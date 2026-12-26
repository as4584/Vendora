"""Identifiers, restocking and labels for each sellable size.

Contract: docs/features/INVENTORY_INTELLIGENCE.md. Mounted before the inventory router.
"""
from decimal import Decimal
from typing import Annotated, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user
from app.models.inventory import InventoryItem
from app.models.locations import StockMovement
from app.models.user import User
from app.services import labels, units, variants
from app.services.barcode_rules import MAX_SCAN_LENGTH, shown_size, size_key

router = APIRouter(prefix="/inventory/{item_id}", tags=["variants"])
MAX_UNITS = 100_000


class VariantOut(BaseModel):
    size: Optional[str]
    quantity: int
    identifier: str
    codes: list[str]  # other barcodes that also mean this size

    model_config = {"from_attributes": True}


class VariantsOut(BaseModel):
    item_id: UUID
    name: str
    color: Optional[str]
    size: Optional[str]
    price: Optional[Decimal]
    quantity: int
    sized: bool
    track_units: bool  # each single unit has its own number
    variants: list[VariantOut]


class IdentifierIn(BaseModel):
    size: Optional[str] = Field(default=None, max_length=50)
    code: str = Field(min_length=1, max_length=MAX_SCAN_LENGTH)


class RestockLine(BaseModel):
    size: Optional[str] = Field(default=None, max_length=50)
    quantity: int = Field(ge=1, le=MAX_UNITS)
    identifier: Optional[str] = Field(default=None, max_length=MAX_SCAN_LENGTH)  # only for a new size


class RestockIn(BaseModel):
    client_request_id: str = Field(min_length=1, max_length=64)
    lines: list[RestockLine] = Field(min_length=1, max_length=variants.MAX_SIZES)
    # The size of the units already here, when an item without sizes gets its second one.
    current_size: Optional[str] = Field(default=None, max_length=50)

    @field_validator("lines")
    @classmethod
    def _once_each(cls, lines):
        if len({size_key(line.size) for line in lines}) != len(lines):
            raise ValueError("Each size can appear once.")
        return lines


class RestockOut(VariantsOut):
    restock_id: UUID  # undo it with PUT /restocks/{restock_id}
    added: int
    duplicate: bool


def _out(db: Session, item: InventoryItem) -> dict:
    rows = variants.listing(db, item)
    return {"item_id": item.id, "name": item.name, "color": item.color, "size": item.size,
            "price": item.expected_sell_price, "quantity": item.quantity or 0,
            "track_units": item.track_units, "sized": rows[0].size is not None, "variants": rows}


@router.get("/variants", response_model=VariantsOut)
def list_variants(item_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Every size with its stock and identifier. Missing identifiers are made here, once."""
    out = _out(db, variants.lock(db, user.id, item_id))
    db.commit()
    return out


@router.put("/identifier", response_model=VariantsOut)
def set_identifier(
    item_id: UUID, body: IdentifierIn, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    item = variants.lock(db, user.id, item_id)
    variants.set_identifier(db, item, body.size, body.code)
    out = _out(db, item)
    db.commit()
    return out


@router.post("/restock", response_model=RestockOut)
def restock(item_id: UUID, body: RestockIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Add stock to one or many sizes at once. Safe to replay."""
    from app.services.google_sheets import enqueue_sheet_push

    item = variants.lock(db, user.id, item_id)
    try:
        duplicate = variants.restock(db, user.id, item, body.client_request_id, body.lines, body.current_size)
    except HTTPException:
        db.rollback()
        raise
    if not duplicate:
        enqueue_sheet_push(db, item)
    movement = db.query(StockMovement.id).filter_by(
        user_id=user.id, client_request_id=body.client_request_id, item_id=item.id).scalar()
    out = {**_out(db, item), "restock_id": movement, "added": sum(line.quantity for line in body.lines), "duplicate": duplicate}
    db.commit()
    return out


# ─── Labels ──────────────────────────────────────────────────────────────────

Part = Literal["name", "variant", "price", "code"]
Inches = Annotated[float, Query(ge=0.75, le=6)]


def _labels(
    db: Session, user: User, item_id: UUID, sizes: list[str], show: list[str], copies: list[int], unit: list[str],
) -> list[labels.VariantLabel]:
    item = variants.lock(db, user.id, item_id)
    by_key = {size_key(v.size): v for v in variants.listing(db, item)}
    db.commit()
    missing = [s for s in sizes if size_key(s) not in by_key]
    if missing:
        raise HTTPException(status_code=404, detail=f"Size {missing[0] or 'missing'} isn't on this item.")
    rows = [by_key[size_key(s)] for s in sizes]
    if unit:
        found = [units.find(db, user.id, code) for code in unit]
        if any(u is None or u.item_id != item.id for u in found):
            raise HTTPException(status_code=404, detail="That number isn't on this item.")
        return [labels.variant_label(item, shown_size(item, u.size_key), u.code, show) for u in found]
    out = []
    for row, count in zip(rows, copies):
        codes = [row.identifier] * count
        if item.track_units:  # the newest ones: right after a delivery, exactly what came in
            codes = [u.code for u in units.in_stock(db, item.id, size_key(row.size))[-count:]]
            if len(codes) < count and not (count == 1 and len(sizes) == 1):
                raise HTTPException(status_code=409, detail=f"Only {len(codes)} in stock"
                                    f"{f' in size {row.size}' if row.size else ''}, and each one gets a single sticker.")
        out += [labels.variant_label(item, row.size, code, show) for code in codes or [row.identifier]]
    return out


class PreviewOut(BaseModel):
    width: float
    height: float
    code: str
    ops: list[dict]


@router.get("/labels/preview", response_model=PreviewOut)
def preview_label(
    item_id: UUID, size: str = "", unit: Optional[str] = None, w: Inches = 2.25, h: Inches = 1.25,
    show: list[Part] = Query(default=[]),
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """The same drawing the PDF uses, for the phone to show before printing."""
    label = _labels(db, user, item_id, [] if unit else [size], show, [1], [unit] if unit else [])[0]
    return {"width": w, "height": h, "code": label.code, "ops": labels.variant_ops(label, w, h)}


@router.get("/labels.pdf")
def print_labels(
    item_id: UUID,
    size: list[str] = Query(default=[""], max_length=variants.MAX_SIZES),
    copies: list[int] = Query(default=[1], max_length=variants.MAX_SIZES),
    unit: list[str] = Query(default=[], max_length=labels.MAX_LABELS),
    w: Inches = 2.25, h: Inches = 1.25, sheet: bool = False,
    show: list[Part] = Query(default=[]),
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """Labels for exact sizes. Never changes stock or identifiers, so it can be reprinted any time."""
    if len(size) != len(copies) or min(copies) < 1:
        raise HTTPException(status_code=422, detail="Send one copy count per size.")
    if sum(copies) > labels.MAX_LABELS:
        raise HTTPException(status_code=422, detail=f"One print holds up to {labels.MAX_LABELS} labels.")
    made = _labels(db, user, item_id, [] if unit else size, show, copies, unit)
    pdf = labels.build_variant_labels_pdf(made, w, h, sheet)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="resqlo-labels.pdf"'})
