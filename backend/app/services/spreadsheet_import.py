"""Spreadsheet inventory import helpers.

Accepts messy reseller spreadsheets and maps common column names into the
Resqlo inventory model. The router owns authentication and persistence.
"""
from __future__ import annotations

import csv
import base64
import hashlib
import io
from itertools import takewhile
import posixpath
import re
import zipfile
from dataclasses import dataclass, field as dataclass_field
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.etree import ElementTree
from urllib.parse import parse_qs, urlencode, urlparse

from fastapi import HTTPException, status

import logging

logger = logging.getLogger(__name__)


MAX_CSV_IMPORT_BYTES = 500 * 1024 * 1024
MAX_XLSX_IMPORT_BYTES = 500 * 1024 * 1024
MAX_EMBEDDED_IMAGE_BYTES = 40 * 1024 * 1024
# Zip-bomb guard for XLSX (a zip archive): total inflated size, member count,
# and per-member compression ratio (legit XML compresses ~10-20x).
MAX_XLSX_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
MAX_XLSX_MEMBERS = 50000
MAX_XLSX_COMPRESSION_RATIO = 1000
# Pictures inside an .xlsx; the text-only reader never opens them.
MEDIA_PREFIXES = ("xl/media/", "xl/embeddings/", "xl/drawings/")
MAX_EMBEDDED_IMAGE_DIMENSION = 640
JPEG_THUMBNAIL_QUALITY = 76

FIELD_ALIASES: dict[str, set[str]] = {
    "name": {"name", "item", "itemname", "title", "product", "productname", "description"},
    "category": {"category", "type", "department", "collection"},
    "sku": {"sku", "style", "stylecode", "stocknumber", "itemnumber", "itemid"},
    "upc": {"upc", "barcode", "ean", "gtin"},
    "size": {"size", "shoe size", "shoesize", "variant", "variantsize"},
    "color": {"color", "colour"},
    "condition": {"condition", "grade"},
    "serial_number": {"serial", "serialnumber", "imei", "watchserial"},
    "buy_price": {"buyprice", "cost", "costbasis", "purchaseprice", "paid", "wholesale"},
    "expected_sell_price": {"expectedprice", "sellprice", "listprice", "price", "askingprice", "retail"},
    "actual_sell_price": {"soldprice", "actualsellprice", "saleprice"},
    "platform": {"platform", "marketplace", "listedon", "channel"},
    "quantity": {"qty", "quantity", "stock", "count", "onhand", "inventory"},
    "vendor_name": {"vendor", "supplier", "source", "purchasedfrom"},
    "notes": {"notes", "note", "memo", "details"},
    "photo_front_url": {
        "photo",
        "photos",
        "image",
        "images",
        "imageurl",
        "image_url",
        "imagelink",
        "image link",
        "picture",
        "thumbnail",
        "productimage",
        "product image",
        "frontphoto",
        "front photo",
        "frontimage",
        "front image",
        "frontimageformula",
        "front image formula",
        "photourl",
        "photo url",
    },
    "photo_back_url": {"backphoto", "back photo", "backimage", "back image", "backimageurl", "secondaryimage"},
    "brand": {"brand", "maker", "designer"},
    "status": {"status", "state"},
}

VALID_STATUSES = {"in_stock", "listed", "sold", "shipped", "paid", "archived"}
STATUS_ALIASES = {
    "instock": "in_stock",
    "available": "in_stock",
    "active": "in_stock",
    "for sale": "listed",
    "forsale": "listed",
    "listed": "listed",
    "sold": "sold",
    "shipped": "shipped",
    "paid": "paid",
    "archived": "archived",
}
URL_RE = re.compile(r"https?://[^\s\"')<>]+", re.IGNORECASE)
SIZE_HEADER_VALUES = {"size", "sizes", "sizeos"}
QTY_HEADER_VALUES = {"qty", "quantity", "stock", "onhand", "qoh", "count", "amount", "units", "pcs", "instock"}
HORIZONTAL_SIZE_HEADERS = {
    "xxs",
    "xs",
    "s",
    "sm",
    "small",
    "m",
    "md",
    "medium",
    "l",
    "lg",
    "large",
    "xl",
    "xxl",
    "2xl",
    "xxxl",
    "3xl",
    "4xl",
    "os",
    "onesize",
}
PRODUCT_WORDS = {
    "beanie",
    "cap",
    "crewneck",
    "hoodie",
    "jacket",
    "pants",
    "shirt",
    "short",
    "shorts",
    "sweater",
    "sweatpant",
    "sweatpants",
    "sweatshirt",
    "tee",
    "zip",
}
COLOR_WORDS = {
    "black",
    "blue",
    "brown",
    "camo",
    "cream",
    "green",
    "grey",
    "gray",
    "monochrome",
    "navy",
    "orange",
    "pink",
    "purple",
    "red",
    "royal",
    "vintage",
    "white",
}


@dataclass
class ParsedImportRow:
    row_number: int
    payload: dict[str, Any]
    external_id: str
    raw: dict[str, Any]
    warnings: list[str]
    item_id: str | None = None


@dataclass(frozen=True)
class EmbeddedImage:
    row: int  # the cell under its top-left corner
    col: int
    data_url: str
    center_row: int | None = None  # the cell under its middle, for pictures floating over the sheet
    center_col: int | None = None


def normalize_header(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


def resolve_field(header: str) -> str | None:
    normalized = normalize_header(header)
    for field, aliases in FIELD_ALIASES.items():
        if normalized in {normalize_header(alias) for alias in aliases}:
            return field
    return None


_CURRENCY_JUNK = re.compile(r"[^\d.,\-()]")
MAX_PRICE = 100_000_000  # what the database column holds
_THOUSANDS_COMMA = re.compile(r"^\d{1,3}(,\d{3})+(\.\d+)?$")
_THOUSANDS_DOT = re.compile(r"^\d{1,3}(\.\d{3}){2,}(,\d+)?$|^\d{1,3}\.\d{3},\d+$")


def parse_money(value: Any) -> tuple[str | None, str | None]:
    """Parse a price cell. Returns (amount "0.00" or None, warning or None).

    Handles "$1,200.00", "1.234,56 EUR", "12,5", "USD 40". Negative amounts
    ("-5", "(5.00)") and non-numbers ("free", "TBD") are rejected with a
    warning rather than silently changed.
    """
    raw = str(value or "").strip()
    if not raw:
        return None, None
    compact = _CURRENCY_JUNK.sub("", raw)
    if not re.search(r"\d", compact):
        return None, f'Could not read price "{raw}"; left blank.'
    if compact.startswith("-") or (compact.startswith("(") and compact.endswith(")")):
        return None, f'Negative price "{raw}" ignored.'
    number = compact.strip("()")
    if "," in number and "." in number:
        if number.rfind(",") > number.rfind("."):
            number = number.replace(".", "").replace(",", ".")  # 1.234,56
        else:
            number = number.replace(",", "")  # 1,234.56
    elif "," in number:
        number = number.replace(",", "") if _THOUSANDS_COMMA.match(number) else number.replace(",", ".")
    elif _THOUSANDS_DOT.match(number):
        number = number.replace(".", "")  # 1.234.567
    try:
        amount = Decimal(number)
    except InvalidOperation:
        return None, f'Could not read price "{raw}"; left blank.'
    if amount >= MAX_PRICE:  # a barcode or a phone number
        return None, f'Could not read price "{raw[:40]}"; left blank.'
    return f"{amount.quantize(Decimal('0.01'))}", None


def decimal_string(value: Any) -> str | None:
    return parse_money(value)[0]


# A formula the file saved without its result (made by a script, never opened
# in Excel). Reads as empty text everywhere except where a count is expected.
UNCALCULATED = "#UNCALCULATED!"
_EXCEL_ERRORS = {"#REF!", "#VALUE!", "#N/A", "#NAME?", "#DIV/0!", "#NULL!", "#NUM!", "#SPILL!", "#CALC!", UNCALCULATED}
_NONE_LEFT = {"-", "--", "\u2013", "\u2014", "n/a", "na", "no", "none", "nil", "zero", "0", "out", "oos", "sold", "sold out",
              "soldout", "out of stock", "0 left"}
_COUNT_WORDS = r"(?:pcs?|pieces?|pairs?|prs?|units?|items?|ea|each|qty|left|in stock|instock|on hand|available|avail|total)"
MAX_COUNT = 1_000_000  # above this it's a barcode or a phone number, not stock


def read_count(value: Any) -> tuple[int, bool]:
    """Read a stock count the way a person would. Returns (count, certain).

    "2 left", "x2", "5+" and "1+1" are counts. A negative, a fraction, a date
    or a note ("3 sold", "ask Mike") is not: the best guess comes back with
    ``certain`` False so the seller is asked instead of getting made-up stock.
    """
    if value is None or isinstance(value, bool):
        return (0, value is None)
    if isinstance(value, (int, float)):
        if value != value or value < 0 or value > MAX_COUNT:
            return 0, False
        return int(value), float(value).is_integer()
    if not isinstance(value, str):
        return 0, False  # Excel turned "1-2" into a date
    raw = " ".join(value.lower().split())
    if not raw or raw in _NONE_LEFT:
        return 0, True
    text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", raw)
    if re.search(r"\d{16}", text):
        return 0, False
    text = re.sub(rf"^(?:qty|quantity)\s*[:=]?\s*(?=\d)|(?<=[\d\s+]){_COUNT_WORDS}\.?$", "", text).strip()
    text = re.sub(r"^x\s*(?=\d)|(?<=\d)\s*x$", "", text)
    text = re.sub(r"(?<=\d)\s*\+$", "", text)
    if re.fullmatch(r"\d+(\.0+)?(\s*\+\s*\d+(\.0+)?)*", text):
        total = sum(int(float(part)) for part in text.split("+"))
        return (total, True) if total <= MAX_COUNT else (0, False)
    if re.match(r"-\s*\d", text) or raw.upper() in _EXCEL_ERRORS or re.match(r"\d{4}-\d\d-\d\d", text):
        return 0, False
    found = re.search(r"\d+", text)
    guess = int(found.group(0)) if found else 0
    return (guess if guess <= MAX_COUNT else 0), False


def parse_quantity(value: Any) -> tuple[int, str | None]:
    """Parse a quantity cell. Returns (quantity, warning or None)."""
    raw = "" if value is None else str(value).strip()
    if not raw:
        return 1, "Quantity missing; set to 1."
    quantity, certain = read_count(raw)
    if certain and re.search(r"\d", raw):
        return quantity, None
    if re.match(r"-\s*\d", raw):
        return 0, f'Negative quantity "{raw}" set to 0.'
    if re.fullmatch(r"\d+\.\d+", raw):
        return quantity, f'Quantity "{raw}" is not a whole number; used {quantity}.'
    if certain and raw.lower() in {"sold", "sold out", "soldout", "out of stock", "oos", "none", "zero"}:
        return 0, None
    if not re.search(r"\d", raw):
        return 1, f'Could not read quantity "{raw}"; set to 1.'
    return quantity, f'Read quantity "{raw}" as {quantity}.'


def int_value(value: Any) -> int:
    return parse_quantity(value)[0]


def parse_status(value: Any) -> tuple[str, str | None]:
    raw = str(value or "").strip().lower()
    if not raw:
        return "in_stock", None
    if raw in VALID_STATUSES:
        return raw, None
    normalized = re.sub(r"[_\-]+", " ", raw)
    known = STATUS_ALIASES.get(normalized) or STATUS_ALIASES.get(normalize_header(raw))
    if known:
        return known, None
    return "in_stock", f'Unknown status "{str(value).strip()}"; set to in stock.'


def marked_gone(value: Any) -> str | None:
    """"sold" or "returned" when a status says this one is no longer here. Any other word: None."""
    text = " ".join(re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).split())
    if parse_status(value)[0] in {"sold", "shipped", "paid"} or re.fullmatch(
        r"sold out|delivered|sold (on|to|via|for|at|through) .+", text
    ):
        return "sold"
    if re.fullmatch(r"(returned|sent back|return) (to )?(the |my )?(supplier|vendor|wholesaler|distributor)|rtv", text):
        return "returned"
    return None


def status_value(value: Any) -> str:
    return parse_status(value)[0]


def unescape_cell(value: Any) -> Any:
    """Undo the export's formula-injection guard ('=x -> =x)."""
    if isinstance(value, str) and len(value) > 1 and value[0] == "'" and value[1] in "=+-@\t\r":
        return value[1:]
    return value


_SIZE_BREAKDOWN_PART = re.compile(r"^\s*(.+?)\s*\((\d+)\)\s*$")


def parse_size_breakdown(value: Any) -> list[dict[str, Any]]:
    """Parse the export's "S (1); M (3)" back into variant rows."""
    variants: list[dict[str, Any]] = []
    for part in str(value or "").split(";"):
        match = _SIZE_BREAKDOWN_PART.match(part)
        if match:
            variants.append({"size": match.group(1), "quantity": int(match.group(2))})
    return variants


# Columns Resqlo writes on export that are bookkeeping, not item data.
EXPORT_ONLY_HEADERS = {"id", "externalid", "createdat", "updatedat", "sizebreakdown", "backimageformula"}
# The export's own `source` column ("spreadsheet"/"manual"/...) is not a vendor.
VENDORA_SOURCE_VALUES = {"spreadsheet", "manual", "lightspeed", "square", "clover", "ebay", "shopify"}


def looks_like_url(value: Any) -> bool:
    raw = str(value or "").strip()
    parsed = urlparse(raw)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def extract_url(value: Any) -> str | None:
    """Extract a direct URL from a plain URL, IMAGE formula, or hyperlink cell."""
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw.startswith("data:image/"):
        return raw
    match = URL_RE.search(raw)
    if not match:
        return None
    return match.group(0).rstrip(".,;")


def google_sheet_csv_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.netloc not in {"docs.google.com", "www.docs.google.com"}:
        return url
    published_match = re.search(r"/spreadsheets/(?:u/\d+/)?d/e/([^/]+)", parsed.path)
    match = re.search(r"/spreadsheets/(?:u/\d+/)?d/([^/]+)", parsed.path)
    qs = parse_qs(parsed.query)
    fragment_qs = parse_qs(parsed.fragment)
    gid = (qs.get("gid") or fragment_qs.get("gid") or ["0"])[0]
    if published_match:
        query = urlencode({"single": "true", "output": "csv", "gid": gid})
        return f"https://docs.google.com/spreadsheets/d/e/{published_match.group(1)}/pub?{query}"
    if not match:
        return url
    query = urlencode({"format": "csv", "gid": gid})
    return f"https://docs.google.com/spreadsheets/d/{match.group(1)}/export?{query}"


def google_sheet_xlsx_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.netloc not in {"docs.google.com", "www.docs.google.com"}:
        return url
    match = re.search(r"/spreadsheets/(?:u/\d+/)?d/([^/]+)", parsed.path)
    if match and match.group(1) == "e":
        return url
    if not match:
        return url
    return f"https://docs.google.com/spreadsheets/d/{match.group(1)}/export?format=xlsx"


def google_sheet_export_urls(url: str) -> list[str]:
    parsed = urlparse(url)
    if parsed.netloc not in {"docs.google.com", "www.docs.google.com"}:
        return [url]
    if re.search(r"/spreadsheets/(?:u/\d+/)?d/e/([^/]+)", parsed.path):
        return [google_sheet_csv_url(url)]
    if re.search(r"/spreadsheets/(?:u/\d+/)?d/([^/]+)", parsed.path):
        return [google_sheet_xlsx_url(url), google_sheet_csv_url(url)]
    return [url]


def google_sheet_candidate_csv_urls(url: str, html: str, limit: int = 80) -> list[str]:
    parsed = urlparse(url)
    match = re.search(r"/spreadsheets/(?:u/\d+/)?d/([^/]+)", parsed.path)
    if parsed.netloc not in {"docs.google.com", "www.docs.google.com"} or not match:
        return []

    gids: list[str] = []
    for pattern in (
        r'gid=(\d+)',
        r'\[\\"(\d{1,10})\\",\d+,\d+,\d+,\d+\].{0,700}(?:ITEM NAME|INVENTORY|XXS|XS|SM|MENS|PANTS|TOTAL)',
        r'"sheetId":(\d+)',
    ):
        for found in re.findall(pattern, html):
            gid = found if isinstance(found, str) else found[0]
            if gid not in gids:
                gids.append(gid)
            if len(gids) >= limit:
                break
        if len(gids) >= limit:
            break

    sheet_id = match.group(1)
    return [
        f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?{urlencode({'format': 'csv', 'gid': gid})}"
        for gid in gids
    ]


def detect_format(filename: str | None, content_type: str | None, content: bytes) -> str:
    name = (filename or "").lower()
    ctype = (content_type or "").lower()
    if name.endswith(".xlsx") or "spreadsheetml" in ctype or content.startswith(b"PK"):
        return "xlsx"
    return "csv"


def _reject_html_download(content: bytes, content_type: str | None = None) -> None:
    ctype = (content_type or "").lower()
    prefix = content[:512].lstrip().lower()
    if "text/html" in ctype or prefix.startswith(b"<!doctype html") or prefix.startswith(b"<html"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "The link downloaded a web page instead of spreadsheet data. "
                "Make the sheet shared as anyone-with-link read-only, or use a direct CSV/XLSX export link."
            ),
        )


STRONG_HEADER_SCORE = 7


def _header_score(values: list[Any]) -> int:
    fields = [resolve_field(str(value)) for value in values if str(value or "").strip()]
    unique_fields = {field for field in fields if field}
    if not unique_fields:
        return 0
    score = len(unique_fields)
    if "name" in unique_fields:
        score += 3
    if {"sku", "upc", "brand", "category"} & unique_fields:
        score += 2
    if {"buy_price", "expected_sell_price", "quantity"} & unique_fields:
        score += 2
    return score


def _unique_headers(values: list[Any]) -> list[str]:
    headers: list[str] = []
    seen: dict[str, int] = {}
    for idx, value in enumerate(values, start=1):
        header = str(value or "").strip() or f"Column {idx}"
        count = seen.get(header, 0)
        seen[header] = count + 1
        headers.append(header if count == 0 else f"{header} {count + 1}")
    return headers


def _compact_text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # Excel stores a size 28 as 28.0
    if value == UNCALCULATED:
        return ""
    return re.sub(r"\s+", " ", str(value or "").strip())


def _non_empty(row: list[Any], col: int) -> str:
    if col < 0 or col >= len(row):
        return ""
    return _compact_text(row[col])


# 12M, 2T, 5Y, with or without the centimetres after it: "(80/55cm)" or "80cm".
_KIDS_SIZE = re.compile(r"\d{1,2}(-\d{1,2})?\s?(M|T|Y|C|K|YRS?|YEARS?|MOS?|MONTHS?)(\s*\(.*\)|\s+\d+(-\d+)?\s?CM)?")
_LETTER_SIZE = re.compile(
    r"X{1,3}S|SM?|MD?|LG?|X{1,4}L|[2-6]X|[2-6]XL|[2-3]XS|SMALL|MED|MEDIUM|LARGE|X-?\s?SMALL|X{1,3}-?\s?LARGE"
    r"|(XS|S|M|L|XL)\s?[/-]\s?(S|M|L|XL|2XL|XXL)|OS|O/S|ONE ?SIZE|OSFA|OSFM|FREE ?SIZE"
)
_NUMBER_SIZE = re.compile(
    r"\d{1,2}(\.\d)?|\d{1,2} [1357]/[248]|\d{1,2}\s?1/2|W\s?\d{2}(\s?L\s?\d{2})?|\d{2}\s?[X/]\s?\d{2}"
    r"|(US|UK|EU|EUR|SIZE)\s?\d{1,2}(\.\d)?|\d{1,2}(\.\d)?\s?(US|UK|EU|W|M)"
)


def _is_matrix_size_label(value: Any) -> bool:
    label = _compact_text(value).upper()
    return bool(label) and any(p.fullmatch(label) for p in (_LETTER_SIZE, _KIDS_SIZE, _NUMBER_SIZE))


# Column titles and markers that sit where a product name could be.
_NOT_A_NAME = {
    "size", "sizes", "sizeos", "qty", "quantity", "stock", "onhand", "qoh", "total", "totals", "subtotal", "single",
    "singles", "bulk", "price", "prices", "cost", "retail", "wholesale", "soldout", "photo", "picture", "image", "count",
    "sold", "unitssold", "qtysold", "returned", "returns", "reserved", "damaged", "onorder", "incoming",
}


@dataclass
class _SizeBlock:
    """One product in a card-grid sheet: a column of sizes with counts beside it."""
    top: int  # row of the first size
    size_col: int
    qty_col: int
    variants: list[dict[str, int | str]]
    bottom: int = 0  # row of the last size
    problems: list[str] = dataclass_field(default_factory=list)  # counts the seller has to check
    unread_size: str | None = None  # the size of the last such count


def _size_quantity_pairs(row: list[Any]) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    for idx, value in enumerate(row):
        if normalize_header(value) not in SIZE_HEADER_VALUES:
            continue
        for qty_col in range(idx + 1, min(idx + 4, len(row))):
            if normalize_header(row[qty_col]) in SIZE_HEADER_VALUES:
                break  # the card beside it
            if normalize_header(row[qty_col]) in QTY_HEADER_VALUES:
                pairs.append((idx, qty_col))
                break
    return pairs


def _matrix_quantity(value: Any) -> int:
    return read_count(value)[0]


def _issue(problems: list[str], where: str) -> str:
    """What's wrong in plain words, then exactly where to look in the sheet."""
    return f"{'. '.join(problems[:4])}. Look at {where}."


def _unclear(cell: str, size: str, written: str) -> str:
    return f"{cell} (size {size}) {f'says {chr(34)}{written[:40]}{chr(34)}' if written else 'has no number'}. Type just a number there"


def _cell_name(row_idx: int, col: int) -> str:
    letters, n = "", col + 1
    while n:
        n, rest = divmod(n - 1, 26)
        letters = chr(65 + rest) + letters
    return f"{letters}{row_idx + 1}"


def _cell(row: list[Any], col: int) -> Any:
    return row[col] if 0 <= col < len(row) else None


def _unheaded_size_columns(table_rows: list[list[Any]], known: set[int]) -> dict[int, int]:
    """Cards whose "Size / QTY" heading was forgotten in the whole column."""
    out: dict[int, int] = {}
    for col in range(max((len(row) for row in table_rows), default=0) - 1):
        if col in known or col - 1 in known:
            continue
        sizes = [row for row in table_rows if _is_matrix_size_label(_cell(row, col))]
        letters = [row for row in sizes if re.search(r"[A-Za-z]", _non_empty(row, col))]
        run = best = 0
        last: float | None = None
        for row in table_rows:  # shoe or waist sizes: numbers going up, each with a count
            label, amount = _non_empty(row, col), _non_empty(row, col + 1)
            number = float(label) if re.fullmatch(r"\d{1,2}(\.\d)?", label) else None
            ok = number is not None and re.fullmatch(r"\d{1,3}", amount) is not None
            run = (run + 1 if last is not None and number > last else 1) if ok else 0
            last = number if ok else None
            best = max(best, run)
        counted = sum(1 for row in letters if read_count(_cell(row, col + 1))[1])
        if best >= 3 or (len(letters) >= 3 and counted >= 0.8 * len(letters)):
            out[col] = col + 1
    return out


def _matrix_blocks(table_rows: list[list[Any]], guess: bool = False) -> list[_SizeBlock]:
    """Follow each size column down the sheet.

    A "Size / QTY" heading only has to appear once per column: people copy a
    block and forget the heading, or leave a second one halfway down. With
    ``guess`` it may be missing from the whole tab.
    """
    columns: dict[int, int] = {}
    headings: dict[tuple[int, int], int] = {}  # a later card may have its count in another column
    for idx, row in enumerate(table_rows):
        for size_col, qty_col in _size_quantity_pairs(row):
            columns.setdefault(size_col, qty_col)
            headings[idx, size_col] = qty_col
    if columns or guess:
        columns.update(_unheaded_size_columns(table_rows, set(columns)))

    names_left = min(columns, default=0) > 0
    blocks: list[_SizeBlock] = []
    headed: set[tuple[int, int]] = set()
    for size_col, qty_col in columns.items():
        def is_heading(idx: int) -> bool:
            return (idx, size_col) in headings

        def is_unusual_size(idx: int, block: _SizeBlock | None) -> bool:
            """"Tall" or "34B": not a size we know, but it sits in the size column with a count."""
            row = table_rows[idx]
            label, amount = _non_empty(row, size_col), _non_empty(row, qty_col)
            if not label or len(label) > 40 or normalize_header(label) in _NOT_A_NAME | QTY_HEADER_VALUES:
                return False
            if _BLOCK_PRICE_CELL.match(label) or "$" in amount:
                return False
            below = [_non_empty(r, size_col) for r in table_rows[idx + 1: idx + 4]]
            if any(is_heading(idx + step) for step in (1, 2, 3)):
                return False  # that is the next product's name
            if block and {v["size"] for v in block.variants} & set(below):
                return False
            if names_left:  # nothing but sizes is ever typed in this column
                return True
            if amount:
                return read_count(_cell(row, qty_col))[1] or bool(re.search(r"\d", amount))
            return bool(below) and _is_matrix_size_label(below[0])

        block: _SizeBlock | None = None
        after_heading = gap = False
        for idx, row in enumerate(table_rows):
            heading = is_heading(idx)
            if heading and headings[idx, size_col] != qty_col:
                qty_col, block = headings[idx, size_col], None
            size = _non_empty(row, size_col)
            count, certain = read_count(_cell(row, qty_col))
            if after_heading and not size and _non_empty(row, qty_col):
                size = "O/S"  # one size, left blank
            elif block and not gap and not size and not heading and count and certain and (
                count != sum(int(v["quantity"]) for v in block.variants)  # that would be a total
            ):
                block.problems.append(f"{_cell_name(idx, qty_col)} says {count}, but there's no size next to it")
                block.variants.append({"size": "No size", "quantity": count})
                block.bottom = idx
                continue
            if _is_matrix_size_label(size) or (
                not heading and (after_heading or (block and not gap)) and is_unusual_size(idx, block)
            ):
                if block and size in {v["size"] for v in block.variants}:
                    block = None  # sizes start over: the next product
                if block is None:
                    block = _SizeBlock(idx, size_col, qty_col, [])
                    blocks.append(block)
                    if after_heading:
                        headed.add((idx, size_col))
                block.variants.append({"size": size, "quantity": count})
                block.bottom = idx
                if not certain:
                    written = _compact_text(_cell(row, qty_col))
                    block.problems.append(_unclear(_cell_name(idx, qty_col), size, written))
                    block.unread_size = size
                gap = False
            elif not heading:
                if gap or size or idx + 1 >= len(table_rows) or not _is_matrix_size_label(
                    _non_empty(table_rows[idx + 1], size_col)
                ):
                    block = None
                gap = True  # one empty row in the middle is a slip, two end the product
            after_heading = heading

    def is_product(b: _SizeBlock) -> bool:
        # "60" alone above a block is its price, not a size; "9" with a count is a shoe.
        only = str(b.variants[0]["size"])
        return (
            len(b.variants) > 1 or (b.top, b.size_col) in headed or bool(re.search(r"[A-Za-z]", only))
            or (int(b.variants[0]["quantity"]) > 0 and bool(re.fullmatch(r"\d{1,2}(\.\d)?", only)) and float(only) <= 18)
        )

    return sorted((b for b in blocks if is_product(b)), key=lambda b: (b.top, b.size_col))


def _block_bounds(block: _SizeBlock, blocks: list[_SizeBlock]) -> tuple[int, int]:
    """The columns that belong to this product, between its neighbours."""
    beside = [b for b in blocks if abs(b.top - block.top) < 8 and b.size_col != block.size_col]
    left = max((b.qty_col + 1 for b in beside if b.size_col < block.size_col), default=0)
    right = min((b.size_col - 2 for b in beside if b.size_col > block.size_col), default=block.qty_col + 2)
    if min(b.size_col for b in blocks) > 0:
        right = min(right, block.qty_col)  # names sit left of the sizes, so what's further right is the neighbour's
    return left, max(left, right, block.qty_col)  # with no gap between cards, the count column is still this card's


def _card_top(block: _SizeBlock, blocks: list[_SizeBlock]) -> int:
    """First row that can belong to this product: below the one above it."""
    above = max((b.bottom for b in blocks if b.size_col == block.size_col and b.bottom < block.top), default=-1)
    return max(above + 1, block.top - 16)


def _find_matrix_product_name(
    table_rows: list[list[Any]], block: _SizeBlock, left_bound: int, right_bound: int, first_row: int = 0,
) -> tuple[str, int, int] | tuple[None, None, None]:
    size_col, qty_col = block.size_col, block.qty_col
    preferred_cols = [size_col - 1, size_col, qty_col - 1, qty_col, *range(left_bound, right_bound + 1)]
    ordered_cols = list(dict.fromkeys(col for col in preferred_cols if left_bound <= col <= right_bound))

    def is_name(candidate: str) -> bool:
        normalized = normalize_header(candidate)
        return not (
            not candidate or normalized in _NOT_A_NAME | SIZE_HEADER_VALUES | QTY_HEADER_VALUES
            or re.match(r"total\s*[:=]", candidate, re.I) or candidate.upper() in _EXCEL_ERRORS
            or _is_matrix_size_label(candidate) or _BLOCK_PRICE_CELL.match(candidate)
            or not re.search(r"[^\W\d_]", candidate)  # "80", "5+", "$80": not a name
        )

    nearest: tuple[str, int, int] | None = None
    only_color: tuple[str, int, int] | None = None
    for row_idx in range(block.top - 1, max(first_row, 0) - 1, -1):
        row = table_rows[row_idx]
        above = _non_empty(row, size_col)
        if _is_matrix_size_label(above) and (re.search(r"[A-Za-z]", above) or _non_empty(row, qty_col)):
            break  # that is the product above
        names = {col: _non_empty(row, col) for col in ordered_cols if is_name(_non_empty(row, col))}
        if not names:
            continue
        first = next(iter(names))
        # "Accolade Hoodie" | "Navy": the color typed in the next cell.
        color = [col for col, text in names.items() if _is_color(text)]
        rest = [col for col in names if col not in color]
        if not rest:  # "Navy" on a row of its own: the name is further up
            only_color = only_color or (names[first], row_idx + 1, first + 1)
            continue
        top = row_idx  # a name copied down several rows starts at the first one
        while top > max(first_row, 0) and _non_empty(table_rows[top - 1], rest[0]) == names[rest[0]]:
            top -= 1
        found = (names[rest[0]], top + 1, rest[0] + 1)
        if color:
            found = (_add_color(found[0], names[color[0]]), *found[1:])
        elif only_color:
            found = (_add_color(found[0], only_color[0]), *found[1:])
        # The name sits on the "Total" row; a note typed under it is not the name.
        if any(normalize_header(_non_empty(row, col)) == "total" for col in range(left_bound, right_bound + 1)):
            return found
        nearest = nearest or found
    return nearest or only_color or (None, None, None)


def _add_color(name: str, color: str) -> str:
    """"Accolade Hoodie $120" + "Navy": the price stays at the end, where it is read."""
    bare, price = _split_name_price(name)
    return f"{bare} {color} ${price}" if price else f"{bare} {color}"


def _is_color(text: str) -> bool:
    words = set(re.findall(r"[a-z]+", text.lower()))
    return bool(words) and words <= COLOR_WORDS


def _infer_category(name: str) -> str | None:
    normalized = normalize_header(name)
    if "sweatshort" in normalized or "short" in normalized:
        return "Shorts"
    if "sweatpant" in normalized:
        return "Sweatpants"
    if "hoodie" in normalized or "zipup" in normalized:
        return "Hoodie"
    if "beanie" in normalized or "cap" in normalized:
        return "Headwear"
    if "shirt" in normalized or normalized.endswith("tee"):
        return "Shirt"
    return None


def _infer_color(raw_name: str) -> str | None:
    lines = [line.strip() for line in str(raw_name or "").splitlines() if line.strip()]
    if not lines:
        return None

    tail_words = re.findall(r"[A-Za-z]+", lines[-1].lower())
    if not tail_words:
        return None

    if not any(word in COLOR_WORDS for word in tail_words):
        return None

    if not any(word in PRODUCT_WORDS for word in tail_words):
        return lines[-1][:50]

    color_tail = list(takewhile(lambda word: word in COLOR_WORDS, reversed(tail_words)))
    if not color_tail:
        return None
    return " ".join(reversed(color_tail)).title()[:50]


def _display_size_label(value: Any) -> str:
    raw = _compact_text(value)
    normalized = normalize_header(raw)
    return {
        "sm": "S",
        "small": "S",
        "md": "M",
        "medium": "M",
        "lg": "L",
        "large": "L",
        "onesize": "OS",
    }.get(normalized, raw.upper())


GRID_NAME_HEADERS = {"itemname", "productname", "name", "product", "item", "model", "style"}


def _is_numeric_size_header(value: Any) -> bool:
    """A header cell that is a shoe size (8, 8.5, "10.5") or a waist size (28, 30)."""
    if isinstance(value, bool):
        return False
    label = _compact_text(value)
    if not re.fullmatch(r"\d{1,2}(\.[05])?", label):
        return False
    return 1 <= float(label) <= 18 or (20 <= float(label) <= 60 and float(label).is_integer())


def _is_text_size_header(value: Any) -> bool:
    return normalize_header(value) in HORIZONTAL_SIZE_HEADERS or (
        bool(re.search(r"[A-Za-z]", _compact_text(value))) and _is_matrix_size_label(value)
    )


def _grids_in_row(row: list[Any], normalized: list[str]) -> list[tuple[int, int]]:
    """(name column, end column) of each table: two can sit side by side."""
    name_cols = [idx for idx, value in enumerate(normalized) if value in GRID_NAME_HEADERS]
    if not name_cols:
        return []
    starts = [name_cols[0]]
    for col in name_cols[1:]:
        if any(_is_text_size_header(v) or _is_numeric_size_header(v) for v in row[starts[-1] + 1: col]):
            starts.append(col)
    return list(zip(starts, [*starts[1:], len(row)]))


def _horizontal_size_table_rows_to_dicts(table_rows: list[list[Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    current_category: str | None = None

    for header_idx, row in enumerate(table_rows):
        normalized = [normalize_header(value) for value in row]
        grids = _grids_in_row(row, normalized)
        if not grids:
            non_empty = [_compact_text(value) for value in row if _compact_text(value)]
            if "inventory" in normalized and non_empty:
                current_category = non_empty[0][:50]
            continue
        for name_col, end_col in grids:
            rows.extend(_horizontal_grid(table_rows, header_idx, name_col, end_col, current_category))

    return rows


def _grid_sizes(header: list[Any], name_col: int) -> list[tuple[int, str]]:
    size_cols = [
        (idx, _display_size_label(value))
        for idx, value in enumerate(header)
        if idx > name_col and (_is_text_size_header(value) or _is_numeric_size_header(value))
    ]
    # Numbers as headers could be anything; two or more sizes make it a grid.
    if len(size_cols) == 1 and _is_numeric_size_header(header[size_cols[0][0]]):
        return []
    return size_cols


def _horizontal_grid(
    table_rows: list[list[Any]], header_idx: int, name_col: int, end_col: int, category: str | None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    header = table_rows[header_idx][:end_col]
    size_cols = _grid_sizes(header, name_col)
    if not size_cols:
        return rows
    total_cols = [
        idx for idx, value in enumerate(header)
        if idx > name_col and normalize_header(value) in {"instock", "total", "quantity", "qty"}
    ]
    # "Tall" between S and the total is a size too, just not one we know.
    first, last = size_cols[0][0], max([size_cols[-1][0], *total_cols])
    known = {idx for idx, _ in size_cols} | set(total_cols)
    size_cols = sorted(size_cols + [
        (idx, _display_size_label(header[idx])) for idx in range(first, last)
        if idx not in known and _non_empty(header, idx) and not resolve_field(_non_empty(header, idx))
        and normalize_header(header[idx]) not in _NOT_A_NAME
    ])

    for row_idx in range(header_idx + 1, len(table_rows)):
        data_row = table_rows[row_idx]
        if _horizontal_size_table_rows_to_dicts_should_stop(data_row[:end_col], name_col):
            break
        name = _non_empty(data_row, name_col)
        if normalize_header(name) in {"itemname", "productname", "totalitemsinstock", "total", "totals", "grandtotal"}:
            continue

        variants: list[dict[str, int | str]] = []
        problems: list[str] = []
        unread_size: str | None = None
        for col, size in size_cols:
            quantity, certain = read_count(_cell(data_row, col))
            same = next((v for v in variants if v["size"] == size), None)
            if same:  # "S" and "Small"
                same["quantity"] += quantity
            else:
                variants.append({"size": size, "quantity": quantity})
            if not certain:
                written = _non_empty(data_row, col)
                problems.append(_unclear(_cell_name(row_idx, col), size, written))
                unread_size = size

        total_quantity = sum(int(variant["quantity"]) for variant in variants)
        if total_quantity == 0 and not problems:
            for total_col in total_cols:
                total_quantity = max(total_quantity, _matrix_quantity(_cell(data_row, total_col)))
        if not name:
            # Column sums under the table have no name either; they aren't stock.
            if not total_quantity or not any(_non_empty(r, name_col) for r in table_rows[row_idx + 1: row_idx + 4]):
                continue
            problems.insert(0, f"This item has no name. You have {total_quantity} in stock")
        typed_something = any(_non_empty(data_row, col) for col in [c for c, _ in size_cols] + total_cols)
        # Excel's 0 is a number: sold out, not blank. Skipping it would shift the ids of same-named rows below.
        typed_something = typed_something or any(
            _cell(data_row, col) == 0 and not isinstance(_cell(data_row, col), bool) for col, _ in size_cols)
        if total_quantity <= 0 and not problems and not typed_something:
            continue  # a section title

        parsed_row: dict[str, Any] = {
            "Product Name": name,
            "Qty": str(total_quantity),
            "__variants": variants,
            "__layout": "horizontal_size_table",
            "__row_number": row_idx + 1,
        }
        if problems:
            parsed_row["__issue"] = _issue(problems, f"row {row_idx + 1}")
            if len(problems) == 1 and unread_size:
                parsed_row["__unread_size"] = unread_size
        if not name:
            del parsed_row["Product Name"]
        if category:
            parsed_row["Category"] = category
        color = _infer_color(name)
        if color:
            parsed_row["Color"] = color
        rows.append(parsed_row)
    return rows


def _horizontal_size_table_rows_to_dicts_should_stop(row: list[Any], name_col: int) -> bool:
    normalized = [normalize_header(value) for value in row]
    if "inventory" in normalized and not {"itemname", "productname"} & set(normalized):
        return True
    for col, end in _grids_in_row(row, normalized):
        sizes = _grid_sizes(row[:end], col)
        if sizes and (col >= name_col or any(idx == name_col for idx, _ in sizes)):
            return True
    return False

_BLOCK_PRICE_CELL = re.compile(r"^\$\s?(\d[\d,]*(?:\.\d{1,2})?)$")
_NAME_PRICE_SUFFIX = re.compile(r"\s*\$\s?(\d[\d,]*(?:\.\d{1,2})?)\s*$")


def _split_name_price(name: str) -> tuple[str, str | None]:
    """'Pine Hoodie Black $120' -> ('Pine Hoodie Black', '120')."""
    match = _NAME_PRICE_SUFFIX.search(name)
    if not match or not match.string[: match.start()].strip():
        return name, None
    return name[: match.start()].strip(), match.group(1).replace(",", "")


def _find_block_price(
    table_rows: list[list[Any]], first_row_idx: int, header_idx: int, left_bound: int, right_bound: int,
) -> str | None:
    """Card-grid sheets put the price anywhere in the card: under the name or beside it.

    Excel stores "$80" as the number 80 with a currency format, so a bare
    number counts too, unless it is the count right after a "Total" label.
    """
    for row in table_rows[max(0, first_row_idx): header_idx]:
        for col in range(left_bound, right_bound + 1):
            value = row[col] if col < len(row) else None
            match = _BLOCK_PRICE_CELL.match(_non_empty(row, col))
            if match:
                return match.group(1).replace(",", "")
            # Under $10 is far more often a shoe size (7.5) than a price.
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 10:
                if col > 0 and normalize_header(_non_empty(row, col - 1)) == "total":
                    continue
                return f"{value:g}" if float(value).is_integer() else f"{value:.2f}"
    return None


def _warehouse_matrix_rows_to_dicts(
    table_rows: list[list[Any]],
    embedded_images: list[EmbeddedImage],
    guess: bool = False,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    blocks = _matrix_blocks(table_rows, guess)
    cards = []
    for block in blocks:
        left_bound, right_bound = _block_bounds(block, blocks)
        first_row = _card_top(block, blocks)
        found = _find_matrix_product_name(table_rows, block, left_bound, right_bound, first_row)
        cards.append((block, left_bound, right_bound, first_row, found))
    photos = _photos_by_card(embedded_images, [
        (found[1] or first_row + 1, block.bottom + 1, left + 1, right + 1)
        for block, left, right, first_row, found in cards
    ])

    for card_idx, (block, left_bound, right_bound, first_row, found) in enumerate(cards):
        header_idx = block.top - 1
        found_name, product_row_number, product_col_number = found
        first_line = (product_row_number or first_row + 1) - 1
        image_url = _closest_matrix_image(
            photos.get(card_idx, []),
            product_row=first_line + 1,
            product_col=product_col_number or left_bound + 1,
        )
        total_quantity = sum(int(variant["quantity"]) for variant in block.variants)
        problems = list(block.problems)
        typed_total = _typed_total(table_rows, first_row, block, left_bound, right_bound)
        if typed_total and not total_quantity and not problems:
            problems.append(f"The total says {typed_total}, but none of the sizes have a number")
        if not found_name:
            if not total_quantity and not problems and not image_url:
                continue  # an empty card, ready for the next product
            counts = ", ".join(f"{v['size']} {v['quantity']}" for v in block.variants if v["quantity"] and v["size"] != "No size")
            have = f"You have {total_quantity} in stock{f' ({counts})' if counts else ''}" if total_quantity or not image_url else "There's only a photo"
            problems.insert(0, f"This item has no name. {have}")

        name, price = _split_name_price(_compact_text(found_name)) if found_name else ("", None)
        parsed_row: dict[str, Any] = {
            "Product Name": name,
            "Qty": str(total_quantity),
            "__variants": block.variants,
            "__layout": "size_quantity_matrix",
            "__row_number": product_row_number or block.top + 1,
        }
        if product_row_number and product_col_number:
            # Only undo a colour actually joined from another cell, never part of a product name.
            original = _non_empty(table_rows[product_row_number - 1], product_col_number - 1)
            bare, _ = _split_name_price(original)
            if bare != name:
                parsed_row["__legacy_name"] = bare
        if problems:
            where = f"cells {_cell_name(block.top, block.size_col)} to {_cell_name(block.bottom, block.qty_col)}"
            parsed_row["__issue"] = _issue(problems, where)
            if len(problems) == 1 and block.unread_size:
                parsed_row["__unread_size"] = block.unread_size
        if not name:
            del parsed_row["Product Name"]
        if image_url:
            parsed_row["Image URL"] = image_url
        price = price or _find_block_price(table_rows, first_line, header_idx, left_bound, right_bound)
        if price:
            parsed_row["Price"] = price
        category = _infer_category(name)
        if category:
            parsed_row["Category"] = category
        color = _infer_color(str(found_name or ""))
        if color:
            parsed_row["Color"] = color
        rows.append(parsed_row)

    return rows


def _typed_total(
    table_rows: list[list[Any]], first_row: int, block: _SizeBlock, left_bound: int, right_bound: int,
) -> int:
    """The number beside this card's own "Total" label, or 0."""
    for row in table_rows[first_row: block.top]:
        for col in range(left_bound, right_bound + 1):
            if normalize_header(_non_empty(row, col)) == "total":
                count, certain = read_count(_cell(row, col + 1))
                if count and certain:
                    return count
    return 0


def assert_safe_xlsx_archive(content: bytes | str, skip_media: bool = False) -> None:
    """Refuse zip bombs before openpyxl or our own reader inflates anything.

    The declared uncompressed sizes in the central directory are checked; a
    member that lies about its size is still capped because zipfile verifies
    the size/CRC while reading. With ``skip_media`` (photos are never read),
    pictures don't count toward the limits, so a sheet with thousands of
    photos is fine.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(content) if isinstance(content, bytes) else content)
    except zipfile.BadZipFile:
        return  # not a zip at all: nothing to inflate; the parser reports it

    infos = archive.infolist()
    if skip_media:
        infos = [info for info in infos if not info.filename.startswith(MEDIA_PREFIXES)]
    total = sum(info.file_size for info in infos)
    if len(infos) > MAX_XLSX_MEMBERS or total > MAX_XLSX_UNCOMPRESSED_BYTES or any(
        info.file_size > 0 and info.compress_size > 0
        and info.file_size / info.compress_size > MAX_XLSX_COMPRESSION_RATIO
        and info.file_size > 1024 * 1024
        for info in infos
    ):
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Spreadsheet expands to more data than Resqlo can import.",
        )


def _image_data_url(image_bytes: bytes, path: str) -> str | None:
    if len(image_bytes) > MAX_EMBEDDED_IMAGE_BYTES:
        return None

    try:
        from PIL import Image
    except ImportError:
        Image = None

    if Image is not None:
        try:
            with Image.open(io.BytesIO(image_bytes)) as image:
                # Decode a big JPEG straight at reduced size: much less memory and time.
                image.draft("RGB", (MAX_EMBEDDED_IMAGE_DIMENSION, MAX_EMBEDDED_IMAGE_DIMENSION))
                image.thumbnail(
                    (MAX_EMBEDDED_IMAGE_DIMENSION, MAX_EMBEDDED_IMAGE_DIMENSION),
                    Image.Resampling.LANCZOS,
                )
                if image.mode not in {"RGB", "L"}:
                    image = image.convert("RGB")
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=JPEG_THUMBNAIL_QUALITY)
                encoded = base64.b64encode(output.getvalue()).decode("ascii")
                return f"data:image/jpeg;base64,{encoded}"
        except Exception:
            logger.warning("Import: thumbnail conversion failed, using original image", exc_info=True)

    extension = path.rsplit(".", 1)[-1].lower()
    mime = {
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "png": "image/png",
        "webp": "image/webp",
    }.get(extension)
    if not mime:
        return None
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _resolve_xlsx_relationship_path(base_path: str, target: str) -> str:
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_path), target))


XLSX_NS = {
    "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
    "rv": "http://schemas.microsoft.com/office/spreadsheetml/2017/richdata",
    "xlrd": "http://schemas.microsoft.com/office/spreadsheetml/2017/richdata",
}
_CELL_REF = re.compile(r"^([A-Z]+)(\d+)$")


def _col_number(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n


def _rels(archive: zipfile.ZipFile, rels_path: str) -> dict[str, str]:
    try:
        root = ElementTree.fromstring(archive.read(rels_path))
    except KeyError:
        return {}
    return {r.attrib.get("Id"): r.attrib.get("Target") for r in root.findall("rel:Relationship", XLSX_NS)}


def _rels_path(part: str) -> str:
    return posixpath.join(posixpath.dirname(part), "_rels", f"{posixpath.basename(part)}.rels")


class _SheetGrid:
    """Row heights and column widths, to know which cell a picture's middle is on."""

    def __init__(self, archive: zipfile.ZipFile, sheet_path: str):
        self.rows: dict[int, float] = {}
        self.cols: dict[int, float] = {}
        self.row_default, self.col_default = 15.0 * 12700, self._width(8.43)
        with archive.open(sheet_path) as sheet:
            tail = b""
            while chunk := sheet.read(1 << 20):
                data = tail + chunk
                cut = data.rfind(b"<")
                data, tail = data[:cut], data[cut:]
                for tag, raw in re.findall(rb"<(sheetFormatPr|col|row)\s([^>]*)>", data):
                    self._read(tag.decode(), dict(re.findall(r'(\w+)="([^"]*)"', raw.decode("utf-8", "replace"))))

    @staticmethod
    def _width(characters: float) -> float:
        return (characters * 7 + 5) * 9525

    def _read(self, tag: str, at: dict[str, str]) -> None:
        try:
            hidden = at.get("hidden") in {"1", "true"}
            if tag == "sheetFormatPr":
                self.row_default = float(at.get("defaultRowHeight", 15)) * 12700
                self.col_default = self._width(float(at.get("defaultColWidth", 8.43)))
            elif tag == "row" and "r" in at and (hidden or "ht" in at):
                self.rows[int(at["r"])] = 0.0 if hidden else float(at["ht"]) * 12700
            elif tag == "col" and (hidden or "width" in at):
                for col in range(int(at["min"]), min(int(at["max"]), 1000) + 1):
                    self.cols[col] = 0.0 if hidden else self._width(float(at["width"]))
        except (KeyError, ValueError):
            pass

    @staticmethod
    def walk(start: int, distance: float, sizes: dict[int, float], default: float) -> int:
        while distance >= sizes.get(start, default) and start < 1_048_576:
            distance -= sizes.get(start, default)
            start += 1
            if default <= 0 and start > max(sizes, default=0):
                break
        return start


def _marker(anchor: Any, name: str) -> tuple[int, int, int, int] | None:
    """(row, col, row offset, col offset) of a picture corner, counted from 1."""
    marker = anchor.find(f"xdr:{name}", XLSX_NS)
    if marker is None:
        return None
    row, col, row_off, col_off = (
        int(marker.findtext(f"xdr:{key}", default="0", namespaces=XLSX_NS)) for key in ("row", "col", "rowOff", "colOff")
    )
    return row + 1, col + 1, row_off, col_off


def _drawing_picture_anchors(
    archive: zipfile.ZipFile, sheet_path: str,
) -> list[tuple[int, int, str, int, int]]:
    """Pictures floating over the sheet: (row, col, media path, middle row, middle col)."""
    out: list[tuple[int, int, str, int, int]] = []
    grid: _SheetGrid | None = None
    sheet_rels = _rels(archive, _rels_path(sheet_path))
    for target in sheet_rels.values():
        if not target or "drawings/" not in target or target.endswith(".vml"):
            continue
        drawing_path = _resolve_xlsx_relationship_path(sheet_path, target)
        try:
            drawing_root = ElementTree.fromstring(archive.read(drawing_path))
        except KeyError:
            continue
        media = _rels(archive, _rels_path(drawing_path))
        for anchor_name in ("oneCellAnchor", "twoCellAnchor"):
            for anchor in drawing_root.findall(f"xdr:{anchor_name}", XLSX_NS):
                start = _marker(anchor, "from")
                blip = anchor.find(".//a:blip", XLSX_NS)
                if start is None or blip is None:
                    continue
                media_target = media.get(blip.attrib.get(f"{{{XLSX_NS['r']}}}embed"))
                if not media_target:
                    continue
                row, col, row_off, col_off = start
                end, ext = _marker(anchor, "to"), anchor.find("xdr:ext", XLSX_NS)
                middle = (row, col)
                if end:
                    middle = ((row + end[0]) // 2, (col + end[1]) // 2)
                elif ext is not None:
                    grid = grid or _SheetGrid(archive, sheet_path)
                    middle = (
                        grid.walk(row, row_off + int(ext.attrib.get("cy", "0")) / 2, grid.rows, grid.row_default),
                        grid.walk(col, col_off + int(ext.attrib.get("cx", "0")) / 2, grid.cols, grid.col_default),
                    )
                out.append((row, col, _resolve_xlsx_relationship_path(drawing_path, media_target), *middle))
    return out


def _in_cell_picture_anchors(archive: zipfile.ZipFile, sheet_path: str) -> list[tuple[int, int, str, int, int]]:
    """Excel 365 "Place in Cell" pictures: cell vm -> metadata -> rich value -> media."""
    names = set(archive.namelist())
    if "xl/metadata.xml" not in names or "xl/richData/rdrichvalue.xml" not in names:
        return []
    try:
        meta = ElementTree.fromstring(archive.read("xl/metadata.xml"))
        future = [
            int(rvb.attrib.get("i", "-1"))
            for bk in meta.findall("main:futureMetadata/main:bk", XLSX_NS)
            for rvb in bk.iter(f"{{{XLSX_NS['xlrd']}}}rvb")
        ]
        value_meta = [
            int(bk.find("main:rc", XLSX_NS).attrib.get("v", "-1"))
            for bk in meta.findall("main:valueMetadata/main:bk", XLSX_NS)
        ]
        # Which position in a rich value holds the picture's relationship index.
        rel_pos: dict[int, int] = {}
        if "xl/richData/rdrichvaluestructure.xml" in names:
            structs = ElementTree.fromstring(archive.read("xl/richData/rdrichvaluestructure.xml"))
            for s_idx, struct in enumerate(structs.findall("rv:s", XLSX_NS)):
                for k_idx, key in enumerate(struct.findall("rv:k", XLSX_NS)):
                    if key.attrib.get("n") == "_rvRel:LocalImageIdentifier":
                        rel_pos[s_idx] = k_idx
        values: list[int | None] = []
        for rv in ElementTree.fromstring(archive.read("xl/richData/rdrichvalue.xml")).findall("rv:rv", XLSX_NS):
            parts = [v.text or "" for v in rv.findall("rv:v", XLSX_NS)]
            pos = rel_pos.get(int(rv.attrib.get("s", "0")), 0)
            values.append(int(parts[pos]) if pos < len(parts) and parts[pos].isdigit() else None)
        rel_ids = [
            rel.attrib.get(f"{{{XLSX_NS['r']}}}id")
            for rel in ElementTree.fromstring(archive.read("xl/richData/richValueRel.xml"))
            if rel.tag.endswith("rel")
        ]
        rel_targets = _rels(archive, "xl/richData/_rels/richValueRel.xml.rels")
    except (KeyError, ValueError, AttributeError, ElementTree.ParseError):
        return []

    out: list[tuple[int, int, str, int, int]] = []
    with archive.open(sheet_path) as sheet:
        for _, cell in ElementTree.iterparse(sheet):
            if not cell.tag.endswith("}c"):
                continue
            vm = cell.attrib.get("vm")
            ref = _CELL_REF.match(cell.attrib.get("r", ""))
            cell.clear()
            if not vm or not ref:
                continue
            try:
                rel_index = values[future[value_meta[int(vm) - 1]]]
                target = rel_targets.get(rel_ids[rel_index])
            except (IndexError, TypeError, ValueError):
                continue
            if target:
                media = _resolve_xlsx_relationship_path("xl/richData/richValueRel.xml", target)
                row, col = int(ref.group(2)), _col_number(ref.group(1))
                out.append((row, col, media, row, col))
    return out


def _sheet_paths(archive: zipfile.ZipFile) -> list[str]:
    """Worksheet parts in tab order (the same order openpyxl lists them)."""
    try:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        rels = _rels(archive, "xl/_rels/workbook.xml.rels")
    except (KeyError, ElementTree.ParseError):
        return []
    paths: list[str] = []
    for sheet in workbook.findall("main:sheets/main:sheet", XLSX_NS):
        target = rels.get(sheet.attrib.get(f"{{{XLSX_NS['r']}}}id"))
        paths.append(_resolve_xlsx_relationship_path("xl/workbook.xml", target) if target else "")
    return paths


def _first_sheet_path(archive: zipfile.ZipFile) -> str:
    try:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        first = workbook.find("main:sheets/main:sheet", XLSX_NS)
        rid = first.attrib.get(f"{{{XLSX_NS['r']}}}id") if first is not None else None
        target = _rels(archive, "xl/_rels/workbook.xml.rels").get(rid)
        if target:
            return _resolve_xlsx_relationship_path("xl/workbook.xml", target)
    except (KeyError, ElementTree.ParseError):
        pass
    return "xl/worksheets/sheet1.xml"


def _xlsx_first_sheet_images(content: bytes | str, on_progress=None) -> list[EmbeddedImage]:
    return _xlsx_sheet_images(content, 0, on_progress)


def _xlsx_sheet_images(content: bytes | str, sheet_idx: int, on_progress=None) -> list[EmbeddedImage]:
    """Every picture on the first sheet, shrunk to a thumbnail one at a time.

    ``content`` is the file's bytes or its path on disk. ``on_progress(done,
    total)`` is called as pictures are processed.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(content) if isinstance(content, bytes) else content)
    except zipfile.BadZipFile:
        return []
    with archive:
        if sheet_idx == 0:
            sheet_path = _first_sheet_path(archive)
        else:
            paths = _sheet_paths(archive)
            sheet_path = paths[sheet_idx] if sheet_idx < len(paths) else ""
        if sheet_path not in archive.namelist():
            return []
        try:
            anchors = _drawing_picture_anchors(archive, sheet_path) + _in_cell_picture_anchors(archive, sheet_path)
        except ElementTree.ParseError:
            return []

        images: list[EmbeddedImage] = []
        cache: dict[str, str | None] = {}
        for done, (row, col, media_path, center_row, center_col) in enumerate(anchors, start=1):
            if media_path not in cache:
                try:
                    too_big = archive.getinfo(media_path).file_size > MAX_EMBEDDED_IMAGE_BYTES
                    cache[media_path] = None if too_big else _image_data_url(archive.read(media_path), media_path)
                except (KeyError, zipfile.BadZipFile, OSError):
                    cache[media_path] = None  # missing or damaged picture: skip it, keep the row
            if cache[media_path]:
                images.append(EmbeddedImage(row, col, cache[media_path], center_row, center_col))
            if on_progress and (done % 25 == 0 or done == len(anchors)):
                on_progress(done, len(anchors))
        return images


def _attach_row_photos(rows: list[tuple[int, dict[str, Any]]], images: list[EmbeddedImage]) -> None:
    """Give each item row the pictures sitting on that row, left to right."""
    by_row: dict[int, list[EmbeddedImage]] = {}
    for image in images:
        by_row.setdefault(image.row, []).append(image)
    for sheet_row, row in rows:
        photos = sorted(by_row.get(sheet_row, []), key=lambda image: image.col)
        if not photos:
            continue
        # Excel shows an in-cell picture's cell value as #VALUE!; it isn't text.
        for key in [k for k, v in row.items() if v == "#VALUE!"]:
            del row[key]
        # A photo link already in the row wins for the front photo.
        has_link = any(
            looks_like_url(v) for k, v in row.items()
            if "photo" in str(k).lower() or "image" in str(k).lower()
        )
        keys = [k for k in ("Front Photo", "Back Photo") if k not in row]
        if has_link and "Front Photo" in keys:
            keys.remove("Front Photo")
        for key, image in zip(keys, photos):
            row[key] = image.data_url


def _photos_by_card(
    images: list[EmbeddedImage], areas: list[tuple[int, int, int, int]],
) -> dict[int, list[EmbeddedImage]]:
    """Each picture goes to the one card its middle is on, else the card its corner is on.

    People drop a photo roughly on a card; its corner often hangs over the row
    above or starts beside the sizes, so the corner alone picks the wrong card.
    ``areas`` are (first row, last row, first col, last col), counted from 1.
    """
    def card_at(row: int, col: int) -> int | None:
        return next((
            idx for idx, (top, bottom, left, right) in enumerate(areas) if top <= row <= bottom and left <= col <= right
        ), None)

    out: dict[int, list[EmbeddedImage]] = {}
    for image in images:
        card = card_at(image.center_row or image.row, image.center_col or image.col)
        if card is None:
            card = card_at(image.row, image.col)
        if card is not None:
            out.setdefault(card, []).append(image)
    return out


def _closest_matrix_image(images: list[EmbeddedImage], *, product_row: int, product_col: int) -> str | None:
    """Of a card's own pictures, the one nearest its name."""
    if not images:
        return None
    return min(images, key=lambda i: abs(i.row - product_row) * 10 + abs(i.col - product_col)).data_url


def _table_rows_to_dicts(
    table_rows: list[list[Any]],
    embedded_images: list[EmbeddedImage] | None = None,
) -> list[dict[str, Any]]:
    horizontal_rows = _horizontal_size_table_rows_to_dicts(table_rows)
    if horizontal_rows:
        return horizontal_rows

    candidates = [
        (idx, _header_score(row))
        for idx, row in enumerate(table_rows[:25])
        if any(str(value or "").strip() for value in row)
    ]
    best = max(candidates, key=lambda item: item[1]) if candidates else None
    # Name + SKU/qty/price headers: an ordinary sheet, even with title rows on top.
    if not best or best[1] < STRONG_HEADER_SCORE:
        no_headings = not best or best[1] < 3
        matrix_rows = _warehouse_matrix_rows_to_dicts(table_rows, embedded_images or [], no_headings)
        if matrix_rows or _matrix_blocks(table_rows):  # only empty cards: nothing in stock
            return matrix_rows
    if not candidates:
        return []

    header_idx, score = best
    # A short sheet ("Name" only, or "Item, Qty") is fine as long as a column is recognised.
    if score < 3 and not any(resolve_field(value) for value in table_rows[header_idx] if value):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Could not find an inventory header row. Add headers like Product Name, SKU, "
                "Brand, Cost, List Price, Qty, or Image URL."
            ),
        )

    headers = _unique_headers(table_rows[header_idx])
    numbered: list[tuple[int, dict[str, Any]]] = []
    number_cols = {
        idx for idx, header in enumerate(headers)
        if resolve_field(header) in {"quantity", "buy_price", "expected_sell_price", "actual_sell_price"}
    }
    for sheet_row, row in enumerate(table_rows[header_idx + 1:], start=header_idx + 2):
        row = [None if value == UNCALCULATED and idx not in number_cols else value for idx, value in enumerate(row)]
        if not any(value not in (None, "") for value in row):
            continue
        numbered.append((sheet_row, {
            headers[idx]: value
            for idx, value in enumerate(row)
            if idx < len(headers) and value not in (None, "")
        }))
    if embedded_images:
        _attach_row_photos(numbered, embedded_images)
    return [row for _, row in numbered]


def _rows_from_workbook(workbook, images_for, uncalculated_for=lambda idx: []) -> list[dict[str, Any]]:
    """Every tab that holds inventory, not just the first one.

    Warehouse sheets keep one brand per tab, so stopping at the first
    readable tab silently dropped most of the stock and its photos.
    """
    rows: list[dict[str, Any]] = []
    unread: list[dict[str, Any]] = []
    last_error: HTTPException | None = None
    for sheet_idx, sheet in enumerate(workbook.worksheets):
        # Some tools save the wrong sheet size in the file, which would cut rows off.
        sheet.reset_dimensions()
        table_rows = [list(row) for row in sheet.iter_rows(values_only=True)]
        if not any(any(cell not in (None, "") for cell in row) for row in table_rows):
            continue
        for row_idx, col in uncalculated_for(sheet_idx):
            if row_idx < len(table_rows) and _cell(table_rows[row_idx], col) in (None, ""):
                table_rows[row_idx] += [None] * (col + 1 - len(table_rows[row_idx]))
                table_rows[row_idx][col] = UNCALCULATED
        tab = " ".join(sheet.title.split())[:100]
        try:
            found = _table_rows_to_dicts(table_rows, embedded_images=images_for(sheet_idx))
        except HTTPException as exc:
            last_error = exc
            if any(_has_number(cell) for row in table_rows for cell in row):
                unread.append({
                    "Qty": "0", "__tab": tab, "__row_number": 1,
                    "__issue": f'We couldn\'t find any products in the "{tab}" tab, so we left it out.',
                })
            continue
        for row in found:
            if row.get("__issue"):
                row["__issue"] = f'{row["__issue"][:-1]} in the "{tab}" tab.'
            # "LEMON HOODIE" on a tab called SP5DER: the tab says what brand it is.
            if row.get("__variants") or not re.fullmatch(r"\s*sheet\s*\d*\s*", sheet.title, re.I):
                row["__tab"] = tab
        rows.extend(found)
    if not rows and last_error:
        raise last_error
    return rows + unread


def _has_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, (int, float)) or bool(re.fullmatch(r"\s*\d+\s*", str(value or "")))


_FORMULA_WITHOUT_RESULT = re.compile(
    # t="str" with an empty value is a formula that really answered "".
    rb'<c r="([A-Z]+)(\d+)"(?![^>]*t="str")[^>]*>\s*<f(?:[^>]*/>|[^>]*>([^<]*)</f>)\s*(?:<v\s*/>|<v></v>)?\s*</c>'
)


def _uncalculated_cells(content: bytes | str, sheet_idx: int) -> list[tuple[int, int]]:
    """Formulas saved without a result, as (row, column) from 0.

    openpyxl reads them as empty cells, so "=5+3" would quietly become no stock.
    """
    out: list[tuple[int, int]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(content) if isinstance(content, bytes) else content) as archive:
            paths = _sheet_paths(archive)
            path = paths[sheet_idx] if sheet_idx < len(paths) else ""
            if path not in archive.namelist():
                return []
            with archive.open(path) as sheet:
                tail = b""
                while chunk := sheet.read(1 << 20):
                    data = tail + chunk
                    end = 0
                    for match in _FORMULA_WITHOUT_RESULT.finditer(data):
                        end = match.end()
                        if not re.match(rb"(?i)\s*(_xlfn\.)?(IMAGE|HYPERLINK)\(", match.group(3) or b""):
                            out.append((int(match.group(2)) - 1, _col_number(match.group(1).decode()) - 1))
                    tail = data[max(end, len(data) - 65536):]
    except zipfile.BadZipFile:
        return []
    return out


def rows_from_bytes(
    content: bytes, file_format: str, content_type: str | None = None, with_images: bool = True,
) -> list[dict[str, Any]]:
    max_bytes = MAX_XLSX_IMPORT_BYTES if file_format == "xlsx" else MAX_CSV_IMPORT_BYTES
    max_mb = max_bytes // (1024 * 1024)
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Spreadsheet is too large. Import files must be {max_mb} MB or less.",
        )
    _reject_html_download(content, content_type)

    if file_format == "xlsx":
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="XLSX import support is not installed on the server.",
            ) from exc
        # Pictures are read one at a time, each with its own cap, so they don't count here.
        assert_safe_xlsx_archive(content, skip_media=True)

        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            return _rows_from_workbook(
                workbook, lambda idx: _xlsx_sheet_images(content, idx) if with_images else [],
                lambda idx: _uncalculated_cells(content, idx),
            )
        finally:
            workbook.close()

    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Excel on Windows saves "CSV" as Windows-1252, not UTF-8.
        text = content.decode("cp1252", errors="replace")
    return _csv_rows(io.StringIO(text, newline=""))


def csv_rows_from_path(path: str) -> list[dict[str, Any]]:
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            return _csv_rows(handle)
    except UnicodeDecodeError:
        with open(path, encoding="cp1252", errors="replace", newline="") as handle:
            return _csv_rows(handle)


def _csv_rows(handle) -> list[dict[str, Any]]:
    sample = handle.read(2048)
    handle.seek(0)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;	|") if sample.strip() else csv.excel
    except csv.Error:
        dialect = csv.excel
    if getattr(dialect, "delimiter", ",") in {"\r", "\n"}:
        dialect = csv.excel
    # newline="" lets the csv module handle \r\n, \n and old-Mac \r endings (and newlines inside quotes).
    return _table_rows_to_dicts(list(csv.reader(handle, dialect=dialect)))


def xlsx_rows_from_path(path: str, with_images: bool = True, on_progress=None) -> list[dict[str, Any]]:
    """Read an .xlsx straight from disk at any file size.

    Rows stream from the file (openpyxl read-only mode). Pictures are read
    one at a time and kept only as small thumbnails, so memory follows the
    number of items, not the file size.
    """
    with open(path, "rb") as handle:
        _reject_html_download(handle.read(512))
    assert_safe_xlsx_archive(path, skip_media=True)
    from openpyxl import load_workbook

    # A file handle (not the path): openpyxl rejects paths not ending in .xlsx.
    with open(path, "rb") as handle:
        workbook = load_workbook(handle, read_only=True, data_only=True)
        try:
            return _rows_from_workbook(
                workbook, lambda idx: _xlsx_sheet_images(path, idx, on_progress) if with_images else [],
                lambda idx: _uncalculated_cells(path, idx),
            )
        finally:
            workbook.close()


def row_fingerprint(fields: dict[str, Any], seen: dict[str, int], *, tab: str | None = None) -> str:
    """The id a row without a SKU keeps between imports of the same sheet.

    Two cards can carry the same name (one per tab, or a new batch); the
    second one gets its own id instead of overwriting the first one's stock.
    """
    base = "|".join(str(fields.get(name) or "") for name in ("sku", "upc", "name", "size", "color"))
    if tab is not None:  # Cards count repeats within one tab. None reproduces the old id.
        base = f"card:{len(tab)}:{tab}|{base}"
    seen[base] = seen.get(base, 0) + 1
    if seen[base] > 1 and not fields.get("sku") and not fields.get("upc"):
        base = f"{base}|#{seen[base]}"
    digest = hashlib.sha256(base.encode("utf-8")).hexdigest()
    # Keep card ids distinguishable from the old 32 hex digits during migration.
    return "t" + digest[:31] if tab is not None else digest[:32]


def parse_inventory_rows(rows: list[dict[str, Any]]) -> list[ParsedImportRow]:
    parsed_rows: list[ParsedImportRow] = []
    seen: dict[str, int] = {}

    for idx, raw in enumerate(rows, start=2):
        row_number = idx
        raw_row_number = raw.get("__row_number")
        if isinstance(raw_row_number, int):
            row_number = raw_row_number
        mapped: dict[str, Any] = {}
        mapped_priority: dict[str, int] = {}
        custom_attributes: dict[str, Any] = {}
        warnings: list[str] = []
        item_id: str | None = None
        size_breakdown: list[dict[str, Any]] = []

        for header, value in raw.items():
            if header == "__row_number":
                continue
            if value is None or str(value).strip() == "":
                continue
            if str(header).startswith("__"):
                attribute_name = {
                    "__variants": "variants",
                    "__layout": "import_layout",
                    "__tab": "sheet_tab",
                }.get(str(header))
                if attribute_name:
                    custom_attributes[attribute_name] = value
                continue
            value = unescape_cell(value)
            normalized = normalize_header(header)
            if normalized in EXPORT_ONLY_HEADERS:
                if normalized == "id":
                    item_id = str(value).strip()
                elif normalized == "sizebreakdown":
                    size_breakdown = parse_size_breakdown(value)
                continue
            if normalized == "source" and str(value).strip().lower() in VENDORA_SOURCE_VALUES:
                continue
            field = resolve_field(header)
            if not field:
                custom_attributes[normalized or str(header)] = value
                continue
            # A column named exactly like the field ("vendor_name", "name")
            # beats an alias ("source", "description"); otherwise first wins.
            priority = 0 if normalized == normalize_header(field) else 1
            if field in mapped and mapped_priority[field] <= priority:
                continue
            mapped[field] = str(value).strip()
            mapped_priority[field] = priority

        if not mapped.get("name"):
            brand = mapped.get("brand")
            sku = mapped.get("sku") or mapped.get("upc")
            category = mapped.get("category")
            mapped["name"] = " ".join(part for part in [brand, category, sku] if part).strip()

        issue = raw.get("__issue")
        if issue:
            warnings.append(issue)
        if not mapped.get("name") and issue:
            parsed_rows.append(ParsedImportRow(row_number, {}, "", raw, warnings))
            continue
        if not mapped.get("name"):
            warnings.append("Skipped row without item name or usable identifier.")
            parsed_rows.append(ParsedImportRow(row_number, {}, "", raw, warnings))
            continue

        if size_breakdown and not custom_attributes.get("variants") and len(size_breakdown) > 1:
            custom_attributes["variants"] = size_breakdown

        buy_price, w1 = parse_money(mapped.get("buy_price"))
        expected_price, w2 = parse_money(mapped.get("expected_sell_price"))
        actual_price, w3 = parse_money(mapped.get("actual_sell_price"))
        quantity, w4 = parse_quantity(mapped.get("quantity"))
        status_val, w5 = parse_status(mapped.get("status"))
        warnings.extend(w for w in (w1, w2, w3, w4, w5) if w)

        payload: dict[str, Any] = {
            "name": mapped["name"][:255],
            "category": mapped.get("category"),
            "sku": mapped.get("sku"),
            "upc": mapped.get("upc"),
            "size": mapped.get("size"),
            "color": mapped.get("color"),
            "condition": mapped.get("condition"),
            "serial_number": mapped.get("serial_number"),
            "buy_price": buy_price,
            "expected_sell_price": expected_price,
            "actual_sell_price": actual_price,
            "platform": mapped.get("platform"),
            "quantity": quantity,
            "vendor_name": mapped.get("vendor_name"),
            "notes": mapped.get("notes"),
            "status": status_val,
        }

        if mapped.get("brand"):
            custom_attributes["brand"] = mapped["brand"]
        photo_front_url = extract_url(mapped.get("photo_front_url"))
        if photo_front_url:
            payload["photo_front_url"] = photo_front_url
        elif mapped.get("photo_front_url"):
            warnings.append("Ignored photo column because it was not a direct http(s) URL.")
        photo_back_url = extract_url(mapped.get("photo_back_url"))
        if photo_back_url:
            payload["photo_back_url"] = photo_back_url

        if issue:
            custom_attributes.setdefault("import_review", {})["check_count"] = issue
        custom_attributes["import_raw"] = {
            str(k): v for k, v in raw.items() if not str(k).startswith("__") and v not in (None, "")
        }

        if not payload.get("buy_price") and not payload.get("expected_sell_price") and not payload.get("actual_sell_price"):
            warnings.append("Price missing. That's fine for counting stock; it can be added later.")
            custom_attributes.setdefault("import_review", {})["missing_price"] = True
        if not payload.get("size") and not custom_attributes.get("variants"):
            warnings.append("Size missing. Ask the user to confirm the size or mark it one-size.")
            custom_attributes.setdefault("import_review", {})["missing_size"] = True
        if not payload.get("photo_front_url"):
            warnings.append("Photo missing. Ask the user if they want to add a product photo.")
            custom_attributes.setdefault("import_review", {})["missing_photo"] = True

        payload["custom_attributes"] = custom_attributes
        payload = {k: v for k, v in payload.items() if v not in (None, "")}

        tab = raw.get("__tab", "") if raw.get("__variants") else None
        external_id = row_fingerprint(payload, seen, tab=tab)
        parsed_rows.append(ParsedImportRow(row_number, payload, external_id, raw, warnings, item_id))

    return parsed_rows
