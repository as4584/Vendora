"""Pydantic schemas for Inventory endpoints."""
from datetime import datetime
from decimal import Decimal
from uuid import UUID
from typing import Any, Optional

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field

from app.services.barcode_rules import CODE_LIMIT, clean_code


def _fit_upc(value):
    """A long QR scanned into the UPC field is shortened, not rejected."""
    if isinstance(value, str):
        value = value.strip()
        # Long codes take the same short form a scan resolves to.
        return clean_code(value) if len(value) > CODE_LIMIT else value
    return value


class SizeVariant(BaseModel):
    """A single size/quantity pair stored inside custom_attributes.variants."""
    size: str
    quantity: int = Field(1, ge=0)


class PhotoUpdate(BaseModel):
    """Payload for PATCH /inventory/{id}/photos."""
    photo_front: str | None = None   # base64 data URL or remote URL
    photo_back: str | None = None    # base64 data URL or remote URL


class InventoryImportRequest(BaseModel):
    """Import inventory from a public/read-only spreadsheet link."""
    url: str = Field(..., max_length=2048)
    dry_run: bool = False
    source_name: str | None = Field(None, max_length=100)


class InventoryImportIssue(BaseModel):
    row: int
    message: str


class InventoryImportResult(BaseModel):
    dry_run: bool
    rows_seen: int
    rows_importable: int
    created: int
    updated: int
    skipped: int
    errors: list[InventoryImportIssue]
    warnings: list[InventoryImportIssue]
    sample_items: list[dict[str, Any]]


VALID_STATUSES = ["in_stock", "listed", "sold", "shipped", "paid", "archived"]


class ItemCreate(BaseModel):
    name: str = Field(..., max_length=255)
    category: str | None = Field(None, max_length=100)
    sku: str | None = Field(None, max_length=100)
    upc: Annotated[str | None, BeforeValidator(_fit_upc)] = Field(None, max_length=50)
    size: str | None = Field(None, max_length=50)
    color: str | None = Field(None, max_length=50)
    condition: str | None = Field(None, max_length=50)
    serial_number: str | None = Field(None, max_length=100)
    custom_attributes: dict[str, Any] | None = None
    buy_price: Decimal | None = Field(None, ge=0, decimal_places=2)
    expected_sell_price: Decimal | None = Field(None, ge=0, decimal_places=2)
    actual_sell_price: Decimal | None = Field(None, ge=0, decimal_places=2)
    platform: str | None = Field(None, max_length=100)
    photo_front_url: str | None = None
    photo_back_url: str | None = None
    quantity: int = Field(1, ge=1)
    vendor_name: str | None = Field(None, max_length=255)
    notes: str | None = None
    # The same id again (a lost reply, a retry) returns the item already made.
    client_request_id: str | None = Field(None, min_length=8, max_length=64)


class ItemUpdate(BaseModel):
    name: str | None = Field(None, max_length=255)
    category: str | None = Field(None, max_length=100)
    sku: str | None = Field(None, max_length=100)
    upc: Annotated[str | None, BeforeValidator(_fit_upc)] = Field(None, max_length=50)
    size: str | None = Field(None, max_length=50)
    color: str | None = Field(None, max_length=50)
    condition: str | None = Field(None, max_length=50)
    serial_number: str | None = Field(None, max_length=100)
    custom_attributes: dict[str, Any] | None = None
    buy_price: Decimal | None = Field(None, ge=0, decimal_places=2)
    expected_sell_price: Decimal | None = Field(None, ge=0, decimal_places=2)
    actual_sell_price: Decimal | None = Field(None, ge=0, decimal_places=2)
    platform: str | None = Field(None, max_length=100)
    photo_front_url: str | None = None
    photo_back_url: str | None = None
    quantity: int | None = Field(None, ge=0)
    # The quantity the client saw when the edit started. When given, only the
    # user's change (quantity - expected_quantity) is applied, so sales or
    # syncs that happened meanwhile aren't overwritten.
    expected_quantity: int | None = Field(None, ge=0)
    # The same for sizes: what the client saw, so only its own changes are applied.
    expected_variants: list[dict[str, Any]] | None = None
    # The same id again never applies a stock change twice.
    client_request_id: str | None = Field(None, min_length=8, max_length=64)
    vendor_name: str | None = Field(None, max_length=255)
    notes: str | None = None


class StatusUpdate(BaseModel):
    status: str = Field(..., description="Target status for state transition")


class PriceSource(BaseModel):
    """One place an estimate came from."""
    name: str
    price: str
    url: str | None = None
    date: str | None = None


class EstimateResponse(BaseModel):
    """What similar items go for. Never the seller's own price."""
    value: Decimal
    low: Decimal
    high: Decimal
    listing_count: int
    kind: str
    checked_at: datetime
    matched_title: str | None = None
    matched_image: str | None = None
    source_name: str | None = None
    sources: list[PriceSource] | None = None

    model_config = {"from_attributes": True}


class EstimateOption(BaseModel):
    id: str
    title: str
    image_url: str | None = None
    price: str | None = None


class EstimateAnswer(BaseModel):
    option_id: str | None = Field(None, max_length=40)  # None: none of these, or the estimate is wrong


class ItemResponse(BaseModel):
    id: UUID
    user_id: UUID
    name: str
    category: str | None
    sku: str | None
    upc: str | None
    size: str | None
    color: str | None
    condition: str | None
    serial_number: str | None
    custom_attributes: dict[str, Any] | None
    buy_price: Decimal | None
    expected_sell_price: Decimal | None
    actual_sell_price: Decimal | None
    platform: str | None
    status: str
    photo_front_url: str | None = None
    photo_back_url: str | None = None
    quantity: int = 1
    vendor_name: str | None = None
    notes: str | None = None
    source: str | None = None
    external_id: str | None = None
    rsq_code: str | None = None
    track_units: bool = False
    estimate: EstimateResponse | None = None
    estimate_options: list[EstimateOption] | None = None
    estimate_hint: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ItemRow(ItemResponse):
    """An item in a list: its photo is the little copy, and the back one is left out."""
    photo_front_url: str | None = Field(None, validation_alias="photo_thumb")
    photo_back_url: str | None = Field(None, validation_alias="photo_not_in_lists")


class PaginatedItems(BaseModel):
    items: list[ItemRow]
    total: int
    page: int
    per_page: int
    pages: int


class InventoryActivityEntry(BaseModel):
    """One stock/activity event for an inventory item."""

    id: UUID
    inventory_item_id: UUID
    delta_quantity: int
    quantity_after: int
    event_type: str
    source_type: str | None = None
    source_id: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


# ─── Import schemas ────────────────────────────────────────────────────

class ImportRowResult(BaseModel):
    """Preview or commit result for a single CSV row."""
    id: Optional[UUID] = None       # InventoryImportRow id — target of PATCH .../rows/{row_id}
    row_number: int
    action: Optional[str]           # create | update | skip | error
    inventory_item_id: Optional[UUID] = None
    mapped_data: Optional[dict[str, Any]] = None
    match_key: Optional[str] = None
    match_value: Optional[str] = None
    error_message: Optional[str] = None


class ImportRowUpdate(BaseModel):
    """PATCH body for one previewed import row.

    ``data`` replaces the row's mapped fields (validated exactly like a CSV
    cell); ``skip`` discards the row (true) or restores it (false).
    """
    data: Optional[dict[str, Any]] = None
    skip: Optional[bool] = None


class ImportJobResponse(BaseModel):
    """Status and summary for a spreadsheet import job."""
    id: UUID
    status: str                     # pending | previewed | committed | failed
    filename: Optional[str] = None
    field_mapping: Optional[dict[str, Any]] = None
    total_rows: int
    rows_created: int
    rows_updated: int
    rows_skipped: int
    rows_errored: int
    created_at: datetime
    updated_at: datetime
    # While a big .xlsx is processed in the background (status "pending").
    progress: Optional[dict[str, int]] = None   # {"done": photos read, "total": photos}
    error: Optional[str] = None                 # why a background preview failed

    model_config = {"from_attributes": True}


class ImportPreviewResponse(BaseModel):
    """Response for POST /inventory/imports/preview."""
    job_id: UUID
    status: str
    filename: Optional[str] = None
    detected_mapping: dict[str, str]  # csv_col → canonical_field
    rows: list[ImportRowResult]
    total_rows: int
    rows_to_create: int
    rows_to_update: int
    rows_to_skip: int
    rows_errored: int


class ImportCommitResponse(BaseModel):
    """Response for POST /inventory/imports/{job_id}/commit."""
    job_id: UUID
    status: str
    rows_created: int
    rows_updated: int
    rows_skipped: int
    rows_errored: int
