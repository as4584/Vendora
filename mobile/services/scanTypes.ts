/** Wire types for Inventory Intelligence. Contract: docs/features/INVENTORY_INTELLIGENCE.md */
import type { RuleShape, LookupField } from "../utils/barcodeRules";

export interface StockLevel { location_id: string; quantity: number }

export interface ScanUnit { code: string; size_key: string; status: string }

/** An inventory item as the scanner needs it: small, no photos. */
export interface ScanItem {
  id: string;
  name: string;
  rsq_code: string | null;
  sku: string | null;
  upc: string | null;
  serial_number: string | null;
  size: string | null;
  color: string | null;
  status: string;
  quantity: number;
  /** Units sold, net of refunds. */
  sold: number;
  buy_price: string | null;
  expected_sell_price: string | null;
  /** Extra store barcodes linked to this item. */
  codes: string[];
  /** Of those codes, the ones printed on our own labels. Missing from an index saved by an older app. */
  identifiers?: string[];
  /** Each size with its stock and its own codes. */
  sizes?: { size: string; quantity: number; codes: string[] }[];
  /** Numbered units that can be sold by their own sticker. */
  units?: ScanUnit[];
  levels: StockLevel[];
}

export interface StockLocation {
  id: string;
  code: string;
  name: string | null;
  /** Permanent label barcode, RSL-XXXXXX. */
  barcode: string;
  units: number;
  products: number;
}

export interface ScanIndex {
  generated_at: string;
  items: ScanItem[];
  locations: StockLocation[];
  rules: (RuleShape & { lookup_field: LookupField })[];
}

export interface ScanLookup {
  code: string;
  kind: "item" | "location" | "unknown";
  matched_by: string | null;
  item: ScanItem | null;
  location: StockLocation | null;
  /** Which size of the item was scanned, when the code says. */
  size?: string | null;
  /** The one physical unit whose own sticker was scanned. */
  unit?: ScanUnit | null;
}

export interface MovementPayload {
  client_request_id: string;
  kind: "move" | "receive";
  item_id: string;
  from_location_id: string | null;
  to_location_id: string | null;
  quantity: number;
}

export interface StockMovement {
  id: string;
  kind: "move" | "receive" | "count" | "auto";
  item_id: string;
  from_location_id: string | null;
  to_location_id: string | null;
  from_code: string | null;
  to_code: string | null;
  /** Units moved. For counts: the signed correction. */
  quantity: number;
  created_at: string;
}

export interface MovementResult { movement: StockMovement; item: ScanItem; duplicate: boolean }

export interface CountPayload {
  client_request_id: string;
  location_id: string;
  lines: { item_id: string; counted: number; expected: number }[];
}

export interface CountResult {
  lines: { item_id: string; delta: number; quantity: number }[];
  duplicate: boolean;
}

export interface LocationDetail {
  location: StockLocation;
  items: { item: ScanItem; quantity: number }[];
}

export interface GeneratedIdentifier { item_id: string; rsq_code: string; sku: string | null }

export type InventoryLabelLayout = "thermal" | "large" | "sheet";
