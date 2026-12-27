"""Numbered single units, undoing deliveries, and getting a deleted item back.

Contract: docs/features/INVENTORY_INTELLIGENCE.md. Mounted before the inventory router.
"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.tier_limiter import enforce_item_limit
from app.models.customer import Customer
from app.models.inventory import InventoryItem
from app.models.locations import StockMovement, StockUnit
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.inventory import ItemResponse, ItemRow
from app.services import barcode_rules, units, variants
from app.services.inventory import enqueue_stock_change

router = APIRouter(prefix="/inventory", tags=["units"])


class UnitOut(BaseModel):
    code: str
    size: Optional[str]
    status: str
    received_at: datetime
    left_at: Optional[datetime]
    assumed: bool  # picked oldest first; nobody scanned this one
    maker_serial: Optional[str]
    sold_for: Optional[Decimal]
    customer: Optional[str]


class UnitsOut(BaseModel):
    item_id: UUID
    name: str
    on: bool
    units: list[UnitOut]


def _units(db: Session, item: InventoryItem) -> dict:
    rows = (
        db.query(StockUnit, Transaction, Customer.name)
        .outerjoin(Transaction, Transaction.id == StockUnit.transaction_id)
        .outerjoin(Customer, Customer.id == Transaction.customer_id)
        .filter(StockUnit.item_id == item.id)
        .order_by(StockUnit.status != "in_stock", StockUnit.received_at.desc(), StockUnit.code.desc())
    )
    return {"item_id": item.id, "name": item.name, "on": item.track_units, "units": [{
        "code": u.code, "size": barcode_rules.shown_size(item, u.size_key), "status": u.status,
        "received_at": u.received_at, "left_at": u.left_at, "assumed": u.assumed, "maker_serial": u.maker_serial,
        "sold_for": (txn.gross_amount / max(1, txn.quantity or 1)).quantize(Decimal("0.01")) if txn else None,
        "customer": customer,
    } for u, txn, customer in rows]}


@router.get("/deleted", response_model=list[ItemRow])
def deleted_items(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Deleted in the last 30 days, newest first."""
    return db.query(InventoryItem).filter(
        InventoryItem.user_id == user.id, InventoryItem.deleted_at > datetime.now(timezone.utc) - variants.KEEP_DELETED,
    ).order_by(InventoryItem.deleted_at.desc()).limit(100).all()


@router.post("/{item_id}/restore", response_model=ItemResponse)
def restore_item(item_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = db.query(InventoryItem).filter_by(id=item_id, user_id=user.id).with_for_update().first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found.")
    if item.deleted_at:
        enforce_item_limit(user, db)
        item.deleted_at = None
        enqueue_stock_change(db, item)  # its sheet row and listings showed none
        db.commit()
    return item


@router.get("/{item_id}/units", response_model=UnitsOut)
def list_units(item_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return _units(db, variants.lock(db, user.id, item_id))


class SwitchIn(BaseModel):
    on: bool


@router.put("/{item_id}/units", response_model=UnitsOut)
def switch_units(item_id: UUID, body: SwitchIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Number every single unit of this item, or stop. Numbers already given are kept."""
    item = variants.lock(db, user.id, item_id)
    if body.on and not item.track_units:
        if (item.quantity or 0) > units.MAX_PER_ITEM:
            raise HTTPException(status_code=409, detail=f"Single numbers work for up to {units.MAX_PER_ITEM:,} of one item.")
        units.settle(db, item, grow=False)  # what left while this was off
        units.start(db, item)
    item.track_units = body.on
    db.commit()
    return _units(db, item)


class UnitPatch(BaseModel):
    here: Optional[bool] = None  # false: lost, broken or added by mistake
    maker_serial: Optional[str] = Field(default=None, max_length=100)


@router.patch("/{item_id}/units/{code}", response_model=UnitsOut)
def update_unit(
    item_id: UUID, code: str, body: UnitPatch, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    item = variants.lock(db, user.id, item_id)
    unit = units.find(db, user.id, code)
    if not unit or unit.item_id != item.id:
        raise HTTPException(status_code=404, detail="That number isn't on this item.")
    try:
        if "maker_serial" in body.model_fields_set:
            unit.maker_serial = barcode_rules.clean_code(body.maker_serial or "") or None
            db.flush()
        if body.here is not None:
            variants.set_unit_status(db, item, unit, body.here)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Another one in stock already has that serial number.")
    except HTTPException:
        db.rollback()
        raise
    return _units(db, item)


# ─── Deliveries ──────────────────────────────────────────────────────────────

class RestockEntry(BaseModel):
    id: UUID
    created_at: datetime
    quantity: int
    lines: list[dict]
    undone_at: Optional[datetime]

    model_config = {"from_attributes": True}


def _deliveries(db: Session, item: InventoryItem):
    return db.query(StockMovement).filter_by(item_id=item.id, kind="receive").filter(StockMovement.lines.isnot(None))


@router.get("/{item_id}/restocks", response_model=list[RestockEntry])
def list_restocks(item_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = db.query(InventoryItem).filter_by(id=item_id, user_id=user.id, deleted_at=None).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found.")
    return _deliveries(db, item).order_by(StockMovement.created_at.desc()).limit(50).all()


class UndoIn(BaseModel):
    undone: bool


@router.put("/{item_id}/restocks/{restock_id}", response_model=list[RestockEntry])
def undo_restock(
    item_id: UUID, restock_id: UUID, body: UndoIn, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """Take back exactly one delivery, or put it back."""
    from app.services.google_sheets import enqueue_sheet_push

    item = variants.lock(db, user.id, item_id)
    movement = _deliveries(db, item).filter(StockMovement.id == restock_id).populate_existing().first()
    if not movement:
        raise HTTPException(status_code=404, detail="Delivery not found.")
    try:
        variants.undo_restock(db, item, movement, body.undone)
    except HTTPException:
        db.rollback()
        raise
    enqueue_sheet_push(db, item)
    db.commit()
    return _deliveries(db, item).order_by(StockMovement.created_at.desc()).limit(50).all()
