"""Import review: edit / discard previewed rows before committing."""
import csv
import hashlib
import io

import pytest
from openpyxl import Workbook

from app.models.inventory import InventoryItem

PREVIEW = "/api/v1/inventory/imports/preview"


def _csv(rows: list[dict]) -> bytes:
    fields = sorted({k for r in rows for k in r})
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode()


def _preview(client, headers, rows):
    resp = client.post(PREVIEW, files={"file": ("r.csv", _csv(rows), "text/csv")}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _patch(client, headers, job_id, row_id, body):
    return client.patch(f"/api/v1/inventory/imports/{job_id}/rows/{row_id}", json=body, headers=headers)


def test_preview_rows_carry_ids(client, auth_headers):
    data = _preview(client, auth_headers, [{"name": "Dunk", "sku": "D-1"}])
    assert data["rows"][0]["id"]


def test_edit_fixes_error_row_and_commit_uses_edits(client, db, auth_headers):
    data = _preview(client, auth_headers, [
        {"name": "", "sku": "", "quantity": "2"},
        {"name": "Keep me", "sku": "K-1", "quantity": "1"},
    ])
    job, (bad, keep) = data["job_id"], data["rows"]
    assert bad["action"] == "error"

    resp = _patch(client, auth_headers, job, bad["id"], {"data": {
        "name": "Fixed Jordan", "sku": "BAD-1", "quantity": "4", "buy_price": "$50.00",
        "expected_sell_price": "120", "size": "10", "color": "Black",
    }})
    assert resp.status_code == 200, resp.text
    fixed = resp.json()
    assert fixed["action"] == "create" and fixed["error_message"] is None
    assert fixed["mapped_data"]["buy_price"] == 50.0 and fixed["mapped_data"]["quantity"] == 4

    edited = _patch(client, auth_headers, job, keep["id"], {"data": {"name": "Renamed", "sku": "K-1"}})
    assert edited.json()["mapped_data"]["name"] == "Renamed"

    commit = client.post(f"/api/v1/inventory/imports/{job}/commit", headers=auth_headers).json()
    assert commit["rows_created"] == 2
    names = {i.name for i in db.query(InventoryItem).all()}
    assert {"Fixed Jordan", "Renamed"} <= names


def test_edit_applies_importer_validation(client, auth_headers):
    data = _preview(client, auth_headers, [{"name": "Dunk", "sku": "D-2"}])
    job, row = data["job_id"], data["rows"][0]
    for body, msg in [
        ({"name": ""}, "name"),
        ({"name": "Dunk", "quantity": "two"}, "quantity"),
        ({"name": "Dunk", "buy_price": "abc"}, "buy_price"),
        ({"name": "Dunk", "quantity": "-1"}, "negative"),
    ]:
        out = _patch(client, auth_headers, job, row["id"], {"data": body}).json()
        assert out["action"] == "error" and msg in out["error_message"], out
    # an error row is not imported
    commit = client.post(f"/api/v1/inventory/imports/{job}/commit", headers=auth_headers).json()
    assert commit["rows_created"] == 0 and commit["rows_skipped"] == 1


def test_unknown_field_rejected(client, auth_headers):
    data = _preview(client, auth_headers, [{"name": "Dunk"}])
    resp = _patch(client, auth_headers, data["job_id"], data["rows"][0]["id"],
                  {"data": {"name": "x", "user_id": "evil"}})
    assert resp.status_code == 422


def test_discard_and_undo(client, db, auth_headers):
    data = _preview(client, auth_headers, [{"name": "A", "sku": "A-1"}, {"name": "B", "sku": "B-1"}])
    job, (a, b) = data["job_id"], data["rows"]
    assert _patch(client, auth_headers, job, a["id"], {"skip": True}).json()["action"] == "skip"
    assert _patch(client, auth_headers, job, b["id"], {"skip": True}).json()["action"] == "skip"
    assert _patch(client, auth_headers, job, b["id"], {"skip": False}).json()["action"] == "create"

    commit = client.post(f"/api/v1/inventory/imports/{job}/commit", headers=auth_headers).json()
    assert commit["rows_created"] == 1 and commit["rows_skipped"] == 1
    assert [i.name for i in db.query(InventoryItem).all()] == ["B"]


def test_edit_sku_to_existing_item_becomes_update(client, auth_headers):
    client.post("/api/v1/inventory", json={"name": "Existing", "sku": "EX-1", "quantity": 1}, headers=auth_headers)
    data = _preview(client, auth_headers, [{"name": "New", "sku": "NEW-1"}])
    row = data["rows"][0]
    assert row["action"] == "create"
    out = _patch(client, auth_headers, data["job_id"], row["id"], {"data": {"name": "New", "sku": "ex-1"}}).json()
    assert out["action"] == "update" and out["inventory_item_id"]


def test_committed_job_rows_are_frozen(client, auth_headers):
    data = _preview(client, auth_headers, [{"name": "A"}])
    job, row = data["job_id"], data["rows"][0]
    client.post(f"/api/v1/inventory/imports/{job}/commit", headers=auth_headers)
    assert _patch(client, auth_headers, job, row["id"], {"skip": True}).status_code == 400
    # commit stays idempotent
    assert client.post(f"/api/v1/inventory/imports/{job}/commit", headers=auth_headers).status_code == 400


def test_other_user_cannot_edit_row(client, auth_headers, second_auth_headers):
    data = _preview(client, auth_headers, [{"name": "A"}])
    resp = _patch(client, second_auth_headers, data["job_id"], data["rows"][0]["id"], {"skip": True})
    assert resp.status_code == 404
    other = _preview(client, second_auth_headers, [{"name": "B"}])
    # row from another job (owned by the caller) cannot be reached through this job
    resp = _patch(client, auth_headers, data["job_id"], other["rows"][0]["id"], {"skip": True})
    assert resp.status_code == 404


# ── Card sheets: a card that can't be imported as it stands is shown, not dropped ──

def _cards(unnamed="", second_count=4):
    """Three made-up cards on one tab: a named one, a nameless one, and one with an unclear count."""
    book = Workbook()
    sheet = book.active
    sheet.title = "PINE CO"
    for row in (
        ["Pine Tee", "", "", "", unnamed, "", "", "", "Pine Hoodie"],
        ["", "Size", "QTY", "", "", "Size", "QTY", "", "", "Size", "QTY"],
        ["", "S", 1, "", "", "S", 3, "", "", "S", second_count],
        ["", "M", 2, "", "", "M", 0, "", "", "M", "3 sold"],
    ):
        sheet.append([None if cell == "" else cell for cell in row])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _preview_cards(client, headers, content):
    resp = client.post(PREVIEW, files={"file": ("cards.xlsx", content, "application/octet-stream")}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _commit(client, headers, job):
    resp = client.post(f"/api/v1/inventory/imports/{job}/commit", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _stock(db):
    db.expire_all()
    return {
        i.name: (i.quantity, {v["size"]: v["quantity"] for v in (i.custom_attributes or {}).get("variants", [])})
        for i in db.query(InventoryItem).filter(InventoryItem.deleted_at.is_(None))
    }


def _form(row, **changes):
    """What the app sends when the seller saves the edit form."""
    fields = ("name", "category", "color", "quantity", "expected_sell_price")
    return {"data": {**{f: (row["mapped_data"] or {}).get(f) for f in fields}, **changes}}


def test_nameless_card_is_shown_and_keeps_its_sizes_once_named(client, db, auth_headers):
    data = _preview_cards(client, auth_headers, _cards())
    assert (data["rows_to_create"], data["rows_errored"]) == (1, 2)
    tee, nameless, unclear = data["rows"]
    assert nameless["error_message"] == 'This item has no name. You have 3 in stock (S 3). Look at cells F3 to G4 in the "PINE CO" tab.'
    assert nameless["mapped_data"]["quantity"] == 3
    assert unclear["error_message"] == 'K4 (size M) says "3 sold". Type just a number there. Look at cells J3 to K4 in the "PINE CO" tab.'

    named = _patch(client, auth_headers, data["job_id"], nameless["id"], _form(nameless, name="Pine Cap")).json()
    assert named["action"] == "create" and named["error_message"] is None
    # The one unclear size takes the difference to the total the seller types.
    _patch(client, auth_headers, data["job_id"], unclear["id"], _form(unclear, quantity="9"))
    # Fixing a spelling keeps the sizes too.
    _patch(client, auth_headers, data["job_id"], tee["id"], _form(tee, name="Pine T-Shirt"))

    assert _commit(client, auth_headers, data["job_id"])["rows_created"] == 3
    assert _stock(db) == {
        "Pine T-Shirt": (3, {"S": 1, "M": 2}), "Pine Cap": (3, {"S": 3, "M": 0}), "Pine Hoodie": (9, {"S": 4, "M": 5}),
    }
    assert {i.custom_attributes["sheet_tab"] for i in db.query(InventoryItem)} == {"PINE CO"}


def test_a_total_that_no_longer_fits_the_sizes_drops_them(client, db, auth_headers):
    data = _preview_cards(client, auth_headers, _cards())
    tee = data["rows"][0]
    edited = _patch(client, auth_headers, data["job_id"], tee["id"], _form(tee, quantity="8")).json()
    assert "_variants" not in edited["mapped_data"]
    back = _patch(client, auth_headers, data["job_id"], tee["id"], _form(tee, quantity="3")).json()
    assert back["mapped_data"]["_variants"] == tee["mapped_data"]["_variants"]


def test_the_same_card_sheet_twice_does_not_double_the_stock(client, db, auth_headers):
    first = _preview_cards(client, auth_headers, _cards("Pine Tee"))  # two cards, one name
    late = _preview_cards(client, auth_headers, _cards("Pine Tee"))  # previewed before the first was added
    assert _commit(client, auth_headers, first["job_id"])["rows_created"] == 2
    again = _commit(client, auth_headers, late["job_id"])
    assert (again["rows_created"], again["rows_updated"]) == (0, 2)
    preview = _preview_cards(client, auth_headers, _cards("Pine Tee"))
    assert (preview["rows_to_create"], preview["rows_to_update"]) == (0, 2)
    db.expire_all()
    assert sorted(i.quantity for i in db.query(InventoryItem)) == [3, 3]


def test_two_nameless_cards_given_one_name_stay_two_items(client, db, auth_headers):
    data = _preview_cards(client, auth_headers, _cards())
    nameless = data["rows"][1]
    named = _patch(client, auth_headers, data["job_id"], nameless["id"], _form(nameless, name="Pine Tee")).json()
    assert named["mapped_data"]["_external_id"] != data["rows"][0]["mapped_data"]["_external_id"]
    assert _commit(client, auth_headers, data["job_id"])["rows_created"] == 2


def test_a_deleted_card_can_be_imported_again(client, db, auth_headers):
    for path in ("review", "direct", "direct"):
        if path == "review":
            _commit(client, auth_headers, _preview_cards(client, auth_headers, _cards())["job_id"])
        else:
            resp = client.post(
                "/api/v1/inventory/import/file", files={"file": ("cards.xlsx", _cards(), "application/octet-stream")},
                headers=auth_headers,
            )
            assert resp.status_code == 200, resp.text
        assert _stock(db)["Pine Tee"] == (3, {"S": 1, "M": 2})
        for item in db.query(InventoryItem).filter(InventoryItem.deleted_at.is_(None)).all():
            assert client.delete(f"/api/v1/inventory/{item.id}", headers=auth_headers).status_code < 300


def test_direct_import_reports_what_it_left_out_and_keeps_same_named_cards_apart(client, db, auth_headers):
    def send():
        return client.post(
            "/api/v1/inventory/import/file", files={"file": ("cards.xlsx", _cards(), "application/octet-stream")},
            headers=auth_headers,
        ).json()

    result = send()
    assert (result["created"], result["skipped"]) == (1, 2)
    assert "This item has no name. You have 3 in stock (S 3). Look at cells F3 to G4" in result["errors"][0]["message"]
    assert "K4 (size M) says" in result["warnings"][0]["message"]
    assert "K4 (size M) says" in result["errors"][1]["message"]
    assert "Pine Hoodie" not in _stock(db)
    twins = client.post(
        "/api/v1/inventory/import/file", files={"file": ("cards.xlsx", _cards("Pine Tee"), "application/octet-stream")},
        headers=auth_headers,
    ).json()
    assert (twins["created"], twins["updated"], twins["skipped"]) == (1, 1, 1)


def _send_grid(client, headers, content, *, review=False, dry_run=False):
    url = PREVIEW if review else f"/api/v1/inventory/import/file?dry_run={dry_run}"
    resp = client.post(url, files={"file": ("stock.csv", content, "text/csv")}, headers=headers)
    assert resp.status_code == (201 if review else 200), resp.text
    return resp.json()


GRID = b"Product Name,S,M\nBirch Tee,5,4\n"


def _old_card(user, **changes):
    sizes = [{"size": "M", "quantity": 2}, {"size": "S", "quantity": 1}]
    fields = dict(user_id=user.id, name="Birch Tee", source="spreadsheet", quantity=3, custom_attributes={"variants": sizes})
    return InventoryItem(**{**fields, **changes})


@pytest.mark.parametrize("review", [False, True])
@pytest.mark.parametrize("label", [True, False], ids=["generated_sku", "removed_size"])
def test_legacy_card_survives_label_or_size_change(client, db, auth_headers, test_user, review, label):
    from app.services.stock_locations import ensure_identifiers

    old = _old_card(test_user)
    db.add(old)
    db.flush()
    if label:
        ensure_identifiers(db, test_user.id, [old.id])
    db.commit()
    content = b"Name,S,M\nBirch Tee,1,2\n" if label else b"Name,M\nBirch Tee,2\n"
    for _ in range(2):
        result = _send_grid(client, auth_headers, content, review=review)
        if review:
            _commit(client, auth_headers, result["job_id"])
        assert [(i.id, i.quantity) for i in db.query(InventoryItem)] == [(old.id, 3 if label else 2)]
        if label:
            assert old.sku and old.sku == old.generated_sku


@pytest.mark.parametrize("review", [True, False])
@pytest.mark.parametrize("status,quantity", [("sold", 0), ("sold", 1), ("archived", 0), ("paid", 0), ("shipped", 0)])
def test_import_only_restocks_sold_out_cards(client, db, auth_headers, review, status, quantity):
    from app.services.inventory import deduct_stock, get_available_quantity

    content = b"Name,S,M\nBirch Tee,1,2\n"
    _send_grid(client, auth_headers, content)
    item = db.query(InventoryItem).one()
    if status == "sold" and quantity == 0:
        deduct_stock(db, item, 3, "sale", "sale", "birch")
    else:
        item.status, item.quantity = status, quantity
    item.actual_sell_price = 18
    db.commit()
    # Three more came in. The old numbers alone would restock nothing.
    result = _send_grid(client, auth_headers, b"Name,S,M\nBirch Tee,2,4\n", review=review)
    if review:
        _commit(client, auth_headers, result["job_id"])
    db.refresh(item)
    if status == "sold" and quantity == 0:
        assert (item.status, item.actual_sell_price, get_available_quantity(item)) == ("in_stock", None, 3)
        deduct_stock(db, item, 1, "sale", "sale", "birch-again")
        assert item.quantity == 2
    else:
        assert item.status == status and get_available_quantity(item) == 0


def test_corrected_count_applies_once_to_equivalent_sizes(client, db, auth_headers):
    preview = _send_grid(client, auth_headers, b"Name,S,Small,M\nBirch Tee,0,?,0\n", review=True)
    row, = preview["rows"]
    assert row["action"] == "error"
    edit = _patch(client, auth_headers, preview["job_id"], row["id"], _form(row, quantity=2))
    assert edit.json()["action"] == "create"
    _commit(client, auth_headers, preview["job_id"])
    item = db.query(InventoryItem).one()
    assert sum(v["quantity"] for v in item.custom_attributes["variants"]) == item.quantity == 2
    assert _stock(db) == {"Birch Tee": (2, {"S": 2, "M": 0})}


def test_duplicate_upc_card_edit_asks_for_review(client, db, auth_headers, monkeypatch):
    from app.routers import inventory

    preview = _send_grid(client, auth_headers, b"Size,Qty,Size,Qty\nS,1,S,2\n", review=True)
    first, second = preview["rows"]
    original = inventory.row_fingerprint
    calls = 0

    def bounded(*args, **kwargs):
        nonlocal calls
        calls += 1
        assert calls <= 4, "Repeated the same occupied card ID"
        return original(*args, **kwargs)

    monkeypatch.setattr(inventory, "row_fingerprint", bounded)
    for row in (first, second):
        body = _form(row, name="Birch Tee", upc="123456789012")
        edited = _patch(client, auth_headers, preview["job_id"], row["id"], body).json()
    assert edited["action"] == "error" and "UPC" in edited["error_message"]
    assert "C2 to D2" in edited["error_message"]
    assert _commit(client, auth_headers, preview["job_id"])["rows_created"] == 1


def test_concurrent_card_commits_create_once(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, BrokenBarrierError
    from uuid import uuid4

    from app.models.user import User
    from app.routers import inventory
    from tests.conftest import TestSessionLocal

    # Separate transactions so the unique index really sees both inserts.
    with TestSessionLocal() as db:
        seller = User(email=f"{uuid4()}@vendora.test", password_hash="unused")
        db.add(seller)
        db.commit()
        seller_id = seller.id
        jobs = [inventory._build_import_preview("stock.csv", GRID, db, seller).job_id for _ in range(2)]

    read = inventory._ImportMatches.__init__
    ready = Barrier(2)

    def interleave(*args, **kwargs):
        read(*args, **kwargs)
        try:
            ready.wait(timeout=1)
        except BrokenBarrierError:
            pass  # the other transaction waits for the seller's lock

    def commit(job):
        with TestSessionLocal() as session:
            return inventory.commit_import(job, session, session.get(User, seller_id))

    monkeypatch.setattr(inventory._ImportMatches, "__init__", interleave)
    with TestSessionLocal() as db:
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(commit, jobs))
            assert sorted((r.rows_created, r.rows_updated) for r in results) == [(0, 1), (1, 0)]
            assert db.query(InventoryItem).filter_by(user_id=seller_id).one().quantity == 9
        finally:
            db.query(User).filter_by(id=seller_id).delete()
            db.commit()


def test_upc_without_sku_updates_on_reimport(client, db, auth_headers):
    rows = [{"name": "Birch Tee", "upc": "123456789012", "quantity": 2}]
    _commit(client, auth_headers, _preview(client, auth_headers, rows)["job_id"])
    preview = _preview(client, auth_headers, rows)
    row, = preview["rows"]
    assert (row["action"], row["match_key"]) == ("update", "upc")
    edited = _patch(client, auth_headers, preview["job_id"], row["id"], {"data": rows[0]}).json()
    assert edited["action"] == "update"
    _commit(client, auth_headers, preview["job_id"])
    assert db.query(InventoryItem).one().quantity == 2


@pytest.mark.parametrize("review", [True, False])
@pytest.mark.parametrize("upgrade", [True, False])
def test_a_plain_list_can_be_imported_again(client, db, auth_headers, review, upgrade):
    """No SKU, no barcode, no sizes: still the same items the second time."""
    content = b"Name,Qty\nPine Lamp,2\nPine Lamp,3\nElm Mug,4\n"
    for _ in range(3):
        result = _send_grid(client, auth_headers, content, review=review)
        if review:
            _commit(client, auth_headers, result["job_id"])
        assert sorted((i.name, i.quantity) for i in db.query(InventoryItem)) == [
            ("Elm Mug", 4), ("Pine Lamp", 2), ("Pine Lamp", 3)]
        if upgrade:  # what the released version saves
            db.query(InventoryItem).update({"external_id": None})
            db.commit()


def test_a_csv_copy_and_the_excel_file_are_the_same_stock(client, db, auth_headers):
    _commit(client, auth_headers, _send_grid(client, auth_headers, GRID, review=True)["job_id"])
    book = Workbook()
    for row in ("Product Name", "S", "M"), ("Birch Tee", 2, 1):
        book.active.append(row)
    out = io.BytesIO()
    book.save(out)
    for _ in range(2):
        _commit(client, auth_headers, _preview_cards(client, auth_headers, out.getvalue())["job_id"])
        assert _stock(db) == {"Birch Tee": (3, {"S": 2, "M": 1})}


def test_two_previews_of_one_sku_list_do_not_double_it(client, db, auth_headers):
    rows = [{"name": "Birch Tee", "sku": "B-1", "quantity": 2}, {"name": "Elm Tee", "upc": "123456789012", "quantity": 3}]
    jobs = [_preview(client, auth_headers, rows)["job_id"] for _ in range(2)]
    for job in jobs:
        _commit(client, auth_headers, job)
    assert _stock(db) == {"Birch Tee": (2, {}), "Elm Tee": (3, {})}


def test_a_barcode_in_the_price_column_is_asked_about(client, auth_headers):
    row, = _preview(client, auth_headers, [{"name": "Birch Tee", "price": "9" * 40}])["rows"]
    assert row["action"] == "error" and "price" in row["error_message"]


def test_ambiguous_upc_needs_review(client, db, auth_headers, test_user):
    db.add_all([_old_card(test_user, upc="123456789012", size=size) for size in ("S", "M")])
    db.commit()
    preview = _preview(client, auth_headers, [{"name": "Birch Tee", "upc": "123456789012", "quantity": 2}])
    row, = preview["rows"]
    assert row["action"] == "error" and "UPC" in row["error_message"]
    assert _commit(client, auth_headers, preview["job_id"])["rows_skipped"] == 1
    assert [item.quantity for item in db.query(InventoryItem)] == [3, 3]


@pytest.mark.parametrize("bad_price", [True, False], ids=["correct_price", "conflicting_sku"])
def test_exported_id_wins_through_review(client, db, auth_headers, test_user, bad_price):
    target = _old_card(test_user)
    other = _old_card(test_user, name="Elm Tee", sku="ELM")
    db.add_all([target, other])
    db.commit()
    data = {"id": str(target.id), "name": "Birch Top", "price": "ask" if bad_price else 25}
    if not bad_price:
        data["sku"] = "ELM"
    preview = _preview(client, auth_headers, [data])
    row, = preview["rows"]
    if bad_price:
        assert row["action"] == "error"
    else:
        assert row["inventory_item_id"] == str(target.id)
    edit = _form(row, expected_sell_price=25, sku=data.get("sku"))
    edited = _patch(client, auth_headers, preview["job_id"], row["id"], edit).json()
    assert (edited["match_key"], edited["inventory_item_id"]) == ("id", str(target.id))
    assert _commit(client, auth_headers, preview["job_id"])["rows_updated"] == 1
    assert (target.name, target.expected_sell_price, other.name) == ("Birch Top", 25, "Elm Tee")


def test_review_backfills_only_the_sellers_matching_legacy_card(client, db, auth_headers, test_user, second_user):
    old = _old_card(test_user, name=" BIRCH   tee ")
    others = [
        _old_card(second_user), _old_card(test_user, source="manual"),
        _old_card(test_user, custom_attributes={"variants": [{"size": "XL", "quantity": 3}]}),
        _old_card(test_user, external_id="unrelated-id"),
    ]
    db.add_all([old, *others])
    db.commit()
    preview = _send_grid(client, auth_headers, GRID, review=True)
    row = preview["rows"][0]
    assert row["action"] == "update" and row["inventory_item_id"] == str(old.id)
    assert old.external_id is None
    edited = _patch(client, auth_headers, preview["job_id"], row["id"], _form(row, name="Birch Top")).json()
    assert edited["action"] == "update"
    assert _commit(client, auth_headers, preview["job_id"])["rows_updated"] == 1
    assert (old.name, old.quantity, old.external_id) == ("Birch Top", 9, row["mapped_data"]["_external_id"])
    assert all(item.quantity == 3 for item in others)
    assert _send_grid(client, auth_headers, GRID)["updated"] == 1


def test_direct_recognizes_the_old_matrix_name_before_color_was_added(client, db, auth_headers, test_user):
    original_id = hashlib.sha256(b"||Birch Tee||").hexdigest()[:32]
    old = _old_card(test_user, external_id=original_id)
    db.add(old)
    db.commit()
    matrix = b"Birch Tee,Navy,\n,Size,Qty\n,S,5\n,M,4\n"
    assert _send_grid(client, auth_headers, matrix, dry_run=True)["updated"] == 1
    assert old.external_id == original_id
    for _ in range(2):
        assert _send_grid(client, auth_headers, matrix)["updated"] == 1
        assert _stock(db) == {"Birch Tee Navy": (9, {"S": 5, "M": 4})}
        assert old.external_id and old.external_id != original_id


def test_legacy_card_with_no_color_cannot_choose_between_two_colors(client, db, auth_headers, test_user):
    old = _old_card(test_user)
    db.add(old)
    db.commit()
    cards = b"Birch Tee,Navy,,,Birch Tee,Red,\n,Size,Qty,,,Size,Qty\n,S,5,,,S,2\n,M,4,,,M,2\n"
    preview = _send_grid(client, auth_headers, cards, review=True)
    assert preview["rows_errored"] == 2
    assert _send_grid(client, auth_headers, cards)["skipped"] == 2
    assert db.query(InventoryItem).one().quantity == 3


def test_legacy_default_sheet_had_no_saved_tab(client, db, auth_headers, test_user):
    old = _old_card(test_user)
    db.add(old)
    db.commit()
    book = Workbook()
    book.active.append(["Name", "S", "M"])
    book.active.append(["Birch Tee", 5, 4])
    out = io.BytesIO()
    book.save(out)
    preview = _preview_cards(client, auth_headers, out.getvalue())
    assert preview["rows"][0]["inventory_item_id"] == str(old.id)
    assert _commit(client, auth_headers, preview["job_id"])["rows_updated"] == 1
    assert db.query(InventoryItem).one().quantity == 9


def test_ambiguous_legacy_cards_need_review_in_both_flows(client, db, auth_headers, test_user):
    db.add_all([_old_card(test_user), _old_card(test_user)])
    db.commit()
    preview = _send_grid(client, auth_headers, GRID, review=True)
    row = preview["rows"][0]
    assert row["action"] == "error" and "multiple" in row["error_message"].lower()
    edited = _patch(client, auth_headers, preview["job_id"], row["id"], _form(row, quantity=4)).json()
    assert edited["action"] == "error"
    assert _commit(client, auth_headers, preview["job_id"])["rows_skipped"] == 1
    result = _send_grid(client, auth_headers, GRID)
    assert result["skipped"] == 1 and "multiple" in result["errors"][0]["message"].lower()
    assert [i.quantity for i in db.query(InventoryItem)] == [3, 3]


def test_one_legacy_card_cannot_be_claimed_twice(client, db, auth_headers, test_user):
    db.add(_old_card(test_user))
    db.commit()
    content = GRID + b"Birch Tee,1,1\n"
    preview = _send_grid(client, auth_headers, content, review=True)
    assert (preview["rows_to_update"], preview["rows_to_create"]) == (1, 1)
    _commit(client, auth_headers, preview["job_id"])
    assert _send_grid(client, auth_headers, content)["updated"] == 2
    assert sorted(i.quantity for i in db.query(InventoryItem)) == [2, 9]


def test_direct_reuses_a_sku_only_after_an_export_row_frees_it(client, db, auth_headers, test_user):
    old = InventoryItem(user_id=test_user.id, name="Birch Tee", sku="GROVE-A", quantity=2)
    db.add(old)
    db.commit()
    content = f"ID,Name,SKU,Qty\n{old.id},Birch Tee,GROVE-B,3\n,Elm Top,GROVE-A,6\n".encode()
    _send_grid(client, auth_headers, content)
    assert {(i.name, i.sku, i.quantity) for i in db.query(InventoryItem)} == {
        ("Birch Tee", "GROVE-B", 3), ("Elm Top", "GROVE-A", 6),
    }


@pytest.mark.parametrize("review", [False, True])
def test_card_lookup_queries_do_not_grow_per_row(client, db, auth_headers, review):
    from sqlalchemy import event

    def queries(count, small):
        content = b"Name,S,M\n" + b"".join(f"Elm Tee {i},{small},2\n".encode() for i in range(count))
        reads = []

        def record(conn, cursor, statement, *args):
            if statement.startswith("SELECT"):
                reads.append(statement)

        connection = db.connection()
        event.listen(connection, "before_cursor_execute", record)
        try:
            result = _send_grid(client, auth_headers, content, review=review)
            if review:
                result = _commit(client, auth_headers, result["job_id"])
            assert result["rows_updated" if review else "updated"] == count
        finally:
            event.remove(connection, "before_cursor_execute", record)
        return len(reads)

    _send_grid(client, auth_headers, b"Name,S,M\n" + b"".join(f"Elm Tee {i},1,2\n".encode() for i in range(8)))
    assert queries(1, 1) == queries(8, 1)
    assert queries(1, 2) == queries(8, 3)


def test_bulk_stock_changes_queue_each_affected_listing_once(client, db, auth_headers, test_user):
    from app.models.google_sheets import GoogleSheetLink
    from app.models.inventory import InventoryExternalLink
    from app.models.provider_outbox import ProviderOutbox
    from app.models.stockx import StockxListing

    _send_grid(client, auth_headers, GRID + b"Fir Cap,3,1\n")
    tee = db.query(InventoryItem).filter_by(name="Birch Tee").one()
    db.add(GoogleSheetLink(user_id=test_user.id, spreadsheet_id="made-up", sheet_tab="Grove"))
    db.add(InventoryExternalLink(
        user_id=test_user.id, inventory_item_id=tee.id, provider="ebay", external_id="birch",
        offer_id="offer", listing_status="active",
    ))
    for size in ("S", "M"):
        db.add(StockxListing(
            user_id=test_user.id, inventory_item_id=tee.id, product_id="birch", variant_id=size,
            size=size, listing_id=f"birch-{size}", amount=14, status="active",
        ))
    db.commit()
    for count in (3, 2):
        content = f"Name,S,M\nBirch Tee,0,{count}\nFir Cap,1,{count}\n".encode()
        preview = _send_grid(client, auth_headers, content, review=True)
        assert _commit(client, auth_headers, preview["job_id"])["rows_updated"] == 2
        assert sorted(job.action for job in db.query(ProviderOutbox)) == [
            "delete_listing", "push_row", "push_row", "sync_quantity",
        ]


def test_direct_skips_a_broken_count_without_erasing_stock(client, db, auth_headers):
    _send_grid(client, auth_headers, GRID)
    for dry_run in (True, False):
        result = _send_grid(client, auth_headers, b"Product Name,S,M\nBirch Tee,#REF!,0\n", dry_run=dry_run)
        assert (result["updated"], result["rows_importable"], result["skipped"]) == (0, 0, 1)
        assert "#REF!" in result["errors"][0]["message"]
        assert _stock(db) == {"Birch Tee": (9, {"S": 5, "M": 4})}


@pytest.mark.parametrize("total, expected", [(0, {"S": 0, "M": 0}), (6, {})])
def test_edited_total_replaces_stale_sizes_and_queues_stock(client, db, auth_headers, monkeypatch, total, expected):
    from app.services.stockx import remaining_for_size

    _send_grid(client, auth_headers, GRID)
    preview = _send_grid(client, auth_headers, GRID, review=True)
    row = preview["rows"][0]
    _patch(client, auth_headers, preview["job_id"], row["id"], _form(row, quantity=total))
    queued = []
    monkeypatch.setattr("app.services.inventory.enqueue_stock_change", lambda db, item, **kw: queued.append(item.quantity))
    assert _commit(client, auth_headers, preview["job_id"])["rows_updated"] == 1
    assert _stock(db) == {"Birch Tee": (total, expected)}
    if total == 0:
        assert remaining_for_size(db.query(InventoryItem).one(), "S") == 0
    assert queued == [total]


@pytest.mark.parametrize("header", ["Name", "Style", "Model", "Product", "Item", "Item Name", "Product Name"])
def test_repeated_grid_headers_count_each_section_once(header):
    from app.services.spreadsheet_import import rows_from_bytes

    rows = rows_from_bytes(f"Name,S,M\nBirch Cap,1,2\n{header},S,M\nElm Hat,3,4\n".encode(), "csv")
    assert [(r["Product Name"], r["Qty"]) for r in rows] == [("Birch Cap", "3"), ("Elm Hat", "7")]


def test_repeated_header_does_not_end_the_grid_beside_it():
    from app.services.spreadsheet_import import rows_from_bytes

    rows = rows_from_bytes(
        b"Name,S,M,,Name,S,M\nElm Tee,1,2,,Elm Cap,1,1\nFir Tee,2,2,,Style,S,M\nAsh Tee,3,2,,Ash Cap,2,4\n", "csv",
    )
    assert sorted((r["Product Name"], r["Qty"]) for r in rows) == [
        ("Ash Cap", "6"), ("Ash Tee", "5"), ("Elm Cap", "2"), ("Elm Tee", "3"), ("Fir Tee", "4"),
    ]


def test_repeated_grid_can_start_one_column_earlier():
    from app.services.spreadsheet_import import rows_from_bytes

    rows = rows_from_bytes(b",Name,S,M\n,Elm Tee,1,2\nStyle,S,M,\nAsh Tee,3,4,\n", "csv")
    assert [(r["Product Name"], r["Qty"]) for r in rows] == [("Elm Tee", "3"), ("Ash Tee", "7")]


def test_a_flagged_row_far_down_still_shows_its_picture():
    from app.routers.inventory import PREVIEW_PHOTO_ROWS, ImportRowResult, _slim_preview_rows

    photo = {"photo_front_url": "data:image/png;base64,AA"}
    rows = [ImportRowResult(row_number=n, action="create", mapped_data=photo) for n in range(PREVIEW_PHOTO_ROWS + 1)]
    rows.append(ImportRowResult(row_number=999, action="error", mapped_data=photo))
    assert [bool(r.mapped_data) for r in _slim_preview_rows(rows)[-2:]] == [False, True]


def test_fixing_one_cell_does_not_lose_the_rest_of_the_row(client, auth_headers):
    data = _preview(client, auth_headers, [
        {"name": "Pine Tee", "quantity": "12", "price": "ask"}, {"name": "Pine Cap", "quantity": "2-3", "price": "5"},
    ])
    price, count = data["rows"]
    price["mapped_data"].pop("_external_id")
    assert price["mapped_data"] == {"name": "Pine Tee", "quantity": 12, "expected_sell_price": "ask"}
    assert count["action"] == "error" and "2-3" in count["error_message"]  # not silently 2


@pytest.mark.parametrize("review", [True, False])
def test_first_import_after_an_upgrade_updates_what_an_older_version_saved(client, db, auth_headers, test_user, review):
    """The older version saved no tab and no id, missed sizes, wrote 28 as "28.0" and used names as colours."""
    def old(name, sizes, **more):
        variants = [{"size": s, "quantity": q} for s, q in sizes.items()]
        return InventoryItem(user_id=test_user.id, name=name, source="spreadsheet", quantity=sum(sizes.values()),
                             custom_attributes={"variants": variants}, **more)

    db.add_all([
        old("Fern Pants", {"28.0": 1, "30.0": 2}), old("Moss Tee", {"S": 1}),
        old("Twin Cap", {"S": 0, "M": 4}), old("Twin Cap", {"S": 3, "M": 0}),
        old("Candy Pink Top", {"S": 2, "M": 0}, color="Candy Pink Top"),
        old("Trail Shoe", {"S": 1, "M": 1}),
    ])
    db.commit()
    book, sheet = Workbook(), None
    cards = {
        "FERN": [("Fern Pants", {28: 1, 30: 5})], "MOSS": [("Moss Tee", {"S": 1, "M": 6})],
        "TWIN": [("Twin Cap", {"S": 3, "M": 0}), ("Twin Cap", {"S": 0, "M": 4})],
        "MISC": [("Candy Pink Top", {"S": 2, "M": 0}), ("Trail Shoe", {"9": 1, "10": 1})],
    }
    for tab, items in cards.items():
        sheet = book.active if sheet is None else book.create_sheet()
        sheet.title = tab
        for name, sizes in items:
            for row in ([name], ["Size", "QTY"], *sizes.items(), []):
                sheet.append(list(row))
    out = io.BytesIO()
    book.save(out)
    for _ in range(2):
        if review:
            preview = client.post(PREVIEW, files={"file": ("s.xlsx", out.getvalue())}, headers=auth_headers).json()
            assert (preview["rows_to_create"], preview["rows_to_update"], preview["rows_errored"]) == (0, 6, 0)
            assert _commit(client, auth_headers, preview["job_id"])["rows_updated"] == 6
        else:
            done = client.post("/api/v1/inventory/import/file", files={"file": ("s.xlsx", out.getvalue())},
                               headers=auth_headers).json()
            assert (done["created"], done["updated"], done["errors"]) == (0, 6, [])
        db.expire_all()
        assert sorted((i.name, i.quantity) for i in db.query(InventoryItem)) == [
            ("Candy Pink Top", 2), ("Fern Pants", 6), ("Moss Tee", 7), ("Trail Shoe", 2), ("Twin Cap", 3), ("Twin Cap", 4)]
