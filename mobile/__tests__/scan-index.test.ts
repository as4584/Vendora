import { buildLookup, projectIndex } from "../services/offline/scanIndex";
import type { ScanIndex, ScanItem } from "../services/scanTypes";

const item = {
  id: "x", sku: "A01-B2", serial_number: "sn", codes: ["tag"], quantity: 7,
  upc: "123456789012", rsq_code: "RSQ-000001",
  levels: [{ location_id: "b", quantity: 3 }, { location_id: "a", quantity: 3 }],
  name: "hat", size: null, color: null, status: "in_stock", sold: 0, buy_price: null, expected_sell_price: null,
} satisfies ScanItem;
const index: ScanIndex = {
  generated_at: "", items: [{ ...item, id: "empty", quantity: 0, levels: [] }, item],
  locations: [{ id: "a", barcode: "RSL-123456", code: "A01-B2", name: null, units: 0, products: 0 }],
  rules: [{ prefix: "P", lookup_field: "sku" }],
};

test("labels, rules, linked codes, UPC variants and stock preference", () => {
  const find = buildLookup(index);
  for (const code of ["resqlo:item:x", "rsq-000001", "tag", "0123456789012", "sn", "PA01-B2", "A01-B2"]) {
    expect(find(code).item?.id).toBe("x");
  }
  expect(find("RSL-123456").location?.id).toBe("a");
  expect(find("missing").kind).toBe("unknown");
});

test("sale consumes loose stock then lowest id on a tie, without changing the base", () => {
  const result = projectIndex(index, [{ kind: "quick_sale", body: { item_id: "x", quantity: 3 } }]);
  expect(result.items[1].levels.map(l => l.quantity)).toEqual([3, 1]);
  expect(result.locations[0]).toMatchObject({ units: 1, products: 1 });
  expect(item.quantity).toBe(7);
});

test("moving and finding loose units preserve ownership, then a trade drains the fullest shelf", () => {
  const result = projectIndex(index, [
    { kind: "stock_move", body: { kind: "move", item_id: "x", quantity: 2, from_location_id: "b",
      to_location_id: "a", client_request_id: "move" } },
    { kind: "stock_count", body: { location_id: "a", client_request_id: "count",
      lines: [{ item_id: "x", expected: 5, counted: 7 }] } },
    { kind: "trade", body: { give: [{ item_id: "x", quantity: 4 }] } },
  ]);
  expect(result.items[1].quantity).toBe(4);
  expect(result.items[1].levels.map(l => l.quantity)).toEqual([1, 3]);
});

test("each size's own code finds that size, offline too; old labels mean the size they were made for", () => {
  const shoe: ScanItem = {
    ...item, id: "shoe", sku: "HR", upc: null, serial_number: null, rsq_code: "RSQ-000009", quantity: 3, levels: [],
    codes: ["HR-10", "HR-11", "RSQ-000009", "049000028911"], identifiers: ["HR-10", "HR-11"],
    sizes: [{ size: "10", quantity: 1, codes: ["HR-10", "RSQ-000009"] }, { size: "11", quantity: 2, codes: ["HR-11", "049000028911"] }],
  };
  const find = buildLookup({ ...index, items: [shoe], rules: [{ prefix: "HR", lookup_field: "sku" }] });
  expect(find("hr-11")).toMatchObject({ kind: "item", size: "11", item: { id: "shoe" } });
  expect(find("0049000028911").size).toBe("11");
  expect(find("RSQ-000009").size).toBe("10");
  expect(find("resqlo:item:shoe").size).toBe("10");
  expect(find("HR").size).toBeUndefined(); // the style: the seller picks the size
  const sold = projectIndex({ ...index, items: [shoe] }, [
    { kind: "sale_order", body: { lines: [{ item_id: "shoe", quantity: 2, size: "11" }] } },
    { kind: "trade", body: { give: [{ item_id: "shoe", quantity: 1, size: "10 " }] } },
  ]);
  expect(sold.items[0].sizes?.map(s => s.quantity)).toEqual([0, 0]);
  // Sold out everywhere, and an index saved before sizes existed, still find the item.
  expect(buildLookup(sold)("HR-11").item?.id).toBe("shoe");
  const old = { ...shoe, identifiers: undefined, sizes: undefined };
  expect(buildLookup({ ...index, items: [old] })("HR-11")).toMatchObject({ item: { id: "shoe" } });
});

test("a single unit's own sticker finds that unit, and can't be sold twice while waiting to sync", () => {
  const shoe: ScanItem = { ...item, id: "s", quantity: 2, levels: [], codes: [], sizes: [{ size: "11 W", quantity: 2, codes: [] }],
    units: [{ code: "RSN-000001", size_key: "11 w", status: "in_stock" }, { code: "RSN-000002", size_key: "11 w", status: "in_stock" }] };
  const base = { ...index, items: [shoe] };
  expect(buildLookup(base)("rsn-000001")).toMatchObject({ kind: "item", size: "11 W", unit: { code: "RSN-000001" }, item: { id: "s" } });
  const after = projectIndex(base, [{ kind: "sale_order", body: { lines: [{ item_id: "s", quantity: 1, size: "11 W", units: ["RSN-000001"] }] } }]);
  expect(buildLookup(after)("RSN-000001").kind).toBe("unknown");
  expect(buildLookup(after)("RSN-000002").item?.quantity).toBe(1);
});
