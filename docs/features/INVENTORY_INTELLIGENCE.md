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
| Size code | `HR9060-11` | One per sellable size (or one for an item without sizes). Made from the SKU and size the first time it is needed, or the seller's own barcode. Never changes on restock, reprint or sale. Changing it keeps the old code scanning. Stored as an `item_barcodes` row with `is_identifier`. |
| Unit number | `RSN-000123` | Optional, per item: one permanent number per single unit. From a per-business counter that only goes up, unique in the database, never reused after a sale, undo or delete. Each remembers the delivery it came in and when. |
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
GET    /inventory/labels.pdf?ids=&per_unit=&layout=thermal|large|sheet&style=price|inventory|label&w=&h=&show=
GET    /inventory/{item_id}/variants                each size: stock and its code (made here once if missing)
PUT    /inventory/{item_id}/identifier              {size, code}: use the seller's own code
POST   /inventory/{item_id}/restock                 {client_request_id, lines: [{size, quantity, identifier?}], current_size?}
GET    /inventory/{item_id}/labels/preview?size=&w=&h=&show=   the exact drawing the PDF uses
GET    /inventory/{item_id}/labels.pdf?size=&copies=&w=&h=&sheet=&show=   never changes stock or codes
```

- Restock: every line or none; replaying the same request id returns `duplicate: true` and adds nothing.
  An item without sizes that gets a second size asks `current_size` for the units it already has; its old
  labels and box barcode then mean that size.
- Undo: `PUT /inventory/{item_id}/restocks/{id} {undone}` takes back exactly one delivery, or puts it back with the
  same unit numbers. Refused (409) when some of it already left. `GET /inventory/{item_id}/restocks` lists them.
- Units: `GET|PUT /inventory/{item_id}/units {on}`, `PATCH /inventory/{item_id}/units/{code} {here?, maker_serial?}`. The
  count stays the truth: whatever changes it (sale, refund, import, sync, edit), units are matched to it before the
  commit. A sale without a scan takes the oldest and marks it `assumed`; scanning that sticker later swaps the guess.
  A sale line can name `units`; selling one twice is 409.
- `GET /inventory/deleted` (30 days) and `POST /inventory/{item_id}/restore`.
- Scanning a size code answers with `size`. Sales name the size; when an item has more than one size in
  stock and the sale names none, the server refuses (409 `size_needed`) instead of guessing.
- Label sizes 0.75 to 6 inches; one print holds up to 600 labels. Too-long codes keep the QR and drop the bars.

Shapes are the TypeScript types in `mobile/services/scanTypes.ts` (field names identical).

- Movement body: `{client_request_id, kind: "move"|"receive", item_id, from_location_id, to_location_id, quantity}`.
  `null` location = "not shelved". `receive` requires `from_location_id: null` and adds stock.
  A move with from == to (including both null) is 422. Too few units at the source is 409.
- Idempotency: the same `client_request_id` replayed returns the original movement with
  `duplicate: true` and changes nothing; reused with a different body is 409.
- Count body: `{client_request_id, location_id, lines: [{item_id, counted, expected}]}`. The correction
  applied is `counted - expected` on top of the current level, so a sale or move made since the
  count isn't undone. Extra units come from "not shelved" first, then increase stock; missing units reduce stock.

## Counts that come from somewhere else

The app sells between two looks at a sheet or a shop, so an outside number is never copied over ours. We remember
the last number each source gave and apply only the difference.

- **Spreadsheet import** (`inventory_items.last_import`): same number as last time changes nothing; a new number adds or
  takes the difference; a new number equal to ours is the same sale written down twice. The review shows what will happen
  to each count before anything is saved. One row per pair stays one item per pair. Rows marked sold have no stock.
- **Google Sheets sync**: only cells edited since our last write apply, with the same rule for counts. Deleted items stay deleted.
  An empty cell is no opinion, never zero. "Sold" in the status column means none left. Linking our own sheet again keeps our
  count. Items are saved before anything is written to Google, so a checkout never waits for Google.
- **Locks**: always the item first (several: by id, `lock_items`), then its link or its outbox job.
- **Square, Clover, Lightspeed, eBay** (`inventory_external_links.last_quantity`): everything is read before anything is
  written, so a failed read changes nothing. Links made before migration 046 only remember the count at their first sync.
  A change from one shop is passed on to the item's other listings.
- Cancelled or fully refunded sales there become `failed` and are no income; partial refunds come off.
  A refund without a cancellation doesn't restock, since the item may not be back.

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

- Size-run items (one item holding many sizes) are shelved as a whole, not per size; each size has its own code and stock count.
- Colors are separate items ("It came in another color" starts one filled in).
- One login is one business. Separate employee logins and roles are not part of this module.
- Unique used goods (phones, graded cards) are one item each, so each gets its own Resqlo ID;
  scanning the item's serial number also finds it.
