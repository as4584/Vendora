"""Inventory Intelligence: locations, scan-to-organize, receiving, counts, IDs.

Contract: docs/features/INVENTORY_INTELLIGENCE.md
"""
import random
import threading
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func

from app.models.barcode import BarcodeRule, ItemBarcode
from app.models.catalog import CatalogProduct
from app.models.inventory import InventoryItem, InventoryStockLedger
from app.models.locations import StockLevel, StockMovement
from app.models.transaction import Transaction
from app.services import stock_locations as stock
from app.services.auth import hash_password
from app.services.inventory import deduct_stock

API = "/api/v1/inventory"


def make_item(db, user, **kw):
    item = InventoryItem(user_id=user.id, **{"name": "Cotton T-Shirt", "quantity": 24, "status": "in_stock", **kw})
    db.add(item)
    db.commit()
    return item


def rid():
    return f"mv-{uuid.uuid4().hex}"


@pytest.fixture()
def shop(client, auth_headers, db, test_user):
    """A business with one item and two shelves, driven through the real API."""
    class Shop:
        item = make_item(db, test_user)

        def get(self, path, **params):
            return client.get(API + path, params=params, headers=auth_headers)

        def post(self, path, body):
            return client.post(API + path, json=body, headers=auth_headers)

        def shelf(self, code):
            res = self.post("/locations", {"code": code})
            assert res.status_code == 201, res.text
            return res.json()["id"]

        def ids(self, *items):
            return self.post("/identifiers/generate", {"item_ids": [str(i.id) for i in items]}).json()["items"]

        def move(self, qty, src=None, dst=None, item=None, key=None, kind="move"):
            return self.post("/movements", {
                "client_request_id": key or rid(), "kind": kind, "item_id": str((item or self.item).id),
                "from_location_id": src, "to_location_id": dst, "quantity": qty,
            })

        def count(self, shelf, lines, key=None):
            return self.post("/counts", {"client_request_id": key or rid(), "location_id": shelf, "lines": [
                {"item_id": str(i.id), "counted": c, "expected": e} for i, c, e in lines]})

        def levels(self, item=None):
            rows = db.query(StockLevel).filter_by(item_id=(item or self.item).id).populate_existing()
            return {str(r.location_id): r.quantity for r in rows}

        def qty(self, item=None):
            db.expire_all()
            return db.get(InventoryItem, (item or self.item).id).quantity

    s = Shop()
    s.a, s.b = s.shelf("A01-A1"), s.shelf("A01-B2")
    return s


class TestIdentifiers:
    def test_register_without_barcode_gets_permanent_id_and_readable_sku(self, shop, db, test_user):
        shirt = make_item(db, test_user, category="Shirts", color="Black", size="Medium")
        [out] = shop.ids(shirt)
        assert out["rsq_code"] == "RSQ-000001"
        assert out["sku"] == "TSH-BLK-M-0001"
        assert shop.ids(shirt) == [out]

    def test_existing_sku_is_kept(self, shop, db, test_user):
        assert shop.ids(make_item(db, test_user, sku="DD1391-100"))[0]["sku"] == "DD1391-100"

    def test_no_collisions_and_no_reuse_after_delete(self, shop, client, auth_headers, db, test_user):
        items = [make_item(db, test_user, name=f"Shirt {i}", category="Shirts", color="Black", size="M") for i in range(60)]
        rows = shop.ids(*items)
        assert [r["item_id"] for r in rows] == [str(i.id) for i in items]
        assert len({r["rsq_code"] for r in rows}) == 60 and len({r["sku"] for r in rows}) == 60
        client.delete(f"{API}/{items[-1].id}", headers=auth_headers)
        assert shop.ids(make_item(db, test_user))[0]["rsq_code"] == "RSQ-000061"

    def test_generated_sku_skips_one_already_in_use(self, shop, db, test_user):
        make_item(db, test_user, sku="tsh-blk-m-0001")
        assert shop.ids(make_item(db, test_user, category="Shirts", color="Black", size="M"))[0]["sku"] == "TSH-BLK-M-0002"

    def test_id_cannot_be_edited(self, shop, client, auth_headers):
        shop.ids(shop.item)
        body = client.put(f"{API}/{shop.item.id}", json={"rsq_code": "RSQ-999999", "name": "x"}, headers=auth_headers).json()
        assert body["rsq_code"] == "RSQ-000001"

    def test_generated_sku_never_reaches_the_shared_catalog(self, shop, client, auth_headers, db, test_user):
        item = make_item(db, test_user, category="Shirts", color="Black", size="M")
        shop.ids(item)
        assert client.post(f"{API}/{item.id}/rq-code", headers=auth_headers).status_code == 422
        assert db.query(CatalogProduct).count() == 0
        client.put(f"{API}/{item.id}", json={"sku": "DD1391-100"}, headers=auth_headers)
        assert client.post(f"{API}/{item.id}/rq-code", headers=auth_headers).status_code == 200

    @pytest.mark.parametrize("fields,expected", [
        ({"category": "Sneakers", "color": "University Red", "size": "10.5"}, "SNK-UNI-10.5"),
        ({"name": "Pokemon Charizard"}, "POK"),
        ({"name": "日本"}, "ITM"),
        ({"category": "Hoodies", "size": "Extra Large"}, "HOO-XL"),
    ])
    def test_sku_stems(self, fields, expected):
        assert stock.sku_stem(InventoryItem(**{"name": "x", **fields})) == expected

    def test_other_business_ids_are_not_found(self, shop, db, second_user):
        theirs = make_item(db, second_user)
        assert shop.post("/identifiers/generate", {"item_ids": [str(theirs.id)]}).status_code == 404
        db.expire_all()
        assert db.get(InventoryItem, theirs.id).rsq_code is None


class TestLocations:
    def test_create_normalizes_and_rejects_duplicates(self, shop):
        res = shop.post("/locations", {"code": " a02  b3 ", "name": "Back wall"})
        assert res.status_code == 201
        assert res.json()["code"] == "A02-B3" and res.json()["barcode"].startswith("RSL-")
        assert shop.post("/locations", {"code": "A02-B3"}).status_code == 409

    @pytest.mark.parametrize("code", ["", "   ", "RSQ-000001", "RSL-ABC", "A" * 25, "shelf✓", "resqlo:item:1"])
    def test_bad_codes(self, shop, code):
        assert shop.post("/locations", {"code": code}).status_code == 422

    def test_grid_like_the_mockup_is_repeatable(self, shop):
        res = shop.post("/locations/bulk", {"prefix": "a01", "rows": 3, "columns": 3}).json()
        assert res["skipped"] == ["A01-A1", "A01-B2"]
        assert [x["code"] for x in res["created"]] == ["A01-A2", "A01-A3", "A01-B1", "A01-B3", "A01-C1", "A01-C2", "A01-C3"]
        codes = [x["code"] for x in shop.get("/locations").json()]
        assert codes == sorted(codes) and len(codes) == 9

    def test_natural_sort(self, shop):
        shop.post("/locations/bulk", {"prefix": "B", "rows": 1, "columns": 11})
        codes = [x["code"] for x in shop.get("/locations").json()]
        assert codes.index("B-A2") < codes.index("B-A10")

    def test_rename_keeps_printed_barcode(self, shop, client, auth_headers):
        def patch(body):
            return client.patch(f"{API}/locations/{shop.a}", json=body, headers=auth_headers)
        before = shop.get(f"/locations/{shop.a}").json()["location"]
        res = patch({"code": "Z9", "name": "Window"}).json()
        assert (res["code"], res["name"], res["barcode"]) == ("Z9", "Window", before["barcode"])
        assert patch({"code": "A01-B2"}).status_code == 409
        assert patch({"code": None}).status_code == 422
        assert patch({"name": None}).json()["name"] is None

    def test_delete_only_when_empty_and_history_survives(self, shop, client, auth_headers):
        shop.move(5, dst=shop.a)
        url = f"{API}/locations/{shop.a}"
        assert client.delete(url, headers=auth_headers).status_code == 409
        shop.move(5, src=shop.a)
        assert client.delete(url, headers=auth_headers).status_code == 204
        history = shop.get("/movements", item_id=str(shop.item.id)).json()
        assert [(m["from_code"], m["to_code"]) for m in history] == [("A01-A1", None), (None, "A01-A1")]

    def test_two_businesses_can_use_the_same_code(self, shop, client, second_auth_headers):
        assert client.post(f"{API}/locations", json={"code": "A01-A1"}, headers=second_auth_headers).status_code == 201

    def test_limit(self, shop, monkeypatch):
        monkeypatch.setattr(stock, "MAX_LOCATIONS", 3)
        assert shop.post("/locations/bulk", {"prefix": "Q", "rows": 1, "columns": 2}).status_code == 409
        assert shop.post("/locations", {"code": "Q1"}).status_code == 201
        assert shop.post("/locations", {"code": "Q2"}).status_code == 409


class TestScanToOrganize:
    def test_scan_product_scan_shelf_enter_quantity(self, shop):
        """The killer feature, end to end through scanned codes."""
        rsq = shop.ids(shop.item)[0]["rsq_code"]
        shelf_barcode = shop.get(f"/locations/{shop.b}").json()["location"]["barcode"]
        product = shop.get("/lookup", code=rsq).json()
        shelf = shop.get("/lookup", code=shelf_barcode).json()
        assert (product["kind"], shelf["kind"]) == ("item", "location")
        res = shop.move(10, dst=shelf["location"]["id"])
        assert res.status_code == 201
        assert res.json()["item"]["levels"] == [{"location_id": shop.b, "quantity": 10}]
        assert res.json()["item"]["quantity"] == 24
        detail = shop.get(f"/locations/{shop.b}").json()
        assert (detail["location"]["units"], detail["location"]["products"]) == (10, 1)
        assert detail["items"][0]["item"]["id"] == str(shop.item.id) and detail["items"][0]["quantity"] == 10
        assert shop.get("/movements", location_id=shop.b).json()[0]["to_code"] == "A01-B2"

    def test_move_between_shelves_does_not_touch_stock_or_ledger(self, shop, db):
        shop.move(10, dst=shop.a)
        shop.move(4, src=shop.a, dst=shop.b)
        assert shop.levels() == {shop.a: 6, shop.b: 4}
        shop.move(6, src=shop.a, dst=shop.b)
        assert shop.levels() == {shop.b: 10}
        assert shop.qty() == 24
        assert db.query(InventoryStockLedger).filter_by(inventory_item_id=shop.item.id).count() == 0

    def test_cannot_move_more_than_the_source_holds(self, shop):
        shop.move(20, dst=shop.a)
        too_many = shop.move(5, dst=shop.b)  # only 4 not shelved
        assert too_many.status_code == 409 and too_many.json()["detail"]["available"] == 4
        assert shop.move(21, src=shop.a, dst=shop.b).status_code == 409
        assert shop.move(1, src=shop.b, dst=shop.a).status_code == 409
        assert shop.levels() == {shop.a: 20}

    def test_duplicate_movement_is_applied_once(self, shop, db):
        key = rid()
        first = shop.move(5, dst=shop.a, key=key)
        again = shop.move(5, dst=shop.a, key=key)
        assert (first.json()["duplicate"], again.json()["duplicate"]) == (False, True)
        assert first.json()["movement"] == again.json()["movement"]
        assert shop.levels() == {shop.a: 5}
        assert db.query(StockMovement).filter_by(client_request_id=key).count() == 1
        assert shop.move(6, dst=shop.a, key=key).status_code == 409
        assert shop.move(5, dst=shop.b, key=key).status_code == 409

    @pytest.mark.parametrize("bad", [
        {"quantity": 0}, {"quantity": -3}, {"quantity": 1.5}, {"client_request_id": ""}, {"kind": "auto"},
        {"to_location_id": None}, {"item_id": "nope"},
    ])
    def test_invalid_bodies(self, shop, bad):
        body = {"client_request_id": rid(), "kind": "move", "item_id": str(shop.item.id),
                "from_location_id": None, "to_location_id": shop.a, "quantity": 1, **bad}
        assert shop.post("/movements", body).status_code == 422

    def test_same_shelf_and_receive_from_shelf_are_invalid(self, shop):
        assert shop.move(1, src=shop.a, dst=shop.a).status_code == 422
        assert shop.move(1, src=shop.a, dst=shop.b, kind="receive").status_code == 422


class TestReceiveAndCount:
    def test_receive_raises_stock_through_the_ledger_once(self, shop, db):
        key = rid()
        assert shop.move(6, dst=shop.a, kind="receive", key=key).json()["item"]["quantity"] == 30
        assert shop.move(6, dst=shop.a, kind="receive", key=key).json()["duplicate"] is True
        assert shop.qty() == 30 and shop.levels() == {shop.a: 6}
        entry = db.query(InventoryStockLedger).filter_by(inventory_item_id=shop.item.id).one()
        assert (entry.delta_quantity, entry.quantity_after, entry.source_type) == (6, 30, "receive")

    def test_receive_unshelved_and_restock_sold_out(self, shop, db, test_user):
        gone = make_item(db, test_user, quantity=0, status="sold")
        out = shop.move(2, kind="receive", item=gone).json()
        assert (out["item"]["quantity"], out["item"]["status"], out["item"]["levels"]) == (2, "in_stock", [])
        shipped = make_item(db, test_user, quantity=0, status="shipped")
        assert shop.move(2, kind="receive", item=shipped).status_code == 409

    def test_size_runs_move_but_are_not_received_or_corrected(self, shop, db, test_user):
        run = make_item(db, test_user, quantity=2, custom_attributes={"variants": [{"size": "9", "quantity": 2}]})
        assert shop.move(2, dst=shop.a, item=run).status_code == 201
        assert shop.move(1, dst=shop.a, item=run, kind="receive").status_code == 409
        assert shop.count(shop.a, [(run, 1, 2)]).status_code == 409
        assert shop.count(shop.a, [(run, 2, 2)]).status_code == 200
        assert shop.qty(run) == 2 and shop.levels(run) == {shop.a: 2}

    def test_count_short(self, shop, db):
        shop.move(10, dst=shop.a)
        res = shop.count(shop.a, [(shop.item, 7, 10)])
        assert res.json()["lines"] == [{"item_id": str(shop.item.id), "delta": -3, "quantity": 7}]
        assert shop.levels() == {shop.a: 7} and shop.qty() == 21
        assert db.query(InventoryStockLedger).filter_by(source_type="count").one().delta_quantity == -3

    def test_count_over_uses_unshelved_units_before_adding_stock(self, shop):
        shop.move(20, dst=shop.a)                       # 4 not shelved
        shop.count(shop.a, [(shop.item, 23, 20)])
        assert shop.levels() == {shop.a: 23} and shop.qty() == 24
        shop.count(shop.a, [(shop.item, 30, 23)])       # 1 not shelved, 6 found
        assert shop.levels() == {shop.a: 30} and shop.qty() == 30

    def test_offline_count_does_not_undo_a_later_move(self, shop):
        shop.move(10, dst=shop.a)
        shop.move(4, src=shop.a, dst=shop.b)            # happened after counting began at 10
        shop.count(shop.a, [(shop.item, 9, 10)])
        assert shop.levels() == {shop.a: 5, shop.b: 4} and shop.qty() == 23

    def test_count_replay_is_ignored_and_exact_counts_are_logged(self, shop):
        shop.move(10, dst=shop.a)
        key = rid()
        assert shop.count(shop.a, [(shop.item, 8, 10)], key).json()["duplicate"] is False
        again = shop.count(shop.a, [(shop.item, 8, 10)], key).json()
        assert again["duplicate"] is True and again["lines"][0]["delta"] == -2
        assert shop.qty() == 22
        assert shop.count(shop.b, [(shop.item, 8, 10)], key).status_code == 409
        assert shop.count(shop.a, [(shop.item, 8, 8)]).json()["lines"][0]["delta"] == 0
        assert [m["quantity"] for m in shop.get("/movements", location_id=shop.a).json()] == [0, -2, 10]

    def test_count_is_all_or_nothing(self, shop, db, second_user):
        shop.move(10, dst=shop.a)
        theirs = make_item(db, second_user)
        assert shop.count(shop.a, [(shop.item, 1, 10), (theirs, 5, 0)]).status_code == 404
        assert shop.levels() == {shop.a: 10} and shop.qty() == 24
        assert shop.count(shop.a, [(shop.item, 1, 10), (shop.item, 2, 10)]).status_code == 422


class TestLevelsNeverExceedStock:
    def test_sale_takes_unshelved_first_then_fullest_shelf(self, shop, db):
        shop.move(15, dst=shop.a)
        shop.move(5, dst=shop.b)                         # 4 not shelved
        item = db.get(InventoryItem, shop.item.id)
        deduct_stock(db, item, 4, "sale", "transaction", "1")
        db.commit()
        assert shop.levels() == {shop.a: 15, shop.b: 5}
        deduct_stock(db, item, 12, "sale", "transaction", "2")
        db.commit()
        assert shop.levels() == {shop.a: 3, shop.b: 5}
        auto = db.query(StockMovement).filter_by(kind="auto").one()
        assert (auto.quantity, auto.from_code, auto.to_code) == (12, "A01-A1", None)

    def test_manual_edit_and_import_paths(self, shop, client, auth_headers, db):
        shop.move(24, dst=shop.a)
        client.put(f"{API}/{shop.item.id}", json={"quantity": 10}, headers=auth_headers)
        assert shop.levels() == {shop.a: 10}
        db.expire_all()
        db.get(InventoryItem, shop.item.id).quantity = 0  # what imports and syncs do
        db.commit()
        assert shop.levels() == {}

    def test_quick_sale_endpoint(self, shop, client, auth_headers):
        shop.move(24, dst=shop.a)
        res = client.post("/api/v1/transactions", headers=auth_headers, json={
            "item_id": str(shop.item.id), "method": "cash", "gross_amount": "40.00", "quantity": 2})
        assert res.status_code == 201, res.text
        assert shop.levels() == {shop.a: 22}
        seen = shop.get("/lookup", code=f"resqlo:item:{shop.item.id}").json()["item"]
        assert (seen["quantity"], seen["sold"]) == (22, 2)

    def test_random_walk_keeps_the_invariant(self, shop, db):
        """Self-check against an independent model of the rules, 400 random operations."""
        rng = random.Random(20261225)
        shelves = [shop.a, shop.b, shop.shelf("C1")]
        total, on = 24, dict.fromkeys(shelves, 0)
        for step in range(400):
            op = rng.choice(["move", "move", "move", "receive", "sell", "count"])
            n = rng.randint(1, 8)
            src, dst = rng.choice([None, *shelves]), rng.choice([None, *shelves])
            if op == "move" and src != dst:
                have = on[src] if src else total - sum(on.values())
                res = shop.move(n, src=src, dst=dst)
                assert res.status_code == (201 if n <= have else 409), step
                if n <= have:
                    if src:
                        on[src] -= n
                    if dst:
                        on[dst] += n
            elif op == "receive" and total < 60:
                assert shop.move(n, dst=dst, kind="receive").status_code == 201
                total += n
                if dst:
                    on[dst] += n
            elif op == "sell" and total > n:
                deduct_stock(db, db.get(InventoryItem, shop.item.id), n, "sale", "transaction", str(step))
                db.commit()
                total -= n
                while sum(on.values()) > total:
                    top = min(on, key=lambda k: (-on[k], k))
                    on[top] -= min(on[top], sum(on.values()) - total)
            elif op == "count":
                shelf = rng.choice(shelves)
                if total + n - on[shelf] < 1:
                    continue
                assert shop.count(shelf, [(shop.item, n, on[shelf])]).status_code == 200
                loose, delta = total - sum(on.values()), n - on[shelf]
                on[shelf] = n
                total += delta if delta < 0 else max(0, delta - loose)
            assert shop.levels() == {k: v for k, v in on.items() if v}, (step, op)
            assert shop.qty() == total, (step, op)


class TestLookup:
    def test_every_way_to_find_an_item(self, shop, db, test_user):
        item = make_item(db, test_user, name="iPhone 15", sku="IPH-15", upc="012345678905", serial_number="356938035643809")
        db.add(ItemBarcode(user_id=test_user.id, inventory_item_id=item.id, code="STORETAG"))
        db.add(BarcodeRule(user_id=test_user.id, name="Tags", prefix="T:", lookup_field="sku"))
        db.commit()
        rsq = shop.ids(item)[0]["rsq_code"]
        for code, how in [(rsq, "resqlo_id"), (rsq.lower(), "resqlo_id"), ("012345678905", "upc"), ("0012345678905", "upc"),
                          ("iph-15", "sku"), ("356938035643809", "serial"), ("STORETAG", "linked"),
                          (f"resqlo:item:{item.id}", "label"), ("T:IPH-15", "sku")]:
            out = shop.get("/lookup", code=code).json()
            assert (out["kind"], out["matched_by"]) == ("item", how), code
            assert out["item"]["id"] == str(item.id)

    def test_shelf_and_unknown(self, shop):
        assert shop.get("/lookup", code="a01-b2").json()["location"]["id"] == shop.b
        out = shop.get("/lookup", code="NOPE").json()
        assert (out["kind"], out["item"], out["location"]) == ("unknown", None, None)
        assert shop.get("/lookup", code="RSL-000000").json()["kind"] == "unknown"

    def test_quick_sale_scanner_knows_resqlo_ids(self, shop, client, auth_headers):
        rsq = shop.ids(shop.item)[0]["rsq_code"]
        out = client.get("/api/v1/scan/resolve", params={"code": rsq}, headers=auth_headers).json()
        assert out["item"]["id"] == str(shop.item.id)

    def test_scan_index(self, shop, db, test_user):
        db.add(ItemBarcode(user_id=test_user.id, inventory_item_id=shop.item.id, code="TAG1"))
        db.add(BarcodeRule(user_id=test_user.id, name="r", prefix="X", lookup_field="sku"))
        for amount, qty, refund in ((9, 3, False), (3, 1, True)):
            db.add(Transaction(user_id=test_user.id, item_id=shop.item.id, method="cash", gross_amount=Decimal(amount),
                               net_amount=Decimal(amount), quantity=qty, is_refund=refund))
        db.commit()
        shop.move(5, dst=shop.a)
        out = shop.get("/scan-index").json()
        entry = out["items"][0]
        assert entry["codes"] == ["TAG1"] and entry["sold"] == 2
        assert entry["levels"] == [{"location_id": shop.a, "quantity": 5}]
        assert "photo_front_url" not in entry
        assert [x["units"] for x in out["locations"]] == [5, 0]
        assert out["rules"][0]["prefix"] == "X" and out["rules"][0]["lookup_field"] == "sku"

    def test_deleted_items_leave_shelf_totals(self, shop, client, auth_headers):
        shop.move(5, dst=shop.a)
        client.delete(f"{API}/{shop.item.id}", headers=auth_headers)
        out = shop.get("/scan-index").json()
        assert out["items"] == [] and out["locations"][0]["units"] == 0
        assert shop.get(f"/locations/{shop.a}").json()["items"] == []


class TestIsolation:
    """An employee signed in to one business can't see or change another's."""

    @pytest.fixture()
    def rival(self, client, second_auth_headers, db, second_user):
        def post(path, body):
            return client.post(API + path, json=body, headers=second_auth_headers).json()
        item = make_item(db, second_user, name="Rival item", sku="RIVAL", upc="999999999993")
        shelf = post("/locations", {"code": "SECRET"})
        assert post("/identifiers/generate", {"item_ids": [str(item.id)]})["items"][0]["rsq_code"] == "RSQ-000001"
        post("/movements", {"client_request_id": "rival-move-1", "kind": "move", "item_id": str(item.id),
                            "from_location_id": None, "to_location_id": shelf["id"], "quantity": 7})
        return item, shelf

    def test_reads(self, shop, rival):
        item, shelf = rival
        for code in ("RIVAL", "999999999993", f"resqlo:item:{item.id}", shelf["barcode"], "SECRET", "RSQ-000001"):
            assert shop.get("/lookup", code=code).json()["kind"] == "unknown", code
        index = shop.get("/scan-index").text
        assert "Rival" not in index and "SECRET" not in index
        assert "SECRET" not in shop.get("/locations").text
        assert shop.get("/movements").json() == []
        assert shop.get("/movements", item_id=str(item.id)).json() == []
        assert shop.get("/labels.pdf", ids=str(item.id), style="inventory").status_code == 404
        assert shop.get("/locations/labels.pdf", ids=shelf["id"]).status_code == 404

    def test_writes(self, shop, rival):
        item, shelf = rival
        assert shop.move(1, dst=shelf["id"]).status_code == 404
        assert shop.move(1, src=shelf["id"], dst=shop.a).status_code == 404
        assert shop.move(1, dst=shop.a, item=item).status_code == 404
        assert shop.move(1, dst=shop.a, item=item, kind="receive").status_code == 404
        assert shop.count(shelf["id"], [(shop.item, 1, 0)]).status_code == 404
        assert shop.levels(item) == {shelf["id"]: 7} and shop.qty(item) == 24

    def test_request_ids_do_not_clash_between_businesses(self, shop, rival):
        assert shop.move(1, dst=shop.a, key="rival-move-1").json()["duplicate"] is False

    def test_signed_out(self, client):
        for path in ("/scan-index", "/lookup?code=x", "/locations", "/movements"):
            assert client.get(API + path).status_code == 401


class TestLabelEndpoints:
    def test_product_and_shelf_labels(self, shop):
        for layout in ("thermal", "large", "sheet"):
            res = shop.get("/labels.pdf", ids=str(shop.item.id), style="inventory", layout=layout)
            assert res.status_code == 200 and res.content.startswith(b"%PDF")
            res = shop.get("/locations/labels.pdf", ids=f"{shop.a},{shop.b}", layout=layout)
            assert res.status_code == 200 and res.content.startswith(b"%PDF")
        assert shop.get("/lookup", code="RSQ-000001").json()["item"]["id"] == str(shop.item.id)
        assert shop.get("/locations/labels.pdf", ids="nope").status_code == 422
        assert shop.get("/locations/labels.pdf", ids=" ").status_code == 422

    def test_printed_labels_scan_back(self, shop):
        import pypdfium2
        import zxingcpp

        def scan(res):
            page = pypdfium2.PdfDocument(res.content)[0].render(scale=203 / 72).to_pil()
            return {b.text for b in zxingcpp.read_barcodes(page)}
        found = scan(shop.get("/labels.pdf", ids=str(shop.item.id), style="inventory", layout="large"))
        assert "RSQ-000001" in found
        for code in found:
            assert shop.get("/lookup", code=code).json()["item"]["id"] == str(shop.item.id)
        [code] = scan(shop.get("/locations/labels.pdf", ids=shop.b, layout="large"))
        assert shop.get("/lookup", code=code).json()["location"]["id"] == shop.b


class TestConcurrency:
    """Real parallel transactions on separate connections."""

    @pytest.fixture()
    def live(self, setup_database):
        from app.models.user import User
        from tests.conftest import TestSessionLocal
        db = TestSessionLocal()
        user = User(email=f"live-{uuid.uuid4().hex[:8]}@vendora.test", password_hash=hash_password("TestPass123"))
        db.add(user)
        db.flush()
        item = InventoryItem(user_id=user.id, name="Shirt", quantity=10, status="in_stock")
        db.add(item)
        db.commit()
        shelf = stock.create_location(db, user.id, "S1", None)
        db.commit()
        uid = user.id
        yield db, uid, item.id, shelf.id, TestSessionLocal
        db.rollback()
        db.execute(User.__table__.delete().where(User.id == uid))
        db.commit()
        db.close()

    def _race(self, factory, jobs):
        gate, results = threading.Barrier(len(jobs)), []

        def run(job):
            s = factory()
            try:
                gate.wait()
                out = job(s)
                s.commit()
                results.append(out)
            except Exception as exc:
                s.rollback()
                results.append(getattr(exc, "status_code", repr(exc)))
            finally:
                s.close()
        threads = [threading.Thread(target=run, args=(j,)) for j in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        return results

    def test_same_request_twice_at_once(self, live):
        db, uid, item, shelf, factory = live
        out = self._race(factory, [lambda s: stock.record_movement(
            s, uid, uid, "same", "move", item, None, shelf, 3)[1]] * 6)
        assert sorted(out) == [False, True, True, True, True, True]
        assert db.query(StockLevel).filter_by(item_id=item).one().quantity == 3

    def test_racing_moves_and_sales_never_oversubscribe(self, live):
        db, uid, item, shelf, factory = live

        def move(s):
            stock.record_movement(s, uid, uid, rid(), "move", item, None, shelf, 3)
            return "ok"

        def sell(s):
            deduct_stock(s, s.get(InventoryItem, item), 2, "sale", "transaction", rid())
            return "ok"
        out = self._race(factory, [move, sell] * 5)
        assert set(out) <= {"ok", 409}, out
        db.expire_all()
        on_shelf = db.query(func.coalesce(func.sum(StockLevel.quantity), 0)).filter_by(item_id=item).scalar()
        assert 0 <= on_shelf <= db.get(InventoryItem, item).quantity

    def test_ids_are_unique_under_load(self, live):
        db, uid, _item, _shelf, factory = live
        ids = []
        for i in range(8):
            row = InventoryItem(user_id=uid, name=f"n{i}", quantity=1, status="in_stock")
            db.add(row)
            db.flush()
            ids.append(row.id)
        db.commit()
        out = self._race(factory, [lambda s, i=i: stock.ensure_identifiers(s, uid, [i])[0].rsq_code for i in [*ids, ids[0]]])
        assert len(out) == 9 and len(set(out)) == 8, out
        assert all(code.startswith("RSQ-") for code in out), out
