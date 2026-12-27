"""Resqlo API — FastAPI application entrypoint."""
import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

from alembic.config import Config
from alembic import command as alembic_command

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.middleware import SlowAPIMiddleware
from slowapi.errors import RateLimitExceeded

from app.routers import auth, inventory, transactions, dashboard, invoices, webhooks
from app.routers import export, features, sellers, integrations
from app.routers import subscriptions, support, reset_bridge, legal_pages, scan, stockx, customers
from app.routers import google_sheets, events, devices, trades, barcodes, catalog, stock_locations, units, variants
from app.config import settings
from app.observability import init_sentry
from app.rate_limit import limiter
from app.http_hardening import HardeningMiddleware

logger = logging.getLogger(__name__)
init_sentry()

_TOKEN_IN_QUERY = re.compile(r"(?i)(token=)[^&\s\"]+")


class RedactTokensFilter(logging.Filter):
    """Keep reset tokens (and any other ?token= value) out of access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args and isinstance(record.args, tuple):
            record.args = tuple(
                _TOKEN_IN_QUERY.sub(r"\1[redacted]", a) if isinstance(a, str) else a
                for a in record.args
            )
        return True


logging.getLogger("uvicorn.access").addFilter(RedactTokensFilter())

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Validate production security and migrate the database before serving."""
    if settings.ENVIRONMENT == "production" and (
        settings.SECRET_KEY == "change-me-to-a-secure-random-string"
        or len(settings.SECRET_KEY) < 32
    ):
        raise RuntimeError("Production SECRET_KEY must be a unique value of at least 32 characters.")

    if settings.ENVIRONMENT != "testing":
        alembic_path = Path(__file__).resolve().parents[1] / "alembic.ini"
        alembic_cfg = Config(str(alembic_path))
        alembic_command.upgrade(alembic_cfg, "head")
        logger.info("Alembic migrations applied.")
    from app.services import outbox_worker

    sweeper = None
    if settings.ENVIRONMENT != "testing":
        sweeper = asyncio.create_task(outbox_worker.sweep_forever())
    yield
    if sweeper is not None:
        sweeper.cancel()
        await asyncio.gather(sweeper, return_exceptions=True)

# Interactive API docs are a development aid; production does not publish them.
_docs_enabled = settings.ENVIRONMENT != "production"

app = FastAPI(
    title="Resqlo API",
    description="Reseller Operating System — Inventory + Payments + Profit + Trust",
    version="4.2.0",
    docs_url="/api/v1/docs" if _docs_enabled else None,
    redoc_url="/api/v1/redoc" if _docs_enabled else None,
    openapi_url="/api/v1/openapi.json" if _docs_enabled else None,
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

DEFAULT_ALLOWED_ORIGINS = [
    "http://localhost:19006",
    "http://127.0.0.1:19006",
    "http://localhost:8081",
    "http://127.0.0.1:8081",
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]


def build_allowed_origins(environment: str, configured: str) -> list[str]:
    """Production allows only explicitly configured origins; every other
    environment also gets the localhost Expo/web dev origins."""
    origins = [o.strip() for o in configured.split(",") if o.strip()]
    if environment != "production":
        origins += DEFAULT_ALLOWED_ORIGINS
    return list(dict.fromkeys(origins))


_allowed_origins = build_allowed_origins(settings.ENVIRONMENT, os.getenv("ALLOWED_ORIGIN", ""))
if settings.ENVIRONMENT == "production" and not _allowed_origins:
    logger.warning("ALLOWED_ORIGIN is empty in production; cross-origin browser requests will be refused.")

# CORS — allow mobile app to connect
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Outermost: security headers on every response, request-size cap on every body.
app.add_middleware(HardeningMiddleware)

# Mount routers under /api/v1
app.include_router(auth.router, prefix="/api/v1")
app.include_router(stock_locations.router, prefix="/api/v1")  # before inventory: /inventory/{item_id}
app.include_router(variants.router, prefix="/api/v1")
app.include_router(units.router, prefix="/api/v1")
app.include_router(inventory.router, prefix="/api/v1")
app.include_router(transactions.router, prefix="/api/v1")
app.include_router(dashboard.router, prefix="/api/v1")
app.include_router(invoices.router, prefix="/api/v1")
app.include_router(webhooks.router, prefix="/api/v1")
app.include_router(export.router, prefix="/api/v1")
app.include_router(features.router, prefix="/api/v1")
app.include_router(sellers.router, prefix="/api/v1")
app.include_router(integrations.router, prefix="/api/v1")
app.include_router(stockx.router, prefix="/api/v1")
app.include_router(google_sheets.router, prefix="/api/v1")
app.include_router(subscriptions.router, prefix="/api/v1")
app.include_router(support.router, prefix="/api/v1")
app.include_router(scan.router, prefix="/api/v1")
app.include_router(barcodes.router, prefix="/api/v1")
app.include_router(catalog.router, prefix="/api/v1")
app.include_router(customers.router, prefix="/api/v1")
app.include_router(events.router, prefix="/api/v1")
app.include_router(devices.router, prefix="/api/v1")
app.include_router(trades.router, prefix="/api/v1")
# The password-reset email bridge page lives at the site root, outside /api/v1.
app.include_router(reset_bridge.router)
app.include_router(legal_pages.router)


@app.get("/api/v1/health", tags=["health"])
def health_check():
    """Health check endpoint."""
    return {"status": "ok", "version": "4.2.0"}


# Web app (Expo web export) at "/". Registered last so every API and page
# route above wins. Unknown non-API paths fall back to index.html for
# client-side routing.
from fastapi import HTTPException as _HTTPException  # noqa: E402
from fastapi.responses import FileResponse as _FileResponse  # noqa: E402


_web_index: dict = {"key": None, "files": {}}


def _web_files(root: Path) -> dict[str, Path]:
    """Map of servable relative paths -> files, rebuilt when the export changes.

    Requests are only ever looked up in this map, so a request path never
    reaches the filesystem (no traversal possible).
    """
    key = (str(root), (root / "index.html").stat().st_mtime_ns)
    if _web_index["key"] != key:
        _web_index["files"] = {
            f.relative_to(root).as_posix(): f for f in root.rglob("*") if f.is_file()
        }
        _web_index["key"] = key
    return _web_index["files"]


@app.get("/{full_path:path}", include_in_schema=False)
def serve_web_app(full_path: str):
    root = Path(settings.WEB_DIST_DIR).resolve() if settings.WEB_DIST_DIR else None
    if root is None or not (root / "index.html").is_file() or full_path.startswith("api/"):
        raise _HTTPException(status_code=404, detail="Not Found")
    files = _web_files(root)
    match = files.get(full_path) if full_path else None
    if match is not None:
        cache = "public, max-age=31536000, immutable" if full_path.startswith("_expo/static/") else "no-cache"
        return _FileResponse(match, headers={"Cache-Control": cache})
    return _FileResponse(files["index.html"], headers={"Cache-Control": "no-cache"})
