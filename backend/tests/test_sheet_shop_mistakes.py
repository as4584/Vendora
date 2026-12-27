"""Google Sheets and marketplace jobs in a real shop: both sides edited, deleted items, two workers.

Found by the December 2026 audit; a few tests guard what already worked.
"""
# ruff: noqa: F811 - the fixtures are imported
import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from app.models.inventory import InventoryExternalLink, InventoryItem
from app.models.provider_outbox import ProviderOutbox
from app.models.stockx import StockxListing
from app.models.user import User
from app.services import ebay_listing, google_sheets as gs
from app.services.google_sheets import google_sheets_service as sheets
from app.services.inventory import deduct_stock
from app.services.outbox import enqueue_stock_change, process_outbox, retry_job
from app.services.stockx import stockx_service
from tests.conftest import TestSessionLocal, engine
from tests.test_google_sheets_sync import (  # noqa: F401 - fixtures
    SID, _col, _item, _row_for, configured, fake, token,
)

API = "/api/v1"


def _sell(db, item, count=1):
    deduct_stock(db, item, count, "sale", "transaction", uuid.uuid4().hex)
    db.commit()


async def _push(db, user):
    return await process_outbox(db, user_id=user.id, provider="google_sheets")


def _mine(db, user):
    db.expire_all()
    return db.query(InventoryItem).filter_by(user_id=user.id, deleted_at=None).all()


def _job(db, user, **kw):
    job = ProviderOutbox(**{"user_id": user.id, "provider": "ebay", "action": "sync_quantity", "payload": {},
                            "idempotency_key": uuid.uuid4().hex, "next_attempt_at": datetime.now(timezone.utc), **kw})
    db.add(job)
    db.commit()
    return job


# ─── Both sides edited ───────────────────────────────────────────────────────

async def test_a_price_in_the_sheet_does_not_undo_a_sale_in_the_app(db, test_user, token, fake):
    item = _item(db, test_user)
    await sheets.create_sheet(db, test_user.id)
    _sell(db, item)
    _row_for(fake, item)[_col("expected_sell_price")] = "260"
    await sheets.pull(db, test_user.id)
    db.refresh(item)
    assert (item.quantity, item.expected_sell_price) == (2, Decimal("260.00"))
    await _push(db, test_user)
    assert _row_for(fake, item)[_col("quantity")] == 2


# 3 in stock. The same number on both sides is one sale written down twice.
@pytest.mark.parametrize("typed, sold, left", [("10", 1, 9), ("2", 1, 2), ("1", 1, 0), ("0", 2, 0)])
async def test_a_count_changed_on_both_sides_keeps_both_changes(db, test_user, token, fake, typed, sold, left):
    item = _item(db, test_user)
    await sheets.create_sheet(db, test_user.id)
    _sell(db, item, sold)
    _row_for(fake, item)[_col("quantity")] = typed
    for _ in range(2):  # the second pull has nothing left to apply
        await sheets.pull(db, test_user.id)
        db.refresh(item)
        assert item.quantity == left
    await _push(db, test_user)
    assert int(_row_for(fake, item)[_col("quantity")]) == left


async def test_a_lost_reply_to_our_own_write_is_not_a_second_sale(db, test_user, token, fake, monkeypatch):
    item = _item(db, test_user)
    await sheets.create_sheet(db, test_user.id)
    _sell(db, item)
    write = sheets._write_cells

    async def lost_reply(*args):
        await write(*args)
        raise httpx.ReadTimeout("no reply")

    with monkeypatch.context() as patch:
        patch.setattr(sheets, "_write_cells", lost_reply)
        await _push(db, test_user)
    assert _row_for(fake, item)[_col("quantity")] == 2
    await sheets.pull(db, test_user.id)
    db.refresh(item)
    assert item.quantity == 2


# ─── Deleted items ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("bulk", [False, True])
async def test_a_deleted_item_stays_deleted_and_comes_back_whole(
    client, auth_headers, db, test_user, second_user, token, fake, bulk,
):
    item, other = _item(db, test_user), _item(db, test_user, sku="OTHER", name="Other")
    await sheets.create_sheet(db, test_user.id)
    rows = len(fake.grid())
    if bulk:
        ids = [str(item.id), str(other.id)]
        assert client.post(f"{API}/inventory/bulk-delete", json={"item_ids": ids}, headers=auth_headers).json()["deleted"] == 2
    else:
        assert client.delete(f"{API}/inventory/{item.id}", headers=auth_headers).status_code == 204
    await sheets.pull(db, test_user.id)  # before the queued job has run
    await _push(db, test_user)
    _row_for(fake, item)[_col("notes")] = "still in the sheet"
    await sheets.pull(db, test_user.id)
    assert item.id not in [i.id for i in _mine(db, test_user)] and len(_mine(db, test_user)) == (0 if bulk else 1)
    assert _row_for(fake, item)[_col("quantity")] == 0

    assert client.post(f"{API}/inventory/{item.id}/restore", headers=auth_headers).status_code == 200
    await sheets.pull(db, test_user.id)
    await _push(db, test_user)
    db.refresh(item)
    assert (item.quantity, item.notes) == (3, "still in the sheet")
    assert _row_for(fake, item)[_col("quantity")] == 3 and len(fake.grid()) == rows


async def test_another_sellers_deleted_id_does_not_hide_a_row(db, test_user, second_user, token, fake):
    theirs = _item(db, second_user, sku="THEIRS", deleted_at=datetime.now(timezone.utc))
    fake.add_sheet([["id", "name", "quantity"], [str(theirs.id), "Lamp", "2"]])
    await sheets.link_existing(db, test_user.id, SID)
    await sheets.pull(db, test_user.id)
    assert [(i.name, i.quantity) for i in _mine(db, test_user)] == [("Lamp", 2)]


def _listings(db, item):
    link = InventoryExternalLink(inventory_item_id=item.id, user_id=item.user_id, provider="ebay", external_id=str(item.id),
                                 offer_id="OF", listing_status="active", listed_quantity=3)
    ask = StockxListing(user_id=item.user_id, inventory_item_id=item.id, product_id="p", variant_id="v", size="10",
                        listing_id="lst-1", amount=Decimal("250"), status="active")
    db.add_all([link, ask])
    db.commit()
    return link, ask


@pytest.fixture()
def market(monkeypatch):
    calls = []

    async def opened(*args, **kw):
        return None

    async def withdraw(*args):
        calls.append("ebay off")

    async def quantity(*args, quantity, **kw):
        calls.append(f"ebay {quantity}")

    async def delist(db, user_id, listing):
        calls.append("stockx off")
        listing.status = "deleted"

    monkeypatch.setattr(ebay_listing.SellerSession, "open", opened)
    monkeypatch.setattr(ebay_listing, "withdraw", withdraw)
    monkeypatch.setattr(ebay_listing, "push_price_quantity", quantity)
    monkeypatch.setattr(stockx_service, "delete_listing", delist)
    return calls


async def test_deleting_takes_the_item_off_the_marketplaces(client, auth_headers, db, test_user, market):
    item = _item(db, test_user)
    _listings(db, item)
    client.delete(f"{API}/inventory/{item.id}", headers=auth_headers)
    await process_outbox(db, user_id=test_user.id)
    assert sorted(market) == ["ebay off", "stockx off"]


async def test_a_quick_restore_keeps_the_listings_and_a_later_delete_still_ends_them(
    client, auth_headers, db, test_user, market,
):
    item = _item(db, test_user)
    _listings(db, item)
    client.delete(f"{API}/inventory/{item.id}", headers=auth_headers)
    client.post(f"{API}/inventory/{item.id}/restore", headers=auth_headers)
    await process_outbox(db, user_id=test_user.id)
    assert market == ["ebay 3"]
    client.delete(f"{API}/inventory/{item.id}", headers=auth_headers)
    await process_outbox(db, user_id=test_user.id)
    assert sorted(market[1:]) == ["ebay off", "stockx off"]


# ─── One SKU in several sizes, and repeated ids ──────────────────────────────

async def _link(db, user, fake, *rows):
    fake.add_sheet([["name", "sku", "size", "quantity"], *rows])
    await sheets.link_existing(db, user.id, SID)
    return await sheets.pull(db, user.id)


async def test_linking_matches_the_size_not_just_the_sku(db, test_user, token, fake):
    for size, count in (("9", 1), ("10", 2), ("11", 3)):
        _item(db, test_user, sku="NB9060", size=size, quantity=count)
    await _link(db, test_user, fake, ["NB", "NB9060", "US 11", "3"], ["NB", "NB9060", "9", "1"], ["NB", "NB9060", "10", "5"],
                ["NB", "NB9060", "12", "1"])
    assert sorted((gs._size(i.size), i.quantity) for i in _mine(db, test_user)) == [("10", 5), ("11", 3), ("12", 1), ("9", 1)]


async def test_a_row_per_size_does_not_double_an_item_kept_with_all_sizes(db, test_user, token, fake):
    item = _item(db, test_user, sku="NB9060", size=None, quantity=3,
                 custom_attributes={"variants": [{"size": "S", "quantity": 1}, {"size": "M", "quantity": 2}]})
    run = await _link(db, test_user, fake, ["NB", "NB9060", "S", "1"], ["NB", "NB9060", "M", "2"])
    assert [(i.id, i.quantity) for i in _mine(db, test_user)] == [(item.id, 3)]
    assert run.items_skipped == 2 and "Row 2 is one size" in run.metadata_["note"]


async def test_the_only_item_with_a_sku_and_no_size_is_still_found(db, test_user, token, fake):
    item = _item(db, test_user, sku="NB9060", size=None)
    await _link(db, test_user, fake, ["NB", "NB9060", "10", "3"])
    assert [(i.id, i.size) for i in _mine(db, test_user)] == [(item.id, "10")]


async def test_a_repeated_id_is_never_a_second_item(db, test_user, token, fake):
    item = _item(db, test_user)
    await sheets.create_sheet(db, test_user.id)
    fake.grid().append(list(_row_for(fake, item)))
    run = await sheets.pull(db, test_user.id)
    assert [i.id for i in _mine(db, test_user)] == [item.id]
    assert "Row 3 repeats the id" in run.metadata_["note"]


async def test_a_new_row_does_not_take_the_item_of_a_row_below_it(db, test_user, token, fake):
    item = _item(db, test_user)
    await sheets.create_sheet(db, test_user.id)
    row = list(_row_for(fake, item))
    row[0], row[_col("quantity")] = "", "1"
    fake.grid().insert(1, row)
    await sheets.pull(db, test_user.id)
    db.refresh(item)
    assert item.quantity == 3 and len(_mine(db, test_user)) == 2


# ─── Two workers at once ─────────────────────────────────────────────────────

async def test_pull_and_push_wait_for_each_other(client, auth_headers, db, test_user, token, fake):
    item = _item(db, test_user)
    await sheets.create_sheet(db, test_user.id)
    _sell(db, item)
    calls = len(fake.calls)
    with engine.connect() as other:
        other.execute(select(func.pg_advisory_lock(gs.LOCK_SPACE, func.hashtext(str(test_user.id)))))
        assert await sheets.pull(db, test_user.id, trigger="periodic") is None
        busy = client.post(f"{API}/integrations/google/sync", headers=auth_headers)
        assert (busy.status_code, busy.json()["detail"]) == (409, gs.STILL_SYNCING)
        await _push(db, test_user)
        assert len(fake.calls) == calls
        other.execute(select(func.pg_advisory_unlock_all()))
    job = db.query(ProviderOutbox).one()
    assert job.status == "pending"
    await process_outbox(db, user_id=test_user.id, now=job.next_attempt_at)
    assert _row_for(fake, item)[_col("quantity")] == 2


async def test_the_lock_is_let_go_after_a_failed_sync(db, test_user, token, fake):
    await sheets.create_sheet(db, test_user.id)
    fake.forbidden.add(SID)
    for _ in range(2):
        with pytest.raises(gs.GoogleApiError):
            await sheets.pull(db, test_user.id)
    with engine.connect() as other:
        assert other.scalar(select(func.pg_try_advisory_lock(gs.LOCK_SPACE, func.hashtext(str(test_user.id)))))
        other.execute(select(func.pg_advisory_unlock_all()))


async def test_two_workers_never_run_the_same_job(monkeypatch):
    ran = []

    async def slow(db, item_id):
        ran.append(item_id)
        await asyncio.sleep(0.05)
        return "ok"

    monkeypatch.setattr(ebay_listing, "sync_listing_quantity", slow)
    with TestSessionLocal() as one, TestSessionLocal() as two:  # really committed, so both workers see it
        user = User(email=f"{uuid.uuid4().hex}@vendora.test", password_hash="x", business_name="Shop")
        one.add(user)
        one.flush()
        try:
            for _ in range(4):
                _job(one, user, inventory_item_id=_item(one, user).id)
            counts = await asyncio.gather(*(process_outbox(s, user_id=user.id) for s in (one, two)))
            assert sum(counts) == 4 and len(ran) == len(set(ran)) == 4 and all(counts)
        finally:
            one.rollback()
            one.delete(one.get(User, user.id))
            one.commit()


async def test_a_job_cut_off_by_a_crash_runs_again_within_its_limit(db, test_user):
    old = datetime.now(timezone.utc) - timedelta(minutes=11)
    crashed = _job(db, test_user, status="processing", attempts=1, updated_at=old, inventory_item_id=_item(db, test_user).id)
    spent = _job(db, test_user, status="processing", attempts=6, updated_at=old)
    running = _job(db, test_user, status="processing", attempts=1)
    assert await process_outbox(db, user_id=test_user.id) == 1
    assert (crashed.status, crashed.attempts) == ("done", 2)
    assert (spent.status, spent.attempts) == ("failed", 6)
    assert (running.status, running.attempts) == ("processing", 1)
    assert (await retry_job(db, running)).attempts == 1  # someone has it already


async def test_restoring_queues_the_sheet_row(db, test_user, token, fake):
    item = _item(db, test_user)
    await sheets.create_sheet(db, test_user.id)
    item.deleted_at = datetime.now(timezone.utc)
    enqueue_stock_change(db, item)
    db.commit()
    await _push(db, test_user)
    assert _row_for(fake, item)[_col("quantity")] == 0
    item.deleted_at = None
    enqueue_stock_change(db, item)
    db.commit()
    await _push(db, test_user)
    assert _row_for(fake, item)[_col("quantity")] == 3
