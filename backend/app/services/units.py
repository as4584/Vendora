"""Single units: one permanent number (RSN-000123) per physical thing.

A number comes from a per-business counter that only goes up, so it is never
repeated or reused, not even after a delete, an undo or a return. Each unit
remembers the delivery it came in, so two of the same item bought at different
times stay different.

``quantity`` (and the size counts) remain the truth about how many there are.
Whatever changes them, ``_keep_in_step`` runs before the commit and makes the
units match, so a sync, an import or a manual edit can't leave them apart.

``assumed`` marks a unit we picked because nobody scanned one (oldest first). If
the seller later scans that sticker, it was a different one that left: swap them.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import event, func, inspect
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.inventory import InventoryItem, InventoryStockLedger
from app.models.locations import InventoryCounter, StockMovement, StockUnit
from app.services.barcode_rules import UNIT_PREFIX, clean_code, size_key, sized_rows

PENDING = "units_to_check"
MAX_PER_ITEM = 5_000


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=409, detail=message)


def in_stock(db: Session, item_id, key: Optional[str] = None) -> list[StockUnit]:
    """Oldest first: the order they are sold in when nobody scans one."""
    query = db.query(StockUnit).filter_by(item_id=item_id, status="in_stock")
    if key is not None:
        query = query.filter_by(size_key=key)
    return query.order_by(StockUnit.received_at, StockUnit.code).all()


def wanted(item: InventoryItem) -> dict[str, int]:
    sizes = sized_rows(item)
    return {size_key(size): units for size, units in sizes} if sizes else {"": max(0, item.quantity or 0)}


def create(db: Session, item: InventoryItem, key: str, dates: list[datetime], movement: Optional[StockMovement] = None) -> None:
    if not dates:
        return
    count = len(dates)
    # The upsert locks the business's counter row until commit, so two phones never get the same number.
    upsert = insert(InventoryCounter).values(user_id=item.user_id, last_item_number=0, last_unit_number=count)
    last = db.execute(upsert.on_conflict_do_update(
        index_elements=["user_id"], set_={"last_unit_number": InventoryCounter.last_unit_number + count},
    ).returning(InventoryCounter.last_unit_number)).scalar_one()
    db.add_all(StockUnit(
        user_id=item.user_id, item_id=item.id, size_key=key, code=f"{UNIT_PREFIX}{number:06d}",
        received_at=date, movement_id=movement.id if movement else None,
    ) for number, date in enumerate(dates, start=last - count + 1))
    db.flush()


def _leave(unit: StockUnit, status: str, txn_id=None, assumed: bool = False) -> None:
    unit.status, unit.transaction_id, unit.assumed, unit.left_at = status, txn_id, assumed, _now()


def _return(db: Session, unit: StockUnit) -> None:
    if unit.maker_serial and db.query(StockUnit.id).filter(
            StockUnit.user_id == unit.user_id, StockUnit.maker_serial == unit.maker_serial,
            StockUnit.status == "in_stock", StockUnit.id != unit.id).first():
        unit.maker_serial = None  # it was typed on another unit since; that one is in hand
    unit.status, unit.transaction_id, unit.assumed, unit.left_at = "in_stock", None, False, None


# ─── Receiving ───────────────────────────────────────────────────────────────

def receive(db: Session, item: InventoryItem, movement: StockMovement) -> None:
    """Numbers for exactly what this delivery brought."""
    if item.track_units:
        for line in movement.lines:
            create(db, item, size_key(line["size"]), [movement.created_at] * line["quantity"], movement)


def start(db: Session, item: InventoryItem) -> None:
    """Number everything already here. The newest deliveries are the ones still on the shelf."""
    item.track_units = True
    db.flush()
    history = db.query(StockMovement).filter_by(item_id=item.id, kind="receive", undone_at=None).filter(
        StockMovement.lines.isnot(None)).order_by(StockMovement.created_at.desc()).all()
    for key, units in wanted(item).items():
        missing = units - len(in_stock(db, item.id, key))
        for movement in history:
            came = sum(line["quantity"] for line in movement.lines if size_key(line["size"]) == key)
            came -= db.query(StockUnit.id).filter_by(movement_id=movement.id, size_key=key).count()
            take = max(0, min(missing, came))
            create(db, item, key, [movement.created_at] * take, movement)
            missing -= take
        create(db, item, key, [item.created_at] * max(0, missing))


# ─── Selling ─────────────────────────────────────────────────────────────────

def find(db: Session, user_id, raw: str) -> Optional[StockUnit]:
    return db.query(StockUnit).filter_by(user_id=user_id, code=clean_code(raw)).first()


def available(db: Session, unit: StockUnit) -> bool:
    """In stock, or only assumed gone while another of the same size is still here."""
    if unit.status == "in_stock":
        return True
    return unit.assumed and bool(in_stock(db, unit.item_id, unit.size_key))


def why_not(unit: StockUnit) -> str:
    when = f" on {unit.left_at:%b} {unit.left_at.day}" if unit.left_at else ""
    return f"{unit.code} was already {'sold' if unit.status == 'sold' else 'removed'}{when}."


def _swap(db: Session, unit: StockUnit, keep: list[StockUnit]) -> bool:
    """This one is still here after all: another of the same size is the one that left."""
    other = next((u for u in in_stock(db, unit.item_id, unit.size_key) if u not in keep), None)
    if not unit.assumed or not other:
        return False
    left_at = unit.left_at
    _leave(other, unit.status, unit.transaction_id, assumed=True)
    other.left_at = left_at
    _return(db, unit)
    db.flush()
    return True


def claim(db: Session, item: InventoryItem, codes: Iterable[str]) -> list[StockUnit]:
    """The exact units scanned for a sale. The item is locked."""
    out = []
    for code in codes:
        unit = find(db, item.user_id, code)
        if not unit or unit.item_id != item.id:
            raise _conflict(f"{clean_code(code)} isn't one of '{item.name}'.")
        if unit in out:
            raise _conflict(f"{unit.code} is in this sale twice.")
        if unit.status != "in_stock" and not _swap(db, unit, out):
            raise _conflict(why_not(unit))
        out.append(unit)
    return out


def sell(db: Session, item: InventoryItem, size: Optional[str], quantity: int, txn_id, scanned: list[StockUnit]) -> None:
    for unit in scanned:
        _leave(unit, "sold", txn_id)
    db.flush()
    if not item.track_units:
        return
    for unit in in_stock(db, item.id, size_key(size))[:quantity - len(scanned)]:
        _leave(unit, "sold", txn_id, assumed=True)
    db.flush()


def refund(db: Session, txn_id) -> None:
    for unit in db.query(StockUnit).filter_by(transaction_id=txn_id).all():
        _return(db, unit)
    db.flush()


# ─── Undoing a delivery ──────────────────────────────────────────────────────

def take_back(db: Session, item: InventoryItem, movement: StockMovement, changes: list[tuple[str, int]]) -> None:
    """Remove exactly the units this delivery brought, or say which ones already left."""
    mine = db.query(StockUnit).filter_by(movement_id=movement.id).order_by(StockUnit.code).all()
    brought = Counter({size_key(size): count for size, count in changes})
    if mine and Counter(u.size_key for u in mine) != brought:
        raise _conflict("Some of these were changed to another size since. Correct the count on the Edit page instead.")
    gone = [u for u in mine if u.status != "in_stock" and not _swap(db, u, mine)]
    if gone:
        raise _conflict(f"{why_not(gone[0])} Undo that first, or remove the others one by one.")
    for unit in mine:
        _leave(unit, "removed")
    db.flush()


def bring_back(db: Session, movement: StockMovement) -> None:
    for unit in db.query(StockUnit).filter_by(movement_id=movement.id, status="removed").all():
        _return(db, unit)
    db.flush()


# ─── Staying in step with the counts ─────────────────────────────────────────

def _total(attrs: Optional[dict]) -> Optional[int]:
    rows = (attrs or {}).get("variants")
    if not isinstance(rows, list) or not rows:
        return None
    return sum(max(0, int(v.get("quantity") or 0)) for v in rows if isinstance(v, dict))


@event.listens_for(Session, "after_flush")
def _note_changes(session: Session, _ctx) -> None:
    """Remember what each item looked like before this transaction touched its stock."""
    for obj in session.dirty:
        if not isinstance(obj, InventoryItem):
            continue
        state = inspect(obj).attrs
        count, attrs = state.quantity.history, state.custom_attributes.history
        if not count.has_changes() and not attrs.has_changes():
            continue
        before = (count.deleted[0] if count.deleted else None) if count.has_changes() else obj.quantity
        sizes = (attrs.deleted[0] if attrs.deleted else None) if attrs.has_changes() else obj.custom_attributes
        session.info.setdefault(PENDING, {}).setdefault(obj.id, (before, _total(sizes)))


@event.listens_for(Session, "after_soft_rollback")
def _forget(session: Session, undone) -> None:
    if not undone.nested:  # undoing one step keeps what was changed before it
        session.info.pop(PENDING, None)


@event.listens_for(Session, "before_commit")
def _keep_in_step(session: Session) -> None:
    if session.in_nested_transaction():
        return
    session.flush()
    touched = session.info.pop(PENDING, {})
    for item_id, before in touched.items():
        item = session.get(InventoryItem, item_id)
        if item is None:
            continue
        attributes = item.custom_attributes
        share_out(item, *before)
        session.flush()
        if item.custom_attributes is not attributes:  # a size we just emptied may still be for sale on StockX
            from app.services.stockx import enqueue_sellout_delists  # local: avoid import cycle

            enqueue_sellout_delists(session, item)
        if item.track_units:
            settle(session, item)
    session.info.pop(PENDING, None)


def share_out(item: InventoryItem, count_before: Optional[int], sizes_before: Optional[int]) -> None:
    """Another app changed only the total: bring the sizes along, so nothing sold can be sold again.

    With one size to choose from there is no doubt. Otherwise the biggest pile is taken from (or
    added to) and ``check_sizes`` asks the seller to look, because nobody told us which size it was.
    """
    count, sizes = max(0, item.quantity or 0), _total(item.custom_attributes)
    if sizes is None or sizes == count:
        return
    if count and (sizes_before is None or sizes_before != count_before):
        return  # they were apart already: guessing would only make it worse
    rows = [dict(v) if isinstance(v, dict) else v for v in item.custom_attributes["variants"]]
    piles = [v for v in rows if isinstance(v, dict)]
    for v in piles:
        v["quantity"] = max(0, int(v.get("quantity") or 0))
    stocked = [v for v in piles if v["quantity"]]
    sure = not count or len(piles) == 1 or (count < sizes and len(stocked) == 1)
    if not count:
        for v in piles:
            v["quantity"] = 0
    elif count > sizes:
        max(piles, key=lambda v: v["quantity"])["quantity"] += count - sizes
    else:
        for _ in range(sizes - count):
            max(piles, key=lambda v: v["quantity"])["quantity"] -= 1
    item.custom_attributes = {**item.custom_attributes, "variants": rows, **({} if sure else {"check_sizes": True})}


def settle(db: Session, item: InventoryItem, grow: bool = True) -> None:
    want = wanted(item)
    have = defaultdict(list)
    for unit in in_stock(db, item.id):
        have[unit.size_key].append(unit)
    gone = [key for key in have if key not in want]
    fresh = [key for key, units in want.items() if units and key not in have]
    if len(gone) == len(fresh) == 1:  # a size was renamed: the stickers stay right
        for unit in have.pop(gone[0]):
            unit.size_key = fresh[0]
            have[fresh[0]].append(unit)
    reason = db.query(InventoryStockLedger.event_type).filter_by(inventory_item_id=item.id).order_by(
        InventoryStockLedger.created_at.desc()).limit(1).scalar()
    for key in sorted({*want, *have}):
        extra = len(have[key]) - want.get(key, 0)
        for unit in have[key][:max(0, extra)]:
            _leave(unit, "sold" if reason == "sale" else "removed", assumed=True)
        if extra >= 0 or not grow:
            continue
        missing = -extra
        # A refund or a corrected count brings back the ones we took off, with their old numbers.
        back = {"refund": "sold", "manual_adjust": "removed"}.get(reason)
        if back:
            for unit in db.query(StockUnit).filter_by(item_id=item.id, size_key=key, status=back, assumed=True).order_by(
                    StockUnit.left_at.desc(), StockUnit.code.desc()).limit(missing).all():
                _return(db, unit)
                missing -= 1
        create(db, item, key, [_now()] * missing)
    db.flush()


def counts(db: Session, item_id) -> dict[str, int]:
    return dict(db.query(StockUnit.size_key, func.count()).filter_by(item_id=item_id, status="in_stock").group_by(
        StockUnit.size_key).all())
