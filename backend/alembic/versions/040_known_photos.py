"""Products recognised by their photo.

Revision ID: 040
Revises: 039
"""
from alembic import op
import sqlalchemy as sa

revision = "040"
down_revision = "039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "known_photos",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("look", sa.LargeBinary(), nullable=False),
        sa.Column("typed", sa.String(40), nullable=True),
        sa.Column("certainty", sa.String(10), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("brand", sa.String(100), nullable=True),
        sa.Column("price", sa.Numeric(10, 2), nullable=True),
        sa.Column("source", sa.String(80), nullable=True),
        sa.Column("url", sa.String(1000), nullable=True),
        sa.Column("image", sa.String(1000), nullable=True),
        sa.Column("priced_on", sa.Date(), nullable=True),
        sa.Column("learned_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("item_estimates", sa.Column("photo_key", sa.String(40), nullable=True))
    op.add_column("item_estimates", sa.Column("known_photo", sa.String(40), nullable=True))


def downgrade() -> None:
    op.drop_column("item_estimates", "known_photo")
    op.drop_column("item_estimates", "photo_key")
    op.drop_table("known_photos")
