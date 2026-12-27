"""Turn any scanned code into an inventory item, under the seller's control.

Order for one scan:
  1. Resqlo label QR (``resqlo:item:<id>``) or permanent id (``RSQ-000128``)
  2. each enabled rule that matches, in the seller's order, looked up as told
  3. the raw code itself, looked up every way (linked code, UPC, SKU,
     serial number)
  4. the Resqlo catalog: a Resqlo code or a box barcode any store has seen,
     matched to this store's item with the same style code and size
Items with stock left win over sold-out ones for the same code.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Iterable, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.barcode import BarcodeRule, ItemBarcode
from app.models.inventory import InventoryItem
from app.models.locations import StockUnit

LABEL_PREFIX = "RESQLO:ITEM:"
UNIT_PREFIX = "RSN-"  # one single unit
CODE_LIMIT = 50  # fits every barcode column (inventory UPC is the narrowest)
MAX_SCAN_LENGTH = 4096  # QR codes can hold whole URLs


def fit_code(code: str, limit: int = CODE_LIMIT) -> str:
    """Shorten an over-long code (a QR holding a URL) to a fixed form.

    Plain truncation would make two URLs that share a beginning collide;
    the hash of the full code keeps every long code distinct, and the same
    code always shortens to the same value so it matches on every scan.
    """
    if len(code) <= limit:
        return code
    import hashlib

    digest = hashlib.sha256(code.encode("utf-8")).hexdigest()[:16].upper()
    return code[: limit - 17] + "H" + digest


def size_key(size: Optional[str]) -> str:
    """How a size is compared everywhere: '10.5 ' and '10.5' are one size."""
    return (size or "").strip().lower()[:50]


def sized_rows(item) -> list[tuple[str, int]]:
    """(size, units) for an item that comes in sizes."""
    raw = (item.custom_attributes or {}).get("variants")
    rows: dict[str, tuple[str, int]] = {}
    for v in raw if isinstance(raw, list) else []:
        size = str(v.get("size") or "").strip() if isinstance(v, dict) else ""
        if size:
            shown, units = rows.get(size_key(size), (size, 0))
            rows[size_key(size)] = (shown, units + max(0, int(v.get("quantity") or 0)))
    return list(rows.values())


def clean_code(raw: str) -> str:
    """Trim scanner noise (whitespace, control chars) and fold case."""
    return fit_code("".join(ch for ch in raw.strip() if ch.isprintable() and not ch.isspace()).upper())


def rule_matches(rule: BarcodeRule, code: str) -> bool:
    if not rule.enabled:
        return False
    if rule.prefix and not code.startswith(rule.prefix.upper()):
        return False
    if rule.suffix and not code.endswith(rule.suffix.upper()):
        return False
    if rule.min_length and len(code) < rule.min_length:
        return False
    if rule.max_length and len(code) > rule.max_length:
        return False
    return bool(rule.prefix or rule.suffix or rule.min_length or rule.max_length)


def apply_rule(rule: BarcodeRule, code: str) -> str:
    out = code
    if rule.prefix and rule.strip_prefix:
        out = out[len(rule.prefix):]
    if rule.suffix and rule.strip_suffix and out.endswith(rule.suffix.upper()):
        out = out[: len(out) - len(rule.suffix)]
    if rule.slice_start:
        start = rule.slice_start - 1
        out = out[start: start + rule.slice_length] if rule.slice_length else out[start:]
    elif rule.slice_length:
        out = out[: rule.slice_length]
    return out


@dataclass
class Candidate:
    code: str
    field: str  # auto | sku | upc | linked
    rule: Optional[BarcodeRule] = None


def candidates(raw: str, rules: Iterable[BarcodeRule]) -> list[Candidate]:
    code = clean_code(raw)
    out: list[Candidate] = []
    for rule in rules:
        if rule_matches(rule, code):
            transformed = apply_rule(rule, code)
            if transformed:
                out.append(Candidate(transformed, rule.lookup_field, rule))
    out.append(Candidate(code, "auto"))
    return out


def upc_variants(code: str) -> set[str]:
    variants = {code}
    if code.isdigit():
        variants.add(f"0{code}")
        if code.startswith("0") and len(code) > 1:
            variants.add(code[1:])
    return variants


def _live(db: Session, user_id):
    return db.query(InventoryItem).filter(
        InventoryItem.user_id == user_id, InventoryItem.deleted_at.is_(None)
    )


def _best(query) -> Optional[InventoryItem]:
    # Prefer an item that can still be sold, then the newest.
    return query.order_by((InventoryItem.quantity > 0).desc(), InventoryItem.created_at.desc()).first()


def find_item(db: Session, user_id, code: str, field: str) -> tuple[Optional[InventoryItem], Optional[str]]:
    if field in ("auto", "linked"):
        links = db.query(ItemBarcode).filter(
            ItemBarcode.user_id == user_id, ItemBarcode.code.in_(sorted(upc_variants(code)))).all()
        for link in sorted(links, key=lambda x: x.code != code):
            item = _live(db, user_id).filter(InventoryItem.id == link.inventory_item_id).first()
            if item:
                return item, "linked"
    if field in ("auto", "upc"):
        item = _best(_live(db, user_id).filter(InventoryItem.upc.in_(sorted(upc_variants(code)))))
        if item:
            return item, "upc"
    if field in ("auto", "sku"):
        item = _best(_live(db, user_id).filter(func.upper(InventoryItem.sku) == code))
        if item:
            return item, "sku"
    if field == "auto":
        item = _best(_live(db, user_id).filter(func.upper(InventoryItem.serial_number) == code))
        if item:
            return item, "serial"
    return None, None


@dataclass
class Resolution:
    code: str
    item: Optional[InventoryItem]
    matched_by: Optional[str]  # label | resqlo_id | linked | upc | sku | serial | catalog | None
    rule_name: Optional[str]
    size: Optional[str] = None  # which size of the item, when the code says
    unit: Optional[StockUnit] = None  # the one physical unit, when its own sticker was scanned


def scanned_size(db: Session, item: InventoryItem, code: str, matched_by: Optional[str]) -> Optional[str]:
    """The size this code was printed for. A label made before the item had sizes means the size it had then."""
    if matched_by == "label":
        code = item.rsq_code or code
    rows = db.query(ItemBarcode).filter(
        ItemBarcode.inventory_item_id == item.id, ItemBarcode.code.in_(sorted(upc_variants(code))),
        ItemBarcode.size_key != "").all()
    row = min(rows, key=lambda x: x.code != code, default=None)
    if row is None:
        return None
    return shown_size(item, row.size_key)


def shown_size(item: InventoryItem, key: str) -> Optional[str]:
    return next((size for size, _ in sized_rows(item) if size_key(size) == key), key.upper()) or None


def user_rules(db: Session, user_id) -> list[BarcodeRule]:
    return (
        db.query(BarcodeRule)
        .filter_by(user_id=user_id)
        .order_by(BarcodeRule.position, BarcodeRule.created_at)
        .all()
    )


def resolve(db: Session, user_id, raw: str) -> Resolution:
    found = _resolve(db, user_id, raw)
    if found.unit:
        found.size = shown_size(found.item, found.unit.size_key)
    elif found.item:
        found.size = scanned_size(db, found.item, found.code, found.matched_by)
    return found


def _own_label(db: Session, user_id, code: str) -> Optional[InventoryItem]:
    """An identifier printed on one of our labels. Seller rules never reinterpret it."""
    link = db.query(ItemBarcode).filter_by(user_id=user_id, code=code, is_identifier=True).first()
    item = _live(db, user_id).filter(InventoryItem.id == link.inventory_item_id).first() if link else None
    if item and not link.size_key and not item.quantity:
        # A plain SKU shared with a newer item: the one still in stock is the one in hand.
        return _best(_live(db, user_id).filter(func.upper(InventoryItem.sku) == code)) or item
    return item


def _resolve(db: Session, user_id, raw: str) -> Resolution:
    code = clean_code(raw)
    if code.startswith(LABEL_PREFIX):
        try:
            item_id = uuid.UUID(code[len(LABEL_PREFIX):])
        except ValueError:
            item_id = None
        item = _live(db, user_id).filter(InventoryItem.id == item_id).first() if item_id else None
        return Resolution(code, item, "label" if item else None, None)

    if code.startswith(UNIT_PREFIX):
        unit = db.query(StockUnit).filter_by(user_id=user_id, code=code).first()
        item = _live(db, user_id).filter(InventoryItem.id == unit.item_id).first() if unit else None
        if item:
            return Resolution(code, item, "unit", None, unit=unit)

    if code.startswith("RSQ-"):
        item = _live(db, user_id).filter(InventoryItem.rsq_code == code).first()
        if item:
            return Resolution(code, item, "resqlo_id", None)

    item = _own_label(db, user_id, code)
    if item:
        return Resolution(code, item, "linked", None)

    for cand in candidates(code, user_rules(db, user_id)):
        item, how = find_item(db, user_id, cand.code, cand.field)
        if item:
            return Resolution(cand.code, item, how, cand.rule.name if cand.rule else None)

    from app.services import catalog  # avoids an import cycle

    product = catalog.find(db, code)
    if product:
        matches = catalog.items_for_product(db, user_id, product)
        if matches:
            return Resolution(code, matches[0], "catalog", None)
    return Resolution(code, None, None, None)
