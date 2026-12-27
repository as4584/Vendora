import asyncio
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import event

from app.config import settings
from app.models.estimate import ItemEstimate
from app.models.inventory import InventoryItem
from app.services import ebay_listing, estimates, outbox_worker
from app.services.product_match import Product, Verdict

INV = "/api/v1/inventory"
REAL_CLIENT = httpx.AsyncClient


def comps(prices, title="Nike Pegasus 40", kind="active_asks"):
    return {"kind": kind, "items": [{"title": title, "price": str(p)} for p in prices]}


def run(db, limit=2):
    db.commit()  # keep what the fixtures added: the sweep starts by rolling back
    return asyncio.run(estimates.run_due(db, limit))


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    """No pauses left over, and nothing is a trading card."""
    monkeypatch.setattr(estimates, "_paused_until", None)
    monkeypatch.setattr(estimates, "_later", {})

    async def not_a_card(_item):
        return None

    monkeypatch.setattr(estimates.card_catalogs, "look_up", not_a_card)
    monkeypatch.setattr(estimates.brand_stores, "look_up", not_a_card)


@pytest.fixture
def ebay(monkeypatch):
    for key, value in (("EBAY_ENV", "production"), ("EBAY_CLIENT_ID", "x"), ("EBAY_CLIENT_SECRET", "x")):
        monkeypatch.setattr(settings, key, value)


@pytest.fixture
def stock(db, test_user):
    item = InventoryItem(user_id=test_user.id, name="Nike Pegasus 40", quantity=3)
    db.add(item)
    db.commit()
    return item


@pytest.fixture
def stores(monkeypatch):
    """Fake store-price site; answers[path] is (status, items)."""
    now = time.time()

    def offer(store, price, **kw):
        return {"merchant": store, "price": price, "condition": "New", "currency": "", "updated_t": now, **kw}

    site = type("Site", (), {"offer": staticmethod(offer), "answers": {}, "calls": [], "remaining": 90})()

    def handle(request):
        path = request.url.path.rsplit("/", 1)[-1]
        site.calls.append((path, dict(request.url.params)))
        code, items = site.answers.get(path, (200, []))
        return httpx.Response(code, json={"items": items}, headers={"X-RateLimit-Remaining": str(site.remaining)})

    monkeypatch.setattr(estimates.httpx, "AsyncClient",
                        lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(settings, "EBAY_ENV", "sandbox")
    return site


def store_products(*prices, title="Nike Pegasus 40"):
    return [Product(title=title, prices=tuple((f"s{i}", Decimal(str(p))) for i, p in enumerate(prices)))]


def test_price_range_ignores_outliers_and_refuses_disagreement():
    got = estimates.price_range(store_products(10, 11, 12, 13, 14, 999), 5)
    assert got == dict(low=11, value=12, high=13, listing_count=5)
    for prices in ([1, 2, 3, 4], [10, 11, 12, 28, 29, 30], [0, 0, 0, 0, 0], []):
        assert estimates.price_range(store_products(*prices), 5) is None
    # The same store twice is one opinion.
    twice = [Product(title="a", prices=(("target", Decimal(5)),)), Product(title="b", prices=(("target", Decimal(6)),))]
    assert estimates.price_range(twice, 2) is None


def ask_two(db, monkeypatch, stores):
    """Two real candidates, so the seller has to say which."""
    o = stores.offer
    stores.answers["search"] = (200, [
        {"title": "Apple iPhone 13 128GB", "ean": "0194252707234", "images": ["http://img/a.jpg"],
         "offers": [o("Target", 400), o("Best Buy", 420)]},
        {"title": "Apple iPhone 13 512GB", "ean": "0194252708231", "offers": [o("Target", 700)]},
        {"title": "Apple iPhone 13 256GB", "offers": [o("Gone", 0)]},
    ])
    monkeypatch.setattr(estimates, "judge", lambda _i, products, cost: Verdict("ask", tuple(products)))


@pytest.fixture
def phone(db, test_user):
    item = InventoryItem(user_id=test_user.id, name="iPhone 13", quantity=2)
    db.add(item)
    db.commit()
    return item


def test_unsure_asks_and_one_tap_answers_every_identical_item(
    db, phone, test_user, stores, client, auth_headers, second_auth_headers, monkeypatch
):
    ask_two(db, monkeypatch, stores)
    twin = InventoryItem(user_id=test_user.id, name=" iphone  13 ", quantity=1)
    db.add(twin)
    db.commit()
    assert run(db) == 1  # the twin costs no lookup
    assert db.query(ItemEstimate).filter_by(status="ask").count() == 2
    url = f"{INV}/{phone.id}"
    got = client.get(url, headers=auth_headers).json()
    assert got["estimate"] is None
    first, second = got["estimate_options"]  # the one with no price is not offered
    assert first == {"id": first["id"], "title": "Apple iPhone 13 128GB", "image_url": "https://img/a.jpg", "price": "410.00"}
    waiting = client.get(f"{INV}?needs_match=true", headers=auth_headers).json()
    assert waiting["total"] == client.get("/api/v1/dashboard", headers=auth_headers).json()["items_to_match"] == 2
    assert client.get(f"{INV}?needs_match=true", headers=second_auth_headers).json()["total"] == 0

    reply = f"{url}/estimate/answer"
    assert client.post(reply, json={"option_id": first["id"]}, headers=second_auth_headers).status_code == 404
    assert client.post(reply, json={"option_id": "nope"}, headers=auth_headers).status_code == 409
    done = client.post(reply, json={"option_id": second["id"]}, headers=auth_headers).json()
    assert done["estimate_options"] is None and done["expected_sell_price"] is None
    assert (done["estimate"]["value"], done["estimate"]["matched_title"]) == ("700.00", "Apple iPhone 13 512GB")
    assert client.get(f"{INV}?needs_match=true", headers=auth_headers).json()["total"] == 0
    # A second tap on an old screen changes nothing.
    assert client.post(reply, json={"option_id": first["id"]}, headers=auth_headers).status_code == 409


def test_the_answer_survives_a_refresh(db, phone, stores, client, auth_headers, monkeypatch):
    ask_two(db, monkeypatch, stores)
    run(db)
    option = client.get(f"{INV}/{phone.id}", headers=auth_headers).json()["estimate_options"][1]["id"]
    client.post(f"{INV}/{phone.id}/estimate/answer", json={"option_id": option}, headers=auth_headers)
    db.get(ItemEstimate, phone.id).checked_at = datetime.now(timezone.utc) - timedelta(days=15)
    stores.answers["lookup"] = (200, [{"title": "x", "ean": "0194252708231", "offers": [stores.offer("Target", 650)]}])
    assert run(db) == 1
    assert stores.calls[-1] == ("lookup", {"upc": "0194252708231"})
    row = db.get(ItemEstimate, phone.id, populate_existing=True)
    assert (row.status, row.value, row.chosen_title) == ("ok", 650, "Apple iPhone 13 512GB")


def test_wrong_match_stays_hidden_until_renamed(db, phone, stores, client, auth_headers, monkeypatch):
    ask_two(db, monkeypatch, stores)
    run(db)
    url = f"{INV}/{phone.id}"
    got = client.post(f"{url}/estimate/answer", json={"option_id": None}, headers=auth_headers).json()
    assert got["estimate"] is None and got["estimate_options"] is None
    row = db.get(ItemEstimate, phone.id)
    row.checked_at = datetime.now(timezone.utc) - timedelta(days=99)
    row.item_updated_at = datetime.now(timezone.utc) - timedelta(days=99)
    assert run(db) == 0
    client.put(url, json={"name": "iPhone 13 128GB"}, headers=auth_headers)
    assert run(db) == 1


def test_answering_while_a_refresh_is_running_wins(db, phone, stores, client, auth_headers, monkeypatch):
    ask_two(db, monkeypatch, stores)
    run(db)
    db.get(ItemEstimate, phone.id).checked_at = datetime.now(timezone.utc) - timedelta(days=15)
    db.commit()
    real = estimates._look_up

    async def slow(*args):
        found = await real(*args)
        await estimates.answer(db, phone, None)
        return found

    monkeypatch.setattr(estimates, "_look_up", slow)
    run(db)
    assert db.get(ItemEstimate, phone.id, populate_existing=True).status == "dismissed"


@pytest.mark.parametrize("name", ["", "   ", "🔥🔥🔥", "a" * 255, "<script>alert(1)</script>", "'; DROP TABLE users;--", "???"])
def test_hopeless_names_never_break_the_sweep(db, test_user, stores, name):
    db.add(InventoryItem(user_id=test_user.id, name=name, quantity=1, custom_attributes={"brand": ["odd"]}, upc="0" * 12))
    db.commit()
    run(db)
    assert db.query(ItemEstimate).one().status == "no_match"


def test_estimate_shows_everywhere_but_never_becomes_a_price(
    db, stock, client, auth_headers, second_auth_headers, ebay, monkeypatch
):
    async def fetch(query, **kw):
        assert not db.in_transaction()
        assert kw["condition"] is None
        return comps(range(10, 15))

    monkeypatch.setattr(ebay_listing, "fetch_comps", fetch)
    assert run(db) == 1
    assert run(db) == 0  # nothing new to look up
    url = f"{INV}/{stock.id}"
    detail = client.get(url, headers=auth_headers).json()
    assert detail["estimate"]["value"] == "12.00" and detail["expected_sell_price"] is None
    assert client.get(INV, headers=auth_headers).json()["items"][0]["estimate"] == detail["estimate"]
    assert client.get(url, headers=second_auth_headers).status_code == 404
    dash = client.get("/api/v1/dashboard", headers=auth_headers).json()
    assert (Decimal(dash["estimated_value"]), dash["items_estimated"]) == (36, 1)
    assert Decimal(dash["total_expected_value"]) == Decimal(dash["total_inventory_value"]) == 0
    other = client.get("/api/v1/dashboard", headers=second_auth_headers).json()
    assert other["items_estimated"] == 0

    # Renamed: the old estimate is for something else, so it disappears at once.
    renamed = client.put(url, json={"name": "Nike Pegasus 41"}, headers=auth_headers).json()
    assert renamed["estimate"] is None
    assert client.get("/api/v1/dashboard", headers=auth_headers).json()["items_estimated"] == 0
    assert run(db) == 1
    assert db.get(ItemEstimate, stock.id).status == "no_match"
    client.put(url, json={"name": "Nike Pegasus 40"}, headers=auth_headers)
    # The whole test is one database transaction, so the clock behind updated_at stands still.
    db.get(ItemEstimate, stock.id).item_updated_at = datetime.now(timezone.utc) - timedelta(days=1)
    run(db)
    # Priced by the seller: their number wins.
    assert client.get(url, headers=auth_headers).json()["estimate"]
    priced = client.put(url, json={"expected_sell_price": "20"}, headers=auth_headers).json()
    assert priced["estimate"] is None


def test_unrelated_edits_do_not_use_up_lookups_but_age_does(db, stock, ebay, monkeypatch):
    calls = []

    async def fetch(query, **_kw):
        calls.append(query)
        return comps(range(10, 15))

    monkeypatch.setattr(ebay_listing, "fetch_comps", fetch)
    run(db)
    stock.quantity = 2
    db.commit()
    assert run(db) == 0
    assert estimates._due(db, datetime.now(timezone.utc), 9, "ebay") == []
    db.get(ItemEstimate, stock.id).checked_at = datetime.now(timezone.utc) - timedelta(days=15)
    db.commit()
    assert run(db) == 1
    assert len(calls) == 2


def test_sellers_take_turns_and_vague_items_cost_nothing(db, test_user, second_user, ebay, monkeypatch):
    for i in range(3):
        db.add(InventoryItem(user_id=test_user.id, name=f"Nike Pegasus 3{i}", quantity=1))
    db.add(InventoryItem(user_id=second_user.id, name="Sony Walkman WM-F10", quantity=1, condition="used"))
    db.add(InventoryItem(user_id=second_user.id, name="Black Tee", quantity=1))
    db.commit()
    asked = []

    async def fetch(query, condition, **_kw):
        asked.append((query, condition))
        return comps([])

    monkeypatch.setattr(ebay_listing, "fetch_comps", fetch)
    assert run(db) == 2
    assert "used" in [c for _q, c in asked]
    assert db.query(ItemEstimate).filter(ItemEstimate.user_id == second_user.id).count() == 2


@pytest.mark.parametrize("change", ["price", "rename", "delete", "timeout", "limited"])
def test_changes_and_failures_during_a_lookup_store_nothing(db, stock, ebay, monkeypatch, change):
    item_id = stock.id

    async def fetch(_query, **_kw):
        if change == "timeout":
            raise TimeoutError
        if change == "limited":
            raise ebay_listing.EbayApiError(429, "slow down", code="ebay_comps_failed")
        if change == "price":
            stock.expected_sell_price = 25
        elif change == "rename":
            stock.name = "Nike Pegasus 41"
        else:
            stock.deleted_at = datetime.now(timezone.utc)
        db.commit()
        return comps(range(10, 15))

    monkeypatch.setattr(ebay_listing, "fetch_comps", fetch)
    assert run(db) == 1
    row = db.get(ItemEstimate, item_id, populate_existing=True)
    assert row.queued and row.value is None  # still waiting its turn
    if change == "limited":
        assert run(db) == 0  # backs off


def test_one_refused_search_does_not_block_the_queue(db, stock, ebay, monkeypatch):
    async def fetch(_query, **_kw):
        raise ebay_listing.EbayApiError(400, "bad query", code="ebay_comps_failed")

    monkeypatch.setattr(ebay_listing, "fetch_comps", fetch)
    run(db)
    assert db.get(ItemEstimate, stock.id).status == "no_match"


def test_store_prices_by_name_until_ebay_is_connected(db, stock, stores, client, auth_headers, monkeypatch):
    o = stores.offer
    stores.answers["search"] = (200, [
        {"title": "Nike Pegasus 40 Running", "offers": [
            o("Finish Line", 115), o("Finish Line", 60), o("Journeys", 119.99),
            o("Kmart", 20, updated_t=time.time() - 4 * 365 * 86400),
            o("123Ink.ca", 160), o("Resale", 50, condition="Used"), o("Gone", 0),
        ]},
        {"title": "Refurbished Nike Pegasus 40", "offers": [o("Target", 45)]},
        {"title": "Nike Pegasus 41", "offers": [o("Macys", 140)]},
    ])
    assert run(db) == 1
    got = client.get(f"{INV}/{stock.id}", headers=auth_headers).json()["estimate"]
    assert (got["kind"], got["listing_count"], got["low"], got["high"]) == ("store", 2, "116.25", "118.74")

    # Real eBay keys arrive: everything is checked again there.
    for key, value in (("EBAY_ENV", "production"), ("EBAY_CLIENT_ID", "x"), ("EBAY_CLIENT_SECRET", "x")):
        monkeypatch.setattr(settings, key, value)

    async def fetch(_query, **_kw):
        return comps(range(10, 15))

    monkeypatch.setattr(ebay_listing, "fetch_comps", fetch)
    assert run(db) == 1
    assert db.get(ItemEstimate, stock.id, populate_existing=True).kind == "active_asks"


def test_store_lookup_by_barcode_then_name(db, test_user, stores):
    o = stores.offer
    db.add(InventoryItem(user_id=test_user.id, name="Black Tee", upc="012345678905", quantity=1))
    db.commit()
    stores.answers["lookup"] = (200, [{"title": "Hanes Tee", "ean": "0012345678905", "offers": [o("A", 10), o("B", 12)]}])
    assert run(db) == 1
    assert [c[0] for c in stores.calls] == ["lookup"]
    assert db.query(ItemEstimate).one().value == 11
    stores.answers["lookup"] = (404, [])
    db.add(InventoryItem(user_id=test_user.id, name="Hanes Beefy Tee 5180", upc="012345678905", quantity=1))
    run(db)
    assert [c[0] for c in stores.calls[1:]] == ["lookup", "search"]


def test_used_items_get_no_new_store_price(db, stock, stores):
    stock.condition = "Used - good"
    db.commit()
    assert run(db) == 0
    assert stores.calls == [] and db.get(ItemEstimate, stock.id).status == "no_match"


def test_background_work_leaves_lookups_for_scanning(db, stock, test_user, stores):
    db.add(InventoryItem(user_id=test_user.id, name="Nike Pegasus 41", quantity=1))
    db.commit()
    stores.remaining = estimates.STORE_RESERVE - 1
    assert run(db) == 1
    assert run(db) == 0


@pytest.mark.parametrize("code", [429, 500])
def test_store_site_trouble_stores_nothing(db, stock, stores, code):
    stores.answers["search"] = (code, [])
    run(db)
    row = db.get(ItemEstimate, stock.id)
    assert row.queued and row.value is None


def test_list_does_not_query_per_item(db, test_user, client, auth_headers):
    def queries(n):
        db.add_all(InventoryItem(user_id=test_user.id, name=f"Thing {i}", quantity=1) for i in range(n))
        db.commit()
        seen = []

        def note(*_a):
            seen.append(1)

        event.listen(db.get_bind(), "before_cursor_execute", note)
        try:
            client.get(f"{INV}?per_page=100", headers=auth_headers)
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", note)
        return len(seen)

    assert queries(2) == queries(20)


def test_sweep_step_never_crashes_the_worker(monkeypatch):
    async def boom(_db):
        raise RuntimeError

    monkeypatch.setattr(estimates, "run_due", boom)
    asyncio.run(outbox_worker._estimates_once())


def test_twin_batch_skips_photos(db, test_user, monkeypatch):
    items = [InventoryItem(user_id=test_user.id, name="Moontrail Runner", quantity=1,
                           photo_front_url="made-up-photo") for _ in range(4)]
    db.add_all(items)
    db.commit()
    monkeypatch.setattr(estimates, "SPECIALIST_LOOKUPS", 200)
    run(db, 0)
    first = items[0]
    item_id, print_ = first.id, estimates.fingerprint(first)
    queries = []

    def note(conn, cursor, statement, params, context, many):
        queries.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", note)
    try:
        estimates._tell_twins(db, item_id, print_, "store", datetime.now(timezone.utc))
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", note)
    assert any("queued" in sql and "LIMIT" in sql for sql in queries)
    assert all("photo_front_url" not in sql and "photo_back_url" not in sql for sql in queries)


def test_estimate_lock_ends_transaction(monkeypatch):
    from sqlalchemy import text

    observed = []

    async def check(db):
        observed.append(db.execute(text(
            "SELECT count(*) FROM pg_locks JOIN pg_stat_activity USING (pid) "
            "WHERE locktype = 'advisory' AND objid = 39039 AND xact_start IS NOT NULL"
        )).scalar())

    monkeypatch.setattr(estimates, "run_due", check)
    asyncio.run(outbox_worker._estimates_once())
    assert observed == [0]


async def test_slow_estimate_allows_retries_and_releases_lock(monkeypatch):
    started, retried, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []

    async def slow(db):
        calls.append(True)
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    loop = asyncio.get_running_loop()

    def retry():
        if started.is_set():
            loop.call_soon_threadsafe(retried.set)

    monkeypatch.setattr(estimates, "run_due", slow)
    monkeypatch.setattr(outbox_worker, "SWEEP_SECONDS", 0.01)
    monkeypatch.setattr(outbox_worker, "_run_once", retry)
    for name in ("_pull_sheets_once", "_auto_sync_once", "_aging_alerts_once"):
        monkeypatch.setattr(outbox_worker, name, lambda: None)
    worker = asyncio.create_task(outbox_worker.sweep_forever())
    try:
        await asyncio.wait_for(retried.wait(), 3)
        await outbox_worker._estimates_once()
        assert len(calls) == 1
    finally:
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
    assert stopped.is_set()

    async def again(db):
        calls.append(True)

    monkeypatch.setattr(estimates, "run_due", again)
    await outbox_worker._estimates_once()
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_price_lookups_never_block_the_server():
    import threading
    import time

    from app.services import outbox_worker

    seen, where = [], []

    async def slow_matching():
        where.append(threading.current_thread())
        time.sleep(0.3)  # heavy work that never yields

    async def requests():
        while True:
            seen.append(1)
            await asyncio.sleep(0.01)

    serving = asyncio.create_task(requests())
    await outbox_worker._on_own_thread(slow_matching)
    serving.cancel()
    assert len(seen) > 5 and where[0] is not threading.current_thread()


@pytest.mark.asyncio
async def test_shutdown_stops_a_price_lookup_and_waits_for_it():
    from app.services import outbox_worker

    events = []

    async def long_lookup():
        events.append("started")
        try:
            await asyncio.sleep(60)
        finally:
            events.append("lock released")

    task = asyncio.create_task(outbox_worker._on_own_thread(long_lookup))
    while not events:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert events == ["started", "lock released"]
