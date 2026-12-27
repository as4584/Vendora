"""Inventory service — State machine enforcement + stock mutation.

Per STATE_MACHINES.md:
  Inventory states: in_stock, listed, sold, shipped, paid, archived
  Transitions are strictly enforced.
  Cannot revert from paid → in_stock.
  archived is a terminal state.

Stock mutation functions (deduct_stock / restore_stock) are the sole
write path for quantity changes. Every mutation writes an immutable
InventoryStockLedger entry. Callers should supply an idempotency_key
so that webhook replays or duplicate calls are safe no-ops.
"""
import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Awaitable, Optional

import httpx
from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.inventory import InventoryExternalLink, InventoryItem, InventoryStockLedger
from app.models.transaction import Transaction

logger = logging.getLogger(__name__)


# ─── State machine ────────────────────────────────────────────────────────────

VALID_TRANSITIONS: dict[str, list[str]] = {
    "in_stock": ["listed", "sold"],
    "listed": ["sold", "in_stock"],
    "sold": ["shipped", "paid"],
    "shipped": ["paid"],
    "paid": ["archived"],
    "archived": [],  # terminal state
}

ALL_STATUSES = list(VALID_TRANSITIONS.keys())


def validate_transition(current_status: str, target_status: str) -> bool:
    """Check if a state transition is allowed."""
    return target_status in VALID_TRANSITIONS.get(current_status, [])


def transition_item(item: InventoryItem, new_status: str, db: Session) -> InventoryItem:
    """Transition an inventory item to a new status.

    Raises HTTPException 400 if the transition is invalid.
    """
    if new_status not in ALL_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "invalid_status",
                "message": f"'{new_status}' is not a valid status.",
                "valid_statuses": ALL_STATUSES,
            },
        )

    if not validate_transition(item.status, new_status):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error": "invalid_transition",
                "message": f"Cannot transition from '{item.status}' to '{new_status}'.",
                "current_status": item.status,
                "target_status": new_status,
                "allowed_transitions": VALID_TRANSITIONS[item.status],
            },
        )

    _lock_fresh(db, item)
    if new_status == "sold" and (item.quantity or 0) > 0:
        # "Sold" means none are left, or a later delivery would bring the sold ones back too.
        deduct_stock(db, item, item.quantity, "sale", "manual", str(item.id))
    item.status = new_status
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


# ─── Stock availability helpers ───────────────────────────────────────────────

def get_available_quantity(item: InventoryItem) -> int:
    """Return how many sellable units this item has right now.

    Returns 0 for sold/shipped/paid/archived items or soft-deleted items,
    regardless of the stored quantity field.
    """
    if item.deleted_at or item.status in ("sold", "shipped", "paid", "archived"):
        return 0
    return max(item.quantity, 0)


def check_availability(item: InventoryItem, requested_qty: int) -> None:
    """Raise HTTP 409 if the item does not have enough available stock."""
    available = get_available_quantity(item)
    if available < requested_qty:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "insufficient_stock",
                "message": (
                    f"Only {available} unit(s) available for '{item.name}'. "
                    f"{requested_qty} requested."
                ),
                "available": available,
                "requested": requested_qty,
                "item_id": str(item.id),
            },
        )


# ─── Stock mutation ───────────────────────────────────────────────────────────

def _lock_fresh(db: Session, item: InventoryItem) -> None:
    """Lock the item row and reload its quantity, so two concurrent sales
    (app, webhook, provider sync) can't both read the same stock and overwrite
    each other. Pending changes are flushed first so they aren't discarded."""
    db.flush()
    db.refresh(item, with_for_update=True)


def lock_items(db: Session, user_id, item_ids) -> None:
    """Lock several items in the order checkout does, so neither can end up waiting for the other."""
    db.flush()
    db.query(InventoryItem).filter(InventoryItem.user_id == user_id, InventoryItem.id.in_(set(item_ids))).order_by(
        InventoryItem.id).with_for_update().populate_existing().all()


def enqueue_stock_change(db: Session, item: InventoryItem, *, source_type: Optional[str] = None) -> None:
    from app.services.outbox import enqueue_stock_change as _enqueue  # local: avoid import cycle

    _enqueue(db, item, source_type=source_type)


def deduct_stock(
    db: Session,
    item: InventoryItem,
    quantity: int,
    event_type: str,
    source_type: str,
    source_id: str,
    idempotency_key: Optional[str] = None,
) -> Optional[InventoryStockLedger]:
    """Deduct *quantity* units from *item*, write a ledger entry, and transition
    status to 'sold' when stock reaches zero.

    Idempotency: if *idempotency_key* is provided and a ledger entry with that
    key already exists, the existing entry is returned and nothing else happens.
    This makes invoice-payment and webhook handlers safe to replay.

    Raises HTTP 409 if available stock is insufficient.
    Returns the InventoryStockLedger entry (existing or newly created).
    """
    if idempotency_key:
        existing = (
            db.query(InventoryStockLedger)
            .filter(InventoryStockLedger.idempotency_key == idempotency_key)
            .first()
        )
        if existing:
            return existing

    _lock_fresh(db, item)
    check_availability(item, quantity)

    new_qty = item.quantity - quantity
    item.quantity = new_qty
    if new_qty <= 0 and item.status in ("in_stock", "listed"):
        item.status = "sold"
    db.add(item)

    entry = InventoryStockLedger(
        inventory_item_id=item.id,
        user_id=item.user_id,
        delta_quantity=-quantity,
        quantity_after=new_qty,
        event_type=event_type,
        source_type=source_type,
        source_id=source_id,
        idempotency_key=idempotency_key,
    )
    db.add(entry)
    db.flush()  # make entry visible to same-session queries (needed with autoflush=False)
    # Same transaction: queue every provider side effect (StockX sell-out
    # delists, eBay quantity push). The jobs exist iff the sale commits.
    enqueue_stock_change(db, item, source_type=source_type)
    return entry


def restore_stock(
    db: Session,
    item: InventoryItem,
    quantity: int,
    event_type: str,
    source_type: str,
    source_id: str,
    idempotency_key: Optional[str] = None,
) -> Optional[InventoryStockLedger]:
    """Restore *quantity* units to *item* (refund), write a ledger entry, and
    revert status from 'sold' → 'in_stock' when stock rises above zero.

    Idempotency: same as deduct_stock — returns the existing entry on replay.
    Returns the InventoryStockLedger entry (existing or newly created).
    """
    if idempotency_key:
        existing = (
            db.query(InventoryStockLedger)
            .filter(InventoryStockLedger.idempotency_key == idempotency_key)
            .first()
        )
        if existing:
            return existing

    _lock_fresh(db, item)
    # Marked sold before that also cleared the count: those units are gone.
    new_qty = (0 if item.status == "sold" else item.quantity or 0) + quantity
    item.quantity = new_qty
    if item.status == "sold" and new_qty > 0:
        item.status = "in_stock"
        item.actual_sell_price = None
    db.add(item)

    entry = InventoryStockLedger(
        inventory_item_id=item.id,
        user_id=item.user_id,
        delta_quantity=quantity,
        quantity_after=new_qty,
        event_type=event_type,
        source_type=source_type,
        source_id=source_id,
        idempotency_key=idempotency_key,
    )
    db.add(entry)
    db.flush()  # make entry visible to same-session queries (needed with autoflush=False)
    # Same transaction: queue the marketplace quantity push (never double-sell).
    enqueue_stock_change(db, item, source_type=source_type)
    return entry


# ─── Connected shops (Square, Clover, Lightspeed, eBay, StockX) ───────────────

class ShopError(HTTPException):
    """A connected shop gave no usable answer, so the whole sync stops before any stock is written."""

    def __init__(self, shop: str, code: Optional[int] = None):
        self.code = code
        # Never pass the shop's own 401 on: the app would take it as being signed out of Resqlo.
        gone = code == 401
        super().__init__(status.HTTP_409_CONFLICT if gone else status.HTTP_502_BAD_GATEWAY, detail={
            "error": "shop_reconnect_required" if gone else "shop_unreachable",
            "message": f"{shop} session expired, please reconnect." if gone else
                       f"Couldn't read everything from {shop}, so your stock was not changed. We'll try again soon.",
        })

    def __str__(self) -> str:
        return self.detail["message"]


async def read_shop(shop: str, request: Awaitable[httpx.Response]) -> httpx.Response:
    try:
        resp = await request
    except httpx.HTTPError as exc:
        logger.error("%s request failed: %r", shop, exc)
        raise ShopError(shop) from exc
    if resp.status_code >= 400:
        logger.error("%s API error %s: %s", shop, resp.status_code, resp.text[:500])
        raise ShopError(shop, resp.status_code)
    return resp


async def read_shop_json(shop: str, request: Awaitable[httpx.Response]) -> dict[str, Any]:
    resp = await read_shop(shop, request)
    try:
        return resp.json()
    except ValueError as exc:
        raise ShopError(shop) from exc


def shop_time(value: Any) -> Optional[datetime]:
    """A shop's timestamp in UTC, or None when it is missing or unreadable."""
    try:
        when = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return when.astimezone(timezone.utc) if when.tzinfo else when.replace(tzinfo=timezone.utc)


def follow_shop_count(db: Session, item: InventoryItem, link: InventoryExternalLink, count: Optional[int]) -> None:
    """Move our stock by what changed in the shop since last time, so sales made in Resqlo stay sold.

    None means the shop doesn't count this item. The first count we ever see is only remembered,
    unless nobody has said anything about this item's stock yet.
    """
    if count is None:
        return
    _lock_fresh(db, item)
    db.refresh(link, with_for_update=True)  # another sync may have applied this same change
    count = max(0, count)
    before, link.last_quantity = link.last_quantity, count
    current = item.quantity or 0
    if before is None and not current and not db.query(InventoryStockLedger.id).filter_by(inventory_item_id=item.id).first():
        before = 0
    target = current if before is None else max(0, current + count - before)
    if target == current:
        return
    item.quantity = target
    if target == 0 and item.status in ("in_stock", "listed"):
        item.status = "sold"
    elif target > 0 and item.status == "sold":
        item.status = "in_stock"
        item.actual_sell_price = None
    db.add(InventoryStockLedger(
        inventory_item_id=item.id,
        user_id=item.user_id,
        delta_quantity=target - current,
        quantity_after=target,
        event_type="sync",
        source_type=link.provider,
        source_id=link.external_id,
    ))
    db.flush()
    # Sold at the counter: its listings elsewhere must not sell it again.
    enqueue_stock_change(db, item, source_type=link.provider)


def refunded_in_app(db: Session, txn: Transaction) -> bool:
    return txn.id is not None and db.query(Transaction.id).filter_by(
        original_transaction_id=txn.id, is_refund=True).first() is not None


def book_shop_sale(
    db: Session, txn: Transaction, *, total: Decimal, when: Optional[datetime], refunded: Decimal = Decimal("0.00"),
    tax: Decimal = Decimal("0.00"), sale_status: str = "completed",
) -> None:
    """Bring an imported sale in line with what the shop says now. Safe to repeat.

    A sale that was cancelled or fully refunded there becomes 'failed': 'refunded' still counts
    as income here, because it expects a refund row next to it.
    """
    if refunded_in_app(db, txn):
        return  # the refund row already takes this sale off
    if refunded > 0 and refunded >= total:
        sale_status = "failed"
    txn.status = sale_status
    txn.gross_amount = total if sale_status == "failed" else total - refunded
    txn.net_amount = txn.gross_amount - tax - (txn.fee_amount or Decimal("0.00"))
    if when:
        txn.created_at = when
    db.add(txn)
