"""Focused branch coverage for spreadsheet import's defensive helpers."""
from __future__ import annotations

from datetime import datetime
import base64
import io
import builtins
import sys
import zipfile

import pytest
from fastapi import HTTPException
from PIL import Image
from openpyxl import Workbook
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
import openpyxl
import openpyxl.drawing.image

from app.services import spreadsheet_import as subject


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("$1,234.5", "1234.50"),
        ("-", None),
        ("not a price", None),
        ("-2", None),
    ],
)
def test_decimal_string_defensive_inputs(value, expected):
    assert subject.decimal_string(value) == expected


def test_decimal_string_rejects_malformed_numeric_text():
    assert subject.decimal_string("1.2.3") is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 1), ("many", 1), ("qty: 7", 7), ("0", 0)],
)
def test_int_value_defensive_inputs(value, expected):
    assert subject.int_value(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, "in_stock"), ("in_stock", "in_stock"), ("FOR-SALE", "listed"), ("unknown", "in_stock")],
)
def test_status_value_normalizes_aliases(value, expected):
    assert subject.status_value(value) == expected


def test_url_extractors_accept_supported_forms_only():
    data_url = "data:image/png;base64,abc"
    assert subject.extract_url(data_url) == data_url
    assert subject.extract_url('=IMAGE("https://example.test/a.png"),') == "https://example.test/a.png"
    assert subject.extract_url("not a link") is None
    assert subject.looks_like_url("https://example.test/a")
    assert not subject.looks_like_url("file:///tmp/a")


def test_google_sheet_export_variants():
    plain = "https://example.test/sheet.csv"
    published = "https://docs.google.com/spreadsheets/d/e/PUB-ID/pubhtml#gid=42"
    editable = "https://docs.google.com/spreadsheets/u/1/d/SHEET-ID/edit?gid=9"
    malformed = "https://docs.google.com/not-a-sheet"

    assert subject.google_sheet_csv_url(plain) == plain
    assert "d/e/PUB-ID/pub?" in subject.google_sheet_csv_url(published)
    assert "gid=42" in subject.google_sheet_csv_url(published)
    assert "format=csv" in subject.google_sheet_csv_url(editable)
    assert subject.google_sheet_csv_url(malformed) == malformed
    assert subject.google_sheet_xlsx_url(plain) == plain
    assert subject.google_sheet_xlsx_url(published) == published
    assert subject.google_sheet_xlsx_url(malformed) == malformed
    assert subject.google_sheet_export_urls(plain) == [plain]
    assert len(subject.google_sheet_export_urls(editable)) == 2
    assert len(subject.google_sheet_export_urls(published)) == 1
    assert subject.google_sheet_export_urls(malformed) == [malformed]


def test_google_sheet_candidate_urls_deduplicate_and_limit():
    url = "https://docs.google.com/spreadsheets/d/SHEET-ID/edit"
    html = 'gid=12 gid=12 "sheetId":34 gid=56'
    candidates = subject.google_sheet_candidate_csv_urls(url, html, limit=2)
    assert len(candidates) == 2
    assert "gid=12" in candidates[0]
    assert "gid=56" in candidates[1]
    assert subject.google_sheet_candidate_csv_urls("https://example.test/a", html) == []
    assert subject.google_sheet_candidate_csv_urls(url, "no sheet ids here") == []


def test_format_detection_and_html_rejection():
    assert subject.detect_format("items.xlsx", None, b"data") == "xlsx"
    assert subject.detect_format(None, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", b"data") == "xlsx"
    assert subject.detect_format("items.csv", "text/csv", b"PKzip") == "xlsx"
    assert subject.detect_format("items.csv", "text/csv", b"a,b") == "csv"
    for content, content_type in ((b"<html>no</html>", None), (b" <!doctype html>", None), (b"x", "text/html")):
        with pytest.raises(HTTPException) as exc:
            subject._reject_html_download(content, content_type)
        assert exc.value.status_code == 400


def test_header_and_matrix_primitives():
    assert subject._header_score(["nothing"]) == 0
    assert subject._header_score(["Product Name", "SKU", "Cost"]) == 10
    assert subject._header_score(["SKU", "Cost"]) == 6
    assert subject._unique_headers(["Name", "Name", None]) == ["Name", "Name 2", "Column 3"]
    assert subject._non_empty([" a  b "], 0) == "a b"
    assert subject._non_empty([], -1) == ""
    assert subject._non_empty([], 2) == ""
    assert subject._is_matrix_size_label("O/S")
    assert subject._is_matrix_size_label("10.5")
    assert not subject._is_matrix_size_label("purple")
    assert not subject._is_matrix_size_label("")
    assert subject._size_quantity_pairs(["Size", "x", "Qty"]) == [(0, 2)]
    assert subject._size_quantity_pairs(["Size", "x", "x", "x", "Qty"]) == []
    assert subject._matrix_quantity(None) == 0
    assert subject._matrix_quantity("many") == 0
    assert subject._matrix_quantity("qty 4") == 4


def _products(rows):
    return [(r.get("Product Name"), r["Qty"], [v["size"] for v in r["__variants"]])
            for r in subject._warehouse_matrix_rows_to_dicts(rows, [])]


def test_matrix_name_and_variant_collection_edges():
    assert _products([["Blue Hoodie", "", ""], ["", "Size", "Qty"], ["", "S", "2"], ["", "M", "many"],
                      ["", "Size", "Qty"]]) == [("Blue Hoodie", "2", ["S", "M"])]
    assert _products([["Size", "Qty"], ["S", "1"], ["M", "1"]]) == [
        (None, "2", ["S", "M"])]  # nobody named it: reported, not dropped
    assert _products([["Size", "Qty"], ["", ""]]) == []
    assert _products([["Size", "Qty"], ["Purple", "1"]]) == [(None, "1", ["Purple"])]


SIZES = ["S", "M", "L"]


def _block(name, counts, heading=True, extra=""):
    rows = [[name, extra, "Total", sum(counts)]]
    if heading:
        rows.append(["", "", "Size", "QTY"])
    return rows + [["", "", size, count] for size, count in zip(SIZES, counts)] + [[""] * 4]


def test_a_block_without_a_heading_still_counts():
    assert _products(_block("Hoodie Black", [1, 2, 3]) + _block("Hoodie Navy", [4, 0, 1], heading=False)) == [
        ("Hoodie Black", "6", SIZES), ("Hoodie Navy", "5", SIZES)]


def test_a_heading_or_empty_row_halfway_down_does_not_cut_the_count():
    for slip in (["", "", "Size ", "QTY"], ["", "", "", ""]):
        rows = _block("Hoodie Grey", [3, 3, 1])
        rows.insert(4, slip)
        assert _products(rows) == [("Hoodie Grey", "7", SIZES)]


def test_the_color_in_the_next_cell_belongs_to_the_name():
    assert _products(_block("Pine Hoodie ", [1, 0, 0], extra="Navy "))[0][0] == "Pine Hoodie Navy"


def test_neighbours_whose_heading_was_never_typed():
    rows = [["SS 1", "", "", "", "SS2"], ["", "", "Size", "QTY", "", "", "Total", 9]]
    rows += [["", "", size, 1, "", "", size, 3] for size in SIZES]
    assert _products(rows) == [("SS 1", "3", SIZES), ("SS2", "9", SIZES)]


def test_kids_sizes_and_one_size_left_blank():
    assert _products([["Style 2", "", ""], ["", "SIzes", "QTY"], ["", "12M\n(80/55cm)", 9], ["", "2T\n(90/60cm)", 10]]) == [
        ("Style 2", "19", ["12M (80/55cm)", "2T (90/60cm)"])]
    assert _products([["Bandana", "", ""], ["", "Size/OS", "QTY"], ["", "", 1]]) == [("Bandana", "1", ["O/S"])]


def test_a_price_above_the_sizes_is_not_a_size():
    assert _products([["Sand Hoodie", 60.0, ""], ["", "Total", 3], ["", "Size", "QTY"], ["", "S", 1], ["", "M", 2]]) == [
        ("Sand Hoodie", "3", ["S", "M"])]


HEAD = ["", "Size", "QTY"]


def _issues(rows):
    return [(r.get("Product Name"), r["Qty"], r.get("__issue")) for r in subject._table_rows_to_dicts(rows)]


@pytest.mark.parametrize(("typed", "count", "certain"), [
    (None, 0, True), ("", 0, True), ("-", 0, True), ("sold out", 0, True), (3, 3, True), (3.0, 3, True), ("3.0", 3, True),
    ("2 left", 2, True), ("x2", 2, True), ("2x", 2, True), ("5+", 5, True), ("1+1", 2, True), ("2 + 1 + 1", 4, True),
    ("1,200", 1200, True), ("qty: 7", 7, True), ("3 pairs", 3, True),
    (-3, 0, False), ("-3", 0, False), (2.5, 2, False), ("2,5", 2, False), ("2-3", 2, False), ("3 sold", 3, False),
    ("ask Mo", 0, False), ("#REF!", 0, False), (datetime(2026, 1, 2), 0, False), (True, 0, False),
    (4006381333931, 0, False), (float("nan"), 0, False), (subject.UNCALCULATED, 0, False),
])
def test_a_count_is_read_like_a_person_would_or_questioned(typed, count, certain):
    assert subject.read_count(typed) == (count, certain)


def test_an_unclear_count_is_reported_with_its_cell():
    assert _issues([["Pine Tee"], HEAD, ["", "S", 1], ["", "M", "3 sold"], ["", "L", -2]]) == [
        ("Pine Tee", "4", 'C4 (size M) says "3 sold". Type just a number there. C5 (size L) says "-2". Type just a number there. Look at cells B3 to C5.')]


def test_sizes_with_centimetres_but_no_brackets():
    assert _products([["Style 2", "", ""], HEAD, ["", "12M\n80cm", 0], ["", "2T\n90cm", 10]]) == [
        ("Style 2", "10", ["12M 80cm", "2T 90cm"])]


def test_any_label_in_the_size_column_is_a_size():
    sizes = ["Tall", "34B", "7 1/8", "32x30", "EU 42", "Medium"]
    assert _products([["Pine Tee", "", ""], HEAD, *(["", s, 1] for s in sizes)]) == [("Pine Tee", "6", sizes)]


def test_excel_numbers_keep_their_size_name():
    assert _products([["Pine Jeans", "", ""], HEAD, ["", 28.0, 1.0], ["", 9.5, 2.0]]) == [("Pine Jeans", "3", ["28", "9.5"])]


def test_a_nameless_card_is_reported_and_never_takes_its_neighbours_name():
    rows = [["", "", "Total", 3, "Pine Tee", "", "Total", 1], ["", "", "Size", "QTY", "", "", "Size", "QTY"],
            ["", "", "S", 1, "", "", "S", 1], ["", "", "M", 2, "", "", "M", 0], ["", "", "", "", "", "", "", ""],
            ["", "", "Size", "QTY", "", "", "", ""], ["", "", "S", "", "", "", "", ""]]  # an empty card is not a problem
    assert _issues(rows) == [
        (None, "3", "This item has no name. You have 3 in stock (S 1, M 2). Look at cells C3 to D4."), ("Pine Tee", "1", None)]


def test_the_name_is_not_a_color_a_note_or_a_broken_picture():
    sizes = [HEAD, ["", "S", 1]]
    assert _products([["Pine Tee $80"], ["Navy"], *sizes])[0][0] == "Pine Tee Navy"
    assert _products([["Pine Tee", "Total", 1], ["restock friday"], *sizes])[0][0] == "Pine Tee"
    assert _products([["Pine Tee"], ["#VALUE!"], *sizes])[0][0] == "Pine Tee"
    assert _products([["", "Singles", "Bulk"], *sizes])[0][0] is None


def test_a_card_never_shows_its_neighbours_photo():
    rows = [["Pine Tee", "", "", "", "Pine Cap"], ["Pine Tee", "", "Total", 1], ["", "", "Size", "QTY", "", "", "Size", "QTY"],
            ["", "", "S", 1, "", "", "S", 1]]
    cap = subject.EmbeddedImage(1, 5, "cap")
    assert [r.get("Image URL") for r in subject._warehouse_matrix_rows_to_dicts(rows, [cap])] == [None, "cap"]
    tee = subject.EmbeddedImage(1, 1, "tee")  # on the first of the rows that repeat the name
    assert [r.get("Image URL") for r in subject._warehouse_matrix_rows_to_dicts(rows, [cap, tee])] == ["tee", "cap"]


def test_stock_with_no_size_is_kept_and_reported():
    assert _issues([["Pine Tee"], HEAD, ["", "S", 1], ["", "M", 2], ["", "", 7]]) == [
        ("Pine Tee", "10", "C5 says 7, but there's no size next to it. Look at cells B3 to C5.")]
    assert _issues([["Pine Tee"], HEAD, ["", "S", 1], ["", "M", 2], ["", "", 3]]) == [("Pine Tee", "3", None)]  # their sum


def test_a_total_without_any_size_counts_is_reported():
    [(name, _, issue)] = _issues([["Pine Tee", "Total", 12], HEAD, ["", "S", ""], ["", "M", ""]])
    assert name == "Pine Tee" and "The total says 12" in issue


def test_shoe_sizes_whose_heading_was_never_typed():
    rows = [["Pine Tee", "", "", "Pine Runner", "", ""], [*HEAD, "", "", ""],
            ["", "S", 1, "", 8, 1], ["", "M", 1, "", 9, 2], ["", "L", 1, "", 10, 3]]
    assert _products(rows)[1] == ("Pine Runner", "6", ["8", "9", "10"])


def test_a_tab_without_any_heading():
    assert _products([["Pine Tee", "", ""], *(["", s, 1] for s in SIZES)]) == []
    assert [(r["Product Name"], r["Qty"]) for r in subject._table_rows_to_dicts(
        [["Pine Tee", "", ""], *(["", s, 1] for s in SIZES)])] == [("Pine Tee", "3")]


def test_an_unknown_size_between_the_sizes_of_a_grid():
    [row] = subject._table_rows_to_dicts([["Item", "S", "Tall", "Total"], ["Pine Tee", 1, 2, 3]])
    assert row["Qty"] == "3" and [v["size"] for v in row["__variants"]] == ["S", "TALL"]


def test_size_grid_with_waists_two_tables_and_unclear_counts():
    rows = subject._table_rows_to_dicts([["Product", 28, 30, "5XL", "", "Product", "S", "M"],
                                         ["Pine Jeans", 1, "2-3", 4, "", "Pine Tee", 3, 5]])
    assert [(r["Product Name"], r["Qty"], [v["size"] for v in r["__variants"]]) for r in rows] == [
        ("Pine Jeans", "7", ["28", "30", "5XL"]), ("Pine Tee", "8", ["S", "M"])]
    assert rows[0]["__issue"] == 'C2 (size 30) says "2-3". Type just a number there. Look at row 2.' and "__issue" not in rows[1]


def _saved(book, change=lambda name, data: data):
    plain, out = io.BytesIO(), io.BytesIO()
    book.save(plain)
    with zipfile.ZipFile(plain) as source, zipfile.ZipFile(out, "w") as target:
        for name in source.namelist():
            target.writestr(name, change(name, source.read(name)))
    return out.getvalue()


def test_formula_without_a_saved_result_and_a_wrong_sheet_size():
    book = Workbook()
    book.active.title = "PINE"
    for row in (["Pine Tee", "Total", "=SUM(C3:C4)"], HEAD, ["", "S", "=1+2"], ["", "M", 2]):
        book.active.append(row)
    small = _saved(book, lambda name, data: data.replace(b'ref="A1:C4"', b'ref="A1:B2"'))
    [row] = subject.rows_from_bytes(small, "xlsx")
    assert (row["Qty"], row["__issue"]) == (
        "2", 'C3 (size S) has no number. Type just a number there. Look at cells B3 to C4 in the "PINE" tab.')

    flat = Workbook()
    for row in (["Name", "Qty", "Notes"], ["Pine Tee", "=1+2", "=A1"]):
        flat.active.append(row)
    [row] = subject.rows_from_bytes(_saved(flat), "xlsx")
    assert row["Qty"] == subject.UNCALCULATED and "Notes" not in row


def test_a_tab_that_cannot_be_read_is_reported():
    book = Workbook()
    book.active.append(["Product Name", "SKU", "Qty"])
    book.active.append(["Pine Tee", "P-1", 2])
    book.create_sheet("Backroom").append(["pine boxes", 14])
    book.create_sheet("Ideas").append(["call the printer"])  # nothing to count: not worth a warning
    rows = subject.rows_from_bytes(_saved(book), "xlsx")
    assert [r.get("__issue") for r in rows] == [
        None, 'We couldn\'t find any products in the "Backroom" tab, so we left it out.']


def test_two_cards_with_one_name_keep_their_own_id():
    card = {"Product Name": "Pine Tee", "Qty": "1", "__variants": [{"size": "S", "quantity": 1}]}
    first, second = subject.parse_inventory_rows([card, {**card, "__tab": "B"}])
    alone = subject.parse_inventory_rows([card])[0]
    assert first.external_id == alone.external_id != second.external_id


@pytest.mark.parametrize(
    ("name", "expected"),
    [("Running shorts", "Shorts"), ("Cozy sweatpants", "Sweatpants"), ("Zip-up", "Hoodie"), ("Wool cap", "Headwear"), ("Logo tee", "Shirt"), ("Watch", None)],
)
def test_category_inference(name, expected):
    assert subject._infer_category(name) == expected


def test_color_and_size_inference_edges():
    assert subject._infer_color("") is None
    assert subject._infer_color("123") is None
    assert subject._infer_color("Product\nSpecial Edition") is None
    assert subject._infer_color("Product\nNavy") == "Navy"
    assert subject._infer_color("Hoodie Black") == "Black"
    assert subject._infer_color("Red Hoodie") is None
    assert subject._display_size_label("medium") == "M"
    assert subject._display_size_label("xl") == "XL"


def test_image_encoding_fallbacks_and_size_limit(monkeypatch):
    assert subject._image_data_url(b"x" * (subject.MAX_EMBEDDED_IMAGE_BYTES + 1), "a.png") is None
    assert subject._image_data_url(b"not-an-image", "a.unknown") is None
    assert subject._image_data_url(b"not-an-image", "a.png").startswith("data:image/png;base64,")
    png = io.BytesIO()
    Image.new("RGBA", (2, 2), (255, 0, 0, 128)).save(png, format="PNG")
    assert subject._image_data_url(png.getvalue(), "a.png").startswith("data:image/jpeg;base64,")

    real_import = builtins.__import__

    def without_pillow(name, *args, **kwargs):
        if name == "PIL":
            raise ImportError("Pillow unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_pillow)
    assert subject._image_data_url(b"raw", "a.png").startswith("data:image/png;base64,")


def test_relationship_and_closest_image_helpers():
    assert subject._resolve_xlsx_relationship_path("xl/a.xml", "/xl/media/a.png") == "xl/media/a.png"
    assert subject._resolve_xlsx_relationship_path("xl/a.xml", "media/a.png") == "xl/media/a.png"
    images = [subject.EmbeddedImage(2, 2, "far"), subject.EmbeddedImage(1, 1, "near")]
    assert subject._closest_matrix_image(images, product_row=1, product_col=1) == "near"
    assert subject._closest_matrix_image([], product_row=1, product_col=1) is None
    outside = subject.EmbeddedImage(20, 20, "outside")
    assert subject._photos_by_card([*images, outside], [(1, 3, 1, 3), (9, 12, 1, 3)]) == {0: images}


def _photo_book(anchors, heights=()):
    """Two shelves of two made-up cards, with photos dropped at (cell, offset in points, size in points)."""
    book = Workbook()
    sheet = book.active
    for top, names in ((1, ("Pine Tee", "Pine Cap")), (9, ("Pine Hoodie", ""))):
        for left, name in ((1, names[0]), (5, names[1])):
            sheet.cell(top, left, name or None)
            for step, (size, count) in enumerate((("Size", "QTY"), ("S", 1), ("M", 0))):
                sheet.cell(top + 3 + step, left + 2, size)
                sheet.cell(top + 3 + step, left + 3, count if name or step == 0 else None)
    for row, height in heights:
        sheet.row_dimensions[row].height = height
    for shade, (row, col, down, tall, wide) in enumerate(anchors):
        png = io.BytesIO()
        Image.new("L", (8, 8), 40 * shade).save(png, format="PNG")
        picture = openpyxl.drawing.image.Image(png)
        picture.anchor = OneCellAnchor(
            _from=AnchorMarker(row=row - 1, col=col - 1, rowOff=down * 12700, colOff=0),
            ext=XDRPositiveSize2D(wide * 12700, tall * 12700),
        )
        sheet.add_image(picture)
    out = io.BytesIO()
    book.save(out)
    shades = []
    for row in subject.rows_from_bytes(out.getvalue(), "xlsx"):
        url = row.get("Image URL")
        shade = Image.open(io.BytesIO(base64.b64decode(url.split(",")[1]))).getpixel((4, 4)) if url else None
        shades.append((row.get("Product Name"), None if shade is None else round(shade / 40), row.get("__issue")))
    return shades


def test_a_photo_belongs_to_the_card_its_middle_is_on():
    # Pine Cap's photo starts below its size heading; Pine Hoodie's hangs over the shelf above.
    found = _photo_book([(5, 5, 4, 20, 80), (6, 1, 10, 100, 80)])
    assert found == [("Pine Tee", None, None), ("Pine Cap", 0, None), ("Pine Hoodie", 1, None)]
    # Tall rows are measured: the same picture now stays inside the first shelf.
    assert _photo_book([(6, 1, 10, 100, 80)], heights=[(6, 200)])[0] == ("Pine Tee", 0, None)


def test_a_photo_without_a_name_is_reported():
    assert _photo_book([(9, 5, 0, 60, 80)])[-1] == (
        None, 0, 'This item has no name. There\'s only a photo. Look at cells G13 to H14 in the "Sheet" tab.')


def test_table_and_csv_parsing_defensive_paths(monkeypatch):
    assert subject._table_rows_to_dicts([]) == []
    with pytest.raises(HTTPException, match="Could not find"):
        subject._table_rows_to_dicts([["random", "values"]])
    rows = subject._table_rows_to_dicts([["Product Name", "SKU", "SKU", None], [None, "", "", ""], ["Hat", "A", "B", ""]])
    assert rows == [{"Product Name": "Hat", "SKU": "A", "SKU 2": "B"}]
    with pytest.raises(HTTPException) as exc:
        subject.rows_from_bytes(b"x" * (subject.MAX_CSV_IMPORT_BYTES + 1), "csv")
    assert exc.value.status_code == 413
    with pytest.raises(HTTPException, match="web page"):
        subject.rows_from_bytes(b"<html>oops", "csv")
    assert subject.rows_from_bytes(b"Product Name,SKU\nHat,A\n", "csv") == [{"Product Name": "Hat", "SKU": "A"}]
    monkeypatch.setattr(subject.csv.Sniffer, "sniff", lambda *args, **kwargs: (_ for _ in ()).throw(subject.csv.Error()))
    assert subject.rows_from_bytes(b"Product Name,SKU\nHat,A\n", "csv") == [{"Product Name": "Hat", "SKU": "A"}]


def test_horizontal_and_warehouse_layout_edge_rows():
    horizontal = [
        ["ESSENTIALS", "INVENTORY", ""],
        ["ITEM NAME", "XS", "TOTAL"],
        ["", "1", "1"],
        ["Zero", "0", "0"],
        ["ACCESSORIES", "", ""],
        ["Hoodie Navy", "0", "3"],
        ["ITEM NAME", "XS", "TOTAL"],
    ]
    unnamed, sold_out, hoodie = subject._horizontal_size_table_rows_to_dicts(horizontal)
    assert unnamed["Qty"] == "1" and "This item has no name" in unnamed["__issue"]
    assert (sold_out["Product Name"], sold_out["Qty"]) == ("Zero", "0")
    assert [hoodie] == [{
        "Product Name": "Hoodie Navy",
        "Qty": "3",
        "__variants": [{"size": "XS", "quantity": 0}],
        "__layout": "horizontal_size_table",
        "__row_number": 6,
        "Category": "ESSENTIALS",
        "Color": "Navy",
    }]
    assert subject._horizontal_size_table_rows_to_dicts_should_stop(["INVENTORY"], 0)
    no_category = subject._horizontal_size_table_rows_to_dicts([
        ["ITEM NAME", "S", "TOTAL"],
        ["Plain Product", "1", "1"],
    ])
    assert "Category" not in no_category[0]
    assert subject._warehouse_matrix_rows_to_dicts([["Size", "Qty"], ["S", ""]], []) == []
    plain_matrix = subject._warehouse_matrix_rows_to_dicts([
        ["Watch"],
        ["Size", "Qty"],
        ["S", "1"],
    ], [])
    assert plain_matrix[0]["Product Name"] == "Watch"
    assert "Category" not in plain_matrix[0] and "Color" not in plain_matrix[0]


def _zip_bytes(files):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return output.getvalue()


def test_xlsx_image_reader_rejects_incomplete_archives():
    assert subject._xlsx_first_sheet_images(b"not-a-zip") == []
    assert subject._xlsx_first_sheet_images(_zip_bytes({"other": "x"})) == []
    sheet_no_drawing = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" />'
    rels = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships" />'
    base = {
        "xl/worksheets/sheet1.xml": sheet_no_drawing,
        "xl/worksheets/_rels/sheet1.xml.rels": rels,
    }
    assert subject._xlsx_first_sheet_images(_zip_bytes(base)) == []

    sheet_missing_id = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><drawing /></worksheet>'
    assert subject._xlsx_first_sheet_images(_zip_bytes({**base, "xl/worksheets/sheet1.xml": sheet_missing_id})) == []

    sheet = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<drawing r:id="rId1" /></worksheet>'
    )
    assert subject._xlsx_first_sheet_images(_zip_bytes({**base, "xl/worksheets/sheet1.xml": sheet})) == []
    rels_with_target = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Target="../drawings/drawing1.xml" /></Relationships>'
    )
    assert subject._xlsx_first_sheet_images(_zip_bytes({
        **base,
        "xl/worksheets/sheet1.xml": sheet,
        "xl/worksheets/_rels/sheet1.xml.rels": rels_with_target,
    })) == []

    sheet_rid2 = sheet.replace('r:id="rId1"', 'r:id="rId2"')
    two_rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Target="../drawings/ignored.xml" />'
        '<Relationship Id="rId2" Target="../drawings/drawing2.xml" /></Relationships>'
    )
    assert subject._xlsx_first_sheet_images(_zip_bytes({
        **base,
        "xl/worksheets/sheet1.xml": sheet_rid2,
        "xl/worksheets/_rels/sheet1.xml.rels": two_rels,
    })) == []


def test_xlsx_image_reader_skips_malformed_anchors_and_missing_media():
    sheet = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<drawing r:id="rId1" /></worksheet>'
    )
    sheet_rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Target="../drawings/drawing1.xml" /></Relationships>'
    )
    drawing = (
        '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<xdr:oneCellAnchor><a:blip r:embed="rIdImage" /></xdr:oneCellAnchor>'
        '<xdr:oneCellAnchor><xdr:from><xdr:col>0</xdr:col><xdr:row>0</xdr:row></xdr:from><a:blip r:embed="unknown" /></xdr:oneCellAnchor>'
        '<xdr:twoCellAnchor><xdr:from><xdr:col>0</xdr:col><xdr:row>0</xdr:row></xdr:from><a:blip r:embed="rIdImage" /></xdr:twoCellAnchor>'
        '</xdr:wsDr>'
    )
    drawing_rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rIdImage" Target="../media/missing.png" /></Relationships>'
    )
    content = _zip_bytes({
        "xl/worksheets/sheet1.xml": sheet,
        "xl/worksheets/_rels/sheet1.xml.rels": sheet_rels,
        "xl/drawings/drawing1.xml": drawing,
        "xl/drawings/_rels/drawing1.xml.rels": drawing_rels,
    })
    assert subject._xlsx_first_sheet_images(content) == []


def test_xlsx_import_missing_dependency_and_invalid_sheet(monkeypatch):
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    with pytest.raises(HTTPException) as exc:
        subject.rows_from_bytes(b"PK placeholder", "xlsx")
    assert exc.value.status_code == 500


def test_xlsx_import_raises_last_header_error_after_all_sheets():
    workbook = Workbook()
    workbook.active.append(["random", "values"])
    workbook.create_sheet("Second").append(["still", "not inventory"])
    output = io.BytesIO()
    workbook.save(output)
    with pytest.raises(HTTPException, match="Could not find"):
        subject.rows_from_bytes(output.getvalue(), "xlsx")


def test_xlsx_import_empty_workbook_returns_no_rows(monkeypatch):
    fake = type("Workbook", (), {"worksheets": [], "close": lambda self: None})()
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *args, **kwargs: fake)
    assert subject.rows_from_bytes(b"PK placeholder", "xlsx") == []


def test_parse_inventory_rows_handles_skips_synthesis_and_review_flags():
    rows = [
        {"__row_number": 8, "Unknown": "", "__layout": "matrix", "__ignored": "value"},
        {"Brand": "Acme", "Category": "Hat", "SKU": "A-1", "Photo": "not a url", "Odd Field": "kept", "Status": "for sale"},
        {"Product Name": "Complete", "Size": "M", "Cost": "$2", "Front Photo": "https://example.test/front.jpg", "Back Photo": "https://example.test/back.jpg", "__variants": [{"size": "M", "quantity": 1}]},
    ]
    parsed = subject.parse_inventory_rows(rows)
    assert parsed[0].row_number == 8
    assert parsed[0].payload == {}
    assert parsed[0].external_id == ""
    assert "without item name" in parsed[0].warnings[0]
    assert parsed[1].payload["name"] == "Acme Hat A-1"
    assert parsed[1].payload["status"] == "listed"
    assert parsed[1].payload["custom_attributes"]["oddfield"] == "kept"
    assert parsed[1].payload["custom_attributes"]["import_review"] == {
        "missing_price": True,
        "missing_size": True,
        "missing_photo": True,
    }
    assert any("Ignored photo" in warning for warning in parsed[1].warnings)
    assert parsed[2].payload["photo_front_url"].startswith("https://")
    assert parsed[2].payload["photo_back_url"].startswith("https://")
    assert len(parsed[2].external_id) == 32
