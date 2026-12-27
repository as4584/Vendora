"""Ways an estimate could go wrong behind the seller's back."""
import asyncio
from decimal import Decimal

import httpx
import pytest
from sqlalchemy.orm import Session

from app.models.inventory import InventoryItem
from app.services import estimates as e
from app.services.product_match import Product, understand, judge


@pytest.fixture
def stock(db, test_user, monkeypatch):
    monkeypatch.setattr(e, "current_source", lambda: "store")
    monkeypatch.setattr(e, "_paused_until", None)
    monkeypatch.setattr(e, "_later", {})

    async def not_a_card(_item):
        return None

    monkeypatch.setattr(e.card_catalogs, "look_up", not_a_card)
    monkeypatch.setattr(e.brand_stores, "look_up", not_a_card)
    item = InventoryItem(user_id=test_user.id, name="Nike Pegasus 40", quantity=1)
    db.add(item)
    db.commit()
    return item


def offers(title="Nike Pegasus 40"):
    return [Product(title, (("A", Decimal(100)), ("B", Decimal(100))))]


def test_wrong_model_with_scan():
    code = "036000291452"
    item = understand("iPhone 13", barcode=code)
    assert judge(item, [Product("iPhone 15", ean=code)]).kind == "ask"


def test_used_with_explicit_condition():
    item = understand("Used Nike Pegasus 40", condition="good")
    assert not e._searchable(item, "store")


def test_cost_change(db, stock, monkeypatch):
    async def search(*args):
        return offers()

    monkeypatch.setattr(e, "_ask_store", search)
    asyncio.run(e.run_due(db))
    assert stock.estimate.value == 100
    stock.buy_price = Decimal(5)
    db.commit()
    asyncio.run(e.run_due(db))
    assert stock.estimate_options


def test_only_one_server_process_sweeps(db, monkeypatch):
    from sqlalchemy import text

    from app import database
    from app.services import outbox_worker

    swept = []

    async def sweep(_db):
        swept.append(1)

    monkeypatch.setattr(e, "run_due", sweep)
    engine = db.get_bind().engine
    monkeypatch.setattr(database, "SessionLocal", lambda: Session(engine))
    with engine.connect() as other:
        other.execute(text("SELECT pg_advisory_xact_lock(39039)"))
        asyncio.run(outbox_worker._estimates_once())
        assert not swept
    asyncio.run(outbox_worker._estimates_once())
    assert swept


def test_reserve(db, stock, monkeypatch):
    stock.upc = "036000291452"
    db.commit()
    calls = []
    client = httpx.AsyncClient

    def reply(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"items": []}, headers={"X-RateLimit-Remaining": "40"})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(reply), **kw))
    asyncio.run(e.run_due(db))
    assert len(calls) == 1


def test_queue_progress(db, stock, monkeypatch):
    from datetime import timedelta

    later = InventoryItem(user_id=stock.user_id, name="Apple iPhone 13", quantity=1,
                          created_at=stock.created_at + timedelta(seconds=1))
    db.add(later)
    db.commit()
    calls = []

    async def search(path, params):
        calls.append(params["s"])
        if "pegasus" in params["s"].lower():
            raise e.LookupFailed(500)
        return []

    monkeypatch.setattr(e, "_ask_store", search)
    for _ in range(3):
        asyncio.run(e.run_due(db))
    assert len(set(calls)) > 1, calls


def test_quantity_edit_keeps_question(db, stock):
    from sqlalchemy import text

    e._save(db, stock.id, e.fingerprint(stock), "store",
            e._columns(e.Found(status="ask"), [e._option(offers()[0], "store")]), None)
    db.execute(text("UPDATE inventory_items SET quantity=2 WHERE id=:id"), {"id": stock.id})
    db.commit()
    assert stock.estimate_options
    assert e.totals(db, stock.user_id)["items_to_match"] == 1


def test_deleted_twin(db, stock):
    from datetime import datetime, timezone

    e._save(db, stock.id, e.fingerprint(stock), "store", e._columns(e.Found(status="dismissed")), None)
    stock.deleted_at = datetime.now(timezone.utc)
    replacement = InventoryItem(user_id=stock.user_id, name=stock.name, quantity=1)
    db.add(replacement)
    db.commit()
    assert not e._copy_from_twin(db, replacement, e.fingerprint(replacement), "store",
                                 datetime.now(timezone.utc), any_seller=True)


def test_priced_between_selection_and_fetch(db, stock, monkeypatch):
    original = e._due
    calls = []

    def select_then_price(*args):
        batch = original(*args)
        stock.expected_sell_price = Decimal(50)
        db.commit()
        return batch

    async def search(*args):
        calls.append(args)
        return []

    monkeypatch.setattr(e, "_due", select_then_price)
    monkeypatch.setattr(e, "_ask_store", search)
    asyncio.run(e.run_due(db))
    assert not calls


def test_large_queue(db, stock, monkeypatch):
    from sqlalchemy import event, text

    db.execute(text("""
        INSERT INTO inventory_items (id, user_id, name, quantity, created_at, updated_at)
        SELECT gen_random_uuid(), :uid, 'Nike Pegasus ' || n, 1, now(), now()
        FROM generate_series(100, 10098) n
    """), {"uid": stock.user_id})
    db.commit()
    queries = []

    def count(conn, cursor, statement, *args):
        if statement.startswith("SELECT"):
            queries.append(statement)

    async def search(*args):
        return []

    monkeypatch.setattr(e, "_ask_store", search)
    connection = db.connection()
    event.listen(connection, "before_cursor_execute", count)
    try:
        assert asyncio.run(e.run_due(db)) == 1
    finally:
        event.remove(connection, "before_cursor_execute", count)
    # 200 items are sorted per round, however large the inventory is.
    assert len(queries) < 200 * 8


def test_source_details(db, stock):
    from app.schemas.inventory import ItemResponse

    found = e._columns(*e.decide(understand(stock.name), offers(), "store", None))
    e._save(db, stock.id, e.fingerprint(stock), "store", found, None)
    response = ItemResponse.model_validate(stock).model_dump()
    assert response["estimate"]["value"] == 100
    assert {"source_name", "sources"} <= response["estimate"].keys()


def test_variant_change(db, stock):
    stock.custom_attributes = {"variants": [{"size": "9", "quantity": 1}]}
    db.commit()
    found = e._columns(*e.decide(understand(stock.name), offers(), "store", None))
    e._save(db, stock.id, e.fingerprint(stock), "store", found, None)
    stock.custom_attributes = {"variants": [{"size": "11", "quantity": 1}]}
    db.commit()
    assert stock.estimate is None
