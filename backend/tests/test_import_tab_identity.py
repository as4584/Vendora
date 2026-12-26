"""A workbook tab owns its stock even when another tab sells the same card."""
import hashlib
import io

import pytest
from openpyxl import Workbook

from app.models.inventory import InventoryItem
from tests.test_import_review import _commit, _form, _patch, _preview_cards


def _book(*, reordered=False, **tabs):
    book = Workbook()
    book.remove(book.active)
    for tab, quantity in tabs.items():
        sheet = book.create_sheet(tab)
        sizes = [[None, "S", 1], [None, "M", quantity - 1]]
        if reordered:
            sheet.append([])  # move the card down as well as reversing its sizes
            sizes.reverse()
        sheet.append(["Kestrel Tee"])
        sheet.append([None, "Size", "QTY"])
        for row in sizes:
            sheet.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@pytest.fixture(params=["direct", "review"])
def send(request, client, auth_headers):
    def upload(content, **expected_ids):
        created = sum(value is None for value in expected_ids.values())
        updated = len(expected_ids) - created
        if request.param == "direct":
            response = client.post(
                "/api/v1/inventory/import/file", headers=auth_headers,
                files={"file": ("cards.xlsx", content, "application/octet-stream")},
            )
            assert response.status_code == 200, response.text
            result = response.json()
            assert (result["created"], result["updated"]) == (created, updated)
        else:
            preview = _preview_cards(client, auth_headers, content)
            assert {r["mapped_data"]["_tab"]: r["inventory_item_id"] for r in preview["rows"]} == expected_ids
            result = _commit(client, auth_headers, preview["job_id"])
            assert (result["rows_created"], result["rows_updated"]) == (created, updated)

    return upload


def _stock(db):
    db.expire_all()
    items = db.query(InventoryItem).filter(InventoryItem.deleted_at.is_(None)).all()
    assert len(items) == 2
    return {i.custom_attributes["sheet_tab"]: (str(i.id), i.quantity) for i in items}


def test_card_follows_tab_through_reordering_and_partial_import(send, db):
    both = _book(North=3, South=5)
    send(both, North=None, South=None)
    stock = _stock(db)
    north, south = stock["North"][0], stock["South"][0]
    assert stock == {"North": (north, 3), "South": (south, 5)}
    send(both, North=north, South=south)
    assert _stock(db) == stock
    send(_book(South=7, North=4, reordered=True), South=south, North=north)
    assert _stock(db) == {"North": (north, 4), "South": (south, 7)}
    send(_book(South=9), South=south)
    assert _stock(db) == {"North": (north, 4), "South": (south, 9)}


def test_card_ids_follow_products_when_rows_and_tabs_move():
    from app.services.spreadsheet_import import parse_inventory_rows

    def ids(tabs, names):
        rows = [{"Product Name": name, "__tab": tab, "__variants": [{"size": "M", "quantity": 1}]}
                for tab in tabs for name in names]
        card_ids = {}
        for row in parse_inventory_rows(rows):
            card_ids.setdefault((row.raw["__tab"], row.payload["name"]), []).append(row.external_id)
        return card_ids

    both = ids(["North", "South"], ["Kestrel Tee", "Finch Cap", "Kestrel Tee"])
    assert len({key for group in both.values() for key in group}) == 6
    assert both == ids(["South", "North"], ["Kestrel Tee", "Kestrel Tee", "Finch Cap"])
    assert ids(["South"], ["Finch Cap", "Kestrel Tee", "Kestrel Tee"]) == {
        key: value for key, value in both.items() if key[0] == "South"
    }


def test_review_rename_then_delete_and_reimport(send, client, auth_headers, db):
    preview = _preview_cards(client, auth_headers, _book(North=3, South=5))
    row = next(r for r in preview["rows"] if r["mapped_data"]["_tab"] == "South")
    edit = _patch(client, auth_headers, preview["job_id"], row["id"], _form(row, name="Kestrel Shirt"))
    assert edit.status_code == 200, edit.text
    assert _commit(client, auth_headers, preview["job_id"])["rows_created"] == 2
    stock = _stock(db)
    south = stock["South"][0]
    assert str(db.query(InventoryItem).filter_by(name="Kestrel Shirt").one().id) == south
    send(_book(South=8), South=south)
    assert _stock(db) == {**stock, "South": (south, 8)}
    assert client.delete(f"/api/v1/inventory/{south}", headers=auth_headers).status_code < 300
    send(_book(South=6), South=None)
    restored = _stock(db)
    assert restored["North"] == stock["North"]
    assert restored["South"][0] != south and restored["South"][1] == 6


@pytest.mark.parametrize("north", ["unchanged", "deleted", "renamed"])
def test_partial_import_matches_legacy_global_occurrence_by_stored_tab(send, db, test_user, north, client, auth_headers):
    for tab, suffix, quantity in [("North", "", 3), ("South", "|#2", 5)]:
        # Old workbooks numbered duplicate names across the entire file.
        legacy_id = hashlib.sha256(f"||Kestrel Tee||{suffix}".encode()).hexdigest()[:32]
        db.add(InventoryItem(
            user_id=test_user.id, source="spreadsheet", name="Kestrel Tee", quantity=quantity,
            external_id=legacy_id, custom_attributes={
                "sheet_tab": tab,
                "variants": [{"size": "S", "quantity": 1}, {"size": "M", "quantity": quantity - 1}],
            },
        ))
    db.commit()
    stock = _stock(db)
    south = stock["South"][0]
    if north == "deleted":
        assert client.delete(f"/api/v1/inventory/{stock['North'][0]}", headers=auth_headers).status_code < 300
    if north == "renamed":
        preview = _preview_cards(client, auth_headers, _book(North=3))
        row = preview["rows"][0]
        _patch(client, auth_headers, preview["job_id"], row["id"], _form(row, name="Kestrel Shirt"))
        assert _commit(client, auth_headers, preview["job_id"])["rows_updated"] == 1
    send(_book(South=9), South=south)
    if north == "deleted":
        live = db.query(InventoryItem).filter(InventoryItem.deleted_at.is_(None)).one()
        assert (str(live.id), live.quantity) == (south, 9)
    else:
        assert _stock(db) == {**stock, "South": (south, 9)}
