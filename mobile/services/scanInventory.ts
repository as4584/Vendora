/**
 * Inventory Intelligence client. Screens import only from here.
 */
import type {
  CountPayload, GeneratedIdentifier, InventoryLabelLayout, LocationDetail,
  MovementPayload, ScanIndex, ScanLookup, StockLocation,
} from "./scanTypes";

import { AppState } from "react-native";
import { API_BASE_URL, isNetworkError, onStockChangedElsewhere, request } from "./api";
import { acceptScanDownload, isOnline, readScanChanges, recordStock, subscribeNetwork, subscribeSync } from "./offline";
import { buildLookup, projectIndex } from "./offline/scanIndex";
import { tempId } from "./offline/store";
import { assertSession, captureSession, isCurrentSession, requireAccount, subscribeSession } from "./session";
import { cleanCode } from "../utils/barcodeRules";

let cached: Promise<ScanIndex | null> | undefined;
let lookupBase: ScanIndex | undefined;
let lookup: ReturnType<typeof buildLookup> | undefined;
function invalidate() {
  cached = undefined;
  lookupBase = undefined;
  lookup = undefined;
}
subscribeSession(invalidate);
subscribeSync(invalidate);

function saveStock(body: MovementPayload | CountPayload) {
  const account = requireAccount();
  return recordStock(account, body, (path, payload) =>
    request(path, { method: "POST", body: JSON.stringify(payload) }, true, account), isNetworkError);
}

async function mutate<T>(path: string, body?: unknown): Promise<T> {
  const account = requireAccount();
  const result = await request<T>("/inventory" + path, {
    method: body ? "POST" : "DELETE", body: JSON.stringify(body),
  }, true, account);
  assertSession(account);
  await refreshScanIndex();
  assertSession(account);
  return result;
}

/** Download a fresh index. Resolves false when offline or when local changes are still syncing. */
export async function refreshScanIndex(): Promise<boolean> {
  const account = requireAccount();
  if (!isOnline()) return false;
  const { busy, revision } = await readScanChanges(account);
  if (busy) return false;
  try {
    const base = await request<ScanIndex>("/inventory/scan-index", {}, true, account);
    return await acceptScanDownload(account, revision, base);
  } catch (error) {
    assertSession(account);
    if (isNetworkError(error)) return false;
    throw error;
  }
}
const FOREGROUND_REFRESH_MS = 60_000;

/** Keep the phone ready to scan offline: on launch, on reconnect, on return to the app, and after refunds, imports and deletes. */
export function keepScanIndexFresh(settleMs = 1500): () => void {
  let last = 0;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const refresh = () => {
    last = Date.now();
    void refreshScanIndex().catch(() => undefined);
  };
  const soon = () => {
    clearTimeout(timer);
    timer = setTimeout(refresh, settleMs);
  };
  refresh();
  const stopWrites = onStockChangedElsewhere(soon);
  const stopNetwork = subscribeNetwork(online => { if (online) soon(); });
  const app = AppState.addEventListener("change", state => {
    if (state === "active" && Date.now() - last >= FOREGROUND_REFRESH_MS) refresh();
  });
  return () => {
    clearTimeout(timer);
    stopWrites();
    stopNetwork();
    app.remove();
  };
}
/** Index with every unsynced local change applied. Null until the first download on this phone. */
export async function getScanIndex(): Promise<ScanIndex | null> {
  const session = captureSession();
  if (!session.ownerId) return null;
  if (!cached) {
    cached = readScanChanges(requireAccount(session)).then(({ base, changes }) => {
      assertSession(session);
      return base ? projectIndex(base, changes) : null;
    }).catch(error => {
      if (isCurrentSession(session)) invalidate();
      throw error;
    });
  }
  const index = await cached;
  assertSession(session);
  return index;
}
/** Local first; asks the server only when the phone doesn't know the code and is online. */
export async function lookupScan(code: string): Promise<ScanLookup> {
  const session = captureSession();
  const index = await getScanIndex();
  assertSession(session);
  if (index && lookupBase !== index) {
    lookupBase = index;
    lookup = buildLookup(index);
  }
  const local: ScanLookup = index && lookup ? lookup(code) :
    { code: cleanCode(code), kind: "unknown", matched_by: null, item: null, location: null };
  if (local.kind !== "unknown" || !isOnline() || !session.ownerId) return local;
  try {
    return await request<ScanLookup>(`/inventory/lookup?code=${encodeURIComponent(code)}`, {}, true, session);
  } catch (error) {
    assertSession(session);
    if (isNetworkError(error)) return local;
    throw error;
  }
}
/** Queued when offline. Resolves { pending: true } when saved on this phone only. */
export async function recordMovement(p: Omit<MovementPayload, "client_request_id"> & { client_request_id?: string }): Promise<{ pending: boolean }> {
  return saveStock({ ...p, client_request_id: p.client_request_id || tempId("stock") });
}
export async function recordCount(p: Omit<CountPayload, "client_request_id"> & { client_request_id?: string }): Promise<{ pending: boolean }> {
  return saveStock({ ...p, client_request_id: p.client_request_id || tempId("stock") });
}
/** From the local index (works offline), sorted by code naturally (A01-B2 before A01-B10). */
export async function listLocations(): Promise<StockLocation[]> {
  const index = await getScanIndex();
  return [...(index?.locations ?? [])].sort((a, b) => a.code.localeCompare(b.code, undefined, { numeric: true }));
}
export async function getLocation(id: string): Promise<LocationDetail | null> {
  const index = await getScanIndex();
  const location = index?.locations.find(l => l.id === id);
  if (!location || !index) return null;
  const items = index.items.flatMap(item => {
    const quantity = item.levels.find(l => l.location_id === id)?.quantity ?? 0;
    return quantity > 0 ? [{ item, quantity }] : [];
  });
  return { location, items };
}
/** Online only; these refresh the local index before resolving. */
export async function createLocation(code: string, name?: string): Promise<StockLocation> {
  return mutate("/locations", { code, name });
}
export async function createLocationGrid(prefix: string, rows: number, columns: number): Promise<{ created: StockLocation[]; skipped: string[] }> {
  return mutate("/locations/bulk", { prefix, rows, columns });
}
export async function deleteLocation(id: string): Promise<void> {
  return mutate("/locations/" + encodeURIComponent(id), undefined);
}
export async function generateIdentifiers(itemIds: string[]): Promise<GeneratedIdentifier[]> {
  return mutate("/identifiers/generate", { item_ids: itemIds });
}
/** Absolute authenticated PDF URLs (use with downloadAndShareRemote). */
export function productLabelsUrl(ids: string[], layout: InventoryLabelLayout, perUnit: boolean): string {
  return `${API_BASE_URL}/inventory/labels.pdf?${new URLSearchParams({ ids: ids.join(","), layout, per_unit: String(perUnit), style: "inventory" })}`;
}
export function locationLabelsUrl(ids: string[], layout: InventoryLabelLayout): string {
  return `${API_BASE_URL}/inventory/locations/labels.pdf?${new URLSearchParams({ ids: ids.join(","), layout })}`;
}
