"""Estimated value for items without a price.

Revision ID: 039
Revises: 038
"""
from alembic import op
import sqlalchemy as sa

revision = "039"
down_revision = "038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "item_estimates",
        sa.Column("item_id", sa.Uuid(), sa.ForeignKey("inventory_items.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("low", sa.Numeric(10, 2), nullable=True),
        sa.Column("value", sa.Numeric(10, 2), nullable=True),
        sa.Column("high", sa.Numeric(10, 2), nullable=True),
        sa.Column("listing_count", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=True),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("ref", sa.String(200), nullable=True),
        sa.Column("sources", sa.JSON(), nullable=True),
        sa.Column("hint", sa.String(200), nullable=True),
        sa.Column("queued", sa.Boolean(), nullable=False),
        sa.Column("fingerprint", sa.String(40), nullable=False),
        sa.Column("matched_title", sa.String(255), nullable=True),
        sa.Column("matched_image", sa.String(1000), nullable=True),
        sa.Column("options", sa.JSON(), nullable=True),
        sa.Column("chosen_title", sa.String(255), nullable=True),
        sa.Column("chosen_ean", sa.String(14), nullable=True),
        sa.Column("chosen_ref", sa.String(200), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("item_updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_item_estimates_user_id", "item_estimates", ["user_id"])
    op.create_index("ix_item_estimates_fingerprint", "item_estimates", ["fingerprint"])


def downgrade() -> None:
    op.drop_table("item_estimates")
