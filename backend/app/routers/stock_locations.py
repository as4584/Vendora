"""Inventory Intelligence endpoints. Contract: docs/features/INVENTORY_INTELLIGENCE.md

Mounted before the inventory router so /inventory/{item_id} can't shadow them.
Every query is scoped to the signed-in business; other businesses' ids are 404.
"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user
from app.models.locations import InventoryLocation, StockMovement
from app.models.user import User
from app.services import barcode_rules, stock_locations as stock

router = APIRouter(prefix="/inventory", tags=["inventory-intelligence"])
LabelLayout = Literal["thermal", "large", "sheet"]
MAX_UNITS = 100_000


class LevelOut(BaseModel):
    location_id: UUID
    quantity: int


class ScanSizeOut(BaseModel):
    size: str
    quantity: int
    codes: list[str]


class ScanUnitOut(BaseModel):
    code: str
    size_key: str
    status: str

    model_config = {"from_attributes": True}


class ScanItemOut(BaseModel):
    id: UUID
    name: str
    rsq_code: Optional[str]
    sku: Optional[str]
    upc: Optional[str]
    serial_number: Optional[str]
    size: Optional[str]
    color: Optional[str]
    status: str
    quantity: int
    sold: int
    buy_price: Optional[Decimal]
    expected_sell_price: Optional[Decimal]
    codes: list[str]
    identifiers: list[str]  # of those codes, the ones our own labels carry
    sizes: list[ScanSizeOut]
    units: list[ScanUnitOut]  # numbered units that can be sold by their own sticker
    levels: list[LevelOut]


class LocationOut(BaseModel):
    id: UUID
    code: str
    name: Optional[str]
    barcode: str
    units: int
    products: int


class RuleOut(BaseModel):
    prefix: Optional[str]
    suffix: Optional[str]
    min_length: Optional[int]
    max_length: Optional[int]
    strip_prefix: bool
    strip_suffix: bool
    slice_start: Optional[int]
    slice_length: Optional[int]
    lookup_field: str
    enabled: bool

    model_config = {"from_attributes": True}


class ScanIndexOut(BaseModel):
    generated_at: datetime
    items: list[ScanItemOut]
    locations: list[LocationOut]
    rules: list[RuleOut]


class LookupOut(BaseModel):
    code: str
    kind: Literal["item", "location", "unknown"]
    matched_by: Optional[str]
    item: Optional[ScanItemOut]
    location: Optional[LocationOut]
    size: Optional[str] = None
    unit: Optional[ScanUnitOut] = None


@router.get("/scan-index", response_model=ScanIndexOut)
def scan_index(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Everything a phone needs to scan with no signal."""
    return {
        "generated_at": datetime.now(timezone.utc),
        "items": stock.scan_items(db, user.id),
        "locations": stock.locations_out(db, user.id),
        "rules": barcode_rules.user_rules(db, user.id),
    }


@router.get("/lookup", response_model=LookupOut)
def lookup(
    code: str = Query(min_length=1, max_length=barcode_rules.MAX_SCAN_LENGTH),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return stock.lookup(db, user.id, code)


# ─── Identifiers ─────────────────────────────────────────────────────────────

class GenerateIn(BaseModel):
    item_ids: list[UUID] = Field(min_length=1, max_length=500)


class IdentifierOut(BaseModel):
    item_id: UUID
    rsq_code: str
    sku: Optional[str]


class GenerateOut(BaseModel):
    items: list[IdentifierOut]


@router.post("/identifiers/generate", response_model=GenerateOut)
def generate_identifiers(body: GenerateIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    items = stock.ensure_identifiers(db, user.id, body.item_ids)
    db.commit()
    return {"items": [{"item_id": i.id, "rsq_code": i.rsq_code, "sku": i.sku} for i in items]}


# ─── Locations ───────────────────────────────────────────────────────────────

class LocationIn(BaseModel):
    code: str = Field(max_length=80)
    name: Optional[str] = Field(default=None, max_length=80)


class LocationPatch(BaseModel):
    code: Optional[str] = Field(default=None, max_length=80)
    name: Optional[str] = Field(default=None, max_length=80)


class GridIn(BaseModel):
    prefix: str = Field(max_length=20)
    rows: int = Field(ge=1, le=26)
    columns: int = Field(ge=1, le=50)


class GridOut(BaseModel):
    created: list[LocationOut]
    skipped: list[str]


class ShelfItemOut(BaseModel):
    item: ScanItemOut
    quantity: int


class LocationDetailOut(BaseModel):
    location: LocationOut
    items: list[ShelfItemOut]


@router.get("/locations", response_model=list[LocationOut])
def list_locations(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return stock.locations_out(db, user.id)


@router.post("/locations", response_model=LocationOut, status_code=status.HTTP_201_CREATED)
def create_location(body: LocationIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    location = stock.create_location(db, user.id, body.code, body.name)
    db.commit()
    return stock.locations_out(db, user.id, [location])[0]


@router.post("/locations/bulk", response_model=GridOut)
def create_location_grid(body: GridIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    created, skipped = stock.create_grid(db, user.id, body.prefix, body.rows, body.columns)
    db.commit()
    return {"created": stock.locations_out(db, user.id, created), "skipped": skipped}


@router.get("/locations/labels.pdf")
def location_labels(
    ids: str = Query(..., description="Comma-separated location ids (max 200)"),
    layout: LabelLayout = "large",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    from app.services.labels import LocationLabel, build_location_labels_pdf

    try:
        wanted = [UUID(part.strip()) for part in ids.split(",") if part.strip()]
    except ValueError:
        raise HTTPException(status_code=422, detail="ids must be shelf UUIDs")
    if not wanted or len(wanted) > 200:
        raise HTTPException(status_code=422, detail="Pick between 1 and 200 shelves")
    found = db.query(InventoryLocation).filter(
        InventoryLocation.user_id == user.id, InventoryLocation.id.in_(wanted)).all()
    if not found:
        raise HTTPException(status_code=404, detail="Shelves not found")
    found.sort(key=lambda x: stock.natural_key(x.code))
    pdf = build_location_labels_pdf([LocationLabel(code=x.code, name=x.name, barcode=x.barcode) for x in found], layout)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="resqlo-shelf-labels.pdf"'})


@router.get("/locations/{location_id}", response_model=LocationDetailOut)
def get_location(location_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    location = stock.get_location(db, user.id, location_id)
    return {"location": stock.locations_out(db, user.id, [location])[0],
            "items": stock.location_items(db, user.id, location.id)}


@router.patch("/locations/{location_id}", response_model=LocationOut)
def update_location(
    location_id: UUID, body: LocationPatch, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    location = stock.get_location(db, user.id, location_id, lock="change")
    stock.update_location(db, location, body.model_dump(exclude_unset=True))
    db.commit()
    return stock.locations_out(db, user.id, [location])[0]


@router.delete("/locations/{location_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_location(location_id: UUID, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    stock.delete_location(db, user.id, location_id)
    db.commit()


# ─── Movements and counts ────────────────────────────────────────────────────

class MovementIn(BaseModel):
    client_request_id: str = Field(min_length=1, max_length=64)
    kind: Literal["move", "receive"]
    item_id: UUID
    from_location_id: Optional[UUID] = None
    to_location_id: Optional[UUID] = None
    quantity: int = Field(ge=1, le=MAX_UNITS)

    @model_validator(mode="after")
    def _route(self):
        if self.kind == "receive" and self.from_location_id:
            raise ValueError("Received stock doesn't come from a shelf.")
        if self.kind == "move" and self.from_location_id == self.to_location_id:
            raise ValueError("Pick a different shelf to move to.")
        return self


class MovementOut(BaseModel):
    id: UUID
    kind: str
    item_id: UUID
    from_location_id: Optional[UUID]
    to_location_id: Optional[UUID]
    from_code: Optional[str]
    to_code: Optional[str]
    quantity: int
    created_at: datetime

    model_config = {"from_attributes": True}


class MovementResult(BaseModel):
    movement: MovementOut
    item: ScanItemOut
    duplicate: bool


class CountLine(BaseModel):
    item_id: UUID
    counted: int = Field(ge=0, le=MAX_UNITS)
    expected: int = Field(ge=0, le=MAX_UNITS)


class CountIn(BaseModel):
    client_request_id: str = Field(min_length=1, max_length=64)
    location_id: UUID
    lines: list[CountLine] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def _one_line_per_item(self):
        if len({line.item_id for line in self.lines}) != len(self.lines):
            raise ValueError("Each item can appear once in a count.")
        return self


class CountLineOut(BaseModel):
    item_id: UUID
    delta: int
    quantity: int


class CountOut(BaseModel):
    lines: list[CountLineOut]
    duplicate: bool


@router.post("/movements", response_model=MovementResult, status_code=status.HTTP_201_CREATED)
def create_movement(body: MovementIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Move units between shelves, or receive new stock. Safe to replay."""
    movement, duplicate = stock.record_movement(
        db, user.id, user.id, body.client_request_id, body.kind, body.item_id,
        body.from_location_id, body.to_location_id, body.quantity,
    )
    db.commit()
    return {"movement": movement, "duplicate": duplicate, "item": stock.scan_items(db, user.id, [body.item_id])[0]}


@router.get("/movements", response_model=list[MovementOut])
def list_movements(
    item_id: Optional[UUID] = None,
    location_id: Optional[UUID] = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = db.query(StockMovement).filter(StockMovement.user_id == user.id)
    if item_id:
        query = query.filter(StockMovement.item_id == item_id)
    if location_id:
        query = query.filter(or_(StockMovement.from_location_id == location_id, StockMovement.to_location_id == location_id))
    return query.order_by(StockMovement.created_at.desc(), StockMovement.id).limit(limit).all()


@router.post("/counts", response_model=CountOut)
def create_count(body: CountIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    lines, duplicate = stock.record_count(
        db, user.id, user.id, body.client_request_id, body.location_id, body.lines)
    db.commit()
    return {"lines": lines, "duplicate": duplicate}
