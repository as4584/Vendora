"""Card-grid warehouse sheets (one product card per 4 columns) hide the price in different spots."""
import csv
import io

from app.services.spreadsheet_import import parse_inventory_rows, rows_from_bytes


def _csv(rows):
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode()


def _by_name(rows):
    parsed = parse_inventory_rows(rows_from_bytes(_csv(rows), "csv"))
    return {p.payload["name"]: p.payload for p in parsed}


def test_price_under_name():
    items = _by_name([
        ["Shattered Fist Tee Black", "Total", "15", "", "Dog Tag Tee Black", "Total", "14"],
        ["$80", "", "", "", "$80", "", ""],
        ["", "Size", "QTY", "", "", "Size", "QTY"],
        ["", "M", "5", "", "", "M", "4"],
        ["", "L", "10", "", "", "L", "10"],
    ])
    assert items["Shattered Fist Tee Black"]["expected_sell_price"] == "80.00"
    assert items["Dog Tag Tee Black"]["expected_sell_price"] == "80.00"
    assert "$80" not in items


def test_price_in_name_and_in_total_slot():
    items = _by_name([
        ["Accolade Hoodie Black $120", "Total", "8", "", "SAND BELUGA HOODIE", "$60", ""],
        ["", "Size", "QTY", "", "", "Size", "QTY"],
        ["", "S", "3", "", "", "L", "10"],
        ["", "M", "5", "", "", "", ""],
    ])
    assert items["Accolade Hoodie Black"]["expected_sell_price"] == "120.00"
    assert items["SAND BELUGA HOODIE"]["expected_sell_price"] == "60.00"
    assert items["Accolade Hoodie Black"]["quantity"] == 8


def test_excel_currency_number_under_name_is_price_not_name():
    # Excel keeps "$80" as the number 80; a shoe size like 7.5 is not a price.
    rows = [
        ["Shattered Fist Tee Black", "Total", 15, None, "SUPREME AF1 BLACK", "Total", 4],
        [80.0, None, None, None, 7.5, None, None],
        [None, "Size", "QTY", None, None, "Size", "QTY"],
        [None, "M", 5.0, None, None, "9", 4.0],
        [None, "L", 10.0, None, None, None, None],
    ]
    from app.services.spreadsheet_import import _table_rows_to_dicts

    items = {p.payload["name"]: p.payload for p in parse_inventory_rows(_table_rows_to_dicts(rows))}
    assert items["Shattered Fist Tee Black"]["expected_sell_price"] == "80.00"
    assert not items["SUPREME AF1 BLACK"].get("expected_sell_price")
    assert "80.0" not in items


def test_every_tab_is_imported_with_its_photos(tmp_path):
    from openpyxl import Workbook

    from app.services.spreadsheet_import import xlsx_rows_from_path

    wb = Workbook()
    for idx, title in enumerate(["VALE", "AMIRI"]):
        ws = wb.active if idx == 0 else wb.create_sheet()
        ws.title = title
        ws.append([f"{title} Tee", "Total", 3])
        ws.append([None, "Size", "QTY"])
        ws.append([None, "M", 3])
    path = tmp_path / "multi.xlsx"
    wb.save(path)
    names = {p.payload["name"] for p in parse_inventory_rows(xlsx_rows_from_path(str(path)))}
    assert names == {"VALE Tee", "AMIRI Tee"}
