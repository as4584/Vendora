"""Sellable variants: one permanent identifier per size, restocking and labels.

A variant is a size in ``custom_attributes.variants``, or the whole item when it
has no sizes. Its identifier is an ``ItemBarcode`` row, so it is unique in the
business, survives edits and imports, and every scanner already understands it.
Contract: docs/features/INVENTORY_INTELLIGENCE.md
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.models.barcode import ItemBarcode
from app.models.inventory import InventoryItem
from app.models.locations import StockMovement
from app.services import barcode_rules, stock_locations as stock, units
from app.services.barcode_rules import size_key, sized_rows
from app.services.inventory import deduct_stock, restore_stock

CLOSED = ("shipped", "paid", "archived")
RESERVED = ("RSQ-", "RQ-", barcode_rules.UNIT_PREFIX, stock.LOCATION_PREFIX, "RESQLO:")
MAX_CODE = 40
KEEP_DELETED = timedelta(days=30)
MAX_SIZES = 200


@dataclass
class Variant:
    size: Optional[str]
    quantity: int
    identifier: str
    codes: list[str] = field(default_factory=list)


def _codes(db: Session, item: InventoryItem) -> list[ItemBarcode]:
    return db.query(ItemBarcode).filter_by(inventory_item_id=item.id).order_by(
        ItemBarcode.created_at, ItemBarcode.code).all()


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=409, detail=message)


def _gone_for_good(item: InventoryItem) -> bool:
    """A deleted item can be brought back for 30 days, and its stickers must still be its own."""
    return item.deleted_at is not None and item.deleted_at < datetime.now(timezone.utc) - KEEP_DELETED


def _taken(db: Session, item: InventoryItem, code: str, made_up: bool = False) -> Optional[str]:
    """The name of another item that already answers to this code. A code we make up also stays
    clear of deleted items; the seller's own barcode may move on to the item that replaced one."""
    link = db.query(ItemBarcode).filter_by(user_id=item.user_id, code=code).first()
    if link and link.inventory_item_id != item.id:
        owner = db.get(InventoryItem, link.inventory_item_id)
        if owner.deleted_at is None or made_up and not _gone_for_good(owner):
            return owner.name
    other = db.query(InventoryItem.name).filter(
        InventoryItem.user_id == item.user_id, InventoryItem.deleted_at.is_(None), InventoryItem.id != item.id,
        or_(func.upper(InventoryItem.sku) == code, InventoryItem.upc.in_(sorted(barcode_rules.upc_variants(code))),
            func.upper(InventoryItem.serial_number) == code),
    ).first()
    return other[0] if other else None


def _save(db: Session, item: InventoryItem, key: str, code: str) -> bool:
    """False when someone else took the code at the same moment."""
    try:
        with db.begin_nested():
            old = db.query(ItemBarcode).filter_by(user_id=item.user_id, code=code).first()
            if old and old.inventory_item_id != item.id:  # its item was deleted
                db.delete(old)
                db.flush()
                old = None
            # Labels already printed with the previous identifier keep scanning.
            db.query(ItemBarcode).filter_by(inventory_item_id=item.id, size_key=key, is_identifier=True).update(
                {"is_identifier": False})
            if old:
                old.size_key, old.is_identifier = key, True
            else:
                db.add(ItemBarcode(user_id=item.user_id, inventory_item_id=item.id, code=code,
                                   size_key=key, is_identifier=True))
            db.flush()
        return True
    except IntegrityError:  # pragma: no cover - lost a race for the same code
        return False


def _plain(raw: Optional[str], limit: int) -> str:
    return re.sub(r"[^A-Z0-9.\-]", "", (raw or "").upper())[:limit].strip("-.")


def _generate(db: Session, item: InventoryItem, size: Optional[str]) -> str:
    """NB9060-11: the item's SKU plus the size, numbered only if that is taken."""
    base = _plain(item.sku, 28) or "ITEM"
    own = item.sku == item.generated_sku  # already names this one item, size included
    tail = _plain(stock.short_size(size or ("" if own else item.size)), 8)
    stem = f"{base}-{tail}" if tail else base
    if stem.startswith(RESERVED):  # reads like one of our own codes
        stem = f"ITEM-{stem}"[:36]
    mine = {row.code for row in _codes(db, item)}
    number = 1
    while True:
        code = stem if number == 1 else f"{stem}-{number}"
        if code not in mine and not code.startswith(RESERVED) and not _taken(db, item, code, made_up=True) \
                and _save(db, item, size_key(size), code):
            return code
        number += 1


def lock(db: Session, user_id, item_id: uuid.UUID) -> InventoryItem:
    """The item, locked, with its permanent RSQ id and SKU."""
    return stock.ensure_identifiers(db, user_id, [item_id])[0]


def listing(db: Session, item: InventoryItem) -> list[Variant]:
    """Every sellable variant, giving an identifier to any that has none. Item must be locked."""
    rows = sized_rows(item) or [(None, item.quantity or 0)]
    if len(rows) == 1 and rows[0][0] is None:
        _follow_item(db, item)
    out = []
    links = _codes(db, item)
    for size, quantity in rows:
        key = size_key(size)
        mine = [r for r in links if r.size_key == key]
        code = next((r.code for r in mine if r.is_identifier), None) or _generate(db, item, size)
        out.append(Variant(size, quantity, code, [r.code for r in mine if r.code != code]))
    return out


def _follow_item(db: Session, item: InventoryItem) -> None:
    """An item whose sizes were all removed keeps no stale size on its codes unless one stands alone."""
    links = _codes(db, item)
    if not any(r.is_identifier and not r.size_key for r in links):
        sized = [r for r in links if r.is_identifier]
        if len(sized) == 1:
            key = sized[0].size_key
            for row in links:
                if row.size_key == key:
                    row.size_key = ""
            db.flush()


def set_identifier(db: Session, item: InventoryItem, size: Optional[str], raw: str) -> None:
    """Use the seller's own code. Labels printed with the old one keep scanning."""
    key = size_key(size)
    sizes = {size_key(s) for s, _ in sized_rows(item)}
    if not sizes:
        _follow_item(db, item)
    if key not in (sizes or {""}):
        raise HTTPException(status_code=404, detail="That size isn't on this item.")
    code = barcode_rules.clean_code(raw)
    if not code or len(code) > MAX_CODE:
        raise HTTPException(status_code=422, detail=f"Use 1 to {MAX_CODE} letters or numbers.")
    if code.startswith(RESERVED):
        raise HTTPException(status_code=422, detail="That code is reserved for Resqlo's own labels. Pick another.")
    mine = next((r for r in _codes(db, item) if r.code == code), None)
    if mine and mine.is_identifier and mine.size_key == key:
        return
    if mine and mine.size_key and mine.size_key != key:
        raise _conflict(f"That code already belongs to size {_shown(item, mine.size_key)} of this item.")
    if mine and mine.is_identifier and mine.size_key != key:
        raise _conflict("That code already belongs to this item.")
    taken = _taken(db, item, code)
    if taken:
        raise _conflict(f"That code already belongs to {taken}.")
    if not _save(db, item, key, code):  # pragma: no cover - lost a race for the same code
        raise _conflict("That code was just taken.")


def _shown(item: InventoryItem, key: str) -> str:
    return barcode_rules.shown_size(item, key) or ""


def _start_sizes(db: Session, item: InventoryItem, current_size: Optional[str]) -> None:
    """Turn a one-size item into one with sizes. Its printed labels keep meaning the size it had."""
    size = " ".join((item.size or current_size or "").split())
    if not size and item.quantity:
        raise HTTPException(status_code=409, detail={
            "error": "current_size_needed",
            "message": f"Which size are the {item.quantity} you already have?",
        })
    listing(db, item)
    links = _codes(db, item)
    if size:
        # Its RSQ label and box barcode were for this size too.
        for row in links:
            row.size_key = size_key(size)
        for code in dict.fromkeys(barcode_rules.clean_code(c) for c in (item.rsq_code, item.upc) if c):
            if code and not db.query(ItemBarcode.id).filter_by(user_id=item.user_id, code=code).first():
                db.add(ItemBarcode(user_id=item.user_id, inventory_item_id=item.id, code=code,
                                   size_key=size_key(size)))
    else:
        for row in links:
            row.is_identifier = False
    for unit in units.in_stock(db, item.id):
        unit.size_key = size_key(size)
    _set_sizes(item, [{"size": size, "quantity": item.quantity or 0}] if size else [])
    item.size = None
    db.flush()


def _set_sizes(item: InventoryItem, rows: list[dict]) -> None:
    item.custom_attributes = {**(item.custom_attributes or {}), "variants": rows}
    flag_modified(item, "custom_attributes")


def _add_to_sizes(item: InventoryItem, changes: list[tuple[str, int]], drop: frozenset = frozenset()) -> None:
    """Add units to sizes (or take them off), making sizes that are missing. ``drop``: sizes to remove once empty."""
    rows = [dict(v) for v in (item.custom_attributes or {}).get("variants") or [] if isinstance(v, dict)]
    by_key = {size_key(str(v.get("size") or "")): v for v in rows}
    for size, delta in changes:
        key = size_key(size)
        if key not in by_key:
            by_key[key] = {"size": " ".join(size.split()), "quantity": 0}
            rows.append(by_key[key])
        by_key[key]["quantity"] = max(0, max(0, int(by_key[key].get("quantity") or 0)) + delta)
    if len(rows) > MAX_SIZES:
        raise _conflict(f"An item can have up to {MAX_SIZES} sizes.")
    _set_sizes(item, [r for r in rows if r["quantity"] or size_key(str(r.get("size") or "")) not in drop])


def undo_restock(db: Session, item: InventoryItem, movement: StockMovement, undone: bool) -> None:
    """Take back exactly one delivery, or put it back. Repeating it changes nothing."""
    if bool(movement.undone_at) == undone:
        return
    if item.status in CLOSED:
        raise _conflict(f"'{item.name}' is closed out.")
    sizes = {size_key(size): (size, count) for size, count in sized_rows(item)}
    if not sizes and any(line["size"] for line in movement.lines):
        raise _conflict("This item no longer has sizes. Correct its count on the Edit page instead.")
    changes = [(line["size"] or movement_size(db, item, movement), line["quantity"]) for line in movement.lines]
    if undone:
        for size, count in changes:
            left = sizes.get(size_key(size), (size, 0))[1] if sizes else item.quantity or 0
            if left < count:
                raise _conflict(f"Only {left} of these {count} are left{f' in size {size}' if size else ''}, so some already "
                                "sold or left. Correct the count on the Edit page instead.")
        units.take_back(db, item, movement, changes)
        if sizes:
            _add_to_sizes(item, [(size, -count) for size, count in changes],
                          frozenset(size_key(line["size"]) for line in movement.lines if line.get("new")))
        deduct_stock(db, item, movement.quantity, "manual_adjust", "receive_undo", str(movement.id))
        movement.undone_at = datetime.now(timezone.utc)
    else:
        if sizes:
            _add_to_sizes(item, changes)
        restore_stock(db, item, movement.quantity, "manual_adjust", "receive_redo", str(movement.id))
        units.bring_back(db, movement)
        movement.undone_at = None
    db.flush()


def movement_size(db: Session, item: InventoryItem, movement: StockMovement) -> str:
    """A delivery from before the item had sizes came in the size its old label stands for."""
    if not sized_rows(item):
        return ""
    size = barcode_rules.scanned_size(db, item, item.rsq_code or "", "label")
    if not size:
        raise _conflict("This item got sizes since. Correct its count on the Edit page instead.")
    return size


def set_unit_status(db: Session, item: InventoryItem, unit, here: bool) -> None:
    """One unit is gone (lost, broken, added by mistake), or is back."""
    if here == (unit.status == "in_stock"):
        return
    if not here:
        units._leave(unit, "removed")
        if sized_rows(item):
            _add_to_sizes(item, [(unit.size_key, -1)])
        db.flush()
        deduct_stock(db, item, 1, "manual_adjust", "unit", unit.code)
        return
    if unit.status == "sold":
        raise _conflict(f"{units.why_not(unit)} Refund that sale to put it back.")
    if unit.size_key and not sized_rows(item):
        raise _conflict("This item no longer has sizes.")
    delivery = db.get(StockMovement, unit.movement_id) if unit.movement_id else None
    if delivery is not None and delivery.undone_at:
        raise _conflict("Its whole delivery was undone. Tap Put back under What came in on the item page.")
    units._return(db, unit)
    if sized_rows(item):
        _add_to_sizes(item, [(unit.size_key, 1)])
    db.flush()
    restore_stock(db, item, 1, "manual_adjust", "unit", unit.code)


def restock(db: Session, actor_id, item: InventoryItem, request_id: str, lines: list,
            current_size: Optional[str]) -> bool:
    """Receive units for one or many sizes at once, all or nothing. True when it was already done."""
    prior = db.query(StockMovement).filter_by(user_id=item.user_id, client_request_id=request_id).first()
    total = sum(line.quantity for line in lines)
    if prior:
        if (prior.item_id, prior.kind, prior.quantity) != (item.id, "receive", total):
            raise _conflict(stock.REUSED)
        return True
    if item.status in CLOSED:
        raise _conflict(f"'{item.name}' is closed out. Add the new stock as a new item.")
    sized = bool(sized_rows(item))
    whole = [line for line in lines if not size_key(line.size)]
    if whole and (sized or len(lines) > 1):
        raise HTTPException(status_code=422, detail="Pick a size for every line.")
    same = not sized and len(lines) == 1 and size_key(lines[0].size) == size_key(item.size)
    known = {size_key(size) for size, _ in sized_rows(item)} | {size_key(item.size), ""}
    if any(line.identifier and size_key(line.size) in known for line in lines):
        raise _conflict("Restocking keeps the identifier a size already has. Change it on the item page.")
    if not whole and not same:
        if not sized:
            _start_sizes(db, item, current_size)
        _add_to_sizes(item, [(line.size, line.quantity) for line in lines])
    movement = StockMovement(
        user_id=item.user_id, actor_id=actor_id, item_id=item.id, kind="receive", quantity=total,
        client_request_id=request_id, lines=[
            {"size": "" if same else line.size or "", "quantity": line.quantity, "new": size_key(line.size) not in known}
            for line in lines])
    db.add(movement)
    restore_stock(db, item, total, "manual_adjust", "receive", request_id)
    units.receive(db, item, movement)
    for line in lines:
        if line.identifier:
            set_identifier(db, item, line.size, line.identifier)
    return False
