"""Alembic env.py — migration environment configuration."""
import os
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool
from alembic import context

# Add backend to path so models can be imported
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.models.base import Base
from app.models.user import User       # noqa: F401 — register model
from app.models.app_event import AppEvent  # noqa: F401 - register model
from app.models.push_token import PushToken  # noqa: F401 - register model
from app.models.inventory import InventoryItem  # noqa: F401 — register model
from app.models.transaction import Transaction  # noqa: F401 — register model
from app.models.invoice import Invoice, InvoiceItem  # noqa: F401 — register model
from app.models.subscription import Subscription, WebhookEvent  # noqa: F401 — register model
from app.models.integration import LightspeedToken, EbayToken  # noqa: F401 — register model
from app.models.stockx import StockxToken, StockxListing, StockxMarketCache  # noqa: F401
from app.models.provider_outbox import ProviderOutbox  # noqa: F401
from app.models.ebay_insights import EbayListingTraffic, EbayOrderFees, EbayPayout  # noqa: F401
from app.models.square import SquareCredential  # noqa: F401 — register model
from app.models.clover import CloverCredential  # noqa: F401 — register model
from app.models.provider import ProviderSyncRun, ReconciliationIssue, ProviderWebhookEvent  # noqa: F401
from app.models.auth_session import AuthSession  # noqa: F401
from app.models.scan_memory import ScanMemory  # noqa: F401
from app.models.barcode import BarcodeRule, ItemBarcode  # noqa: F401
from app.models.catalog import CatalogBarcode, CatalogProduct  # noqa: F401
from app.models.estimate import BrandCatalog, ItemEstimate, KnownPhoto  # noqa: F401
from app.models.locations import InventoryLocation, StockLevel, StockMovement  # noqa: F401
from app.models.support import SupportRequest  # noqa: F401
from app.models.customer import Customer  # noqa: F401
from app.models.google_sheets import GoogleSheetLink, GoogleToken  # noqa: F401
from app.config import settings

config = context.config

# Override sqlalchemy.url from environment
config.set_main_option("sqlalchemy.url", settings.DATABASE_URL)

if config.config_file_name is not None:
    # Migrations run as the server starts: by default this would silence every log after them.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
