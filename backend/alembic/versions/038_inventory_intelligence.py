"""Inventory Intelligence: Resqlo IDs, locations, stock levels, movements.

Additive only: existing items keep their quantity and start out "not shelved".

Revision ID: 038
Revises: 037c
"""
from alembic import op
import sqlalchemy as sa

revision = "038"
down_revision = "037c"
branch_labels = None
depends_on = None


def _timestamps():
    return [sa.Column(name, sa.DateTime(timezone=True), nullable=False) for name in ("created_at", "updated_at")]


def _user(name="user_id", ondelete="CASCADE", nullable=False):
    return sa.Column(name, sa.Uuid(), sa.ForeignKey("users.id", ondelete=ondelete), nullable=nullable)


def upgrade() -> None:
    op.add_column("inventory_items", sa.Column("rsq_code", sa.String(16), nullable=True))
    op.add_column("inventory_items", sa.Column("generated_sku", sa.String(100), nullable=True))
    op.create_index("uq_inventory_items_user_rsq_code", "inventory_items", ["user_id", "rsq_code"], unique=True)
    op.create_table(
        "inventory_counters",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("last_item_number", sa.Integer(), nullable=False),
    )
    op.create_table(
        "inventory_locations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _user(),
        sa.Column("code", sa.String(24), nullable=False),
        sa.Column("barcode", sa.String(16), nullable=False),
        sa.Column("name", sa.String(80), nullable=True),
        *_timestamps(),
        sa.UniqueConstraint("user_id", "code", name="uq_inventory_locations_user_code"),
        sa.UniqueConstraint("user_id", "barcode", name="uq_inventory_locations_user_barcode"),
    )
    op.create_table(
        "stock_levels",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _user(),
        sa.Column("item_id", sa.Uuid(), sa.ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False),
        sa.Column("location_id", sa.Uuid(), sa.ForeignKey("inventory_locations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("item_id", "location_id", name="uq_stock_levels_item_location"),
        sa.CheckConstraint("quantity > 0", name="ck_stock_levels_quantity_positive"),
    )
    op.create_index("ix_stock_levels_user_id", "stock_levels", ["user_id"])
    op.create_index("ix_stock_levels_location_id", "stock_levels", ["location_id"])
    op.create_table(
        "stock_movements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _user(),
        _user("actor_id", "SET NULL", True),
        sa.Column("item_id", sa.Uuid(), sa.ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("from_location_id", sa.Uuid(), sa.ForeignKey("inventory_locations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("to_location_id", sa.Uuid(), sa.ForeignKey("inventory_locations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("from_code", sa.String(24), nullable=True),
        sa.Column("to_code", sa.String(24), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("client_request_id", sa.String(64), nullable=True),
        *_timestamps(),
        sa.CheckConstraint("kind IN ('move', 'receive', 'count', 'auto')", name="ck_stock_movements_kind"),
        sa.UniqueConstraint("user_id", "client_request_id", "item_id", name="uq_stock_movements_user_request_item"),
    )
    op.create_index("ix_stock_movements_user_created", "stock_movements", ["user_id", "created_at"])
    op.create_index("ix_stock_movements_item_id", "stock_movements", ["item_id"])
    op.create_index("ix_stock_movements_from_location_id", "stock_movements", ["from_location_id"])
    op.create_index("ix_stock_movements_to_location_id", "stock_movements", ["to_location_id"])


def downgrade() -> None:
    for table in ("stock_movements", "stock_levels", "inventory_locations", "inventory_counters"):
        op.drop_table(table)
    op.drop_index("uq_inventory_items_user_rsq_code", table_name="inventory_items")
    op.drop_column("inventory_items", "generated_sku")
    op.drop_column("inventory_items", "rsq_code")
