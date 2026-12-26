"""Importing a real shop's spreadsheet: sold rows, one row per pair, and the same sheet again.

The count is never guessed, and what will happen to it is said before anything is added.
"""
import csv
import io

import pytest

from app.models.inventory import InventoryItem, InventoryStockLedger
from app.services.inventory import deduct_stock
from app.services.spreadsheet_import import marked_gone

IMPORTS = "/api/v1/inventory/imports"


@pytest.fixture()
def sheet(client, auth_headers, db, test_user):
    class Sheet:
        def preview(self, rows):
            content = rows
            if not isinstance(rows, bytes):
                buf = io.StringIO()
                writer = csv.DictWriter(buf, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
                writer.writeheader()
                writer.writerows(rows)
                content = buf.getvalue().encode()
            res = client.post(f"{IMPORTS}/preview", files={"file": ("shop.csv", content, "text/csv")}, headers=auth_headers)
            assert res.status_code == 201, res.text
            return res.json()

        def commit(self, preview):
            res = client.post(f"{IMPORTS}/{preview['job_id']}/commit", headers=auth_headers)
            assert res.status_code == 200, res.text
            return res.json()

        def edit(self, preview, row, **body):
            res = client.patch(f"{IMPORTS}/{preview['job_id']}/rows/{row['id']}", json=body, headers=auth_headers)
            assert res.status_code == 200, res.text
            return res.json()

        def add(self, rows):
            """Import it and return what the review said about each row's count."""
            preview = self.preview(rows)
            self.commit(preview)
            return [(r["mapped_data"] or {}).get("_note") for r in preview["rows"]]

        def items(self):
            db.expire_all()
            return db.query(InventoryItem).filter_by(user_id=test_user.id, deleted_at=None).order_by(
                InventoryItem.buy_price, InventoryItem.notes, InventoryItem.id).all()

        def state(self):
            return {
                str(i.id): (i.name, i.quantity, i.status, i.buy_price, i.notes, i.size, i.updated_at,
                            str(i.custom_attributes), str(i.last_import)) for i in self.items()
            }

        def sell(self, item, quantity=1, size=None):
            deduct_stock(db, item, quantity, "sale", "sale", "test")
            if size:
                item.custom_attributes = {**item.custom_attributes, "variants": [
                    {**v, "quantity": v["quantity"] - quantity} if v["size"] == size else v
                    for v in item.custom_attributes["variants"]]}
            db.commit()

        def make(self, **kw):
            item = InventoryItem(user_id=test_user.id, **{"name": "Dunk", "quantity": 1, **kw})
            db.add(item)
            db.commit()
            return item
    return Sheet()


def sizes(item):
    return {v["size"]: v["quantity"] for v in item.custom_attributes["variants"]}


# ─── Sold rows ───────────────────────────────────────────────────────────────

def test_a_row_marked_sold_is_not_stock(sheet):
    words = ["Sold", "SHIPPED", "paid", "Returned to supplier", "Available", "ask Mike", ""]
    rows = [{"SKU": f"D-{n}", "Name": "Dunk", "Qty": 2, "Cost": n, "Status": word} for n, word in enumerate(words)]
    notes = sheet.add(rows)
    assert notes[:4] == [
        "Marked sold, so none in stock.", "Marked shipped, so none in stock.", "Marked paid, so none in stock.",
        "Marked returned to supplier, so none in stock.",
    ]
    assert notes[4:] == [None] * 3
    assert [(i.quantity, i.status) for i in sheet.items()] == [
        (0, "sold"), (0, "sold"), (0, "sold"), (0, "in_stock"), (2, "in_stock"), (2, "in_stock"), (2, "in_stock")]
    before = sheet.state()
    sheet.add(rows)
    assert sheet.state() == before
    # The sale fell through: the seller changes the word back.
    sheet.add([{**rows[0], "Status": "Available"}])
    assert (sheet.items()[0].quantity, sheet.items()[0].status) == (2, "in_stock")


def test_sold_words():
    for word in ("sold", "Sold!", "sold out", "Sold on eBay", "sold to Mike", "delivered", "sent back to vendor"):
        assert marked_gone(word), word
    for word in ("", "unsold", "not sold", "sold in pairs", "returned", "shipped to us", "in stock", "NJ", None):
        assert marked_gone(word) is None, word


def test_marking_an_item_sold_says_what_happens_to_its_stock(sheet):
    sheet.make(sku="D-1", quantity=2, status="in_stock")
    row = {"SKU": "D-1", "Name": "Dunk", "Qty": 2, "Status": "Sold"}
    preview = sheet.preview([row])
    shown, = preview["rows"]
    assert shown["mapped_data"]["quantity"] == 0
    assert shown["mapped_data"]["_note"] == "Marked sold, so none in stock. The app says 2 now. We'll change it to 0."
    # Renaming it keeps the mark; giving it a count takes the mark away.
    kept = sheet.edit(preview, shown, data={"name": "Dunk Low", "sku": "D-1", "quantity": "0"})
    assert kept["mapped_data"]["_note"] == shown["mapped_data"]["_note"]
    stocked = sheet.edit(preview, shown, data={"name": "Dunk Low", "sku": "D-1", "quantity": "1"})
    assert stocked["mapped_data"]["_note"] == "Sheet says 1, app says 2. We'll change the app to 1."
    sheet.edit(preview, shown, data={"name": "Dunk Low", "sku": "D-1", "quantity": "0"})
    sheet.commit(preview)
    assert sheet.items()[0].quantity == 0


# ─── One row per pair ────────────────────────────────────────────────────────

PAIRS = [
    {"SKU": "D-1", "Name": "Dunk", "Size": "9", "Cost": 100, "Notes": "box"},
    {"SKU": "D-1", "Name": "Dunk", "Size": "9", "Cost": 110, "Notes": "no box"},
    {"SKU": "D-1", "Name": "Dunk", "Size": "9", "Cost": 120, "Notes": "scuffed"},
    {"SKU": "D-1", "Name": "Dunk", "Size": "10", "Cost": 130, "Notes": "box"},
]


@pytest.mark.parametrize("code", ["SKU", "UPC"])
def test_one_row_per_pair_stays_one_item_per_pair(sheet, code):
    rows = [{code if k == "SKU" else k: v for k, v in row.items()} for row in PAIRS]
    sheet.add(rows)
    before = sheet.state()
    assert len(before) == 4
    preview = sheet.preview(rows)
    assert len({r["inventory_item_id"] for r in preview["rows"]}) == 4
    assert [r["mapped_data"].get("_note") for r in preview["rows"]] == [None] * 4
    sheet.commit(preview)
    assert sheet.state() == before
    sheet.add(rows[::-1])  # sorted differently
    assert {k: v[:6] for k, v in sheet.state().items()} == {k: v[:6] for k, v in before.items()}


def test_editing_one_pair_changes_only_that_pair(sheet):
    sheet.add(PAIRS)
    ids = [i.id for i in sheet.items()]
    sheet.sell(sheet.items()[1])
    edited = [PAIRS[2], {**PAIRS[0], "Cost": 105}, PAIRS[3], PAIRS[1]]
    sheet.add(edited)
    assert [(i.id, float(i.buy_price), i.quantity) for i in sheet.items()] == [
        (ids[0], 105, 1), (ids[1], 110, 0), (ids[2], 120, 1), (ids[3], 130, 1)]
    # One more pair is one more item, and a row taken out of the sheet touches nothing.
    sheet.add([PAIRS[1], PAIRS[2], {**PAIRS[0], "Cost": 105}, {**PAIRS[0], "Cost": 90, "Notes": "new"}])
    assert [(float(i.buy_price), i.quantity) for i in sheet.items()] == [(90, 1), (105, 1), (110, 0), (120, 1), (130, 1)]


def test_equal_pairs_keep_their_own_counts(sheet):
    rows = [{"SKU": "D-1", "Name": "Dunk", "Size": "9", "Qty": n} for n in (1, 3)]
    sheet.add(rows)
    before = sheet.state()
    sheet.add(rows[::-1])
    assert {k: v[1] for k, v in sheet.state().items()} == {k: v[1] for k, v in before.items()}
    same = [{"SKU": "T-1", "Name": "Tee"}] * 3
    sheet.add(same)
    before = sheet.state()
    sheet.add(same)
    assert len(before) == 5 and sheet.state() == before


def test_a_removed_or_edited_row_does_not_give_its_item_away(sheet):
    sheet.add(PAIRS[:2])
    first, second = sheet.items()
    preview = sheet.preview([*PAIRS[:2], {**PAIRS[2]}])
    one, two, new = preview["rows"]
    assert new["action"] == "create"
    sheet.edit(preview, one, skip=True)
    edited = sheet.edit(preview, two, data={"name": "Dunk", "sku": "D-1", "size": "9", "buy_price": "100", "notes": "box"})
    assert edited["inventory_item_id"] == str(second.id)
    sheet.commit(preview)
    assert [float(i.buy_price) for i in sheet.items() if i.id == first.id] == [100]
    assert len(sheet.items()) == 3


def test_a_copied_row_with_the_same_id_is_a_new_item(sheet):
    item = sheet.make(name="Lamp", quantity=1)
    sheet.add([{"id": item.id, "name": "Lamp", "quantity": 1}, {"id": item.id, "name": "Chair", "quantity": 4}])
    assert sorted((i.name, i.quantity) for i in sheet.items()) == [("Chair", 4), ("Lamp", 1)]


def test_two_open_reviews_of_one_sheet_add_it_once(sheet):
    first, second = sheet.preview(PAIRS), sheet.preview(PAIRS)
    sheet.commit(first)
    before = sheet.state()
    sheet.commit(second)
    assert sheet.state() == before


def test_a_long_list_of_one_shoe_is_quick(sheet):
    rows = [{"SKU": "D-1", "Name": "Dunk", "Size": "9", "Cost": n} for n in range(600)]
    sheet.add(rows)
    ids = {float(i.buy_price): i.id for i in sheet.items()}
    sheet.add([{**row, "Name": "Dunk Low"} for row in rows])
    assert {float(i.buy_price): i.id for i in sheet.items()} == ids


# ─── The same sheet again ────────────────────────────────────────────────────

@pytest.mark.parametrize("row", [{"SKU": "D-1", "Name": "Dunk"}, {"UPC": "00123", "Name": "Dunk"}, {"Name": "Dunk"}])
def test_an_old_sheet_does_not_bring_back_what_the_app_sold(sheet, db, row):
    sheet.add([{**row, "Qty": 3}])
    item, = sheet.items()
    sheet.sell(item, 3)
    assert sheet.add([{**row, "Qty": 3}]) == ["Sheet still says 3, app says 0. We'll keep 0."]
    item, = sheet.items()
    assert (item.quantity, item.status) == (0, "sold")
    # Two more came in: two more to sell, not five.
    assert sheet.add([{**row, "Qty": 5}]) == ["Sheet went from 3 to 5, app says 0. We'll change the app to 2."]
    item, = sheet.items()
    assert (item.quantity, item.status) == (2, "in_stock")
    assert sheet.add([{**row, "Qty": 1}]) == ["Sheet went from 5 to 1, app says 2. We'll change the app to 0."]
    assert sheet.items()[0].quantity == 0
    ledger = db.query(InventoryStockLedger).filter_by(event_type="import_adjust").order_by(InventoryStockLedger.created_at)
    assert [(e.delta_quantity, e.quantity_after) for e in ledger] == [(2, 2), (-2, 0)]


def test_an_item_the_sheet_never_counted_says_what_will_happen(sheet):
    sheet.make(sku="D-1", quantity=0, status="sold")
    row = {"SKU": "D-1", "Name": "Dunk", "Qty": 2}
    assert sheet.add([row]) == ["Sheet says 2, app says 0. We'll change the app to 2."]
    assert (sheet.items()[0].quantity, sheet.items()[0].status) == (2, "in_stock")
    assert sheet.add([row]) == [None]


def test_a_sheet_without_counts_keeps_the_stock(sheet):
    sheet.make(sku="D-1", quantity=5)
    assert sheet.add([{"SKU": "D-1", "Name": "Dunk"}]) == ["No count in your sheet. We'll keep 5."]
    assert sheet.items()[0].quantity == 5


def test_each_size_of_a_card_keeps_its_own_count(sheet):
    sheet.add(b"Name,S,M\nBirch Tee,2,2\n")
    sheet.sell(sheet.items()[0], 1, size="S")
    assert sheet.add(b"Name,S,M\nBirch Tee,2,2\n") == ["Size S: Sheet still says 2, app says 1. We'll keep 1."]
    assert (sheet.items()[0].quantity, sizes(sheet.items()[0])) == (3, {"S": 1, "M": 2})
    sheet.add(b"Name,S,M,L\nBirch Tee,2,5,1\n")
    assert (sheet.items()[0].quantity, sizes(sheet.items()[0])) == (7, {"S": 1, "M": 5, "L": 1})


@pytest.mark.parametrize("code", ["sku", "upc"])
def test_rows_for_single_sizes_change_only_those_sizes(sheet, code):
    sheet.make(**{code: "555"}, quantity=3, custom_attributes={"variants": [{"size": "9", "quantity": 1}, {"size": "10", "quantity": 2}]})

    def rows(nine, ten):
        return [{code: "555", "Name": "Dunk", "Size": s, "Qty": n} for s, n in (("9", nine), ("10", ten))]

    assert sheet.add(rows(4, 2)) == ["Size 9: Sheet says 4, app says 1. We'll change the app to 4.", None]
    item, = sheet.items()
    assert (item.size, item.quantity, sizes(item)) == (None, 6, {"9": 4, "10": 2})
    sheet.sell(item, 2, size="10")
    sheet.add(rows(4, 2))
    sheet.add(rows(3, 2))
    item, = sheet.items()
    assert (item.quantity, sizes(item)) == (3, {"9": 3, "10": 0})


def test_one_sale_written_in_both_the_sheet_and_the_app_counts_once(sheet):
    sheet.add([{"SKU": "D-1", "Name": "Dunk", "Qty": 3}])
    sheet.sell(sheet.items()[0])
    assert sheet.add([{"SKU": "D-1", "Name": "Dunk", "Qty": 2}]) == [None]
    assert sheet.items()[0].quantity == 2
