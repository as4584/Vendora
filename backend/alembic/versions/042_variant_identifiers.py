"""One permanent identifier per sellable size.

Revision ID: 042
Revises: 041
"""
from alembic import op
import sqlalchemy as sa

revision = "042"
down_revision = "041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("item_barcodes", sa.Column("size_key", sa.String(50), nullable=False, server_default=""))
    op.add_column("item_barcodes", sa.Column("is_identifier", sa.Boolean(), nullable=False, server_default="false"))
    op.create_index("uq_item_barcodes_identifier", "item_barcodes", ["inventory_item_id", "size_key"], unique=True,
                    postgresql_where=sa.text("is_identifier"))


def downgrade() -> None:
    op.drop_index("uq_item_barcodes_identifier", table_name="item_barcodes")
    op.drop_column("item_barcodes", "is_identifier")
    op.drop_column("item_barcodes", "size_key")
