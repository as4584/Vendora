# ruff: noqa
"""Two things happening to one item at once, and counts from outside that are easy to misread.

Every test here but the Lightspeed refund failed before its fix (final review, December 2026).
"""
import asyncio, threading, time, uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import pytest
from sqlalchemy import text
from app.models.inventory import *
from app.models.provider_outbox import ProviderOutbox
from app.models.stockx import StockxListing
from app.models.google_sheets import GoogleSheetLink, GoogleToken
from app.models.user import User
from app.services import google_sheets as gs, ebay_listing
from app.services.ebay import ebay_service
from app.services.google_sheets import google_sheets_service as sheets
from app.services.inventory import deduct_stock, follow_shop_count
from app.services.outbox import enqueue_stock_change, process_outbox
from app.security.token_encryption import encrypt_token
from tests.conftest import TestSessionLocal
from tests.test_connected_shop_mistakes import shop, web, SERVICES
from tests.test_google_sheets_sync import SID, _col, _item, _row_for, configured, fake, token
from tests.test_import_shop_mistakes import sheet, sizes


@pytest.mark.parametrize("name", SERVICES)
async def test_first_real_count_after_untracked(shop, db, name):
    shop.has(name, None)
    await shop.sync(name)
    shop.item.quantity = 5
    db.commit()
    shop.has(name, 5)
    await shop.sync(name)
    assert shop.item.quantity == 5


async def test_new_blank_quantity_column(db, test_user, token, fake):
    item = _item(db, test_user, quantity=3)
    fake.add_sheet([["name", "sku", "size"], ["Jordan 1 Chicago", "DZ5485-612", "10"]])
    await sheets.link_existing(db, test_user.id, SID)
    await sheets.pull(db, test_user.id)
    await sheets.pull(db, test_user.id, trigger="periodic")
    db.refresh(item); assert item.quantity == 3
    fake.grid()[0].append("Quantity"); fake.grid()[0].append("Cost")
    await sheets.pull(db, test_user.id, trigger="periodic")
    db.refresh(item)
    assert (item.quantity, item.status, item.buy_price) == (3, "in_stock", Decimal("180.00"))


async def test_link_with_blank_quantity(db, test_user, token, fake):
    item = _item(db, test_user, quantity=3)
    fake.add_sheet([["name", "sku", "size", "quantity"], ["Jordan 1 Chicago", "DZ5485-612", "10", ""]])
    await sheets.link_existing(db, test_user.id, SID)
    await sheets.pull(db, test_user.id)
    db.refresh(item)
    assert item.quantity == 3


async def test_status_sold_in_sheet_ends_ebay(db, test_user, token, fake):
    item = _item(db, test_user, quantity=1)
    await sheets.create_sheet(db, test_user.id)
    db.add(InventoryExternalLink(user_id=test_user.id, inventory_item_id=item.id, provider="ebay", external_id="s",
                                 offer_id="o", listing_status="active", listed_quantity=1)); db.commit()
    _row_for(fake, item)[_col("status")] = "sold"
    await sheets.pull(db, test_user.id)
    db.refresh(item)
    assert item.status == "sold"
    assert db.query(ProviderOutbox).filter_by(provider="ebay").count() == 1


@pytest.mark.parametrize("route", ["square", "sheet"])
async def test_stockx_ask_for_size_that_reached_zero(db, test_user, token, fake, route):
    item = _item(db, test_user, size=None, quantity=2, custom_attributes={"variants": [{"size": "10", "quantity": 1}, {"size": "11", "quantity": 1}]})
    db.add(StockxListing(user_id=test_user.id, inventory_item_id=item.id, product_id="p", variant_id="v", size="10", status="active", amount=Decimal("100")))
    link = InventoryExternalLink(user_id=test_user.id, inventory_item_id=item.id, provider="square", external_id="s", last_quantity=2)
    db.add(link); db.commit()
    if route == "square":
        follow_shop_count(db, item, link, 1); db.commit()
    else:
        await sheets.create_sheet(db, test_user.id)
        _row_for(fake, item)[_col("quantity")] = "1"
        await sheets.pull(db, test_user.id)
    db.refresh(item)
    assert sizes(item) == {"10": 0, "11": 1}
    assert db.query(ProviderOutbox).filter_by(provider="stockx").count() == 1


def test_import_commit_and_sale_at_once(sheet, db, monkeypatch):
    from app.routers import inventory as r
    sheet.add([{"name": "Cap", "sku": "C1", "quantity": 5}])
    p = sheet.preview([{"name": "Cap", "sku": "C1", "quantity": 6}])
    item = sheet.items()[0]; real = r._ImportMatches
    class M(real):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            # another connection's checkout landing after the items were read
            db.connection().execute(text("update inventory_items set quantity=quantity-1 where id=:i"), {"i": item.id})
    monkeypatch.setattr(r, "_ImportMatches", M)
    sheet.commit(p)
    assert sheet.items()[0].quantity == 5  # 5 -1 sold +1 new


def test_direct_import_sold_row_with_stock_left(sheet, client, auth_headers, db):
    from app.routers import inventory as r
    def go(q, status):
        from app.models.user import User
        u = db.get(User, uid)
        return r._import_inventory_content(filename="a.csv", content_type="text/csv", content=f"name,sku,quantity,status\nCap,C1,{q},{status}\n".encode(),
            dry_run=False, source_name=None, db=db, current_user=u)
    uid = sheet.make(name="x", sku="x").user_id
    go(3, "in stock")
    it = next(i for i in sheet.items() if i.sku == "C1"); it.quantity = 5; db.commit()  # 2 more arrived in the app
    db.add(InventoryExternalLink(user_id=uid, inventory_item_id=it.id, provider="ebay", external_id="s",
                                 offer_id="o", listing_status="active", listed_quantity=1)); db.commit()
    go(0, "sold")
    db.refresh(it)
    assert (it.quantity, it.status) == (2, "in_stock")


# ---- really committed data -------------------------------------------------
@pytest.fixture()
def real():
    s = TestSessionLocal()
    u = User(email=f"{uuid.uuid4().hex}@vendora.test", password_hash="x", business_name="Shop")
    s.add(u); s.commit()
    yield s, u
    s.rollback(); s.close()
    with TestSessionLocal() as c:
        c.delete(c.get(User, u_id(u))); c.commit()

def meet(gate):
    """Try to have both sides hold one lock. With the locks in one order they can't, and nobody waits forever."""
    try:
        gate.wait(2)
    except threading.BrokenBarrierError:
        pass

def u_id(u):
    from sqlalchemy import inspect
    return inspect(u).identity[0]


def _ebay(s, u, item, **kw):
    link = InventoryExternalLink(user_id=u.id, inventory_item_id=item.id, provider="ebay", external_id=str(item.sku), external_sku=item.sku,
                                 **{"offer_id": "o", "listing_status": "active", "listed_quantity": 9, **kw})
    s.add(link); return link


async def test_second_sale_while_worker_takes_the_job(real, monkeypatch):
    s, u = real
    item = _item(s, u, quantity=3); _ebay(s, u, item); s.commit()
    pushed = []
    async def push(db, item_id):
        pushed.append(db.get(InventoryItem, item_id).quantity); return "ok"
    monkeypatch.setattr(ebay_listing, "sync_listing_quantity", push)
    deduct_stock(s, item, 1, "sale", "t", "1"); s.commit()        # job waiting
    deduct_stock(s, item, 1, "sale", "t", "2")                    # second checkout, not committed yet
    with TestSessionLocal() as w:
        await process_outbox(w, user_id=u.id)                     # worker started by the first commit
    s.commit()
    with TestSessionLocal() as w:
        await process_outbox(w, user_id=u.id, now=datetime.now(timezone.utc) + timedelta(hours=1))
    assert pushed[-1] == 1, pushed


def test_two_item_ebay_order_and_checkout(real):
    s, u = real
    a, b = sorted((_item(s, u, sku=x, quantity=5) for x in "AB"), key=lambda i: i.id)
    _ebay(s, u, a); _ebay(s, u, b); s.commit()
    order = {"orderId": "O1", "creationDate": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(),
             "lineItems": [{"sku": i.sku, "lineItemId": i.sku, "quantity": 1} for i in (b, a)]}
    ids, uid, errs, gate = [a.id, b.id], u.id, [], threading.Barrier(2)
    s.commit()
    def checkout():
        with TestSessionLocal() as c:
            try:
                c.query(InventoryItem).filter_by(id=ids[0]).with_for_update().one(); meet(gate); time.sleep(.3)
                c.query(InventoryItem).filter_by(id=ids[1]).with_for_update().one(); c.commit()
            except Exception as e: errs.append(("checkout", type(e.__cause__).__name__))
    def ebay():
        import app.services.ebay as em
        real_d = em.deduct_stock
        def d(*args, **kw):
            r = real_d(*args, **kw)
            if args[1].id == ids[1]: meet(gate)
            return r
        em.deduct_stock = d
        with TestSessionLocal() as c:
            try: ebay_service._apply_order_stock(c, uid, order); c.commit()
            except Exception as e: errs.append(("ebay", type(getattr(e, "__cause__", None)).__name__))
            finally: em.deduct_stock = real_d
    ts = [threading.Thread(target=f) for f in (checkout, ebay)]
    [t.start() for t in ts]; [t.join(20) for t in ts]
    assert errs == []


def test_pull_blocks_the_whole_server_on_one_loop(real, fake):
    """Tap Sync now (Sheets) while a Square sync runs: both are async routes on the same event loop."""
    s, u = real
    s.add(GoogleToken(user_id=u.id, email="e", access_token=encrypt_token("a"), refresh_token=encrypt_token("r"), expires_at=datetime.now(timezone.utc) + timedelta(hours=1)))
    item = _item(s, u); s.commit(); uid, iid = u.id, item.id
    link = InventoryExternalLink(user_id=uid, inventory_item_id=iid, provider="square", external_id="s", last_quantity=3); s.add(link); s.commit(); lid = link.id
    asyncio.run(sheets.create_sheet(s, uid))
    _row_for(fake, item)[_col("quantity")] = "4"
    fake.grid().append(["", "New hat"])  # needs its id written back
    s.commit()
    writing = {}
    out = []
    async def main():
        write = sheets._write_cells
        async def slow(*a):
            writing["yes"].set(); await asyncio.sleep(.2); return await write(*a)
        writing["yes"] = asyncio.Event(); sheets._write_cells = slow
        async def square():
            await writing["yes"].wait()
            with TestSessionLocal() as c:
                c.execute(text("set lock_timeout='4s'"))  # only so this test ends; the app sets none
                try: follow_shop_count(c, c.get(InventoryItem, iid), c.get(InventoryExternalLink, lid), 2); c.commit()
                except Exception as e: out.append(type(e.__cause__).__name__)
        async def pull():
            with TestSessionLocal() as c: await sheets.pull(c, uid)
        try: await asyncio.gather(pull(), square())
        finally: del sheets._write_cells
    asyncio.run(main())
    assert out == []


def test_ebay_sync_and_order_notice_lock_order(real):
    s, u = real
    item = _item(s, u, sku="A", name="Cap", quantity=5, expected_sell_price=None, source="ebay"); _ebay(s, u, item, offer_id=None, last_quantity=5); s.commit()
    uid, iid, errs, gate = u.id, item.id, [], threading.Event()
    order = {"orderId": "O1", "creationDate": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(), "lineItems": [{"sku": "A", "lineItemId": "1", "quantity": 1}]}
    import app.services.ebay as em
    real_lock = em._lock_fresh
    def lk(db, it): real_lock(db, it); gate.set(); time.sleep(1)
    def notice():
        em._lock_fresh = lk
        with TestSessionLocal() as c:
            try: ebay_service._apply_order_stock(c, uid, order); c.commit()
            except Exception as e: errs.append(("notice", type(e.__cause__).__name__))
            finally: em._lock_fresh = real_lock
    def sync():
        gate.wait(5)
        with TestSessionLocal() as c:
            try: ebay_service._upsert_inventory_item(c, uid, {"sku": "A", "product": {"title": "Cap"}, "availability": {"shipToLocationAvailability": {"quantity": 4}}}, None); c.commit()
            except Exception as e: errs.append(("sync", type(e.__cause__).__name__))
    ts = [threading.Thread(target=f) for f in (notice, sync)]
    [t.start() for t in ts]; [t.join(20) for t in ts]
    s.expire_all()
    assert errs == [] and s.get(InventoryItem, iid).quantity == 4


async def test_relinking_our_own_sheet_after_a_sale(db, test_user, token, fake):
    item = _item(db, test_user, quantity=3)
    await sheets.create_sheet(db, test_user.id)
    db.delete(sheets.get_link(db, test_user.id)); db.commit()          # DELETE /sheet, or Google disconnected
    deduct_stock(db, item, 1, "sale", "t", "1"); db.commit()
    await sheets.link_existing(db, test_user.id, SID)
    run = await sheets.pull(db, test_user.id)
    db.refresh(item)
    assert item.quantity == 2, run.metadata_


async def test_lightspeed_refund_sale(shop):
    shop.has("lightspeed", 1, [{"saleID": "1", "total": "50.00"}, {"saleID": "2", "total": "-50.00"}])
    r = await shop.sync("lightspeed")
    assert r.errors_count == 0 and shop.income()[0] == 0


def test_sheet_pull_and_checkout_lock_order(real, fake):
    s, u = real
    s.add(GoogleToken(user_id=u.id, email="e", access_token=encrypt_token("a"), refresh_token=encrypt_token("r"), expires_at=datetime.now(timezone.utc) + timedelta(hours=1)))
    a, b = sorted((_item(s, u, sku=x, quantity=5) for x in "AB"), key=lambda i: i.id); s.commit()
    asyncio.run(sheets.create_sheet(s, u.id))
    ids, uid, errs, gate = [a.id, b.id], u.id, [], threading.Barrier(2)
    g = fake.grid(); g[1:] = [_row_for(fake, b), _row_for(fake, a)]
    for r in g[1:]: r[_col("quantity")] = "4"
    s.commit()
    def checkout():
        with TestSessionLocal() as c:
            try:
                c.query(InventoryItem).filter_by(id=ids[0]).with_for_update().one(); meet(gate); time.sleep(.3)
                c.query(InventoryItem).filter_by(id=ids[1]).with_for_update().one(); c.commit()
            except Exception as e: errs.append(("checkout", type(e.__cause__).__name__))
    def pull():
        real_a = sheets._apply
        def ap(db, item, d):
            real_a(db, item, d)
            if item.id == ids[1]: meet(gate)
        sheets._apply = ap
        with TestSessionLocal() as c:
            try: asyncio.run(sheets.pull(c, uid))
            except Exception as e: errs.append(("pull", type(e.__cause__).__name__))
            finally: del sheets._apply
    ts = [threading.Thread(target=f) for f in (checkout, pull)]
    [t.start() for t in ts]; [t.join(20) for t in ts]
    assert errs == []


async def test_the_first_count_of_an_untouched_item_is_taken(shop, db):
    shop.has("clover", None)
    await shop.sync("clover")
    shop.has("clover", 5)
    await shop.sync("clover")
    assert shop.item.quantity == 5
    shop.add_up()


async def test_an_open_lightspeed_cart_is_no_income_until_paid(shop):
    for completed, income in (("false", 0), ("true", 50)):
        shop.has("lightspeed", 1, [{"saleID": "1", "total": "50.00", "completed": completed}])
        await shop.sync("lightspeed")
        assert shop.income()[0] == income


async def test_a_new_sheet_row_is_added_once_when_google_drops_out(db, test_user, token, fake, monkeypatch):
    await sheets.create_sheet(db, test_user.id)
    fake.grid().append(["", "New hat"])
    async def down(*_):
        raise RuntimeError("Google is down")
    with monkeypatch.context() as patch:
        patch.setattr(sheets, "_write_cells", down)
        with pytest.raises(RuntimeError):
            await sheets.pull(db, test_user.id)
    for _ in range(2):
        await sheets.pull(db, test_user.id)
        assert db.query(InventoryItem).filter_by(user_id=test_user.id, name="New hat").one().quantity == 1


async def test_empty_cells_are_filled_in_from_resqlo(db, test_user, token, fake):
    item = _item(db, test_user, quantity=3)
    fake.add_sheet([["name", "sku", "size", "quantity", "buy_price"], ["Jordan 1 Chicago", "DZ5485-612", "10", "", ""]])
    await sheets.link_existing(db, test_user.id, SID)
    for _ in range(2):
        await sheets.pull(db, test_user.id)
        await process_outbox(db, user_id=test_user.id, now=datetime.now(timezone.utc) + timedelta(minutes=1))
        db.refresh(item)
        assert (item.quantity, item.buy_price) == (3, Decimal("180.00"))
    assert [str(c) for c in fake.grid()[1][3:5]] in (["3", "180.0"], ["3", "180.00"], ["3", "180"])


@pytest.mark.parametrize("both", [False, True])
def test_deleting_an_item_while_it_sells(real, both):
    """Both touch the item and its waiting eBay job, so both must take the item first."""
    s, u = real
    items = [_item(s, u, sku=x, quantity=5) for x in "AB"]
    for i in items:
        _ebay(s, u, i)
    s.commit()
    deduct_stock(s, items[0], 1, "sale", "t", "1"); deduct_stock(s, items[1], 1, "sale", "t", "2"); s.commit()  # jobs waiting
    ids, held, errs = [i.id for i in items], threading.Event(), []
    s.commit()
    from app.routers import inventory as r

    def delete():
        with TestSessionLocal() as c:
            held.wait(5)
            try:
                user = c.get(User, u_id(u))
                if both:
                    r.bulk_delete_items(r.BulkDeleteRequest(item_ids=[str(i) for i in ids]), db=c, current_user=user)
                else:
                    r.delete_item(ids[0], db=c, current_user=user)
            except Exception as e: errs.append(("delete", type(e.__cause__).__name__))
    def sell():
        with TestSessionLocal() as c:
            try:
                c.query(InventoryItem).filter_by(id=ids[0]).with_for_update().one(); held.set(); time.sleep(.7)
                deduct_stock(c, c.get(InventoryItem, ids[0]), 1, "sale", "t", "3"); c.commit()
            except Exception as e: errs.append(("sell", type(e.__cause__).__name__))
    ts = [threading.Thread(target=f) for f in (delete, sell)]
    [t.start() for t in ts]; [t.join(20) for t in ts]
    assert errs == []
