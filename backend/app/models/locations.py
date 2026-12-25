"""Where stock physically is: shelves, units per shelf, and every movement.

``inventory_items.quantity`` stays the source of truth for units owned. Levels
only say where they are; "not shelved" is quantity minus the sum of levels and
is never stored. See docs/features/INVENTORY_INTELLIGENCE.md.
"""
import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer, String, UniqueConstraint, Uuid

from app.models.base import Base, TimestampMixin

MOVEMENT_KINDS = ("move", "receive", "count", "auto")


class InventoryCounter(Base):
    """Last Resqlo ID number handed out per business. Only ever goes up."""
    __tablename__ = "inventory_counters"

    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    last_item_number = Column(Integer, nullable=False)


class InventoryLocation(Base, TimestampMixin):
    __tablename__ = "inventory_locations"
    __table_args__ = (
        UniqueConstraint("user_id", "code", name="uq_inventory_locations_user_code"),
        UniqueConstraint("user_id", "barcode", name="uq_inventory_locations_user_barcode"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    code = Column(String(24), nullable=False)       # A01-B2, can be renamed
    barcode = Column(String(16), nullable=False)    # RSL-XXXXXX, printed, permanent
    name = Column(String(80), nullable=True)


class StockLevel(Base, TimestampMixin):
    __tablename__ = "stock_levels"
    __table_args__ = (
        UniqueConstraint("item_id", "location_id", name="uq_stock_levels_item_location"),
        CheckConstraint("quantity > 0", name="ck_stock_levels_quantity_positive"),
        Index("ix_stock_levels_user_id", "user_id"),
        Index("ix_stock_levels_location_id", "location_id"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    item_id = Column(Uuid, ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False)
    location_id = Column(Uuid, ForeignKey("inventory_locations.id", ondelete="CASCADE"), nullable=False)
    quantity = Column(Integer, nullable=False)


class StockMovement(Base, TimestampMixin):
    """Append-only. Location codes are copied so history outlives a shelf."""
    __tablename__ = "stock_movements"
    __table_args__ = (
        CheckConstraint("kind IN ('move', 'receive', 'count', 'auto')", name="ck_stock_movements_kind"),
        # One row per item per request: a move has one item, a count has many.
        UniqueConstraint("user_id", "client_request_id", "item_id", name="uq_stock_movements_user_request_item"),
        Index("ix_stock_movements_user_created", "user_id", "created_at"),
        Index("ix_stock_movements_item_id", "item_id"),
        Index("ix_stock_movements_from_location_id", "from_location_id"),
        Index("ix_stock_movements_to_location_id", "to_location_id"),
    )

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    actor_id = Column(Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    item_id = Column(Uuid, ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(10), nullable=False)
    from_location_id = Column(Uuid, ForeignKey("inventory_locations.id", ondelete="SET NULL"), nullable=True)
    to_location_id = Column(Uuid, ForeignKey("inventory_locations.id", ondelete="SET NULL"), nullable=True)
    from_code = Column(String(24), nullable=True)
    to_code = Column(String(24), nullable=True)
    # Units moved; for counts the signed correction (0 = counted and correct).
    quantity = Column(Integer, nullable=False)
    client_request_id = Column(String(64), nullable=True)
