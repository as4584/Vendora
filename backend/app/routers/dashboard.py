"""Dashboard router — /api/v1/dashboard

Provides aggregated business metrics per ROADMAP Sprint 2:
    Revenue today, net profit, inventory value.
"""
from datetime import datetime, timedelta, timezone, tzinfo
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.timezone import seller_zone
from app.models.user import User
from app.schemas.dashboard import (
    AdvancedAnalyticsResponse,
    DashboardResponse,
    SavingsResponse,
    ShowStartRequest,
    ShowSummaryResponse,
)
from app.services.estimates import totals as estimate_totals
from app.services.show_summary import build_show_summary
from app.models.inventory import InventoryItem
from app.models.transaction import Transaction
from app.services.profit import (
    get_revenue,
    get_refund_total,
    get_net_profit,
    get_inventory_value,
    get_item_counts,
    get_transaction_counts,
)

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("", response_model=DashboardResponse)
def get_dashboard(
    zone: tzinfo = Depends(seller_zone),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return all dashboard metrics for the current user."""
    now = datetime.now(zone)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=today_start.weekday())
    month_start = today_start.replace(day=1)

    uid = current_user.id

    # Revenue (gross sales - refunds)
    rev_today = get_revenue(db, uid, since=today_start) - get_refund_total(db, uid, since=today_start)
    rev_week = get_revenue(db, uid, since=week_start) - get_refund_total(db, uid, since=week_start)
    rev_month = get_revenue(db, uid, since=month_start) - get_refund_total(db, uid, since=month_start)

    # Net profit
    profit_today = get_net_profit(db, uid, since=today_start)
    profit_week = get_net_profit(db, uid, since=week_start)
    profit_month = get_net_profit(db, uid, since=month_start)
    profit_all = get_net_profit(db, uid)

    # Inventory
    inv = get_inventory_value(db, uid)
    counts = get_item_counts(db, uid)
    txn_counts = get_transaction_counts(db, uid)

    return DashboardResponse(
        revenue_today=rev_today,
        revenue_week=rev_week,
        revenue_month=rev_month,
        net_profit_today=profit_today,
        net_profit_week=profit_week,
        net_profit_month=profit_month,
        net_profit_all_time=profit_all,
        total_inventory_value=inv["total_inventory_value"],
        total_expected_value=inv["total_expected_value"],
        potential_profit=inv["potential_profit"],
        total_items=counts["total_items"],
        items_in_stock=counts["items_in_stock"],
        items_listed=counts["items_listed"],
        items_sold=counts["items_sold"],
        units_in_stock=inv["units_in_stock"],
        items_missing_price=inv["items_missing_price"],
        items_missing_cost=inv["items_missing_cost"],
        **estimate_totals(db, uid),
        total_transactions=txn_counts["total_transactions"],
        total_refunds=txn_counts["total_refunds"],
    )


@router.get("/advanced", response_model=AdvancedAnalyticsResponse)
def get_advanced_analytics(
    days: int = 30,
    zone: tzinfo = Depends(seller_zone),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return Pro analytics with daily trends and category performance."""
    if current_user.subscription_tier != "pro":
        raise HTTPException(status_code=403, detail="Advanced analytics requires Pro.")
    days = max(7, min(days, 90))
    first = datetime.now(zone).date() - timedelta(days=days - 1)
    start = datetime(first.year, first.month, first.day, tzinfo=zone)
    transactions = db.query(Transaction).filter(
        Transaction.user_id == current_user.id,
        Transaction.created_at >= start,
        Transaction.status.in_(["completed", "refunded"]),
    ).all()

    daily_map: dict[str, dict] = {}
    category_map: dict[str, dict] = {}
    sale_revenue = Decimal("0")
    sale_net = Decimal("0")
    orders, sold = set(), Decimal("0")
    item_ids = {txn.item_id for txn in transactions if txn.item_id}
    items = db.query(InventoryItem).filter(InventoryItem.id.in_(item_ids)).all() if item_ids else []
    item_categories = {item.id: item.category or "Uncategorized" for item in items}

    for transaction in transactions:
        date_key = transaction.created_at.astimezone(zone).date().isoformat()
        bucket = daily_map.setdefault(date_key, {"revenue": Decimal("0"), "net": Decimal("0"), "transactions": 0})
        sign = Decimal("-1") if transaction.is_refund else Decimal("1")
        bucket["revenue"] += sign * transaction.gross_amount
        cost = transaction.cost_amount or Decimal("0")
        bucket["net"] += transaction.net_amount - cost
        bucket["transactions"] += 1
        # Refunds come off the totals too, so these match Home.
        sale_revenue += sign * transaction.gross_amount
        sale_net += transaction.net_amount - cost
        category = item_categories.get(transaction.item_id, "Uncategorized")
        cat = category_map.setdefault(category, {"revenue": Decimal("0"), "units_sold": 0})
        cat["revenue"] += sign * transaction.gross_amount
        cat["units_sold"] += int(sign) * transaction.quantity
        if not transaction.is_refund:
            orders.add(transaction.order_id or transaction.invoice_id or transaction.id)
            sold += transaction.gross_amount

    daily = []
    for offset in range(days):
        date_key = (first + timedelta(days=offset)).isoformat()
        bucket = daily_map.get(date_key, {"revenue": Decimal("0"), "net": Decimal("0"), "transactions": 0})
        daily.append({"date": date_key, **bucket})

    counts = get_item_counts(db, current_user.id)
    total_items = counts["total_items"]
    sell_through = (Decimal(counts["items_sold"]) / Decimal(total_items) * 100) if total_items else Decimal("0")
    categories = [
        {"category": category, **metrics}
        for category, metrics in sorted(category_map.items(), key=lambda entry: entry[1]["revenue"], reverse=True)
    ]
    return AdvancedAnalyticsResponse(
        period_days=days,
        revenue=sale_revenue,
        net=sale_net,
        average_order_value=sold / len(orders) if orders else Decimal("0"),
        sell_through_rate=sell_through,
        daily=daily,
        categories=categories,
    )


def local_day_start(now: datetime, tz_offset_minutes: int | None) -> datetime:
    """UTC instant of the seller's local midnight for *now* (UTC midnight if no offset)."""
    offset = timedelta(minutes=tz_offset_minutes or 0)
    local = now - offset
    return local.replace(hour=0, minute=0, second=0, microsecond=0) + offset


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


@router.get("/show-summary", response_model=ShowSummaryResponse)
def show_summary(
    since: datetime | None = Query(None, description="Window start; default: show start, else start of today (UTC)"),
    until: datetime | None = Query(None, description="Window end; default: now"),
    tz_offset_minutes: int | None = Query(
        None, ge=-14 * 60, le=14 * 60,
        description="Client Date.getTimezoneOffset() (minutes UTC is ahead of local, e.g. 300 for "
                    "New York in winter); 'today' then starts at the seller's local midnight",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Close out a show: units, sales, discounts, tax, fees, cost, profit,
    money by payment method (to count the cash box), top items, refunds."""
    now = datetime.now(timezone.utc)
    end = _aware(until) if until else now
    if since:
        start = _aware(since)
    elif current_user.show_started_at:
        start = _aware(current_user.show_started_at)
    else:
        start = local_day_start(now, tz_offset_minutes)
    if start >= end:
        raise HTTPException(status_code=422, detail="since must be before until")
    data = build_show_summary(db, current_user.id, start, end)
    return ShowSummaryResponse(show_started_at=current_user.show_started_at, **data)


@router.put("/show-start", response_model=ShowSummaryResponse)
def start_show(
    payload: ShowStartRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Mark when the current show began (default: now); the summary counts from it."""
    now = datetime.now(timezone.utc)
    started = _aware(payload.started_at) if payload.started_at else now
    if started > now:
        raise HTTPException(status_code=422, detail="The show can't start in the future")
    current_user.show_started_at = started
    db.add(current_user)
    db.commit()
    end = max(now, started + timedelta(seconds=1))
    data = build_show_summary(db, current_user.id, started, end)
    return ShowSummaryResponse(show_started_at=started, **data)


@router.delete("/show-start", status_code=204)
def end_show(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Clear the show start; the summary falls back to today."""
    current_user.show_started_at = None
    db.add(current_user)
    db.commit()


@router.get("/savings", response_model=SavingsResponse)
def get_savings_this_month(
    zone: tzinfo = Depends(seller_zone),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Time and fees Resqlo handled for the seller this calendar month."""
    from app.services.savings import get_savings, month_start

    return get_savings(db, current_user.id, month_start(datetime.now(zone)))
