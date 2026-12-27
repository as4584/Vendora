# ruff: noqa
"""More of what tests/test_stock_races.py covers: what the first round of fixes got wrong (December 2026)."""
from tests.test_stock_races import *
from tests.test_stock_races import _ebay, _item, _row_for, _col
from app.models.provider import ReconciliationIssue
import app.services.inventory as inv
for _n in [n for n in globals() if n.startswith("test_")]: del globals()[_n]

LATER = lambda m=5: datetime.now(timezone.utc) + timedelta(minutes=m)

@pytest.mark.parametrize("status", ["sold", "shipped"])
async def test_new_sold_row_stays_sold(db, test_user, token, fake, status):
    await sheets.create_sheet(db, test_user.id)
    row = [""] * len(fake.grid()[0]); row[_col("name")] = "Hat"; row[_col("quantity")] = "3"; row[_col("status")] = status
    fake.grid().append(row)
    seen = []
    for _ in range(3):
        await sheets.pull(db, test_user.id)
        i = db.query(InventoryItem).filter_by(user_id=test_user.id, name="Hat").one(); db.refresh(i); seen.append((i.quantity, i.status))
    assert seen == [(0, status)] * 3

async def test_relink_stale_sold_status_wipes_restock(db, test_user, token, fake):
    item = _item(db, test_user, quantity=0, status="sold"); await sheets.create_sheet(db, test_user.id)
    db.delete(sheets.get_link(db, test_user.id)); db.commit()
    inv.restore_stock(db, item, 5, "manual_adjust", "receive", "r"); db.commit()
    await sheets.link_existing(db, test_user.id, SID); await sheets.pull(db, test_user.id); db.refresh(item)
    assert (item.quantity, item.status) == (5, "in_stock")

async def test_relink_after_sellout(db, test_user, token, fake):
    item = _item(db, test_user, quantity=1); await sheets.create_sheet(db, test_user.id)
    db.delete(sheets.get_link(db, test_user.id)); db.commit()
    deduct_stock(db, item, 1, "sale", "t", "1"); db.commit()
    await sheets.link_existing(db, test_user.id, SID); await sheets.pull(db, test_user.id); db.refresh(item)
    assert (item.quantity, item.status) == (0, "sold")

@pytest.mark.parametrize("how", ["delete", "bulk_price", "bulk_delete"])
def test_app_edit_and_sale_deadlock(real, how, monkeypatch):
    from app.routers import inventory as r
    s, u = real
    s.add(GoogleSheetLink(user_id=u.id, spreadsheet_id="x", sheet_tab="t", header_map={}, row_state={}))
    a, b = _item(s, u, sku="A"), _item(s, u, sku="B")
    for i in (a, b): enqueue_stock_change(s, i)
    s.commit()
    ids, uid, errs, gate = [a.id, b.id], u.id, [], threading.Barrier(2)
    def checkout():
        with TestSessionLocal() as c:
            try:
                i = c.query(InventoryItem).filter_by(id=ids[0]).with_for_update().one(); meet(gate)
                deduct_stock(c, i, 1, "sale", "t", "1"); c.commit()
            except Exception as e: errs.append(("checkout", type(e.__cause__).__name__))
    def edit():
        with TestSessionLocal() as c:
            real_commit = c.commit
            def commit(): meet(gate); time.sleep(.3); real_commit()
            c.commit = commit
            me = c.get(User, uid)
            try:
                if how == "delete": r.delete_item(ids[0], c, me)
                elif how == "bulk_delete": r.bulk_delete_items(r.BulkDeleteRequest(item_ids=[str(i) for i in ids]), c, me)
                else: r.bulk_update_items(r.BulkUpdateRequest(item_ids=[str(i) for i in ids], buy_price=Decimal("9")), c, me)
            except Exception as e: errs.append((how, type(e.__cause__).__name__))
    ts = [threading.Thread(target=f) for f in (checkout, edit)]
    [t.start() for t in ts]; [t.join(20) for t in ts]
    assert errs == []

def test_two_lines_of_one_listing(db, test_user):
    item = _item(db, test_user, sku="A", quantity=2); link = _ebay(db, test_user, item, listed_quantity=2); db.commit()
    order = {"orderId": "O1", "creationDate": LATER().isoformat(), "lineItems": [{"sku": "A", "lineItemId": str(n), "quantity": 1} for n in (1, 2)]}
    ebay_service._apply_order_stock(db, test_user.id, order); db.commit(); db.refresh(link); db.refresh(item)
    assert (item.quantity, link.listed_quantity, link.listing_status) == (0, 0, "sold")

async def test_sale_during_a_running_push(real, monkeypatch):
    s, u = real
    item = _item(s, u, quantity=3); _ebay(s, u, item); s.commit(); pushed = []; busy = asyncio.Event(); go = asyncio.Event()
    async def push(db, item_id):
        pushed.append(db.get(InventoryItem, item_id).quantity); busy.set()
        if len(pushed) == 1: await go.wait()
        return "ok"
    monkeypatch.setattr(ebay_listing, "sync_listing_quantity", push)
    deduct_stock(s, item, 1, "sale", "t", "1"); s.commit()
    with TestSessionLocal() as one, TestSessionLocal() as two:
        w1 = asyncio.create_task(process_outbox(one, user_id=u.id)); await busy.wait()
        deduct_stock(s, item, 1, "sale", "t", "2"); s.commit()
        await process_outbox(two, user_id=u.id)   # the worker the second sale starts
        go.set(); await w1
    assert pushed == [2, 1]

@pytest.mark.parametrize("cells", [{"quantity": "-1"}, {"quantity": "many"}, {"status": "weird"}, {"expected_sell_price": "tbd"}, {"notes": " a\r\nb "}, {"quantity": ""}, {"status": ""}, {"quantity": "", "buy_price": ""}, {"name": ""}, {"notes": "=1+1"}, {"size": ""}])
async def test_settles(db, test_user, token, fake, cells):
    item = _item(db, test_user); await sheets.create_sheet(db, test_user.id)
    for f, v in cells.items(): _row_for(fake, item)[_col(f)] = v
    for n in range(4):
        await sheets.pull(db, test_user.id, trigger="periodic")
        ran = await process_outbox(db, user_id=test_user.id, now=LATER())
    db.refresh(item)
    assert ran == 0

async def test_conflict_is_still_recorded_when_google_drops(db, test_user, token, fake, monkeypatch):
    item = _item(db, test_user); await sheets.create_sheet(db, test_user.id)
    item.expected_sell_price = Decimal("300"); db.commit()
    _row_for(fake, item)[_col("expected_sell_price")] = "200"; fake.grid().append(["", "New hat"])
    async def down(*_): raise RuntimeError("down")
    with monkeypatch.context() as p:
        p.setattr(sheets, "_write_cells", down)
        with pytest.raises(RuntimeError): await sheets.pull(db, test_user.id)
    await sheets.pull(db, test_user.id); db.refresh(item)
    assert item.expected_sell_price == 200 and db.query(ReconciliationIssue).filter_by(inventory_item_id=item.id).count() == 1

async def test_lost_reply_for_a_new_row(db, test_user, token, fake, monkeypatch):
    await sheets.create_sheet(db, test_user.id); fake.grid().append(["", "New hat"]); real_w = sheets._write_cells
    async def lost(*a): await real_w(*a); raise RuntimeError("lost")
    with monkeypatch.context() as p:
        p.setattr(sheets, "_write_cells", lost)
        with pytest.raises(RuntimeError): await sheets.pull(db, test_user.id)
    for _ in range(2): await sheets.pull(db, test_user.id)
    assert db.query(InventoryItem).filter_by(user_id=test_user.id, name="New hat").one().quantity == 1


async def test_ids_never_land_on_rows_that_moved(db, test_user, token, fake, monkeypatch):
    await sheets.create_sheet(db, test_user.id)
    fake.grid().append(["", "Red hat"])
    read, reads = sheets._get_values, []

    async def moved(*a):
        reads.append(1)
        if len(reads) == 2:  # the seller adds a row on top while we're saving
            fake.grid().insert(1, ["", "Blue hat"])
        return await read(*a)
    with monkeypatch.context() as p:
        p.setattr(sheets, "_get_values", moved)
        await sheets.pull(db, test_user.id)
    await sheets.pull(db, test_user.id)
    names = {str(i.id): i.name for i in db.query(InventoryItem).filter_by(user_id=test_user.id)}
    assert sorted(names.values()) == ["Blue hat", "Red hat"]
    assert {r[0]: r[1] for r in fake.grid()[1:]} == names


def test_bulk_delete_ignores_an_id_that_is_none(client, auth_headers):
    res = client.post("/api/v1/inventory/bulk-delete", json={"item_ids": ["junk"]}, headers=auth_headers)
    assert (res.status_code, res.json()["deleted"]) == (200, 0)


hats = lambda db, u: db.query(InventoryItem).filter_by(user_id=u.id, name="Hat").count()

def rereads(monkeypatch, change):
    real, n = sheets._get_values, [0]
    async def get(db, link):
        n[0] += 1; v = await real(db, link); return change(n[0], v)
    monkeypatch.setattr(sheets, "_get_values", get)

async def test_typed_and_undone_between_reads(db, test_user, token, fake, monkeypatch):
    _item(db, test_user); await sheets.create_sheet(db, test_user.id); fake.grid().append(["", "Hat"])
    def change(n, v):
        if n == 2: v[1][_col("notes")] = "oops"      # typed during the pull, then Ctrl+Z
        return v
    rereads(monkeypatch, change)
    for _ in range(5): await sheets.pull(db, test_user.id, trigger="periodic")
    assert hats(db, test_user) == 1

async def test_cell_that_changes_on_every_read(db, test_user, token, fake, monkeypatch):
    _item(db, test_user); await sheets.create_sheet(db, test_user.id); fake.grid()[0].append("Checked at"); fake.grid().append(["", "Hat"])
    def change(n, v): v[1] = v[1] + [""] * (len(v[0]) - len(v[1])); v[1][-1] = f"tick {n}"; return v
    rereads(monkeypatch, change)
    for _ in range(5): await sheets.pull(db, test_user.id)
    assert hats(db, test_user) == 1

async def test_edit_that_stays_is_picked_up(db, test_user, token, fake, monkeypatch):
    item = _item(db, test_user); await sheets.create_sheet(db, test_user.id); fake.grid().append(["", "Hat", ])
    def change(n, v):
        if n == 2: fake.grid().insert(1, ["", "Cap"])
        return v if n != 2 else [v[0], ["", "Cap"], *v[1:]]
    rereads(monkeypatch, change)
    for _ in range(3): await sheets.pull(db, test_user.id, trigger="periodic")
    names = sorted(i.name for i in db.query(InventoryItem).filter_by(user_id=test_user.id)); assert names == ["Cap", "Hat", item.name]
    ids = [str(r[0]) for r in fake.grid()[1:]]; assert len(set(ids)) == 3 and all(ids)

@pytest.mark.parametrize("cells", [{"quantity": "3", "status": "sold"}, {"quantity": ""}, {"quantity": "many", "expected_sell_price": "tbd", "status": "weird"}, {"quantity": "-1"}, {"notes": "=1+1"}])
async def test_fresh_row_settles(db, test_user, token, fake, cells):
    await sheets.create_sheet(db, test_user.id); row = [""] * len(fake.grid()[0]); row[_col("name")] = "Hat"
    for f, v in cells.items(): row[_col(f)] = v
    fake.grid().append(row); seen = set()
    for _ in range(4):
        await sheets.pull(db, test_user.id, trigger="periodic"); ran = await process_outbox(db, user_id=test_user.id, now=LATER())
        i = db.query(InventoryItem).filter_by(user_id=test_user.id, name="Hat").one(); db.refresh(i); seen.add((i.quantity, i.status))
    assert ran == 0 and len(seen) == 1, seen
