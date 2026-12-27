"""Creating an item twice with the same request id makes one item; imported sales keep their day.

Revision ID: 045
Revises: 044
"""
from alembic import op
import sqlalchemy as sa

revision = "045"
down_revision = "044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inventory_items", sa.Column("client_request_id", sa.String(64), nullable=True))
    op.create_index("uq_inventory_items_client_request", "inventory_items", ["user_id", "client_request_id"], unique=True,
                    postgresql_where=sa.text("client_request_id IS NOT NULL"))
    # Marketplace files give only a day, saved until now as midnight UTC: the evening before in the US.
    # Noon UTC is the same day everywhere our sellers are.
    op.execute("""
        UPDATE transactions SET created_at = created_at + interval '12 hours'
        WHERE source IN ('poshmark', 'mercari', 'whatnot', 'depop', 'other_csv')
          AND (created_at AT TIME ZONE 'UTC')::time = '00:00:00'
    """)
    # Notices kept from accounts that were deleted.
    op.execute("""
        DELETE FROM provider_webhook_events e WHERE e.user_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM users u WHERE u.id = e.user_id)
    """)


def downgrade() -> None:
    op.drop_index("uq_inventory_items_client_request", table_name="inventory_items")
    op.drop_column("inventory_items", "client_request_id")
