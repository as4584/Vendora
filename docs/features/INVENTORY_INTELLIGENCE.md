# Resqlo Inventory Intelligence

Turn any smartphone into a professional inventory scanner: create product
barcodes, organize shelves, track stock and sell, with no dedicated hardware.

## Concepts

| Thing | Example | Rule |
|---|---|---|
| Resqlo ID | `RSQ-000128` | Permanent, per item, unique within a business. Allocated by the database, never edited or reused. This is what product labels encode. |
| SKU | `TSH-BLK-M-0001` | Human-readable, editable. Generated only when the item has none. A generated SKU never enters the shared cross-store catalog. |
| UPC / EAN | `012345678905` | The manufacturer's barcode. Recognized, never invented. |
| Resqlo catalog code | `RQ-XXXXXXX` | Existing feature: one code per product *across* stores. Unrelated to the per-business Resqlo ID. |
| Location | `A01-B2` | A shelf or bin. Its label encodes a permanent `RSL-XXXXXX`, so renaming a shelf never invalidates a printed label. |

## Stock model

- `inventory_items.quantity` stays the single source of truth for units owned.
- `stock_levels` says where units are. **Not shelved = quantity - sum(levels)**; it is
  computed, never stored, so it cannot drift.
- Invariant: `0 <= sum(levels) <= quantity`, always, on every write path (sales, refunds,
  imports, eBay/Square/Clover/Lightspeed/Sheets sync, manual edits). When quantity falls,
  not-shelved units go first, then the fullest shelf, with an `auto` movement recorded.
- `stock_movements` is append-only: who, what, from, to, how many, when. Location codes are
  copied in, so history survives a deleted shelf.
- A move never changes quantity owned. Receiving and counting do, through the existing
  `inventory_stock_ledger`, so marketplaces are updated exactly as for any stock change.

## HTTP API (all under /api/v1, bearer auth, scoped to the signed-in business)

Another business's item or location id always answers 404.

```
GET    /inventory/scan-index
GET    /inventory/lookup?code=...
POST   /inventory/identifiers/generate   {item_ids: uuid[1..500]}
GET    /inventory/locations
POST   /inventory/locations              {code, name?}
POST   /inventory/locations/bulk         {prefix, rows 1..26, columns 1..50}
GET    /inventory/locations/labels.pdf?ids=a,b&layout=thermal|large|sheet
GET    /inventory/locations/{location_id}
PATCH  /inventory/locations/{location_id} {code?, name?}
DELETE /inventory/locations/{location_id}  409 while it holds stock
POST   /inventory/movements
GET    /inventory/movements?item_id=&location_id=&limit=
POST   /inventory/counts
GET    /inventory/labels.pdf?ids=&per_unit=&layout=thermal|large|sheet&style=price|inventory
```

Shapes are the TypeScript types in `mobile/services/scanTypes.ts` (field names identical).

- Movement body: `{client_request_id, kind: "move"|"receive", item_id, from_location_id, to_location_id, quantity}`.
  `null` location = "not shelved". `receive` requires `from_location_id: null` and adds stock.
  A move with from == to (including both null) is 422. Too few units at the source is 409.
- Idempotency: the same `client_request_id` replayed returns the original movement with
  `duplicate: true` and changes nothing; reused with a different body is 409.
- Count body: `{client_request_id, location_id, lines: [{item_id, counted, expected}]}`. The correction
  applied is `counted - expected` on top of the current level, so a sale or move made since the
  count isn't undone. Extra units come from "not shelved" first, then increase stock; missing units reduce stock.

## Label encoding

- Product labels: Code 128 of the Resqlo ID, plus the existing QR `resqlo:item:<id>`.
- Location labels: Code 128 of `RSL-XXXXXX`, large readable code (`A01-B2`).
- Bars are whole printer dots at 203 dpi, at least 2 dots per module, with 10-module quiet zones.

## Offline

The scan index is stored per account on the phone. Lookups are local first. Moves, receipts
and counts join the existing durable outbox, are shown immediately, and sync automatically.
Anything still waiting is retried after 3 seconds, backing off to once a minute. The index refreshes at launch, on
reconnect, on return to the app, and after new items, trades, refunds, imports, deletes and label printing.

## Known limits

- Size-run items (one item holding many sizes) are shelved as a whole, not per size.
- One login is one business. Separate employee logins and roles are not part of this module.
- Unique used goods (phones, graded cards) are one item each, so each gets its own Resqlo ID;
  scanning the item's serial number also finds it.
