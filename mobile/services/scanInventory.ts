/**
 * Inventory Intelligence client. Screens import only from here.
 * STUB: signatures are the contract; bodies are implemented by the offline workstream.
 */
import type {
  CountPayload, GeneratedIdentifier, InventoryLabelLayout, LocationDetail,
  MovementPayload, ScanIndex, ScanLookup, StockLocation,
} from "./scanTypes";

const todo = (): never => { throw new Error("not implemented"); };

/** Download a fresh index. Resolves false when offline or when local changes are still syncing. */
export async function refreshScanIndex(): Promise<boolean> { return todo(); }
/** Index with every unsynced local change applied. Null until the first download on this phone. */
export async function getScanIndex(): Promise<ScanIndex | null> { return todo(); }
/** Local first; asks the server only when the phone doesn't know the code and is online. */
export async function lookupScan(code: string): Promise<ScanLookup> { return todo(); }
/** Queued when offline. Resolves { pending: true } when saved on this phone only. */
export async function recordMovement(p: Omit<MovementPayload, "client_request_id"> & { client_request_id?: string }): Promise<{ pending: boolean }> { return todo(); }
export async function recordCount(p: Omit<CountPayload, "client_request_id"> & { client_request_id?: string }): Promise<{ pending: boolean }> { return todo(); }
/** From the local index (works offline), sorted by code naturally (A01-B2 before A01-B10). */
export async function listLocations(): Promise<StockLocation[]> { return todo(); }
export async function getLocation(id: string): Promise<LocationDetail | null> { return todo(); }
/** Online only; these refresh the local index before resolving. */
export async function createLocation(code: string, name?: string): Promise<StockLocation> { return todo(); }
export async function createLocationGrid(prefix: string, rows: number, columns: number): Promise<{ created: StockLocation[]; skipped: string[] }> { return todo(); }
export async function deleteLocation(id: string): Promise<void> { return todo(); }
export async function generateIdentifiers(itemIds: string[]): Promise<GeneratedIdentifier[]> { return todo(); }
/** Absolute authenticated PDF URLs (use with downloadAndShareRemote). */
export function productLabelsUrl(ids: string[], layout: InventoryLabelLayout, perUnit: boolean): string { return todo(); }
export function locationLabelsUrl(ids: string[], layout: InventoryLabelLayout): string { return todo(); }
