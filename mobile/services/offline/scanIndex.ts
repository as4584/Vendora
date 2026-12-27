import { applyRule, cleanCode, type LookupField } from "../../utils/barcodeRules";
import type { CountPayload, MovementPayload, ScanIndex, ScanItem, ScanLookup, ScanUnit } from "../scanTypes";

function variants(code: string) {
  if (!/^\d+$/.test(code)) return [code];
  return code.startsWith("0") && code.length > 1 ? [code, "0" + code, code.slice(1)] : [code, "0" + code];
}

export function buildLookup(index: ScanIndex) {
  const items = new Map<string, ScanItem>();
  function add(field: string, value: string | null, item: ScanItem) {
    if (!value) return;
    const key = field + ":" + cleanCode(value);
    if (!items.get(key)?.quantity) items.set(key, item);
  }
  const units = new Map<string, { item: ScanItem; unit: ScanUnit }>();
  for (const item of index.items) {
    for (const unit of item.units ?? []) units.set(unit.code, { item, unit });
    add("label", item.id, item);
    add("rsq_code", item.rsq_code, item);
    add("sku", item.sku, item);
    add("serial_number", item.serial_number, item);
    add("upc", item.upc, item);
    for (const code of item.codes) add("linked", code, item);
    for (const code of item.identifiers ?? []) add("identifier", code, item);
  }
  const labels = new Map(index.locations.map(l => [cleanCode(l.barcode), l]));
  const locations = new Map(index.locations.map(l => [cleanCode(l.code), l]));
  /** A label made before the item had sizes means the size it had then. */
  function sized(hit: ScanLookup): ScanLookup {
    if (hit.unit) return { ...hit, size: hit.item?.sizes?.find(s => s.size.trim().toLowerCase() === hit.unit?.size_key)?.size };
    const codes = variants(hit.matched_by === "label" ? hit.item?.rsq_code ?? "" : hit.code);
    const size = codes.map(code => hit.item?.sizes?.find(s => s.codes.includes(code))).find(Boolean);
    return size ? { ...hit, size: size.size } : hit;
  }
  return (raw: string): ScanLookup => sized(find(raw));
  function find(raw: string): ScanLookup {
    const code = cleanCode(raw);
    const miss: ScanLookup = { code, kind: "unknown", matched_by: null, item: null, location: null };
    function match(value: string, field: string): ScanLookup | null {
      const item = (field === "upc" || field === "linked" ? variants(value) : [value])
        .map(v => items.get(field + ":" + v)).filter((i): i is ScanItem => !!i);
      const best = item.find(i => i.quantity > 0) ?? item[0];
      return best ? { ...miss, code: value, kind: "item", matched_by: field, item: best } : null;
    }
    function candidate(value: string, field: LookupField) {
      if (field !== "auto") return match(value, field);
      return match(value, "linked") ?? match(value, "upc") ?? match(value, "sku") ?? match(value, "serial_number");
    }
    const single = units.get(code);
    if (single) return { ...miss, kind: "item", matched_by: "unit", item: single.item, unit: single.unit };
    if (code.startsWith("RESQLO:ITEM:")) return match(code.slice(12), "label") ?? miss;
    const product = match(code, "rsq_code");
    if (product) return product;
    // Our own printed label: the seller's rules never reinterpret it.
    const own = match(code, "identifier");
    if (own && (own.item?.quantity || own.item?.sizes?.length)) return { ...own, matched_by: "linked" };
    const label = labels.get(code);
    if (label) return { ...miss, kind: "location", matched_by: "location_barcode", location: label };
    for (const rule of index.rules) {
      const value = applyRule(rule, code);
      const hit = value && candidate(value, rule.lookup_field);
      if (hit) return hit;
    }
    const location = locations.get(code);
    return candidate(code, "auto") ?? (location ? { ...miss, kind: "location", matched_by: "location_code", location } : miss);
  }
}

export type StockChange =
  | { kind: "create_item"; body: ScanItem }
  | { kind: "stock_move" | "stock_receive"; body: MovementPayload }
  | { kind: "stock_count"; body: CountPayload }
  | { kind: "quick_sale"; body: { item_id?: string; quantity?: number } }
  | { kind: "sale_order"; body: { lines: { item_id?: string; quantity: number; size?: string; units?: string[] }[] } }
  | { kind: "trade"; body: { give: { item_id: string; quantity?: number; size?: string }[] } }
  | { kind: "update_item"; body: { item_id: string; quantity: number } };

function loose(item: ScanItem) {
  return Math.max(0, item.quantity - item.levels.reduce((sum, l) => sum + l.quantity, 0));
}

/** A positive count first assigns units we already own to the shelf. */
export function countAdjustment(item: ScanItem, locationId: string, difference: number) {
  const current = item.levels.find(l => l.location_id === locationId)?.quantity ?? 0;
  const level = Math.max(-current, difference);
  return { level, owned: level > 0 ? Math.max(0, level - loose(item)) : level };
}

function adjust(item: ScanItem, id: string | null, delta: number) {
  if (!id) return;
  const level = item.levels.find(l => l.location_id === id);
  if (level) level.quantity = Math.max(0, level.quantity + delta);
  else if (delta > 0) item.levels.push({ location_id: id, quantity: delta });
}

export function projectIndex(base: ScanIndex, changes: StockChange[]): ScanIndex {
  const items = new Map(base.items.map(item => [item.id, item]));
  function edit(id?: string) {
    const item = id && items.get(id);
    if (!item) return;
    const copy = { ...item, levels: item.levels.map(l => ({ ...l })) };
    items.set(item.id, copy);
    return copy;
  }
  for (const change of changes) {
    const { body } = change;
    if ("levels" in body) {
      if (!items.has(body.id)) items.set(body.id, body);
    } else if ("location_id" in body) {
      for (const line of body.lines) {
        const item = edit(line.item_id);
        if (!item) continue;
        const delta = countAdjustment(item, body.location_id, line.counted - line.expected);
        item.quantity += delta.owned;
        adjust(item, body.location_id, delta.level);
      }
    } else if ("to_location_id" in body) {
      const item = edit(body.item_id);
      if (!item) continue;
      const available = body.from_location_id === null ? loose(item)
        : item.levels.find(l => l.location_id === body.from_location_id)?.quantity ?? 0;
      const qty = body.kind === "receive" ? body.quantity : Math.min(body.quantity, available);
      if (body.kind === "receive") item.quantity += qty;
      else adjust(item, body.from_location_id, -qty);
      adjust(item, body.to_location_id, qty);
    } else {
      const lines: { item_id?: string; quantity?: number; size?: string; units?: string[] }[] = "give" in body ? body.give : "lines" in body ? body.lines : [body];
      for (const line of lines) {
        const item = edit(line.item_id);
        if (!item) continue;
        const next = change.kind === "update_item" ? change.body.quantity : item.quantity - (line.quantity ?? 1);
        let remaining = item.quantity - Math.max(0, next) - loose(item);
        item.quantity = Math.max(0, next);
        // Sold on this phone: the same sticker can't be sold again while waiting to sync.
        if (line.units?.length) item.units = item.units?.filter(u => !line.units?.includes(u.code));
        const gone = line.size?.trim().toLowerCase();
        if (gone) item.sizes = item.sizes?.map(s => s.size.trim().toLowerCase() === gone
          ? { ...s, quantity: Math.max(0, s.quantity - (line.quantity ?? 1)) } : s);
        if (change.kind !== "update_item" && change.kind !== "trade") item.sold += line.quantity ?? 1;
        const fullest = [...item.levels].sort((a, b) => b.quantity - a.quantity || a.location_id.localeCompare(b.location_id));
        for (const level of fullest) {
          if (remaining <= 0) break;
          const take = Math.min(remaining, level.quantity);
          level.quantity -= take;
          remaining -= take;
        }
      }
    }
  }
  const locations = base.locations.map(l => ({ ...l, units: 0, products: 0 }));
  const byId = new Map(locations.map(l => [l.id, l]));
  for (const item of items.values()) {
    for (const level of item.levels) {
      const location = byId.get(level.location_id);
      if (location && level.quantity > 0) {
        location.units += level.quantity;
        location.products++;
      }
    }
  }
  return { ...base, items: Array.from(items.values()), locations };
}
