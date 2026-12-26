"""Remember what the spreadsheet last said about each item's count.

Revision ID: 047
Revises: 046
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "047"
down_revision = "046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inventory_items", sa.Column("last_import", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("inventory_items", "last_import")
