"""CSV export service — canonical worksheet format.

Export columns match the spreadsheet import template so merchants can
round-trip: export → edit → re-import without column remapping.
"""
import csv
import io

from sqlalchemy import case
from sqlalchemy.orm import Session

from app.models.inventory import InventoryItem
from app.models.transaction import Transaction


# Canonical worksheet column order for inventory export / import template.
# Changing this list is a breaking change — keep in sync with IMPORT_HEADER_MAP
# in services/inventory_import.py.
INVENTORY_EXPORT_COLUMNS = [
    "id", "name", "category", "sku", "upc", "size", "color", "condition",
    "quantity", "buy_price", "expected_sell_price", "actual_sell_price",
    "status", "platform", "vendor_name", "notes",
    "photo_front_url", "photo_back_url", "front_image_formula", "back_image_formula",
    "size_breakdown",
    "source", "external_id",
    "created_at", "updated_at",
]

# Cells a spreadsheet app would evaluate as a formula (CSV/formula injection).
_FORMULA_PREFIXES = ("=", "+", "-", "@", chr(9), chr(13))


def safe_cell(value):
    """Neutralise user text that Excel/Sheets would run as a formula.

    A leading apostrophe makes the cell literal text; the importer strips it
    again so values round-trip unchanged. Non-strings pass through.
    """
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


WAREHOUSE_PRODUCTS_PER_ROW = 2
WAREHOUSE_PRODUCT_WIDTH = 4


def _image_formula(url: str) -> str:
    if not url:
        return ""
    escaped = url.replace('"', '""')
    return f'=IMAGE("{escaped}")'


def _size_breakdown(item: InventoryItem) -> str:
    attrs = item.custom_attributes or {}
    variants = attrs.get("variants")
    if isinstance(variants, list) and variants:
        parts: list[str] = []
        for variant in variants:
            if not isinstance(variant, dict):
                continue
            size = str(variant.get("size") or "").strip()
            quantity = variant.get("quantity")
            if not size:
                continue
            try:
                qty_int = int(quantity)
            except (TypeError, ValueError):
                qty_int = 0
            parts.append(f"{size} ({qty_int})")
        if parts:
            return "; ".join(parts)

    if item.size:
        return f"{item.size} ({item.quantity})"
    return ""


def _variant_rows(item: InventoryItem) -> list[tuple[str, int]]:
    attrs = item.custom_attributes or {}
    variants = attrs.get("variants")
    rows: list[tuple[str, int]] = []
    if isinstance(variants, list):
        for variant in variants:
            if not isinstance(variant, dict):
                continue
            size = str(variant.get("size") or "").strip()
            if not size:
                continue
            try:
                quantity = int(variant.get("quantity") or 0)
            except (TypeError, ValueError):
                quantity = 0
            rows.append((size, max(0, quantity)))
    if rows:
        return rows
    return [(item.size or "OS", max(0, int(item.quantity or 0)))]


def _with_photo_links(db: Session, user_id) -> list[tuple[InventoryItem, dict[str, str]]]:
    """Items with the web links of their photos. A photo stored in the app is far too big
    for a spreadsheet cell; the Excel export carries those as real pictures."""
    def link(column):
        return case((column.like("http%"), column))

    rows = (
        db.query(InventoryItem, link(InventoryItem.photo_front_url), link(InventoryItem.photo_back_url))
        .filter(InventoryItem.user_id == user_id, InventoryItem.deleted_at.is_(None))
        .order_by(InventoryItem.created_at.desc())
    )
    out = []
    for item, front, back in rows:
        old = item.custom_attributes or {}
        links = {key: value or old.get(key) or "" for key, value in (("photo_front", front), ("photo_back", back))}
        out.append((item, {key: "" if value.startswith("data:") else value for key, value in links.items()}))
    return out


def export_inventory_csv(db: Session, user_id) -> str:
    """Export all active inventory items as a canonical worksheet CSV.

    The header row matches the import template so the file can be
    edited and re-imported without remapping columns.
    """
    items = _with_photo_links(db, user_id)

    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow(INVENTORY_EXPORT_COLUMNS)

    for item, links in items:
        photo_front_url, photo_back_url = links["photo_front"], links["photo_back"]
        writer.writerow([
            str(item.id),
            safe_cell(item.name),
            safe_cell(item.category or ""),
            safe_cell(item.sku or ""),
            safe_cell(item.upc or ""),
            safe_cell(item.size or ""),
            safe_cell(item.color or ""),
            safe_cell(item.condition or ""),
            item.quantity,
            str(item.buy_price) if item.buy_price is not None else "",
            str(item.expected_sell_price) if item.expected_sell_price is not None else "",
            str(item.actual_sell_price) if item.actual_sell_price is not None else "",
            item.status,
            safe_cell(item.platform or ""),
            safe_cell(item.vendor_name or ""),
            safe_cell(item.notes or ""),
            photo_front_url,
            photo_back_url,
            _image_formula(photo_front_url),
            _image_formula(photo_back_url),
            _size_breakdown(item),
            item.source or "",
            safe_cell(item.external_id or ""),
            item.created_at.isoformat() if item.created_at else "",
            item.updated_at.isoformat() if item.updated_at else "",
        ])

    return output.getvalue()


def export_inventory_warehouse_csv(db: Session, user_id) -> str:
    """Export inventory in the warehouse Size/QTY matrix layout.

    This mirrors the reseller worksheet shape the importer understands: product
    name above a compact Size/QTY grid, with products arranged side-by-side.
    """
    items = _with_photo_links(db, user_id)

    output = io.StringIO()
    writer = csv.writer(output)

    if not items:
        writer.writerow(["Product Name", "", "", "", "Product Name", "", ""])
        writer.writerow(["Size", "QTY", "", "", "Size", "QTY", ""])
        return output.getvalue()

    for group_start in range(0, len(items), WAREHOUSE_PRODUCTS_PER_ROW):
        group = items[group_start:group_start + WAREHOUSE_PRODUCTS_PER_ROW]
        max_variants = max(len(_variant_rows(item)) for item, _links in group)
        row_width = WAREHOUSE_PRODUCTS_PER_ROW * WAREHOUSE_PRODUCT_WIDTH - 1

        title_row = [""] * row_width
        header_row = [""] * row_width

        for idx, (item, _links) in enumerate(group):
            col = idx * WAREHOUSE_PRODUCT_WIDTH
            title_row[col] = safe_cell(item.name)
            header_row[col] = "Size"
            header_row[col + 1] = "QTY"

        writer.writerow(title_row)
        writer.writerow(header_row)

        variant_cache = [_variant_rows(item) for item, _links in group]
        for row_idx in range(max_variants):
            row = [""] * row_width
            for idx, variants in enumerate(variant_cache):
                if row_idx >= len(variants):
                    continue
                col = idx * WAREHOUSE_PRODUCT_WIDTH
                size, quantity = variants[row_idx]
                row[col] = safe_cell(size)
                row[col + 1] = quantity
            writer.writerow(row)

        image_row = [""] * row_width
        for idx, (_item, links) in enumerate(group):
            photo_front_url = links["photo_front"]
            if not photo_front_url:
                continue
            col = idx * WAREHOUSE_PRODUCT_WIDTH
            image_row[col] = "Image URL"
            image_row[col + 1] = photo_front_url
        if any(image_row):
            writer.writerow(image_row)

        writer.writerow([])

    return output.getvalue()


def export_transactions_csv(db: Session, user_id) -> str:
    """Export all transactions as CSV string."""
    txns = (
        db.query(Transaction, InventoryItem.name)
        .outerjoin(InventoryItem, InventoryItem.id == Transaction.item_id)
        .filter(Transaction.user_id == user_id)
        .order_by(Transaction.created_at.desc())
        .all()
    )

    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow([
        "Date", "Method", "Status", "Gross Amount", "Fee",
        "Net Amount", "Quantity", "Is Refund", "Invoice ID", "Item ID", "Notes",
        "Item", "Size", "Sales Tax", "Discount", "Cost",
    ])

    for txn, item_name in txns:
        writer.writerow([
            txn.created_at.isoformat() if txn.created_at else "",
            txn.method,
            txn.status,
            str(txn.gross_amount),
            str(txn.fee_amount),
            str(txn.net_amount),
            txn.quantity,
            "Yes" if txn.is_refund else "No",
            str(txn.invoice_id) if txn.invoice_id else "",
            str(txn.item_id) if txn.item_id else "",
            safe_cell(txn.notes or ""),
            safe_cell(item_name or ""),
            safe_cell(txn.variant_size or ""),
            str(txn.tax_amount or "0.00"),
            str(txn.discount_amount or "0.00"),
            "" if txn.cost_amount is None else str(txn.cost_amount),
        ])

    return output.getvalue()
