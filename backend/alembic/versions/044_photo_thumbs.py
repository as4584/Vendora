"""A little copy of each photo for lists.

Starts as the photo itself so every list keeps working at once; run
``python -m scripts.shrink_photos`` after deploying to make them small.

Revision ID: 044
Revises: 043
"""
from alembic import op
import sqlalchemy as sa

revision = "044"
down_revision = "043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inventory_items", sa.Column("photo_thumb", sa.Text(), nullable=True))
    op.execute("""
        UPDATE inventory_items SET photo_thumb = COALESCE(NULLIF(photo_front_url, ''), NULLIF(photo_back_url, ''))
        WHERE COALESCE(NULLIF(photo_front_url, ''), NULLIF(photo_back_url, '')) IS NOT NULL
    """)


def downgrade() -> None:
    op.drop_column("inventory_items", "photo_thumb")
