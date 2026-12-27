"""Price labels / hang tags as a printable PDF.

Layouts
-------
- ``thermal``: one 2.25" x 1.25" label per page — Rollo, Dymo, Zebra and
  Brother label printers via AirPrint / the share sheet.
- ``large``: one 3" x 2" label per page.
- ``sheet``: US Letter, Avery 5160/8160 (3 x 10, 2.625" x 1").

Each label shows the name, size/condition, the price large, and a QR code
(``resqlo:item:<id>``) that the Quick Sale scanner adds to the cart. QR stays
crisp at thermal-printer resolution, where a linear barcode of a UPC would
need bars thinner than one printer dot.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable, Literal, Optional

import segno
from fpdf import FPDF

from app.models.inventory import InventoryItem

from app.services.code128 import encode

Layout = Literal["thermal", "large", "sheet"]
MAX_LABELS = 600
QR_PREFIX = "resqlo:item:"


@dataclass(frozen=True)
class Label:
    name: str
    detail: str
    price: str
    qr: str
    code: Optional[str] = None  # human-readable UPC/SKU beside the QR


def _latin1(text: str) -> str:
    """Core PDF fonts are Latin-1; swap the usual offenders, drop the rest."""
    for bad, good in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'),
                      ("–", "-"), ("—", "-"), ("×", "x")):
        text = text.replace(bad, good)
    return text.encode("latin-1", "ignore").decode("latin-1").strip()


def printed_code(item: InventoryItem) -> Optional[str]:
    """UPC, else SKU, as short printable text."""
    for raw in (item.upc, item.sku):
        if raw and raw.strip():
            return _latin1(raw.strip())[:24] or None
    return None


def label_for(item: InventoryItem, size: Optional[str] = None, code: Optional[str] = None) -> Label:
    """``size`` and ``code`` name one size of an item that comes in several."""
    price = item.expected_sell_price
    size = size or item.size
    detail = " - ".join(p for p in (f"Size {size}" if size else "", item.condition or "") if p)
    return Label(
        name=_latin1(item.name or "Item") or "Item",
        detail=_latin1(detail),
        price=f"${Decimal(price):,.2f}" if price is not None else "",
        qr=code or f"{QR_PREFIX}{item.id}",
        code=code or printed_code(item),
    )


def expand(items: Iterable[InventoryItem], per_unit: bool, make=label_for, sizes: Optional[dict] = None,
           limit: Optional[int] = MAX_LABELS) -> list:
    """One label per item or unit. ``sizes`` maps an item id to its (size, units, identifier) rows in stock."""
    labels = []
    for item in items:
        for size, quantity, code in (sizes or {}).get(item.id) or [(None, item.quantity, None)]:
            labels.extend([make(item, size, code)] * (max(1, quantity or 1) if per_unit else 1))
    return labels[:limit]


def _qr(pdf: FPDF, data: str, x: float, y: float, side: float) -> None:
    """Vector QR: one filled run per row of dark modules (no images, prints sharp)."""
    matrix = [list(row) for row in segno.make_qr(data, error="m").matrix_iter(scale=1, border=0)]
    cell = side / len(matrix)
    pdf.set_fill_color(0, 0, 0)
    for r, row in enumerate(matrix):
        c = 0
        while c < len(row):
            if row[c]:
                start = c
                while c < len(row) and row[c]:
                    c += 1
                pdf.rect(x + start * cell, y + r * cell, (c - start) * cell, cell, style="F")
            else:
                c += 1


def _draw(pdf: FPDF, label: Label, x: float, y: float, w: float, h: float) -> None:
    pad = 0.08
    pdf.set_xy(x + pad, y + pad)
    pdf.set_font("Helvetica", "B", 9)
    pdf.multi_cell(w - 2 * pad, 0.15, label.name, align="L", max_line_height=0.15, new_x="LEFT", new_y="NEXT")
    if pdf.get_y() > y + pad + 0.32:  # two lines of name at most
        pdf.set_y(y + pad + 0.32)
    if label.detail:
        pdf.set_x(x + pad)
        pdf.set_font("Helvetica", "", 7)
        pdf.cell(w - 2 * pad, 0.13, label.detail)
    side = 0.5 if h >= 1.2 else 0.36
    qx, qy = x + pad, y + h - pad - side
    _qr(pdf, label.qr, qx, qy, side)
    if label.code:
        pdf.set_font("Helvetica", "", 6)
        pdf.set_xy(qx + side + 0.05, y + h - pad - 0.1)
        pdf.cell(0.8, 0.1, label.code)
    if label.price:
        pdf.set_font("Helvetica", "B", 16)
        pdf.set_xy(x + pad, y + h - pad - 0.42)
        pdf.cell(w - 2 * pad, 0.3, label.price, align="R")


@dataclass(frozen=True)
class InventoryLabel:
    name: str
    rsq_code: str
    qr: str
    sku: Optional[str] = None
    size: Optional[str] = None
    color: Optional[str] = None
    location: Optional[str] = None


def inventory_label_for(item: InventoryItem, size: Optional[str] = None, code: Optional[str] = None) -> InventoryLabel:
    if code:
        return InventoryLabel(item.name or "Item", code, code, item.sku, size, item.color)
    if not item.rsq_code:
        raise ValueError("Missing Resqlo ID")
    return InventoryLabel(item.name or "Item", item.rsq_code, f"{QR_PREFIX}{item.id}",
                          item.sku, item.size, item.color, getattr(item, "location", None))


@dataclass(frozen=True)
class LocationLabel:
    code: str
    name: Optional[str]
    barcode: str


def _bar_rects(value, x, y, w, height):
    """Bars on whole printer dots with quiet zones. ValueError when they can't fit."""
    widths = encode(value)
    modules = sum(widths)
    dots = min(4, int(w * 203 / (modules + 20)))
    if dots < 2:
        raise ValueError("Barcode too wide for label")
    unit = dots / 203
    left = round((x + (w - modules * unit) / 2) * 203) / 203
    out = []
    for i, width in enumerate(widths):
        if i % 2 == 0:
            out.append((left, y, width * unit, height))
        left += width * unit
    return out


def _bars(pdf, value, x, y, w, height):
    for rect in _bar_rects(value, x, y, w, height):
        pdf.rect(*rect, style="F")


# ─── Variant labels ──────────────────────────────────────────────────────────
# One list of rectangles and text drives both the PDF and the preview on the
# phone, so what the seller sees is what comes out of the printer.

@dataclass(frozen=True)
class VariantLabel:
    code: str
    name: str = ""
    variant: str = ""
    price: str = ""
    show_code: bool = True


def variant_label(item: InventoryItem, size: Optional[str], code: str, show) -> VariantLabel:
    size = size or item.size
    detail = " / ".join(p for p in (f"Size {size}" if size else "", item.color or "") if p)
    price = item.expected_sell_price
    return VariantLabel(
        code=code,
        name=item.name if "name" in show else "",
        variant=detail if "variant" in show else "",
        price=f"${price:,.2f}" if "price" in show and price is not None else "",
        show_code="code" in show,
    )


def _qr_rects(data, x, y, side):
    matrix = [list(row) for row in segno.make_qr(data, error="m").matrix_iter(scale=1, border=0)]
    cell = max(1, int(side * 203 / len(matrix))) / 203  # whole printer dots
    x += side - cell * len(matrix)
    out = []
    for r, row in enumerate(matrix):
        c = 0
        while c < len(row):
            start = c
            while c < len(row) and bool(row[c]) == bool(row[start]):
                c += 1
            if row[start]:
                out.append((x + start * cell, y + r * cell, (c - start) * cell, cell))
    return out


_ruler: Optional[FPDF] = None


def _width(text, size, bold):
    global _ruler
    if _ruler is None:
        _ruler = FPDF(unit="in")
    _ruler.set_font("Helvetica", "B" if bold else "", size)
    return _ruler.get_string_width(text)


def _wrap(text, size, bold, w, lines):
    """Whole words on up to ``lines`` lines, cut only when there is no room."""
    out, words = [], " ".join(_latin1(text).split()).split(" ")
    while words and words[0] and len(out) < lines:
        line = words.pop(0)
        while words and _width(f"{line} {words[0]}", size, bold) <= w:
            line += " " + words.pop(0)
        while _width(line, size, bold) > w:
            line = line[:-1]
        out.append(line)
    return out


def variant_ops(label: VariantLabel, w: float, h: float) -> list[dict]:
    pad = 0.07
    ops = []

    def text(value, x, y, size, bold=False, center=False):
        width = _width(value, size, bold)
        ops.append({"text": value, "x": x + ((w - 2 * pad - width) / 2 if center else 0), "y": y,
                    "size": size, "bold": bold, "w": width})

    code = _latin1(label.code)
    bottom = h - pad
    if label.show_code and code:
        size = min(9 * max(1.0, h / 1.25), 14)
        while _width(code, size, True) > w - 2 * pad:
            size -= 0.25
        text(code, pad, bottom, size, True, True)
        bottom -= size / 72 + 0.03
    try:
        height = 0.26 * h
        ops += [{"x": a, "y": b, "w": c, "h": d} for a, b, c, d in _bar_rects(label.code, 0, bottom - height, w, height)]
        bottom -= height + 0.06
    except ValueError:
        pass  # too long for bars at this width: the QR alone carries the code, larger
    side = min(bottom - pad, 0.42 * w)
    ops += [{"x": a, "y": b, "w": c, "h": d} for a, b, c, d in _qr_rects(label.code, w - pad - side, pad, side)]
    room = w - side - 3 * pad
    rows = [r for r in (("name", 2.3), ("variant", 1.15), ("price", 1.7)) if getattr(label, r[0])]
    if rows:
        size = min(16.0, (bottom - pad) * 72 / sum(lines for _, lines in rows))
        y = pad
        for kind, _ in rows:
            value = getattr(label, kind)
            big = size * (1.45 if kind == "price" else 1)
            if kind == "name":  # smaller before shorter, down to what still reads
                lines = _wrap(value, big, True, room, 2)
                while big > 7 and " ".join(lines) != " ".join(_latin1(value).split()):
                    big -= 0.5
                    lines = _wrap(value, big, True, room, 2)
            else:  # never cut a size or a price short
                lines = [" ".join(_latin1(value).split())]
                while big > 1 and _width(lines[0], big, kind == "price") > room:
                    big -= 0.25
            for line in lines:
                y += big * 1.12 / 72
                text(line, pad, y - big * 0.22 / 72, big, kind != "variant")
    return ops


def _variant(pdf, label, x, y, w, h):
    for op in variant_ops(label, w, h):
        if "text" in op:
            pdf.set_font("Helvetica", "B" if op["bold"] else "", op["size"])
            pdf.text(x + op["x"], y + op["y"], op["text"])
        else:
            pdf.rect(x + op["x"], y + op["y"], op["w"], op["h"], style="F")


def build_variant_labels_pdf(labels: list[VariantLabel], w: float, h: float, sheet: bool = False) -> bytes:
    return _build(labels, "sheet" if sheet else "roll", _variant, "Resqlo labels", (w, h))


def _line(pdf, value, x, y, w, size, bold=False, center=False):
    pdf.set_font("Helvetica", "B" if bold else "", size)
    full = " ".join(_latin1(value or "").split())
    text = full[:200]
    while text and pdf.get_string_width(text) > w:
        text = text[:-1]
    if len(text) < len(full) and full[len(text)] != " " and " " in text:
        text = text.rsplit(" ", 1)[0]
    offset = (w - pdf.get_string_width(text)) / 2 if center else 0
    pdf.text(x + offset, y, text)
    return text


def _inventory(pdf, label, x, y, w, h):
    side = {1: 0.41, 1.25: 0.55, 2: 0.78}[h]
    _qr(pdf, label.qr, x + w - side - 0.08, y + 0.07, side)
    width = w - side - 0.25
    step = side / 4
    size = {1: 7, 1.25: 9, 2: 13}[h]
    name = " ".join(_latin1(label.name).split())
    left = x + 0.06
    first = _line(pdf, name, left, y + step, width, size, True)
    _line(pdf, name[len(first):], left, y + 2 * step, width, size, True)
    _line(pdf, label.sku, left, y + 3 * step, width, size - 1)
    detail = " / ".join(v for v in (label.size, label.color, label.location) if v)
    _line(pdf, detail, left, y + side, width, size - 1)
    try:
        _bars(pdf, label.rsq_code, x, y + side + 0.14, w, h - side - 0.32)
    except ValueError:
        pass  # a long size code: the QR carries it
    _line(pdf, label.rsq_code, x, y + h - 0.05, w, 9, True, True)


def _location(pdf, label, x, y, w, h):
    size = int(25 * h)
    pdf.set_font("Helvetica", "B", size)
    width = pdf.get_string_width(_latin1(label.code))
    if width > w - 0.12:
        size = max(6, int(size * (w - 0.12) / width))
    _line(pdf, label.code, x + 0.06, y + h * 0.35, w - 0.12, size, True, True)
    _line(pdf, label.name, x + 0.06, y + h * 0.55, w - 0.12, 9, False, True)
    _bars(pdf, label.barcode, x, y + h * 0.64, w, h * 0.3)


def _build(labels, layout, draw, title, size=None):
    if layout != "sheet":
        w, h = size or ((3, 2) if layout == "large" else (2.25, 1.25))
        pdf = FPDF(unit="in", format=(w, h))
    else:
        w, h = 2.625, 1.0
        pdf = FPDF(unit="in", format="letter")
    pdf.set_auto_page_break(False)
    pdf.set_margins(0, 0)
    pdf.set_title(title)
    if layout != "sheet":
        for label in labels:
            pdf.add_page()
            draw(pdf, label, 0, 0, w, h)
    else:
        cols, rows, left, top, gap = 3, 10, 0.1875, 0.5, 0.125
        for index, label in enumerate(labels):
            slot = index % (cols * rows)
            if slot == 0:
                pdf.add_page()
            draw(pdf, label, left + (slot % cols) * (w + gap), top + (slot // cols) * h, w, h)
    if not labels:
        pdf.add_page()
    return bytes(pdf.output())


def build_labels_pdf(labels: list[Label], layout: Layout) -> bytes:
    return _build(labels, layout, _draw, "Resqlo price labels")


def build_inventory_labels_pdf(labels: list[InventoryLabel], layout: Layout) -> bytes:
    return _build(labels[:MAX_LABELS], layout, _inventory, "Resqlo inventory labels")


def build_location_labels_pdf(labels: list[LocationLabel], layout: Layout) -> bytes:
    return _build(labels[:MAX_LABELS], layout, _location, "Resqlo location labels")
