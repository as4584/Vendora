/** Sizes, restocking and labels. Contract: docs/features/INVENTORY_INTELLIGENCE.md */
import AsyncStorage from "@react-native-async-storage/async-storage";
import { Platform } from "react-native";
import * as FileSystem from "expo-file-system/legacy";
import * as Print from "expo-print";
import { API_BASE_URL, getToken, request, type InventoryItem } from "./api";
import { captureSession } from "./session";
import { refreshScanIndex } from "./scanInventory";
import { downloadAndShareRemote } from "../utils/fileActions";

export interface Variant { size: string | null; quantity: number; identifier: string; codes: string[] }
export interface ItemVariants {
  item_id: string;
  name: string;
  color: string | null;
  size: string | null;
  price: string | null;
  quantity: number;
  sized: boolean;
  /** Each single one has its own number. */
  track_units?: boolean;
  variants: Variant[];
}
export interface RestockLine { size: string | null; quantity: number; identifier?: string }
export interface RestockResult extends ItemVariants { added: number; duplicate: boolean; restock_id: string }
export interface Restock {
  id: string;
  created_at: string;
  quantity: number;
  lines: { size: string; quantity: number }[];
  undone_at: string | null;
}
export interface Unit {
  code: string;
  size: string | null;
  status: "in_stock" | "sold" | "removed";
  received_at: string;
  left_at: string | null;
  /** Nobody scanned it: the oldest one was picked. */
  assumed: boolean;
  maker_serial: string | null;
  sold_for: string | null;
  customer: string | null;
}
export interface ItemUnits { item_id: string; name: string; on: boolean; units: Unit[] }

const at = (id: string, rest: string) => `/inventory/${encodeURIComponent(id)}/${rest}`;

export function getVariants(id: string): Promise<ItemVariants> {
  return request(at(id, "variants"));
}
export function setIdentifier(id: string, size: string | null, code: string): Promise<ItemVariants> {
  return request(at(id, "identifier"), { method: "PUT", body: JSON.stringify({ size, code }) });
}
export function restockItem(id: string, body: {
  client_request_id: string; lines: RestockLine[]; current_size?: string;
}): Promise<RestockResult> {
  return request(at(id, "restock"), { method: "POST", body: JSON.stringify(body) });
}
export function listRestocks(id: string): Promise<Restock[]> {
  return request(at(id, "restocks"));
}
/** Take back exactly one delivery, or put it back. */
export function undoRestock(id: string, restock: string, undone: boolean): Promise<Restock[]> {
  return request(at(id, `restocks/${restock}`), { method: "PUT", body: JSON.stringify({ undone }) });
}
export function getUnits(id: string): Promise<ItemUnits> {
  return request(at(id, "units"));
}
export function switchUnits(id: string, on: boolean): Promise<ItemUnits> {
  return request(at(id, "units"), { method: "PUT", body: JSON.stringify({ on }) });
}
export function updateUnit(id: string, code: string, body: { here?: boolean; maker_serial?: string | null }): Promise<ItemUnits> {
  return request(at(id, `units/${encodeURIComponent(code)}`), { method: "PATCH", body: JSON.stringify(body) });
}
export function listDeleted(): Promise<InventoryItem[]> {
  return request("/inventory/deleted");
}
export function restoreItem(id: string): Promise<InventoryItem> {
  return request(at(id, "restore"), { method: "POST" });
}

// ─── Labels ──────────────────────────────────────────────────────────────────

export type LabelPart = "name" | "variant" | "price" | "code";
export interface LabelLine { size: string | null; copies: number }
export type LabelOp =
  | { x: number; y: number; w: number; h: number; text?: undefined }
  | { x: number; y: number; w: number; text: string; size: number; bold: boolean };
/** The label exactly as it prints, in inches. */
export interface LabelDrawing { width: number; height: number; code: string; ops: LabelOp[] }

export interface Sticker { id: string; w: number; h: number; name: string; hint: string; sheet?: boolean }
export const STICKERS: Sticker[] = [
  // First because label printers like the Rollo know this size without any setup.
  { id: "mini", w: 2, h: 1, name: "Small", hint: '2" x 1"' },
  { id: "small", w: 2.25, h: 1.25, name: "Medium", hint: '2¼" x 1¼"' },
  { id: "long", w: 3.5, h: 1.125, name: "Long", hint: '3½" x 1⅛"' },
  { id: "big", w: 3, h: 2, name: "Big", hint: '3" x 2"' },
  { id: "shipping", w: 4, h: 6, name: "Shipping", hint: '4" x 6"' },
  { id: "sheet", w: 2.625, h: 1, name: "Full page", hint: "30 on a page", sheet: true },
];
export const MIN_INCHES = 0.75;
export const MAX_INCHES = 6;

export interface LabelPrefs {
  sticker: string;
  /** Used when sticker is "custom". */
  w: number;
  h: number;
  parts: LabelPart[];
  /** iPhone only: prints there without asking again. */
  printer?: { name: string; url: string };
}
export const ALL_PARTS: LabelPart[] = ["name", "variant", "price", "code"];
const DEFAULTS: LabelPrefs = { sticker: "mini", w: 2, h: 1, parts: ALL_PARTS };
export const goodInches = (n: unknown): n is number => typeof n === "number" && n >= MIN_INCHES && n <= MAX_INCHES;
const prefsKey = () => `resqlo.labels.v1.${captureSession().ownerId}`;

export async function loadLabelPrefs(): Promise<LabelPrefs> {
  try {
    const saved = JSON.parse(await AsyncStorage.getItem(prefsKey()) ?? "{}");
    return {
      sticker: saved.sticker === "custom" || STICKERS.some(s => s.id === saved.sticker) ? saved.sticker : DEFAULTS.sticker,
      w: goodInches(saved.w) ? saved.w : DEFAULTS.w,
      h: goodInches(saved.h) ? saved.h : DEFAULTS.h,
      parts: Array.isArray(saved.parts) ? ALL_PARTS.filter(p => saved.parts.includes(p)) : ALL_PARTS,
      ...(saved.printer?.url ? { printer: saved.printer } : {}),
    };
  } catch {
    return DEFAULTS;
  }
}
export async function saveLabelPrefs(prefs: LabelPrefs): Promise<void> {
  await AsyncStorage.setItem(prefsKey(), JSON.stringify(prefs)).catch(() => undefined);
}
export function stickerOf(prefs: LabelPrefs): Sticker {
  return STICKERS.find(s => s.id === prefs.sticker) ??
    { id: "custom", w: prefs.w, h: prefs.h, name: "Another size", hint: `${prefs.w}" x ${prefs.h}"` };
}

function design(query: URLSearchParams, paper: { w: number; h: number }, parts: LabelPart[]) {
  query.append("w", String(paper.w));
  query.append("h", String(paper.h));
  for (const part of parts) query.append("show", part);
  return query;
}
export function getLabelDrawing(
  id: string, size: string | null, paper: { w: number; h: number }, parts: LabelPart[], unit?: string,
): Promise<LabelDrawing> {
  return request(at(id, `labels/preview?${design(new URLSearchParams(unit ? { unit } : { size: size ?? "" }), paper, parts)}`));
}
/** Exact copies of exact sizes of one item. */
export function labelsUrl(id: string, lines: LabelLine[], prefs: LabelPrefs, unit?: string): string {
  const sticker = stickerOf(prefs);
  const query = new URLSearchParams();
  if (unit) query.append("unit", unit);
  else for (const line of lines) {
    query.append("size", line.size ?? "");
    query.append("copies", String(line.copies));
  }
  if (sticker.sheet) query.append("sheet", "true");
  return `${API_BASE_URL}${at(id, "labels.pdf")}?${design(query, sticker, prefs.parts)}`;
}
/** Every size of many items: one label each, or one per unit in stock. */
export function manyLabelsUrl(ids: string[], perUnit: boolean, prefs: LabelPrefs): string {
  const sticker = stickerOf(prefs);
  const query = new URLSearchParams({ ids: ids.join(","), style: "label", per_unit: String(perUnit) });
  if (sticker.sheet) query.append("layout", "sheet");
  return `${API_BASE_URL}/inventory/labels.pdf?${design(query, sticker, prefs.parts)}`;
}

const failed = (status: number) => status === 422
  ? "That is more labels than fit in one print. Print fewer at a time."
  : `Could not make the labels (${status}).`;

/** Hand the labels to another app: a label printer's own app, Files, email. */
export async function shareLabels(url: string): Promise<void> {
  await downloadAndShareRemote(url, "resqlo-labels.pdf", await getToken(), "application/pdf", failed);
  // Labels made for the first time carry new codes: learn them now so they scan with no signal.
  void refreshScanIndex().catch(() => undefined);
}

/** Null when the seller closed the list without choosing. */
export async function choosePrinter(): Promise<LabelPrefs["printer"] | null> {
  try {
    const { name, url } = await Print.selectPrinterAsync();
    return { name, url };
  } catch (error) {
    if (closedByUser(error)) return null;
    throw error;
  }
}

/** False when the seller closed the print screen without printing. */
export async function printLabels(url: string, printer?: LabelPrefs["printer"]): Promise<boolean> {
  if (Platform.OS === "web") {
    await shareLabels(url);
    return true;
  }
  const file = await FileSystem.downloadAsync(url, `${FileSystem.cacheDirectory}resqlo-labels.pdf`, {
    headers: { Authorization: `Bearer ${await getToken()}` },
  });
  if (file.status >= 400) throw new Error(failed(file.status));
  void refreshScanIndex().catch(() => undefined);
  try {
    await Print.printAsync({ uri: file.uri, ...(printer ? { printerUrl: printer.url } : {}) });
    return true;
  } catch (error) {
    if (closedByUser(error)) return false;
    throw error;
  }
}
const closedByUser = (error: unknown) =>
  /not complete|incomplete|cancel/i.test(error instanceof Error ? error.message : "");
