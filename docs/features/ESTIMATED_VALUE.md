# Estimated value

For people who only track what they have: Resqlo estimates what unpriced items are worth.

## Rules
- An estimate is never written to `expected_sell_price` or `buy_price`, and never used for a sale, label, listing, profit or tax figure. The seller can copy it into the price with one tap.
- Shown as a range with its source. eBay asking prices are called "asking prices", never "sold".
- No estimate is better than a wrong one: too few or too scattered matches, or a generic name ("Black Tee"), gives none.
- Only in-stock items with no `expected_sell_price` are looked up.
- Source: eBay when `EBAY_ENV == "production"` with keys (never the sandbox, its listings are invented). Until then, dated US store prices from upcitemdb, by barcode or by name: new goods only, at least two stores, nothing for items marked used. Its free plan allows 100 lookups a day for the whole server; the sweep stops at 40 left so barcode scanning keeps working. When eBay keys arrive every item is re-checked there.
- Free for everyone for now (Alex, 2026-12-25). The manual comps and suggestion tools stay Pro.

## Data
Table `item_estimates`: `item_id` (PK, FK inventory_items ON DELETE CASCADE), `user_id` (FK users ON DELETE CASCADE, indexed), `status` (`ok` | `no_match`), `low`, `value`, `high` Numeric(10,2) null, `listing_count` int, `kind` (`active_asks` | `sold` | `store`), `source` (`ebay` | `store`), `fingerprint` (hash of what the seller typed), `checked_at` timestamptz, `item_updated_at` timestamptz (skips untouched items). Migration `039`, down_revision `038`.

`value` = median of the kept listings; `low`/`high` = 25th/75th percentile.
An estimate is stale when older than 14 days, or when the item's search text has changed. A changed-text estimate is not shown.

## API
- `ItemResponse.estimate`: `{value, low, high, listing_count, kind, checked_at} | null` (money as decimal strings). Null when the item has its own price or no `ok` row. Lists must not do one query per item.
- `DashboardResponse.estimated_value` (decimal, sum of value x quantity for unpriced in-stock items), `items_estimated` (int).
- A background sweep looks up missing/stale items, a bounded number per run, fairly across sellers. No user action needed.

## Knowing which product it is
**Never guess silently.** Every lookup ends one of three ways: `sure` (show the estimate and what it was based on), `ask` ("Which one is it?" with photos, one tap), or `none` (blank). A wrong `sure` is the only unacceptable outcome; `ask` beats `none` when a real candidate exists.

`backend/app/services/product_match.py` is pure (no database, network or clock) and must never raise, whatever the input: None, empty, 10,000 characters, emoji, other scripts, HTML, SQL, only punctuation, a pasted URL.

`understand()` turns what the seller typed into a search:
- Fixes typos in known brand and product words ("ninja blendr", "addidas", "controler"), expands nicknames (`smart_search.NICKNAMES`), joins and splits ("air pods", "wh1000xm5"). Never "corrects" a word into a different real product or model number.
- Removes noise: quantities ("5x"), prices ("$80", "paid 40"), sizes, condition, shop talk ("great deal!!", "DM me"), duplicated words, dates, bin and SKU notes. Keeps numbers that are part of the product ("Jordan 4", "501", "iPhone 13").
- Barcodes need a valid check digit; made-up ones (000000000000, 123456789012 when invalid, in-store codes starting 2 or 02/04) are ignored.
- Placeholder names ("item 1", "asdf", "test", "misc", "stuff", "blue one") give query None.

`judge()` decides from the results:
- `sure` only when every telling word is explained by the title, nothing important in the title goes unmentioned by the seller (Pro, Max, Mini, GS/kids, storage size, pack count, bundle, edition, another model number), and the remaining products are the same thing.
- Accessories, cases, skins, parts, toys of, posters, shirts about, replicas, custom/modded, empty boxes, games for a console and used/refurbished versions are not the product. If only those remain: `none`.
- Pack count matters: one can is not a 12 pack. Unstated and results differ: `ask`.
- Seller left out something that changes the price (which iPhone 13, which Lego Star Wars set): `ask` with genuinely different choices, not the same product twice, best first, at most 4.
- A barcode result sharing no telling word with a telling name: `ask`, not `sure` (someone scanned the wrong thing).
- When cost is known and the typical price is over 8x or under 1/4 of it: `ask`, even with one choice.
- Used items never get `sure` from new store prices (the caller already skips these; do not rely on it).

Table `item_estimates` also has `matched_title`, `matched_image`, `options` (JSONB) and `chosen_ean`, `chosen_title`; `status` adds `ask` and `dismissed`.

API:
- `ItemResponse.estimate` adds `matched_title: str | null`, `matched_image: str | null`.
- `ItemResponse.estimate_options`: `[{id: str, title: str, image_url: str | null, price: str | null}] | null` when we need to ask.
- `POST /api/v1/inventory/{id}/estimate/answer` body `{"option_id": "..."}` picks one; `{"option_id": null}` means none of these / this estimate is wrong, and hides it until the item is renamed. Returns `ItemResponse`.
- `GET /inventory?needs_match=true` lists items waiting for an answer; `DashboardResponse.items_to_match` counts them.

## Specialist catalogs and sources
Shapes: `backend/app/services/price_types.py`. A specialist module has two async functions and no database use unless stated:
- `look_up(item: ItemFacts) -> Found | None`: None means "not my kind of item". Otherwise ok, ask, or no_match with a `hint`.
- `price(ref: str) -> Found | None`: price exactly what the seller chose earlier. None when it no longer exists.

Both raise `LookupFailed` for 429, 5xx, timeouts and broken replies (a reply without the expected list is broken, not "nothing found"). Network goes through a module-level `httpx.AsyncClient` factory so tests can use `httpx.MockTransport`. Never raise for any item text.

`app/services/card_catalogs.py` (free, no key):
- Pokémon: TCGdex `https://api.tcgdex.net/v2/en` (`/cards?name=`, `/cards/{id}` has `pricing.tcgplayer.{holofoil,normal,reverse-holofoil,...}.marketPrice` in USD with `updated`; `/sets?name=`). Skip Pocket (digital) sets. Magic: Scryfall `https://api.scryfall.com` (User-Agent and Accept headers required, at most 2 searches a second, `prices.usd` / `usd_foil`). Yu-Gi-Oh: YGOPRODeck `https://db.ygoprodeck.com/api/v7` (`cardsetsinfo.php?setcode=`, `cardinfo.php?name=|fname=`; price "0.00" means unknown).
- The printing decides the price: a 1999 Charizard and a 2023 one are different products. `ok` needs one exact printing (number plus set or total, set code, or only one exists). Up to 4 candidates: `ask`. More: `no_match` with a hint such as "Add the number at the bottom of the card, like 199/165".
- Finishes (holo, reverse, foil, 1st edition) that differ in price and were not stated: `ask`.
- Graded (PSA, BGS, CGC, SGC), signed, damaged or played cards, foreign-language cards, sealed boxes, packs, tins and code cards are never priced as a raw near-mint English single: `no_match` with an honest hint, or None for sealed products so the general lookup can try.

`app/services/stockx_prices.py`: shoes, streetwear and collectibles through StockX's official API with the seller's own connected account (`stockx_service.search`, `get_variants`, `find_variant`, `market_data`). Functions take `(db, user_id, ...)`. New items only. A style code in name or SKU that equals `styleId` is exact; otherwise `product_match.judge` decides. Size matters: without one, `no_match` with hint "Add the size to see what it sells for", unless the product has one size. An item with several sizes, or a size StockX does not list, gets its own hint. Range = highest bid to lowest ask, value = last sale if present, otherwise the midpoint; only an ask: no estimate from one hopeful price. Kids, women's and men's sizes are never mixed up.

Clothes are priced from every size at once (`stockx:<product>:all`). The bid used is a real one three quarters up the list, the ask is the lowest. Within 2.5 times of each other: a `market` range with the midpoint. Otherwise the retail price, raised to the bid when only buyers go higher and lowered to the ask when only sellers go lower (then `kind` is `market`). No retail price and only one side, or a single bid over 2.5 times retail: no estimate, and the hint names the item.

StockX limits (1 request a second, 25,000 a day for the whole app): `StockxService` spaces every request, background lookups stop at 20,000 a day and for 15 minutes after a 429 it could not wait out. Search and product prices are kept in memory for the seller until midnight UTC. This assumes one server process; several would need a shared counter.

Lost connection: other sources still try, a product the seller chose says "Connect StockX again", and connecting looks at everything again. StockX hints and prices are never copied to another seller.

Trust: `ItemResponse.estimate` adds `source_name` (short: "TCGplayer", "StockX", "US stores", "eBay asking prices") and `sources: [{name, price, url, date}]`. The seller sees where every number came from, when it was last updated, and can open the page. `ItemResponse.estimate_hint: str | null` says how to fix an item we could not identify.

### Order and limits
Each sweep first asks the free specialists (cards, then the seller's own StockX, then the brand's official store) for up to 200 due items. What is left joins a queue for eBay or store lookups, which are limited (stores: one a minute, about 60 a day for the whole server). An old estimate stays visible until a new one arrives. A site that fails is retried an hour later for that item, which says so until then; the others carry on. A brand store is asked before StockX, so nothing is spent while its catalog loads, and either one can answer when the other is down. One server process sweeps at a time (advisory lock 39039).

`app/services/brand_stores.py`: Alo, Denim Tears, Hellstar, Sp5der, Gallery Dept, Vale Forever, Purple Brand, BAPE, Essentials, Amiri and Kith publish their current products. Retail price of what is on sale now; past seasons are not there. Loaded one page every 25 seconds per store, once a day: at that pace all eleven gave their full catalog, faster and seven answered 429. Follow robots.txt and never work around a block.

Spreadsheet tabs: an item imported from a tab called "SP5DER" keeps it in `custom_attributes.sheet_tab`, which stands in for a missing brand. Replica wording ("1:1", "replica", "old batch") in the name, brand or tab means no estimate: the price of the real thing would mislead.

Known gaps: graded and sports cards, One Piece/Lorcana, used goods, sold-out streetwear without StockX, Yu-Gi-Oh! first editions. Before charging for estimates, check the terms of each price source for commercial use.

### How a clothing name is matched
Every typed word must be accounted for and every word of the product must be typed, except: the color, the season, the garment type when none was typed, and features the store's own description confirms ("cuffed", "relaxed"). Plain colors use the brand's color group (Espresso is Brown). A color no longer sold gets the line's price when the other colors agree within 25%. A word left out, an unmentioned collab, a "vintage" finish or a missing garment type becomes a question with up to four choices. The same name always gives the same answer, whatever order the store lists its products in.

### Card-grid spreadsheets
`spreadsheet_import._matrix_blocks` follows each size column instead of relying on a "Size / QTY" heading above every block, so forgotten or repeated headings, an empty row, kids' sizes and a blank one-size row no longer lose stock. A color typed in the cell beside the name is joined to it. Blocks that nobody named are still skipped.

## Recognised by photo

`known_photos` (migration `040`) holds products identified from a picture: a 12×12 color grid of the photo, a hash of the name it was typed under, the real name and, when known, one listing price with its link and date. No photo and no seller is stored. `services/known_photos.py` compares an item's photo with it; nothing is sent anywhere.

- `sure`: priced under the real name (catalogs first, then the listing price). If the typed name disagrees with the photo, or two products share the picture, the seller is asked.
- `likely`: always asked, first in the list. `described`: no listing exists, so the hint says what the photo shows and no price is made up.
- A barcode beats a photo. The seller's own name and counts never change.
- Fill it with `python -m scripts.learn_photos photos.json`. That file comes from a seller's sheet: never commit it.

`brand_catalogs` (migration `041`) keeps each brand store's product list across restarts. A limited store resumes at the page it stopped on, and StockX is asked meanwhile.
