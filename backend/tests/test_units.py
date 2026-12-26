"""One number per physical thing: never repeated, always in step with the count, and every mistake can be undone."""
import random
import threading
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pypdfium2 as pdfium
import pytest
import zxingcpp

from app.models.inventory import InventoryItem
from app.models.locations import StockMovement, StockUnit
from app.services.inventory import deduct_stock, restore_stock

API = "/api/v1"


@pytest.fixture()
def shop(client, auth_headers, db, test_user):
    class Shop:
        def call(self, method, path, ok=200, **kw):
            res = client.request(method, API + path, headers=auth_headers, **kw)
            assert res.status_code == ok, res.text
            return res.json() if res.content and ok != 204 else None

        def send(self, method, path, body):
            return client.request(method, path, headers=auth_headers, json=body)

        def raw(self, path, **params):
            res = client.get(API + path, headers=auth_headers, params=params)
            assert res.status_code == 200, res.text
            return res

        def make(self, on=True, sizes=None, **kw):
            attrs = {"variants": [{"size": s, "quantity": q} for s, q in sizes.items()]} if sizes else {}
            quantity = sum(sizes.values()) if sizes else 2
            item = InventoryItem(user_id=test_user.id, **{
                "name": "Harbor Runner", "sku": "HR", "quantity": quantity, "status": "in_stock", "custom_attributes": attrs, **kw})
            db.add(item)
            db.commit()
            if on:
                self.switch(item.id)
            return item.id

        def switch(self, item, on=True, ok=200):
            return self.call("PUT", f"/inventory/{item}/units", ok, json={"on": on})

        def units(self, item, status="in_stock"):
            return [u for u in self.call("GET", f"/inventory/{item}/units")["units"] if u["status"] == status]

        def codes(self, item, status="in_stock"):
            return {u["code"] for u in self.units(item, status)}

        def restock(self, item, *lines, ok=200, **kw):
            return self.call("POST", f"/inventory/{item}/restock", ok, json={"client_request_id": uuid.uuid4().hex, "lines": [
                {"size": s, "quantity": q} for s, q in lines], **kw})

        def undo(self, item, restock, undone=True, ok=200):
            return self.call("PUT", f"/inventory/{item}/restocks/{restock}", ok, json={"undone": undone})

        def sell(self, item, qty=1, size=None, units=(), ok=201):
            line = {"item_id": str(item), "quantity": qty, "unit_price": "100.00", "units": list(units)}
            out = self.call("POST", "/transactions/order", ok, json={"lines": [{**line, **({"size": size} if size else {})}], "method": "cash"})
            return out["transactions"][0]["id"] if ok == 201 else out["detail"]

        def refund(self, txn):
            self.call("POST", f"/transactions/{txn}/refund", 201, json={})

        def edit(self, item, quantity):
            self.call("PUT", f"/inventory/{item}", json={"quantity": quantity})

        def stock(self, item):
            out = self.call("GET", f"/inventory/{item}/variants")
            return out["quantity"], {v["size"]: v["quantity"] for v in out["variants"]}

        def in_step(self, item):
            total, sizes = self.stock(item)
            here = self.units(item)
            assert len(here) == total
            for size, count in sizes.items():
                assert sum(u["size"] == size for u in here) == count, (size, count, here)

    return Shop()


def test_same_item_bought_at_different_times_stays_apart(shop, db):
    item = shop.make(sizes={"10": 1, "11": 1})
    first = shop.codes(item)
    assert first == {"RSN-000001", "RSN-000002"}
    shop.restock(item, ("11", 2))
    b = shop.restock(item, ("11", 1), ("12", 1))
    rows = shop.units(item)
    assert len({u["code"] for u in rows}) == 6
    elevens = [u for u in rows if u["size"] == "11"]
    assert [u["code"] for u in elevens] == ["RSN-000005", "RSN-000004", "RSN-000003", "RSN-000002"]  # newest first
    assert len({u["received_at"] for u in elevens}) == 3 and b["added"] == 2
    # Nobody scanned a sticker: the oldest one goes first, and it says it was a guess.
    shop.sell(item, size="11")
    sold = shop.units(item, "sold")
    assert [(u["code"], u["assumed"], u["sold_for"]) for u in sold] == [("RSN-000002", True, "100.00")]
    shop.in_step(item)


def test_scan_one_sticker_sells_that_one_only_once(shop):
    item = shop.make(sizes={"9": 1, "11": 3})
    code = next(u["code"] for u in shop.units(item) if u["size"] == "11")
    for path in ("/inventory/lookup", "/scan/resolve"):
        found = shop.call("GET", path, params={"code": code.lower()})
        assert found["item"]["id"] == str(item) and found["size"] == "11" and found["unit"]
    txn = shop.sell(item, units=[code])  # the size comes from the sticker
    assert shop.stock(item)[1] == {"9": 1, "11": 2} and shop.codes(item, "sold") == {code}
    assert "already sold" in shop.sell(item, units=[code], ok=409)
    assert "already sold" in shop.call("GET", "/scan/resolve", params={"code": code})["unit_problem"]
    other = next(u["code"] for u in shop.units(item) if u["size"] == "11")
    assert "twice" in shop.sell(item, 2, units=[other, other], ok=409)
    assert "is size" in shop.sell(item, units=[next(u["code"] for u in shop.units(item) if u["size"] == "9")], size="11", ok=409)
    shop.sell(item, 1, units=[other, code], ok=422)
    assert "isn't one of" in shop.sell(item, units=["RSN-999999"], size="9", ok=409)
    shop.refund(txn)
    assert code in shop.codes(item) and shop.codes(item, "sold") == set()
    shop.in_step(item)


def test_a_wrong_guess_is_corrected_by_the_sticker(shop):
    item = shop.make()
    oldest, newest = sorted(shop.codes(item))
    first = shop.sell(item)  # no scan: we assume the oldest left
    assert shop.codes(item, "sold") == {oldest}
    assert shop.call("GET", "/scan/resolve", params={"code": oldest})["unit_problem"] is None
    second = shop.sell(item, units=[oldest])  # but here it is
    sold = {u["code"]: u["assumed"] for u in shop.units(item, "sold")}
    assert sold == {oldest: False, newest: True}
    shop.refund(first)
    assert shop.codes(item) == {newest}
    shop.refund(second)
    shop.in_step(item)


def test_undo_takes_back_exactly_that_delivery_and_can_be_put_back(shop, db):
    item = shop.make(sizes={"10": 1})
    before = shop.codes(item)
    a = shop.restock(item, ("10", 2), ("11", 3))["restock_id"]
    b = shop.restock(item, ("10", 1))["restock_id"]
    mine = shop.codes(item)
    history = shop.undo(item, a)
    assert [(h["id"], bool(h["undone_at"])) for h in history] == [(b, False), (a, True)]
    shop.undo(item, a)  # tapping it twice changes nothing
    assert shop.stock(item) == (2, {"10": 2})  # the size it added is gone too
    gone = mine - shop.codes(item)
    assert len(gone) == 5 and before < shop.codes(item)
    shop.undo(item, a, False)
    assert shop.codes(item) == mine and shop.stock(item) == (7, {"10": 4, "11": 3})  # same numbers, so printed stickers work
    shop.undo(item, a)
    # Numbers from an undone delivery are never handed out again.
    shop.restock(item, ("11", 3))
    assert not gone & shop.codes(item)
    shop.in_step(item)


def test_undo_refuses_when_some_already_sold(shop):
    item = shop.make(sizes={"10": 1})
    done = shop.restock(item, ("10", 2))["restock_id"]
    new = max(shop.codes(item))
    txn = shop.sell(item, units=[new])
    assert "already sold" in shop.undo(item, done, ok=409)["detail"]
    shop.sell(item, 2, "10")
    assert "Only 0 of these 2 are left in size 10" in shop.undo(item, done, ok=409)["detail"]
    shop.refund(txn)
    shop.in_step(item)
    # A guess is not proof: the delivery's own unit can still be here.
    plain = shop.make()
    done = shop.restock(plain, (None, 1))["restock_id"]
    mine = max(shop.codes(plain))
    shop.sell(plain, 2)
    assert shop.codes(plain) == {mine}
    shop.undo(plain, done)
    assert shop.stock(plain)[0] == 0
    shop.undo(plain, uuid.uuid4(), ok=404)
    shop.call("PUT", f"/inventory/{uuid.uuid4()}/units", 404, json={"on": True})
    shop.call("GET", f"/inventory/{uuid.uuid4()}/restocks", 404)


def test_undo_works_without_numbers_and_after_sizes_were_added(shop, db):
    item = shop.make(on=False, size="9")
    early = shop.restock(item, (None, 3))["restock_id"]
    shop.restock(item, ("10", 1))
    assert shop.stock(item) == (6, {"9": 5, "10": 1})
    shop.undo(item, early)
    assert shop.stock(item) == (3, {"9": 2, "10": 1})
    late = shop.restock(item, ("10", 2))["restock_id"]
    row = db.get(InventoryItem, item)
    row.custom_attributes, row.quantity = {}, 5
    db.commit()
    assert "no longer has sizes" in shop.undo(item, late, ok=409)["detail"]
    row.custom_attributes = {"variants": [{"size": "L", "quantity": 5}]}
    row.rsq_code = "RSQ-777777"
    db.commit()
    shop.undo(item, early, False, ok=409)
    row.status = "archived"
    db.commit()
    assert "closed out" in shop.undo(item, late, ok=409)["detail"]
    assert shop.codes(item) == set()


def test_received_through_the_scanner_can_be_undone_too(shop):
    item = shop.make()
    shop.call("POST", "/inventory/movements", 201, json={
        "client_request_id": "scan-1", "kind": "receive", "item_id": str(item), "quantity": 3})
    entry = shop.call("GET", f"/inventory/{item}/restocks")[0]
    assert entry["quantity"] == 3 and len(shop.codes(item)) == 5
    shop.undo(item, entry["id"])
    assert shop.stock(item)[0] == 2
    shop.in_step(item)


def test_one_unit_lost_and_found(shop):
    for sizes in ({"9": 2}, None):
        item = shop.make(sizes=sizes)
        code = min(shop.codes(item))
        path = f"/inventory/{item}/units/{code}"
        shop.call("PATCH", path, json={"here": False})
        shop.call("PATCH", path, json={"here": False})
        assert shop.stock(item)[0] == 1 and shop.codes(item, "removed") == {code}
        assert "already removed" in shop.sell(item, units=[code], ok=409)
        shop.call("PATCH", path, json={"here": True})
        shop.in_step(item)
        txn = shop.sell(item, units=[code])
        assert "Refund that sale" in shop.call("PATCH", path, 409, json={"here": True})["detail"]
        shop.refund(txn)
        shop.call("PATCH", f"/inventory/{item}/units/RSN-999999", 404, json={"here": True})


def test_the_makers_serial_is_never_on_two_things_in_stock(shop):
    item = shop.make()
    a, b = sorted(shop.codes(item))
    def write(code, value, ok=200):
        return shop.call("PATCH", f"/inventory/{item}/units/{code}", ok, json={"maker_serial": value})
    write(a, " imei 123 ")
    assert {u["code"]: u["maker_serial"] for u in shop.units(item)} == {a: "IMEI123", b: None}
    assert "already has that serial" in write(b, "IMEI123", 409)["detail"]
    txn = shop.sell(item, units=[a])
    write(b, "imei123")  # bought back later under a new sticker
    shop.refund(txn)
    assert {u["code"]: u["maker_serial"] for u in shop.units(item)} == {a: None, b: "IMEI123"}
    write(b, "")


def test_counts_changed_anywhere_else_keep_the_units_in_step(shop, db):
    item = shop.make(sizes=None, quantity=4)
    codes = shop.codes(item)
    shop.edit(item, 2)
    shop.in_step(item)
    shop.edit(item, 4)  # oops, put it back: the same stickers are right again
    assert shop.codes(item) == codes
    row = db.get(InventoryItem, item)
    deduct_stock(db, row, 1, "sale", "ebay", "order-1")
    db.commit()
    assert len(shop.codes(item, "sold")) == 1
    restore_stock(db, row, 1, "refund", "ebay", "order-1")
    db.commit()
    assert shop.codes(item) == codes
    row.quantity = 6  # a spreadsheet import says there are more
    db.commit()
    assert len(shop.codes(item)) == 6 and codes < shop.codes(item)
    # Renaming the only size keeps its stickers; removing sizes does too.
    sized = shop.make(sizes={"9": 2})
    had = shop.codes(sized)
    for attrs in ({"variants": [{"size": "9.5", "quantity": 2}]}, {"variants": []}):
        shop.call("PUT", f"/inventory/{sized}", json={"custom_attributes": attrs})
        assert shop.codes(sized) == had
    shop.restock(sized, ("10", 1), current_size="9")
    assert {u["size"] for u in shop.units(sized) if u["code"] in had} == {"9"}
    shop.in_step(sized)


def test_switching_on_later_uses_real_delivery_dates(shop, db):
    item = shop.make(on=False, quantity=2)
    old = shop.restock(item, (None, 2))["restock_id"]
    new = shop.restock(item, (None, 1))["restock_id"]
    for restock, days in ((old, 20), (new, 5)):
        db.get(StockMovement, uuid.UUID(restock)).created_at = datetime.now(timezone.utc) - timedelta(days=days)
    db.commit()
    shop.sell(item, 2)
    shop.switch(item)
    days = sorted((datetime.now(timezone.utc) - datetime.fromisoformat(u["received_at"])).days for u in shop.units(item))
    assert days == [5, 20, 20]  # the first two are what sold
    codes = shop.codes(item)
    shop.switch(item, False)
    shop.sell(item)
    shop.switch(item)
    assert shop.codes(item) < codes and len(shop.codes(item)) == 2  # no new numbers
    big = shop.make(on=False, quantity=6000)
    shop.switch(big, ok=409)


def test_every_sticker_is_different(shop):
    item = shop.make(sizes={"9": 1, "10": 1})
    done = shop.restock(item, ("10", 3))
    assert done["track_units"] is True
    new = sorted(shop.codes(item))[-3:]

    def read(res):
        with pdfium.PdfDocument(res.content) as doc:
            return [{b.text for b in zxingcpp.read_barcodes(p.render(scale=203 / 72).to_pil())} for p in doc]
    path = f"/inventory/{item}/labels"
    raw = shop.raw
    assert read(raw(f"{path}.pdf", size="10", copies=3)) == [{c} for c in new]
    assert read(raw(f"{path}.pdf", unit=[new[1]])) == [{new[1]}]
    assert shop.call("GET", f"{path}/preview", params={"size": "10"})["code"] == new[2]
    assert shop.call("GET", f"{path}/preview", params={"unit": new[0]})["code"] == new[0]
    assert "Only 4 in stock in size 10" in shop.call("GET", f"{path}.pdf", 409, params={"size": "10", "copies": 5})["detail"]
    shop.call("GET", f"{path}.pdf", 404, params={"unit": "RSN-999999"})
    bulk = read(raw("/inventory/labels.pdf", ids=str(item), style="label", per_unit=True))
    assert set().union(*bulk) == shop.codes(item) and len(bulk) == 5
    sold_out = shop.make(sizes={"9": 0})
    assert shop.call("GET", f"/inventory/{sold_out}/labels/preview", params={"size": "9"})["code"].startswith("HR-9")


def test_deleted_by_mistake(shop, db, test_user):
    item = shop.make()
    codes = shop.codes(item)
    shop.call("DELETE", f"/inventory/{item}", 204)
    assert shop.call("GET", "/scan/resolve", params={"code": min(codes)})["item"] is None
    assert [i["id"] for i in shop.call("GET", "/inventory/deleted")] == [str(item)]
    shop.call("POST", f"/inventory/{item}/restore")
    shop.call("POST", f"/inventory/{item}/restore")
    assert shop.codes(item) == codes and shop.call("GET", "/inventory/deleted") == []
    shop.call("POST", f"/inventory/{uuid.uuid4()}/restore", 404)


def test_two_phones_never_get_the_same_number(setup_database):
    """Real separate connections, all receiving at the same moment."""
    from app.models.user import User
    from app.services import variants
    from app.services.auth import hash_password
    from tests.conftest import TestSessionLocal

    db = TestSessionLocal()
    user = User(email=f"race-{uuid.uuid4().hex}@example.com", password_hash=hash_password("x" * 12))
    db.add(user)
    db.flush()
    uid = user.id
    items = [InventoryItem(user_id=uid, name=f"Item {i}", quantity=0, status="in_stock", track_units=True) for i in range(4)]
    db.add_all(items)
    db.commit()
    ids = [i.id for i in items]
    line = SimpleNamespace(size=None, quantity=5, identifier=None)
    gate, errors = threading.Barrier(8), []

    def receive(item):
        session = TestSessionLocal()
        try:
            gate.wait()
            variants.restock(session, uid, variants.lock(session, uid, item), uuid.uuid4().hex, [line], None)
            session.commit()
        except Exception as error:  # pragma: no cover - only on failure
            errors.append(repr(error))
        finally:
            session.close()
    threads = [threading.Thread(target=receive, args=(i,)) for i in ids * 2]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        codes = [c for (c,) in db.query(StockUnit.code).filter_by(user_id=uid)]
        assert not errors and len(codes) == len(set(codes)) == 40
    finally:
        db.rollback()
        db.execute(User.__table__.delete().where(User.id == uid))
        db.commit()
        db.close()


@pytest.mark.parametrize("seed", range(6))
def test_whatever_someone_does_in_any_order(shop, db, seed):
    """Random taps, sober or not. After every one: units match the counts, and no number ever repeats or changes item."""
    rng = random.Random(seed)
    item = shop.make(sizes={"9": 2, "10": 1})
    sales, restocks, born = [], [], {}
    for _ in range(35):
        total, sizes = shop.stock(item)
        here = shop.units(item)
        act = rng.choice(["restock", "restock", "sell", "sell", "scan", "refund", "undo", "undo", "lose", "find", "delete"])
        if act == "restock":
            picked = rng.sample(["9", "10", "11"], rng.randint(1, 3))
            restocks.append(shop.restock(item, *[(s, rng.randint(1, 3)) for s in picked])["restock_id"])
        elif act == "sell" and (options := [s for s, n in sizes.items() if n]):
            size = rng.choice(options)
            sales.append(shop.sell(item, rng.randint(1, sizes[size]), size))
        elif act == "scan" and here:
            sales.append(shop.sell(item, units=[rng.choice(here)["code"]]))
        elif act == "refund" and sales:
            shop.refund(sales.pop(rng.randrange(len(sales))))
        elif act == "undo" and restocks:
            path = f"{API}/inventory/{item}/restocks/{rng.choice(restocks)}"
            assert shop.send("PUT", path, {"undone": rng.random() < 0.7}).status_code in (200, 409)
        elif act == "lose" and here:
            shop.call("PATCH", f"/inventory/{item}/units/{rng.choice(here)['code']}", json={"here": False})
        elif act == "find" and (lost := shop.codes(item, "removed")):
            path = f"{API}/inventory/{item}/units/{rng.choice(sorted(lost))}"
            assert shop.send("PATCH", path, {"here": True}).status_code in (200, 409)
        elif act == "delete":
            shop.call("DELETE", f"/inventory/{item}", 204)
            shop.call("POST", f"/inventory/{item}/restore")
        shop.in_step(item)
        for unit in shop.call("GET", f"/inventory/{item}/units")["units"]:
            assert born.setdefault(unit["code"], unit["received_at"]) == unit["received_at"]
        assert db.query(StockUnit).count() == len(born)
