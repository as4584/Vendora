"""One permanent number per single unit, and restocks that can be undone.

Revision ID: 043
Revises: 042
"""
from alembic import op
import sqlalchemy as sa

revision = "043"
down_revision = "042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inventory_items", sa.Column("track_units", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("inventory_counters", sa.Column("last_unit_number", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("stock_movements", sa.Column("lines", sa.JSON(), nullable=True))
    op.add_column("stock_movements", sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "stock_units",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("item_id", sa.Uuid(), sa.ForeignKey("inventory_items.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code", sa.String(16), nullable=False),
        sa.Column("size_key", sa.String(50), nullable=False, server_default=""),
        sa.Column("status", sa.String(10), nullable=False, server_default="in_stock"),
        sa.Column("movement_id", sa.Uuid(), sa.ForeignKey("stock_movements.id", ondelete="SET NULL"), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("transaction_id", sa.Uuid(), sa.ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("assumed", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("left_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("maker_serial", sa.String(100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "code", name="uq_stock_units_user_code"),
        sa.CheckConstraint("status IN ('in_stock', 'sold', 'removed')", name="ck_stock_units_status"),
    )
    op.create_index("ix_stock_units_item_status", "stock_units", ["item_id", "status"])
    op.create_index("ix_stock_units_movement_id", "stock_units", ["movement_id"])
    op.create_index("ix_stock_units_transaction_id", "stock_units", ["transaction_id"])
    op.create_index("uq_stock_units_maker_serial", "stock_units", ["user_id", "maker_serial"], unique=True,
                    postgresql_where=sa.text("status = 'in_stock' AND maker_serial IS NOT NULL"))


def downgrade() -> None:
    op.drop_table("stock_units")
    op.drop_column("stock_movements", "undone_at")
    op.drop_column("stock_movements", "lines")
    op.drop_column("inventory_counters", "last_unit_number")
    op.drop_column("inventory_items", "track_units")
