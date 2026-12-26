"""Dashboard Pydantic schemas — aggregated business metrics."""
from datetime import datetime
from decimal import Decimal
from typing import Optional
from uuid import UUID

from pydantic import BaseModel


class DashboardResponse(BaseModel):
    """Dashboard v1 — Sprint 2 metrics."""
    # Revenue
    revenue_today: Decimal
    revenue_week: Decimal
    revenue_month: Decimal

    # Profit
    net_profit_today: Decimal
    net_profit_week: Decimal
    net_profit_month: Decimal
    net_profit_all_time: Decimal

    # Inventory value
    total_inventory_value: Decimal  # sum of buy_price for active items
    total_expected_value: Decimal   # sum of expected_sell_price for active items
    potential_profit: Decimal       # expected_value - inventory_value

    # Counts
    total_items: int
    items_in_stock: int
    items_listed: int
    items_sold: int
    # For people who only count stock: how much there is, and what still has no price.
    units_in_stock: int = 0
    items_missing_price: int = 0
    items_missing_cost: int = 0
    # Unpriced stock only, from similar listings; never part of the totals above.
    estimated_value: Decimal = Decimal("0.00")
    items_estimated: int = 0
    items_to_match: int = 0  # waiting for "Which one is it?"

    # Transactions
    total_transactions: int
    total_refunds: int


class AnalyticsPoint(BaseModel):
    date: str
    revenue: Decimal
    net: Decimal
    transactions: int


class CategoryPerformance(BaseModel):
    category: str
    revenue: Decimal
    units_sold: int


class AdvancedAnalyticsResponse(BaseModel):
    period_days: int
    revenue: Decimal
    net: Decimal
    average_order_value: Decimal
    sell_through_rate: Decimal
    daily: list[AnalyticsPoint]
    categories: list[CategoryPerformance]


class ShowPaymentRow(BaseModel):
    method: str
    collected: Decimal
    refunded: Decimal
    net: Decimal
    count: int


class ShowTopItem(BaseModel):
    item_id: UUID
    name: str
    units: int
    revenue: Decimal


class ShowSummaryResponse(BaseModel):
    """Close-out totals for one show / time window. Tax is never profit."""
    since: datetime
    until: datetime
    show_started_at: Optional[datetime] = None
    orders: int
    units_sold: int
    units_refunded: int
    subtotal: Decimal
    discounts: Decimal
    net_sales: Decimal
    tax_collected: Decimal
    fees: Decimal
    refunds: Decimal
    refunded_tax: Decimal
    refund_count: int
    cost_of_goods: Decimal
    sales_missing_cost: int
    profit: Decimal
    collected: Decimal
    payments: list[ShowPaymentRow]
    top_items: list[ShowTopItem]


class ShowStartRequest(BaseModel):
    started_at: Optional[datetime] = None  # default: now


class SavingsResponse(BaseModel):
    """Work Resqlo's integrations did for the seller since `since`."""
    since: datetime
    minutes_saved: int
    items_imported: int
    sales_imported: int
    stock_updates: int
    fees_tracked: Decimal
    minutes_per_item: float
    minutes_per_sale: float
    minutes_per_stock_update: float
