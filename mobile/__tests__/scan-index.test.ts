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
