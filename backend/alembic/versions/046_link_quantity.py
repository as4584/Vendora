"""Remember the count another app last told us, so only its changes are applied to stock.

Revision ID: 046
Revises: 045
"""
from alembic import op
import sqlalchemy as sa

revision = "046"
down_revision = "045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inventory_external_links", sa.Column("last_quantity", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("inventory_external_links", "last_quantity")
