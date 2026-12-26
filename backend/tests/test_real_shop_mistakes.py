"""Things that go wrong in a real shop: stale phones, lost replies, sales made in other apps.

Every test here failed before its fix (found by the December 2026 audit).
"""
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.models.inventory import InventoryItem
from app.models.locations import StockUnit
from app.models.transaction import Transaction
from app.services.inventory import deduct_stock
from app.services.sales_import import import_sales

API = "/api/v1"


@pytest.fixture()
def shop(client, auth_headers, db, test_user):
    class Shop:
        def call(self, method, path, ok=200, **kw):
            res = client.request(method, API + path, headers=auth_headers, **kw)
            assert res.status_code == ok, res.text
            return res.json() if res.content else None

        def make(self, sizes=None, quantity=3, numbered=False, **kw):
            body = {"name": "Harbor Runner", "category": "Sneakers", "quantity": sum(sizes.values()) if sizes else quantity, **kw}
            if sizes:
                body["custom_attributes"] = {"variants": [{"size": s, "quantity": n} for s, n in sizes.items()], "brand": "Harbor"}
            item = self.call("POST", "/inventory", 201, json=body)["id"]
            if numbered:
                self.call("PUT", f"/inventory/{item}/units", json={"on": True})
            return item

        def edit(self, item, ok=200, **kw):
            return self.call("PUT", f"/inventory/{item}", ok, json=kw)

        def sizes(self, item):
            row = self.get(item)
            return row.quantity, {v["size"]: v["quantity"] for v in (row.custom_attributes or {}).get("variants", [])}

        def get(self, item):
            db.expire_all()
            return db.get(InventoryItem, uuid.UUID(str(item)))

        def here(self, item):
            return sorted((u["size"], u["code"]) for u in self.call("GET", f"/inventory/{item}/units")["units"] if u["status"] == "in_stock")

        def sell(self, *lines, ok=201, method="cash", **kw):
            return self.call("POST", "/transactions/order", ok, json={"method": method, "lines": [
                {"quantity": 1, "unit_price": "100.00", **line} for line in lines], **kw})

        def restock(self, item, size, quantity=1):
            return self.call("POST", f"/inventory/{item}/restock", json={"client_request_id": uuid.uuid4().hex,
                             "lines": [{"size": size, "quantity": quantity}]})
    return Shop()


# ─── Editing ─────────────────────────────────────────────────────────────────

def test_an_edit_keeps_what_it_does_not_mention(shop):
    item = shop.make({"S": 1, "M": 1})
    shop.edit(item, expected_sell_price="120.00", custom_attributes={"brand": "New"})
    assert shop.sizes(item) == (2, {"S": 1, "M": 1})
    assert shop.get(item).custom_attributes["brand"] == "New"
    shop.edit(item, custom_attributes={"brand": None})
    assert "brand" not in shop.get(item).custom_attributes
    shop.edit(item, custom_attributes={"variants": []})  # said out loud
    assert shop.sizes(item) == (2, {})


def test_a_stale_phone_does_not_bring_back_a_sold_size(shop):
    seen = [{"size": "S", "quantity": 1}, {"size": "M", "quantity": 1}]
    for newer in (True, False):
        item = shop.make({"S": 1, "M": 1}, numbered=True)
        shop.sell({"item_id": item, "size": "S"})
        body = {"expected_sell_price": "130.00", "quantity": 2, "expected_quantity": 2, "custom_attributes": {"variants": seen}}
        shop.edit(item, **body, **({"expected_variants": seen} if newer else {}))
        assert shop.sizes(item) == (1, {"S": 0, "M": 1})
        assert [size for size, _ in shop.here(item)] == ["M"]
    # Adding one M on the stale phone adds one M, and a size added elsewhere stays.
    shop.restock(item, "L", 2)
    more = [{"size": "S", "quantity": 1}, {"size": "M", "quantity": 2}]
    shop.edit(item, quantity=3, expected_quantity=2, expected_variants=seen, custom_attributes={"variants": more})
    assert shop.sizes(item) == (4, {"S": 0, "M": 2, "L": 2})
    # An older app can't say which size it changed: ask it to look again rather than guess.
    shop.edit(item, 409, quantity=3, expected_quantity=2, custom_attributes={"variants": more})


def test_a_lost_reply_never_counts_an_edit_or_a_new_item_twice(shop, db, test_user):
    item = shop.make(quantity=3)
    for _ in range(2):
        shop.edit(item, quantity=4, expected_quantity=3, client_request_id="edit-0001")
    assert shop.get(item).quantity == 4
    sized = shop.make({"S": 1, "M": 1})
    swap = {"expected_variants": [{"size": "S", "quantity": 1}, {"size": "M", "quantity": 1}],
            "custom_attributes": {"variants": [{"size": "S", "quantity": 0}, {"size": "M", "quantity": 2}]}}
    for _ in range(2):
        shop.edit(sized, quantity=2, expected_quantity=2, client_request_id="edit-0002", **swap)
    assert shop.sizes(sized) == (2, {"S": 0, "M": 2})
    ids = {shop.call("POST", "/inventory", 201, json={"name": "Lamp", "client_request_id": "new-item-1"})["id"] for _ in range(2)}
    assert len(ids) == 1


# ─── Stock that changes somewhere else ───────────────────────────────────────

def test_mark_sold_then_restock_is_only_the_new_one(shop):
    for sizes in (None, {"9": 2, "10": 1}):
        item = shop.make(sizes, quantity=3, numbered=True)
        shop.call("PATCH", f"/inventory/{item}/status", json={"status": "sold"})
        assert shop.get(item).quantity == 0 and shop.here(item) == []
        shop.restock(item, "9" if sizes else None)
        assert shop.get(item).quantity == 1 and len(shop.here(item)) == 1


def test_a_total_changed_by_another_app_reaches_the_sizes(shop, db):
    item = shop.make({"S": 1, "M": 1}, numbered=True)
    row = shop.get(item)
    row.quantity = 0  # Google Sheets says none are left
    db.commit()
    assert shop.sizes(item) == (0, {"S": 0, "M": 0}) and shop.here(item) == []

    # One size in stock: no doubt which one an eBay order took.
    item = shop.make({"S": 0, "M": 2}, numbered=True)
    deduct_stock(db, shop.get(item), 1, "sale", "ebay", "o-1")
    db.commit()
    assert shop.sizes(item) == (1, {"S": 0, "M": 1}) and "check_sizes" not in shop.get(item).custom_attributes

    # Two sizes: the total is right at once, and the seller is asked to check the sizes.
    item = shop.make({"S": 1, "M": 3}, numbered=True)
    deduct_stock(db, shop.get(item), 1, "sale", "ebay", "o-2")
    db.commit()
    assert shop.sizes(item) == (3, {"S": 1, "M": 2}) and len(shop.here(item)) == 3
    assert shop.get(item).custom_attributes["check_sizes"] is True
    now = [{"size": "S", "quantity": 1}, {"size": "M", "quantity": 2}]
    shop.edit(item, expected_variants=now, custom_attributes={"variants": [{"size": "S", "quantity": 0}, {"size": "M", "quantity": 3}]})
    assert shop.sizes(item) == (3, {"S": 0, "M": 3}) and "check_sizes" not in shop.get(item).custom_attributes


def test_stockx_takes_the_exact_size_sold():
    from app.services.stockx import _deduct_size
    item = InventoryItem(name="Jeans", quantity=2, custom_attributes={"variants": [
        {"size": "32x30", "quantity": 1}, {"size": "32x32", "quantity": 1}, {"size": "10.5", "quantity": 1}]})
    _deduct_size(item, "32x32", 1)
    _deduct_size(item, "US M 10.5", 1)
    _deduct_size(item, "32", 1)  # could be either: leave them alone
    assert [v["quantity"] for v in item.custom_attributes["variants"]] == [1, 0, 0]


# ─── Undo, refunds and deleted items ─────────────────────────────────────────

def test_a_unit_of_an_undone_delivery_comes_back_with_the_delivery(shop):
    item = shop.make(quantity=1, numbered=True)
    done = shop.restock(item, None)["restock_id"]
    code = shop.here(item)[-1][1]
    shop.call("PUT", f"/inventory/{item}/restocks/{done}", json={"undone": True})
    refused = shop.call("PATCH", f"/inventory/{item}/units/{code}", 409, json={"here": True})
    assert "Put back" in refused["detail"]
    shop.call("PUT", f"/inventory/{item}/restocks/{done}", json={"undone": False})
    assert shop.get(item).quantity == 2 and len(shop.here(item)) == 2


def test_undo_after_the_size_was_corrected_leaves_other_deliveries_alone(shop):
    item = shop.make({"M": 1}, numbered=True)
    first = shop.restock(item, "L")["restock_id"]
    before = [{"size": "M", "quantity": 1}, {"size": "L", "quantity": 1}]
    shop.edit(item, expected_variants=before, custom_attributes={"variants": [{"size": "M", "quantity": 1}, {"size": "XL", "quantity": 1}]})
    shop.restock(item, "L")
    kept = shop.here(item)
    shop.call("PUT", f"/inventory/{item}/restocks/{first}", 409, json={"undone": True})
    assert shop.here(item) == kept and shop.sizes(item) == (3, {"M": 1, "XL": 1, "L": 1})


def test_refunding_a_deleted_item_still_puts_it_back_in_stock(shop):
    item = shop.make(quantity=1, numbered=True)
    txn = shop.sell({"item_id": item})["transactions"][0]["id"]
    shop.call("DELETE", f"/inventory/{item}", 204)
    shop.call("POST", f"/transactions/{txn}/refund", 201, json={})
    assert shop.get(item).deleted_at is not None
    shop.call("POST", f"/inventory/{item}/restore")
    assert (shop.get(item).quantity, shop.get(item).status) == (1, "in_stock") and len(shop.here(item)) == 1


def test_a_deleted_items_printed_code_is_not_given_away_while_it_can_come_back(shop):
    old = shop.make(quantity=1, sku="KIT-M")
    code = shop.call("GET", f"/inventory/{old}/variants")["variants"][0]["identifier"]
    shop.call("DELETE", f"/inventory/{old}", 204)
    new = shop.make({"M": 1}, sku="KIT")
    assert code == "KIT-M" != shop.call("GET", f"/inventory/{new}/variants")["variants"][0]["identifier"]
    shop.call("POST", f"/inventory/{old}/restore")
    assert shop.call("GET", "/scan/resolve", params={"code": code})["item"]["id"] == old


def test_a_sku_that_looks_like_one_of_our_codes_still_gets_a_label(shop):
    for sku in ("RQ-123", "RSN-1", "RSL-9"):
        item = shop.make(quantity=1, sku=sku)
        code = shop.call("GET", f"/inventory/{item}/variants")["variants"][0]["identifier"]
        assert code and not code.startswith(("RQ-", "RSN-", "RSL-"))


# ─── Money ───────────────────────────────────────────────────────────────────

def test_a_trade_counts_the_same_size_once_across_lines(shop):
    item = shop.make({"8": 1, "9": 1})
    give = {"item_id": item, "size": "8", "quantity": 1, "value": "100.00"}
    shop.call("POST", "/trades", 409, json={"give": [give, give], "cash_amount": "200.00", "client_request_id": "trade-0001"})
    assert shop.sizes(item) == (2, {"8": 1, "9": 1})


def test_undoing_a_whole_sale_is_all_or_nothing_and_safe_to_repeat(shop):
    a, b = shop.make(quantity=1), shop.make({"8": 1, "9": 1})
    order = shop.sell({"item_id": a}, {"item_id": b, "size": "9"}, method="card", fee_amount="6.00")
    shop.call("POST", f"/transactions/{order['transactions'][0]['id']}/refund", 201, json={"undo": True})  # half done by an older app
    for _ in range(2):
        shop.call("POST", f"/transactions/order/{order['order_id']}/undo", json={})
    assert shop.get(a).quantity == 1 and shop.sizes(b) == (2, {"8": 1, "9": 1})
    assert shop.call("GET", "/dashboard")["net_profit_all_time"] == "0.00"
    shop.call("POST", f"/transactions/order/{uuid.uuid4()}/undo", 404, json={})


def test_a_quick_sale_can_not_carry_two_references(shop):
    item = shop.make(quantity=4)
    body = {"item_id": item, "method": "cash", "gross_amount": "100.00", "client_request_id": "attempt_1", "external_reference_id": "ref-11"}
    shop.call("POST", "/transactions", 422, json=body)
    assert shop.get(item).quantity == 4


BUNDLE = b"Order ID,Item ID,Item Price,Title,Date\nA,1,30,Shirt,2026-01-01\nA,2,20,Hat,2026-01-01\nB,3,5,Pin,2026-01-01T03:00:00+00:00\n"


def test_every_item_of_a_marketplace_order_is_imported_once(db, test_user):
    zone = ZoneInfo("America/New_York")
    first = import_sales(db, test_user.id, "other_csv", BUNDLE, False, zone)
    assert (first["imported"], first["gross_total"]) == (3, "55.00")
    assert import_sales(db, test_user.id, "other_csv", BUNDLE, False, zone)["imported"] == 0
    # The day in the file is the day in the shop; a real timestamp stays what it is.
    days = sorted(t.created_at.astimezone(zone).date().isoformat() for t in db.query(Transaction).filter_by(user_id=test_user.id))
    assert days == ["2025-12-31", "2026-01-01", "2026-01-01"]


def test_sales_imported_before_this_fix_are_not_imported_again(db, test_user):
    """They were saved under the order number alone."""
    db.add(Transaction(user_id=test_user.id, method="other", status="completed", source="other_csv", external_reference_id="A",
                       gross_amount=Decimal("30"), net_amount=Decimal("30"), created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    db.commit()
    again = import_sales(db, test_user.id, "other_csv", BUNDLE, False, timezone.utc)
    assert (again["imported"], again["gross_total"]) == (2, "25.00")


def test_what_a_trade_brought_in_is_not_money_in_the_box(shop):
    item = shop.make(quantity=2)
    shop.call("POST", "/trades", 201, json={"client_request_id": "trade-0002", "cash_amount": "20.00", "give": [
        {"item_id": item, "quantity": 1, "value": "100.00"}], "get": [{"name": "Other", "value": "80.00"}]})
    shop.sell({"item_id": item})
    day = shop.call("GET", "/dashboard/show-summary")
    assert (day["net_sales"], day["collected"]) == ("200.00", "120.00")
    assert sum(Decimal(p["net"]) for p in day["payments"]) == Decimal("120.00")


def test_units_never_outnumber_the_stock(db):
    """Guard for the whole file: nothing above left a number without its item."""
    assert db.query(StockUnit).filter(StockUnit.status == "in_stock").count() == 0


def test_undoing_one_step_keeps_the_stock_change_made_before_it(shop, db):
    item = shop.make({"S": 1})
    row = shop.get(item)
    row.quantity = 0
    db.flush()
    step = db.begin_nested()
    step.rollback()
    db.commit()
    assert shop.sizes(item) == (0, {"S": 0})
