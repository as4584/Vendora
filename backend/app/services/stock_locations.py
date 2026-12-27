"""Shelves, stock movements, counts and permanent Resqlo IDs.

Every change to an item's levels happens while its inventory_items row is
locked, so moves, sales and syncs of the same item run one at a time.
Functions here never commit; the caller owns the transaction.
"""
from __future__ import annotations

import re
import secrets
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import case, event, func, inspect, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.barcode import ItemBarcode
from app.models.inventory import InventoryItem
from app.models.locations import InventoryCounter, InventoryLocation, StockLevel, StockMovement, StockUnit
from app.models.transaction import Transaction
from app.services import barcode_rules
from app.services.catalog import _ALPHABET
from app.services.inventory import _lock_fresh, deduct_stock, restore_stock

MAX_LOCATIONS = 5000
LOCATION_PREFIX = "RSL-"
_LOCATION_CODE = re.compile(r"[A-Z0-9][A-Z0-9._/-]{0,23}")
_LEVELS = StockLevel.__table__
_MOVES = StockMovement.__table__


# ─── Resqlo IDs and generated SKUs ───────────────────────────────────────────

_CATEGORY = {"SHIRT": "TSH", "SHIRTS": "TSH", "T-SHIRT": "TSH", "T-SHIRTS": "TSH", "SNEAKERS": "SNK", "SHOES": "SHO"}
_COLOR = {"BLACK": "BLK", "WHITE": "WHT", "BROWN": "BRN", "GREEN": "GRN", "GREY": "GRY", "GRAY": "GRY"}
_SIZE = {"EXTRA SMALL": "XS", "SMALL": "S", "MEDIUM": "M", "LARGE": "L", "EXTRA LARGE": "XL"}


def _short(raw: Optional[str], known: dict[str, str], length: int = 3) -> str:
    text = " ".join((raw or "").upper().split())
    return known.get(text) or re.sub(r"[^A-Z0-9.]", "", text)[:length]


def short_size(size: Optional[str]) -> str:
    return _short(size, _SIZE, 8)


def sku_stem(item: InventoryItem) -> str:
    """TSH-BLK-M from category (or name), color and size."""
    kind = _short(item.category, _CATEGORY) or _short(item.name, {}) or "ITM"
    return "-".join(p for p in (kind, _short(item.color, _COLOR), _short(item.size, _SIZE, 6)) if p)


def _next_sku(db: Session, user_id, stem: str) -> str:
    # Called with the business counter row locked, so numbering can't race.
    pattern = re.escape(stem) + r"-(\d{4,})"
    taken = [
        int(m.group(1))
        for (sku,) in db.query(func.upper(InventoryItem.sku)).filter(
            InventoryItem.user_id == user_id, func.upper(InventoryItem.sku).startswith(stem + "-", autoescape=True))
        if (m := re.fullmatch(pattern, sku))
    ]
    return f"{stem}-{max(taken, default=0) + 1:04d}"


def ensure_identifiers(db: Session, user_id, item_ids: Iterable[uuid.UUID]) -> list[InventoryItem]:
    """Give each item its permanent RSQ id, and a SKU if it has none. Repeatable."""
    wanted = list(dict.fromkeys(item_ids))
    db.flush()
    found = {
        item.id: item for item in db.query(InventoryItem)
        .filter(InventoryItem.id.in_(wanted), InventoryItem.user_id == user_id, InventoryItem.deleted_at.is_(None))
        .order_by(InventoryItem.id).with_for_update().populate_existing()
    }
    if len(found) != len(wanted):
        raise HTTPException(status_code=404, detail="Item not found.")
    items = [found[i] for i in wanted]
    missing = [i for i in items if not i.rsq_code]
    if not missing and all((i.sku or "").strip() for i in items):
        return items
    # The upsert locks the business's counter row until commit.
    upsert = insert(InventoryCounter).values(user_id=user_id, last_item_number=len(missing))
    last = db.execute(upsert.on_conflict_do_update(
        index_elements=["user_id"],
        set_={"last_item_number": InventoryCounter.last_item_number + len(missing)},
    ).returning(InventoryCounter.last_item_number)).scalar_one()
    for number, item in enumerate(missing, start=last - len(missing) + 1):
        item.rsq_code = f"RSQ-{number:06d}"
    for item in items:
        if not (item.sku or "").strip():
            item.sku = item.generated_sku = _next_sku(db, user_id, sku_stem(item))
            db.flush()
    db.flush()
    return items


# ─── Locations ───────────────────────────────────────────────────────────────

def clean_location_code(raw: str) -> str:
    code = "-".join(raw.upper().split())
    if not _LOCATION_CODE.fullmatch(code) or code.startswith(("RSQ-", "RQ-", LOCATION_PREFIX)):
        raise HTTPException(
            status_code=422, detail="Shelf names use up to 24 letters, numbers and dashes, like A01-B2.")
    return code


def natural_key(code: str) -> list:
    """A01-B2 sorts before A01-B10."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", code) if p]


def _check_room(db: Session, user_id, adding: int) -> None:
    count = db.query(func.count(InventoryLocation.id)).filter_by(user_id=user_id).scalar()
    if count + adding > MAX_LOCATIONS:
        raise HTTPException(status_code=409, detail=f"You can have up to {MAX_LOCATIONS} shelves.")


def _add_location(db: Session, user_id, code: str, name: Optional[str]) -> Optional[InventoryLocation]:
    """None when the code is taken."""
    for _ in range(5):
        barcode = LOCATION_PREFIX + "".join(secrets.choice(_ALPHABET) for _ in range(6))
        try:
            with db.begin_nested():
                location = InventoryLocation(user_id=user_id, code=code, barcode=barcode, name=(name or "").strip() or None)
                db.add(location)
            return location
        except IntegrityError:
            if db.query(InventoryLocation.id).filter_by(user_id=user_id, code=code).first():
                return None
    raise RuntimeError("Could not assign a shelf barcode")  # pragma: no cover - 32^6 barcodes


def create_location(db: Session, user_id, code: str, name: Optional[str]) -> InventoryLocation:
    code = clean_location_code(code)
    _check_room(db, user_id, 1)
    location = _add_location(db, user_id, code, name)
    if not location:
        raise HTTPException(status_code=409, detail=f"You already have a shelf called {code}.")
    return location


def create_grid(db: Session, user_id, prefix: str, rows: int, columns: int) -> tuple[list[InventoryLocation], list[str]]:
    """A01 with 3 rows and 3 columns: A01-A1 to A01-C3. Existing shelves are kept."""
    codes = [clean_location_code(f"{prefix}-{chr(65 + r)}{c}") for r in range(rows) for c in range(1, columns + 1)]
    existing = {c for (c,) in db.query(InventoryLocation.code).filter(
        InventoryLocation.user_id == user_id, InventoryLocation.code.in_(codes))}
    new = [c for c in codes if c not in existing]
    _check_room(db, user_id, len(new))
    created = [loc for c in new if (loc := _add_location(db, user_id, c, None))]
    made = {loc.code for loc in created}
    return created, [c for c in codes if c not in made]


def get_location(db: Session, user_id, location_id, lock: Optional[str] = None) -> InventoryLocation:
    query = db.query(InventoryLocation).filter_by(id=location_id, user_id=user_id)
    if lock == "use":       # stops a concurrent delete, allows other moves
        query = query.populate_existing().with_for_update(read=True, key_share=True)
    elif lock == "change":
        query = query.populate_existing().with_for_update()
    location = query.first()
    if not location:
        raise HTTPException(status_code=404, detail="Shelf not found.")
    return location


def update_location(db: Session, location: InventoryLocation, changes: dict) -> None:
    if "code" in changes:
        code = clean_location_code(changes["code"] or "")
        taken = db.query(InventoryLocation.id).filter(
            InventoryLocation.user_id == location.user_id, InventoryLocation.code == code,
            InventoryLocation.id != location.id).first()
        if taken:
            raise HTTPException(status_code=409, detail=f"You already have a shelf called {code}.")
        location.code = code
    if "name" in changes:
        location.name = (changes["name"] or "").strip() or None
    try:
        db.flush()
    except IntegrityError:  # pragma: no cover - lost a race for the same code
        raise HTTPException(status_code=409, detail="That shelf name was just taken.")


def delete_location(db: Session, user_id, location_id) -> None:
    location = get_location(db, user_id, location_id, lock="change")
    units = _location_totals(db, user_id).get(location.id, (0, 0))[0]
    if units:
        raise HTTPException(status_code=409, detail=f"{location.code} still holds {units} units. Move them first.")
    db.delete(location)
    db.flush()


# ─── Levels ──────────────────────────────────────────────────────────────────

def _levels(db: Session, item_id) -> dict[uuid.UUID, int]:
    return dict(db.execute(select(_LEVELS.c.location_id, _LEVELS.c.quantity).where(_LEVELS.c.item_id == item_id)).all())


def _set_level(db: Session, item: InventoryItem, location_id, quantity: int) -> None:
    if quantity == 0:
        db.execute(_LEVELS.delete().where(_LEVELS.c.item_id == item.id, _LEVELS.c.location_id == location_id))
        return
    db.execute(insert(_LEVELS).values(
        user_id=item.user_id, item_id=item.id, location_id=location_id, quantity=quantity,
    ).on_conflict_do_update(
        constraint="uq_stock_levels_item_location",
        set_={"quantity": quantity, "updated_at": datetime.now(timezone.utc)},
    ))


@event.listens_for(Session, "after_flush")
def _shrink_levels(session: Session, _ctx) -> None:
    """Keep sum(levels) <= quantity on every path that lowers stock.

    Runs after the UPDATE, so the item rows are locked and the levels read
    here can't be changed by a concurrent move. Not-shelved units absorb the
    drop first, then the fullest shelf.
    """
    changed = {
        obj.id: obj for obj in session.dirty
        if isinstance(obj, InventoryItem) and inspect(obj).attrs.quantity.history.has_changes()
    }
    if not changed:
        return
    shelves = defaultdict(list)
    rows = session.execute(
        select(_LEVELS.c.item_id, _LEVELS.c.location_id, _LEVELS.c.quantity, InventoryLocation.code)
        .join(InventoryLocation, InventoryLocation.id == _LEVELS.c.location_id)
        .where(_LEVELS.c.item_id.in_(list(changed)))
        .order_by(_LEVELS.c.quantity.desc(), _LEVELS.c.location_id)
    )
    for item_id, location_id, quantity, code in rows:
        shelves[item_id].append((location_id, quantity, code))
    for item_id, levels in shelves.items():
        item = changed[item_id]
        excess = sum(q for _, q, _ in levels) - max(item.quantity or 0, 0)
        for location_id, quantity, code in levels:
            if excess <= 0:
                break
            taken = min(quantity, excess)
            excess -= taken
            _set_level(session, item, location_id, quantity - taken)
            session.execute(_MOVES.insert().values(
                user_id=item.user_id, item_id=item.id, kind="auto", quantity=taken,
                from_location_id=location_id, from_code=code,
            ))


# ─── Movements ───────────────────────────────────────────────────────────────

def _lock_item(db: Session, user_id, item_id) -> InventoryItem:
    item = db.query(InventoryItem).filter(
        InventoryItem.id == item_id, InventoryItem.user_id == user_id, InventoryItem.deleted_at.is_(None)).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found.")
    _lock_fresh(db, item)
    return item


def _require_simple_stock(item: InventoryItem) -> None:
    if (item.custom_attributes or {}).get("variants"):
        raise HTTPException(status_code=409, detail=f"'{item.name}' has sizes. Change its size quantities on the item page.")


def _prior(db: Session, user_id, request_id: str) -> list[StockMovement]:
    return db.query(StockMovement).filter_by(user_id=user_id, client_request_id=request_id).all()


REUSED = "This request id was already used for a different change."


def record_movement(
    db: Session, user_id, actor_id, request_id: str, kind: str, item_id, from_id, to_id, quantity: int,
) -> tuple[StockMovement, bool]:
    """Move or receive units. Returns (movement, duplicate)."""
    item = _lock_item(db, user_id, item_id)
    prior = _prior(db, user_id, request_id)
    if prior:
        old = prior[0]
        # Shelf ids go NULL when a shelf is deleted later; that is still the same request.
        same = (old.kind, old.item_id, old.quantity) == (kind, item.id, quantity) and all(
            stored == sent or (stored is None and code is not None)
            for stored, sent, code in ((old.from_location_id, from_id, old.from_code), (old.to_location_id, to_id, old.to_code))
        )
        if not same:
            raise HTTPException(status_code=409, detail=REUSED)
        return old, True
    # Fixed lock order, so opposite moves can't deadlock.
    shelves = {i: get_location(db, user_id, i, lock="use") for i in sorted({i for i in (from_id, to_id) if i})}
    lines = None
    if kind == "receive":
        _require_simple_stock(item)
        if item.status in ("shipped", "paid", "archived"):
            raise HTTPException(status_code=409, detail=f"'{item.name}' is closed out. Add the new stock as a new item.")
        restore_stock(db, item, quantity, "manual_adjust", "receive", request_id)
        lines = [{"size": "", "quantity": quantity, "new": False}]
    levels = _levels(db, item.id)
    if kind == "move":
        available = levels.get(from_id, 0) if from_id else max(0, item.quantity - sum(levels.values()))
        if quantity > available:
            place = shelves[from_id].code if from_id else "not shelved"
            raise HTTPException(status_code=409, detail={
                "error": "insufficient_stock", "available": available, "requested": quantity,
                "message": f"Only {available} of '{item.name}' {'on ' + place if from_id else place}.",
            })
        if from_id:
            _set_level(db, item, from_id, levels[from_id] - quantity)
    if to_id:
        _set_level(db, item, to_id, levels.get(to_id, 0) + quantity)
    movement = StockMovement(
        user_id=user_id, actor_id=actor_id, item_id=item.id, kind=kind, quantity=quantity, client_request_id=request_id,
        from_location_id=from_id, to_location_id=to_id,
        from_code=shelves[from_id].code if from_id else None, to_code=shelves[to_id].code if to_id else None,
        lines=lines,
    )
    db.add(movement)
    db.flush()
    if kind == "receive":
        from app.services import units  # avoids an import cycle

        units.receive(db, item, movement)
    return movement, False


def record_count(db: Session, user_id, actor_id, request_id: str, location_id, lines: list) -> tuple[list[dict], bool]:
    """Correct a shelf to what was counted. All lines apply, or none."""
    items = {line.item_id: _lock_item(db, user_id, line.item_id) for line in sorted(lines, key=lambda x: x.item_id)}
    location = get_location(db, user_id, location_id, lock="use")
    prior = {m.item_id: m for m in _prior(db, user_id, request_id)}
    if prior:
        if set(prior) != set(items) or any(m.kind != "count" or m.to_location_id != location.id for m in prior.values()):
            raise HTTPException(status_code=409, detail=REUSED)
        return [{"item_id": i, "delta": prior[i].quantity, "quantity": _levels(db, i).get(location.id, 0)} for i in items], True
    out = []
    for line in lines:
        item = items[line.item_id]
        levels = _levels(db, item.id)
        current = levels.get(location.id, 0)
        target = max(0, current + line.counted - line.expected)
        delta = target - current
        if delta:
            _require_simple_stock(item)
        if delta > 0:
            found = delta - max(0, item.quantity - sum(levels.values()))
            if found > 0:
                restore_stock(db, item, found, "manual_adjust", "count", request_id)
            _set_level(db, item, location.id, target)
        elif delta < 0:
            _set_level(db, item, location.id, target)
            deduct_stock(db, item, -delta, "manual_adjust", "count", request_id)
        db.add(StockMovement(
            user_id=user_id, actor_id=actor_id, item_id=item.id, kind="count", quantity=delta,
            client_request_id=request_id, to_location_id=location.id, to_code=location.code,
        ))
        out.append({"item_id": item.id, "delta": delta, "quantity": target})
    db.flush()
    return out, False


# ─── Reads ───────────────────────────────────────────────────────────────────

_ITEM_COLUMNS = [getattr(InventoryItem, name) for name in (
    "id", "name", "rsq_code", "sku", "upc", "serial_number", "size", "color", "status", "quantity",
    "buy_price", "expected_sell_price", "custom_attributes",
)]


def scan_items(db: Session, user_id, item_ids: Optional[list] = None) -> list[dict]:
    """Items as the scanner needs them. Photos are skipped: they can be megabytes."""
    query = db.query(*_ITEM_COLUMNS).filter(InventoryItem.user_id == user_id, InventoryItem.deleted_at.is_(None))

    def scoped(q, column):
        return q.filter(column.in_(item_ids)) if item_ids is not None else q
    rows = scoped(query, InventoryItem.id).order_by(InventoryItem.created_at.desc(), InventoryItem.id).all()
    printed = defaultdict(list)
    levels, codes, by_size = defaultdict(list), defaultdict(list), defaultdict(lambda: defaultdict(list))
    for level in scoped(db.query(_LEVELS.c.item_id, _LEVELS.c.location_id, _LEVELS.c.quantity)
                        .filter(_LEVELS.c.user_id == user_id), _LEVELS.c.item_id).order_by(_LEVELS.c.location_id):
        levels[level.item_id].append({"location_id": level.location_id, "quantity": level.quantity})
    for link in scoped(db.query(ItemBarcode.inventory_item_id, ItemBarcode.code, ItemBarcode.size_key, ItemBarcode.is_identifier)
                       .filter(ItemBarcode.user_id == user_id), ItemBarcode.inventory_item_id).order_by(ItemBarcode.code):
        codes[link.inventory_item_id].append(link.code)
        if link.is_identifier:
            printed[link.inventory_item_id].append(link.code)
        by_size[link.inventory_item_id][link.size_key].append(link.code)
    singles = defaultdict(list)
    for unit in scoped(db.query(StockUnit).filter(StockUnit.user_id == user_id, or_(
            StockUnit.status == "in_stock", StockUnit.assumed.is_(True))), StockUnit.item_id).order_by(StockUnit.code):
        singles[unit.item_id].append({"code": unit.code, "size_key": unit.size_key, "status": unit.status})
    signed = case((Transaction.is_refund.is_(True), -Transaction.quantity), else_=Transaction.quantity)
    sold = dict(scoped(db.query(Transaction.item_id, func.sum(signed)).filter(
        Transaction.user_id == user_id, Transaction.item_id.isnot(None)), Transaction.item_id,
    ).group_by(Transaction.item_id).all())
    return [
        {**{k: v for k, v in row._asdict().items() if k != "custom_attributes"},
         "sizes": [{"size": size, "quantity": units, "codes": by_size[row.id][barcode_rules.size_key(size)]}
                   for size, units in barcode_rules.sized_rows(row)],
         "levels": levels[row.id], "codes": codes[row.id], "identifiers": printed[row.id], "units": singles[row.id], "sold": max(0, sold.get(row.id) or 0)}
        for row in rows
    ]


def _location_totals(db: Session, user_id) -> dict[uuid.UUID, tuple[int, int]]:
    rows = (
        db.query(_LEVELS.c.location_id, func.sum(_LEVELS.c.quantity), func.count())
        .join(InventoryItem, InventoryItem.id == _LEVELS.c.item_id)
        .filter(_LEVELS.c.user_id == user_id, InventoryItem.deleted_at.is_(None))
        .group_by(_LEVELS.c.location_id)
    )
    return {loc: (units, products) for loc, units, products in rows}


def locations_out(db: Session, user_id, locations: Optional[list[InventoryLocation]] = None) -> list[dict]:
    if locations is None:
        locations = db.query(InventoryLocation).filter_by(user_id=user_id).all()
    totals = _location_totals(db, user_id)
    return [
        {"id": loc.id, "code": loc.code, "name": loc.name, "barcode": loc.barcode,
         "units": totals.get(loc.id, (0, 0))[0], "products": totals.get(loc.id, (0, 0))[1]}
        for loc in sorted(locations, key=lambda x: natural_key(x.code))
    ]


def location_items(db: Session, user_id, location_id) -> list[dict]:
    on_shelf = dict(db.query(_LEVELS.c.item_id, _LEVELS.c.quantity).filter(
        _LEVELS.c.user_id == user_id, _LEVELS.c.location_id == location_id).all())
    items = scan_items(db, user_id, list(on_shelf))
    return [{"item": i, "quantity": on_shelf[i["id"]]} for i in sorted(items, key=lambda x: x["name"].lower())]


def lookup(db: Session, user_id, raw: str) -> dict:
    """What a scanned code is: a product, a shelf, or nothing known."""
    code = barcode_rules.clean_code(raw)
    out = {"code": code, "kind": "unknown", "matched_by": None, "item": None, "location": None, "size": None, "unit": None}

    def shelf(field: str) -> Optional[dict]:
        location = db.query(InventoryLocation).filter_by(user_id=user_id, **{field: code}).first()
        return {**out, "kind": "location", "matched_by": f"location_{field}",
                "location": locations_out(db, user_id, [location])[0]} if location else None
    if code.startswith(LOCATION_PREFIX) and (hit := shelf("barcode")):
        return hit
    found = barcode_rules.resolve(db, user_id, raw)
    if found.item:
        return {**out, "code": found.code, "kind": "item", "matched_by": found.matched_by, "size": found.size, "unit": found.unit,
                "item": scan_items(db, user_id, [found.item.id])[0]}
    return shelf("code") or out
