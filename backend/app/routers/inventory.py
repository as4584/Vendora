"""Inventory router — /api/v1/inventory endpoints.

Soft-delete 404 rule: All GET/PUT/PATCH filter WHERE deleted_at IS NULL.
Soft-deleted records return 404, never exposed.
"""
import logging
import csv
import asyncio
import io
import ipaddress
import math
import socket
import os
import re
import shutil
import uuid
import threading
import base64
import binascii
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from decimal import Decimal
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional
from uuid import UUID
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel as _PydBase
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer, selectinload, undefer

from app.services import estimates
from app.services import analytics
from app.database import SessionLocal, get_db
from app.models.user import User
from app.models.inventory import (
    InventoryItem,
    InventoryImportJob,
    InventoryImportRow,
    InventoryStockLedger,
)
from app.schemas.inventory import (
    ItemCreate,
    ItemUpdate,
    EstimateAnswer,
    ItemResponse,
    StatusUpdate,
    PaginatedItems,
    PhotoUpdate,
    ImportJobResponse,
    ImportPreviewResponse,
    ImportRowResult,
    ImportRowUpdate,
    ImportCommitResponse,
    InventoryActivityEntry,
    InventoryImportRequest,
    InventoryImportResult,
)
from app.dependencies.auth import get_current_user
from app.dependencies.tier_limiter import TIER_LIMITS, enforce_item_limit
from app.services import smart_search
from app.services.inventory import lock_items, transition_item
from app.services.scan_memory import remember_items
from app.services.stockx import stockx_service
from app.services.spreadsheet_import import (
    _reject_html_download,
    csv_rows_from_path,
    detect_format,
    google_sheet_candidate_csv_urls,
    google_sheet_export_urls,
    google_sheet_csv_url,
    marked_gone,
    parse_inventory_rows,
    extract_url,
    normalize_header,
    parse_money,
    parse_quantity,
    row_fingerprint,
    resolve_field,
    rows_from_bytes,
    unescape_cell,
    xlsx_rows_from_path,
    MAX_CSV_IMPORT_BYTES,
    MAX_XLSX_IMPORT_BYTES,
)

logger = logging.getLogger(__name__)

# Upper bound on rows scored per search (a seller's whole active inventory).
SEARCH_CANDIDATE_LIMIT = 25_000

router = APIRouter(prefix="/inventory", tags=["inventory"])

# ---------------------------------------------------------------------------
# Canonical CSV header → InventoryItem field mapping (case-insensitive)
# ---------------------------------------------------------------------------
IMPORT_HEADER_MAP: dict[str, str] = {
    "name": "name", "item name": "name", "product name": "name", "title": "name",
    "sku": "sku", "part number": "sku",
    "upc": "upc", "barcode": "upc",
    "category": "category",
    "condition": "condition",
    "size": "size",
    "color": "color",
    # Natural-language aliases (for human-authored spreadsheets)
    "buy price": "buy_price", "cost": "buy_price", "unit cost": "buy_price",
    "sell price": "expected_sell_price", "price": "expected_sell_price",
    "expected sell price": "expected_sell_price",
    "vendor": "vendor_name", "vendor name": "vendor_name",
    # Snake-case aliases — exact column names written by the CSV exporter.
    # These make export → edit → re-import round-trips work without column remapping.
    "buy_price": "buy_price",
    "expected_sell_price": "expected_sell_price",
    "actual_sell_price": "actual_sell_price",
    "vendor_name": "vendor_name",
    "quantity": "quantity", "qty": "quantity", "stock": "quantity",
    "notes": "notes", "description": "notes",
    "platform": "platform",
    "photo_front_url": "photo_front_url",
    "photo_back_url": "photo_back_url",
    "front photo": "photo_front_url",
    "back photo": "photo_back_url",
    "front photo url": "photo_front_url",
    "back photo url": "photo_back_url",
    # Round-trip support: exported 'id' column used as a match key on re-import.
    # id is never written to the item directly; it is used only for lookup.
    "id": "_import_id",
}


def _get_active_item(item_id: str, user_id, db: Session) -> InventoryItem:
    """Helper: fetch an active (non-deleted), user-owned inventory item or raise 404."""
    item = (
        db.query(InventoryItem)
        .filter(
            InventoryItem.id == item_id,
            InventoryItem.user_id == user_id,
            InventoryItem.deleted_at.is_(None),
        )
        .first()
    )
    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found.",
        )
    return item


def _public_url_parts(url: str):
    parsed = urlparse(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Import link must be a public http(s) spreadsheet URL.",
        )

    host = parsed.hostname.lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Import link must be publicly reachable.",
            )
    except ValueError:
        blocked_hosts = {"localhost", "localhost.localdomain", "0.0.0.0"}
        if host in blocked_hosts or host.endswith((".local", ".internal", ".localhost")):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Import link must be publicly reachable.",
            )
    if parsed.port not in {None, 80, 443}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Import links may only use standard HTTP or HTTPS ports.",
        )
    return parsed


def _validate_import_host(url: str) -> list[str]:
    parsed = _public_url_parts(url)
    if parsed.hostname.lower().rstrip(".") in {"docs.google.com", "www.docs.google.com"}:
        return google_sheet_export_urls(url)
    return [google_sheet_csv_url(url)]


async def _assert_public_dns(url: str) -> None:
    parsed = _public_url_parts(url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        addresses = await asyncio.to_thread(
            socket.getaddrinfo,
            parsed.hostname,
            port,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        raise HTTPException(status_code=400, detail="Import link host could not be resolved.") from exc
    resolved = {entry[4][0] for entry in addresses}
    if not resolved or any(not ipaddress.ip_address(address).is_global for address in resolved):
        raise HTTPException(status_code=400, detail="Import link must resolve only to public addresses.")


def _assert_public_peer(response: httpx.Response) -> None:
    stream = getattr(response, "extensions", {}).get("network_stream")
    if stream is None:
        return
    peer = stream.get_extra_info("server_addr")
    if peer and not ipaddress.ip_address(peer[0]).is_global:
        raise HTTPException(status_code=400, detail="Import link connected to a non-public address.")


async def _download_public_content(
    client: httpx.AsyncClient,
    url: str,
    *,
    max_bytes: int = MAX_XLSX_IMPORT_BYTES,
    path: Path | None = None,
) -> tuple[bytes, str | None, str]:
    """When streaming to disk return only the prefix needed to identify the file."""
    @asynccontextmanager
    async def response_context(request_url: str):
        # The compatibility branch keeps lightweight test doubles useful; the
        # production httpx client always takes the streaming branch.
        if hasattr(client, "stream"):
            async with client.stream("GET", request_url) as streamed_response:
                yield streamed_response
        else:
            yield await client.get(request_url)

    current_url = url
    for _ in range(6):
        await _assert_public_dns(current_url)
        async with response_context(current_url) as response:
            _assert_public_peer(response)
            if getattr(response, "is_redirect", False):
                location = response.headers.get("location")
                if not location:
                    raise HTTPException(status_code=400, detail="Spreadsheet link returned an invalid redirect.")
                current_url = urljoin(current_url, location)
                continue
            response.raise_for_status()
            content_length = response.headers.get("content-length")
            if content_length and int(content_length) > max_bytes:
                raise HTTPException(status_code=413, detail="Spreadsheet download is too large.")
            with path.open("w+b") if path else io.BytesIO() as output:
                if path:
                    _check_import_space(int(content_length or 0))

                def write(chunk):
                    if output.tell() + len(chunk) > max_bytes:
                        raise HTTPException(status_code=413, detail="Spreadsheet download is too large.")
                    if path:
                        _check_import_space(len(chunk))
                    output.write(chunk)

                if hasattr(response, "aiter_bytes"):
                    async for chunk in response.aiter_bytes():
                        write(chunk)
                else:
                    write(response.content)
                output.seek(0)
                return output.read(512 if path else -1), response.headers.get("content-type"), current_url
    raise HTTPException(status_code=400, detail="Spreadsheet link redirected too many times.")


async def _read_upload_limited(file: UploadFile, max_bytes: int) -> bytes:
    content = bytearray()
    while chunk := await file.read(1024 * 1024):
        content.extend(chunk)
        if len(content) > max_bytes:
            raise HTTPException(status_code=413, detail="Spreadsheet upload is too large.")
    return bytes(content)


def _name_key(name) -> str:
    return " ".join(str(name).casefold().split())


def _size_counts(variants) -> dict[str, int]:
    """Stock per size. Older versions saved the number 28 as "28.0"."""
    return {
        _size_key(v["size"]).removesuffix(".0"): int(v.get("quantity") or 0)
        for v in variants if isinstance(v, dict) and v.get("size")
    }


def _colors_clash(old, new) -> bool:
    """"Pink" against "Red". Older versions sometimes saved the whole name as the colour."""
    old, new = _name_key(old or ""), _name_key(new or "")
    return bool(old and new) and old not in new and new not in old


def _in_stock(counts: dict[str, int]) -> dict[str, int]:
    return {size: count for size, count in counts.items() if count}


class _ImportMatches:
    """One seller's live items, indexed once for the whole file."""

    def __init__(self, db: Session, user_id, rows, *, direct=False):
        items = db.query(InventoryItem).filter(
            InventoryItem.user_id == user_id,
            InventoryItem.deleted_at.is_(None),
        ).all()
        self.by_id = {str(item.id): item for item in items}
        self.by_upc = {}
        self.by_sku = {}
        self.by_external = {}
        self.sku_key = (lambda sku: sku) if direct else _sku_key
        self.legacy = {}
        self.tabs = {}  # card name -> the tab it came from
        self.unnumbered = {}  # plain rows saved before every row got an id
        self.claimed = set()
        self.taken = set()  # items a row of this file already has, or (item, size) for one size of an item
        self.plans = {}  # row -> (item, what matched, its value)
        for item in items:
            self.index(item)

        old_cards = {}
        for item in items:
            # A SKU we made up for a label says nothing about the sheet.
            if item.source != "spreadsheet" or item.upc or item.sku and item.sku != item.generated_sku:
                continue
            attrs = item.custom_attributes or {}
            variants = attrs.get("variants")
            if not isinstance(variants, list) or not variants:
                if not item.external_id:
                    self.unnumbered.setdefault(self.plain_key(item.name, item.size, item.color), []).append(item)
                continue
            if item.size:
                continue
            if attrs.get("sheet_tab"):
                self.tabs.setdefault(_name_key(item.name), attrs["sheet_tab"])
            if not item.external_id or (item.external_id.startswith("t") and not attrs.get("sheet_tab")):
                self.remember_legacy(item, item.name)
            elif re.fullmatch(r"[0-9a-f]{32}", item.external_id):
                old_cards.setdefault((item.name, item.color), {})[item.external_id] = item

        # Earlier occurrences may already have been renamed, migrated or deleted.
        # Check the old ids across tabs, stopping once the group is accounted for.
        if old_cards:
            for (name, color), pending in old_cards.items():
                seen = {}
                for _ in range(200):  # no sheet repeats one name more often; a renamed item never matches
                    item = pending.pop(row_fingerprint({"name": name, "color": color}, seen), None)
                    if item:
                        self.remember_legacy(item, name)
                    if not pending:
                        break

        # One old name may now describe two different colours. File order
        # cannot tell us which one the seller already owns.
        self.products = {}
        self.wanted = {}  # how many cards in the file point at the same old items
        if self.legacy:
            for raw in rows:
                if raw.get("__variants") and raw.get("Product Name"):
                    found = self.candidates(raw, raw["Product Name"])
                    self.wanted[found] = self.wanted.get(found, 0) + 1
                    for item in found:
                        self.products.setdefault(item.id, set()).add((raw.get("__tab"), raw["Product Name"]))

    @staticmethod
    def plain_key(name, size, color):
        return _name_key(name), _size_key(size), _name_key(color or "")

    def remember_legacy(self, item, name):
        # Kept as it was: committing one card must not change what the next one matches.
        attrs = item.custom_attributes
        self.legacy.setdefault(_name_key(name), []).append(
            (item, attrs.get("sheet_tab"), _size_counts(attrs["variants"]), item.color)
        )

    def index(self, item):
        if item.upc:
            self.by_upc.setdefault(item.upc, []).append(item)
        if item.sku:
            self.by_sku.setdefault(self.sku_key(item.sku), []).append(item)
        if item.source == "spreadsheet" and item.external_id:
            self.by_external[item.external_id] = item

    def unindex(self, item):
        if item.upc:
            self.by_upc[item.upc].remove(item)
        if item.sku:
            self.by_sku[self.sku_key(item.sku)].remove(item)
        if item.source == "spreadsheet" and item.external_id:
            del self.by_external[item.external_id]

    def candidates(self, raw, name) -> frozenset:
        """Items saved by an older version that could be this card, narrowed as far as the facts allow."""
        # Only the reader knows whether the colour came from a separate cell.
        names = {_name_key(n) for n in (raw.get("Product Name") or name, raw.get("__legacy_name")) if n}
        tab, counts = raw.get("__tab"), _size_counts(raw["__variants"])
        found = {}
        for item, old_tab, sizes, color in (old for n in names for old in self.legacy.get(n, [])):
            if (
                old_tab in (None, tab)  # older versions and CSV files don't say which tab
                and (tab or not (item.external_id or "").startswith("t"))
                # They also missed some sizes, or gave a shoe the next card's sizes.
                and (sizes.keys() <= counts.keys() or counts.keys() <= sizes.keys() or 0 < sum(counts.values()) == sum(sizes.values()))
                and not _colors_clash(color, raw.get("Color"))
            ):
                found[item] = old_tab, sizes
        for fits in (
            lambda old_tab, sizes: old_tab == tab,
            lambda _, sizes: sizes.keys() == counts.keys(),
            lambda _, sizes: _in_stock(sizes) == _in_stock(counts),
        ):
            if len(found) > 1:
                found = {it: facts for it, facts in found.items() if fits(*facts)} or found
        return frozenset(found)

    def barcode(self, fields):
        """(existing item, problem) for a row that has a UPC."""
        size, name = _size_key(fields.get("size")), _name_key(fields.get("name") or "")
        found = [it for it in self.by_upc.get(fields.get("upc") or "", []) if self.free(it, size)]
        found = [it for it in found if _size_key(it.size) == size] or [it for it in found if not size or not it.size]
        if len(found) > 1:
            found = [it for it in found if _name_key(it.name) == name] or found
        if len(found) > 1:
            return None, f"{len(found)} items in your inventory have UPC {fields['upc']}. Add a SKU or size here so we update the right one."
        return (found[0] if found else None), None

    def card(self, external_id, raw, fields, planned=None):
        """(existing item, problem). planned: the item the seller saw in the review."""
        name = fields["name"]
        item = self.by_external.get(external_id)
        if item:
            return item, None
        if not raw.get("__variants"):
            alike = self.unnumbered.get(self.plain_key(name, fields.get("size"), fields.get("color")), [])
            free = [it for it in alike if it.id not in self.claimed]
            item = planned if planned in free else next(iter(free), None)  # alike, so any order gives the right stock
            if item:
                self.claimed.add(item.id)
            return item, None
        if not raw.get("__tab") and _name_key(name) in self.tabs:
            return None, (
                f'You already have "{name}" from the "{self.tabs[_name_key(name)]}" tab, and this copy doesn\'t say which tab it is from. '
                "Try the link again, or import the Excel file (.xlsx)."
            )

        candidates = self.candidates(raw, name)
        free = sorted((it for it in candidates if it.id not in self.claimed), key=lambda it: str(it.id))
        if not free:
            return None, None
        # Two alike cards for two alike items: either way round gives the right stock.
        if len(candidates) == 1 or self.wanted.get(candidates) != len(candidates):
            if len(free) > 1:
                return None, f'Multiple inventory items match "{name}" and its sizes. Review the matching items before importing.'
            if len(self.products.get(free[0].id, ())) > 1:
                return None, f'Multiple cards could match "{free[0].name}". Review their names and tabs before importing.'
        item = planned if planned in free else free[0]
        self.claimed.add(item.id)
        return item, None

    def free(self, item, size) -> bool:
        return item.id not in self.taken and (item.id, size) not in self.taken

    def take(self, item, size) -> None:
        """One row, one item. Rows for different sizes can share an item that has those sizes."""
        size = _size_key(size)
        self.taken.update([(item.id, size), (item.id, "")] if size and _sizes_of(item) else [item.id])

    def plan(self, rows: dict, keep=None) -> None:
        """Pair rows with items by SKU, then barcode, for the whole file at once.

        One row per pair repeats the SKU and size, so each row needs its own item, and the
        same one every time. keep: the item an edited row already has.
        """
        for field, index in (("sku", self.by_sku), ("upc", self.by_upc)):
            groups = {}
            for row, mapped in rows.items():
                if row not in self.plans and mapped.get(field):
                    value = _sku_key(mapped[field]) if field == "sku" else mapped[field]
                    groups.setdefault((value, _size_key(mapped.get("size"))), []).append(row)
            for (value, size), group in sorted(groups.items(), key=lambda g: not g[0][1]):  # rows that name a size first
                items = index.get(value, [])
                exact = [it for it in items if _size_key(it.size) == size]
                rest = [it for it in items if _size_key(it.size) != size]
                if size:
                    more = [it for it in items if not it.size and size.removesuffix(".0") in _sizes_of(it)]
                    if field == "upc" and not exact and not more:
                        more = [it for it in rest if not it.size]
                else:
                    more = rest if field == "upc" or len(rest) == 1 else []
                found = [it for it in exact if self.free(it, size)]
                if len(found) < len(group):
                    found += [it for it in more if self.free(it, size)]
                if keep in found:
                    found = [keep]
                if field == "upc" and len(found) > len(group):
                    continue  # barcode() asks which one
                for row, item in _pair_rows({row: rows[row] for row in group}, found, size):
                    self.plans[row] = item, field, rows[row][field]
                    self.take(item, size)

    def review(self, raw, mapped, planned=None, row=None):
        """(existing item, what matched, its value, problem) for a row in the review."""
        if row in self.plans:
            return *self.plans[row], None
        if mapped.get("upc"):
            item, problem = self.barcode(mapped)
            if item:
                self.take(item, mapped.get("size"))
            if item or problem and not mapped.get("sku"):
                return item, "upc", mapped["upc"], problem
        external_id = mapped.get("_external_id")
        if external_id:
            item, problem = self.card(external_id, raw, mapped, planned)
            if item or problem:
                return item, "external_id", external_id, problem
        return None, None, None, None

    def direct(self, parsed):
        payload = parsed.payload
        if parsed.item_id:
            try:
                item = self.by_id.get(str(uuid.UUID(parsed.item_id)))
            except ValueError:
                item = None
            if item:
                return item, None
        item, problem = self.barcode(payload)
        if not item and payload.get("sku"):
            item, problem = _match_existing(self.by_sku.get(payload["sku"], []), payload.get("size")), None
        if item or problem:
            return item, problem
        return self.card(parsed.external_id, parsed.raw, payload)


def _sizes_of(item: InventoryItem) -> dict[str, int]:
    variants = (item.custom_attributes or {}).get("variants")
    return _size_counts(variants) if isinstance(variants, list) else {}


# What tells two pairs with the same SKU and size apart.
_LIKENESS = ("name", "color", "condition", "category", "upc", "vendor_name", "notes", "platform",
             "buy_price", "expected_sell_price", "actual_sell_price")


def _fact(field: str, value) -> str:
    if field in DECIMAL_FIELDS and value is not None:
        return parse_money(value)[0] or ""
    return str(value or "").strip()


def _pair_rows(rows: dict, items: list[InventoryItem], size: str) -> list[tuple]:
    """(row, item) pairs: rows that still say what the item says first, then the closest ones."""
    if not items:
        return []
    fields = [f for f in _LIKENESS if any(mapped.get(f) is not None for mapped in rows.values())]
    counted = any(mapped.get("quantity") is not None for mapped in rows.values())

    def last_count(item):
        counts = (item.last_import or {}).get("counts") or {}
        return counts.get(size.removesuffix(".0") if size and _sizes_of(item) else "", item.quantity)

    item_facts = {it.id: (*(_fact(f, getattr(it, f)) for f in fields), counted and last_count(it)) for it in items}
    row_facts = {
        row: (*(_fact(f, mapped.get(f)) for f in fields), counted and mapped.get("quantity", 1)) for row, mapped in rows.items()
    }
    # Between equals: the one nothing was sold from, then the order they had in the sheet.
    items = sorted(items, key=lambda it: (
        it.quantity != last_count(it), (it.last_import or {}).get("row", 0), it.created_at, str(it.id)))
    same, pairs = {}, []
    for item in reversed(items):
        same.setdefault(item_facts[item.id], []).append(item)
    for row, facts in row_facts.items():
        if same.get(facts):
            pairs.append((row, same[facts].pop()))
    used, done = {item.id for _, item in pairs}, {row for row, _ in pairs}
    items = sorted((it for it in items if it.id not in used), key=lambda it: (it.last_import or {}).get("row", 0))
    left = [row for row in rows if row not in done]
    for start in range(0, len(left), 200):  # comparing every row with every item would never end on a huge sheet
        free = [it for it in items if it.id not in used][:200]
        close = sorted(
            (-sum(a == b for a, b in zip(row_facts[row], item_facts[item.id])), r, i)
            for r, row in enumerate(left[start:start + 200]) for i, item in enumerate(free)
        )
        for _, r, i in close:
            row, item = left[start + r], free[i]
            if row not in done and item.id not in used:
                pairs.append((row, item))
                done.add(row)
                used.add(item.id)
    return pairs


def _count_note(sheet: int, before: int, after: int, last: int | None) -> str | None:
    """What happens to the count, when it isn't simply what the sheet says."""
    if last is None:
        return None if sheet == before else f"Sheet says {sheet}, app says {before}. We'll change the app to {after}."
    if sheet == last:
        return None if sheet == before else f"Sheet still says {sheet}, app says {before}. We'll keep {before}."
    if after == sheet and (after or not before):
        return None
    return f"Sheet went from {last} to {sheet}, app says {before}. We'll change the app to {after}."


def _sheet_stock(item: InventoryItem | None, mapped: dict, row_number: int | None = None) -> SimpleNamespace:
    """What a sheet row does to the count: quantity, sizes (None: leave them), last_import and a note for the seller.

    A sheet doesn't know what the app sold since. A number it already said last time is old news;
    a new number adds or takes the difference.
    """
    rows, gone = mapped.get("_variants"), mapped.get("_gone")
    quantity = mapped.get("quantity")
    total = (item.quantity or 0) if item else 0
    have = _sizes_of(item) if item else {}
    one_size = _size_key(mapped.get("size")).removesuffix(".0") if have and not rows and not item.size else ""
    labels = {_size_key(v["size"]).removesuffix(".0"): v["size"]
              for v in [*((item.custom_attributes or {}).get("variants") if have else []), *(rows or [])]
              if isinstance(v, dict) and v.get("size")}
    if one_size:
        labels.setdefault(one_size, mapped["size"])
    if rows:
        said = {}
        for v in rows:
            key = _size_key(v["size"]).removesuffix(".0")
            said[key] = said.get(key, 0) + int(v["quantity"])
    else:
        said = {one_size: 1 if quantity is None else int(quantity)}
    marked = f"Marked {gone}, so none in stock." if gone else None
    if not item:
        return SimpleNamespace(quantity=1 if quantity is None else int(quantity), sizes=rows, note=marked,
                               last_import={"counts": said, "row": row_number})
    if quantity is None and not rows:
        note = None if total == 1 else f"No count in your sheet. We'll keep {total}."
        return SimpleNamespace(quantity=total, sizes=None, note=note, last_import=item.last_import)

    known = (item.last_import or {}).get("counts") or {}
    last_import = {"counts": said if rows else {**known, **said}, "row": row_number}
    now = have if rows or one_size else {"": total}
    if rows:  # sizes this card no longer has; ones only the app knows stay
        said = {**said, **{k: 0 for k in now if k not in said and (k in known or not known)}}
    # Both say the same: the seller wrote the sale in both places, so it isn't taken off twice.
    after = {k: max(0, now.get(k, 0) + n - known[k]) if k in known and n != now.get(k, 0) else n for k, n in said.items()}
    if gone and item.status in ("sold", "shipped", "paid"):  # the app knows
        return SimpleNamespace(quantity=total, sizes=None, note=marked, last_import=last_import)

    notes = [
        f"Size {labels[k]}: {note}" if k else note for k, n in said.items()
        if (note := _count_note(n, now.get(k, 0), after[k], known.get(k)))
    ]
    note = " ".join(notes[:4] + ([f"{len(notes) - 4} more sizes change too."] if len(notes) > 4 else [])) or None
    if gone:
        left = sum(after.values())
        before = sum(now.get(k, 0) for k in said)
        note = f"Marked {gone}, but the app says {before}. We'll keep {left}." if left else (
            f"{marked} The app says {before} now. We'll change it to 0." if before else marked)
    if all(known.get(k) == n for k, n in said.items()):
        return SimpleNamespace(quantity=total, sizes=None, note=note, last_import=last_import)

    sizes = None
    if rows:
        sizes, written = [], set()
        for v in rows:
            key = _size_key(v["size"]).removesuffix(".0")
            count = int(v["quantity"]) if after[key] == said[key] else 0 if key in written else after[key]
            written.add(key)
            sizes.append({**v, "quantity": count})
        sizes += [{"size": labels[k], "quantity": n} for k, n in {**now, **after}.items() if n and k not in written]
        total = sum(v["quantity"] for v in sizes)
    elif one_size:
        sizes = [dict(v) if isinstance(v, dict) else v for v in item.custom_attributes["variants"]]
        mine = next((v for v in sizes if isinstance(v, dict) and v.get("size")
                     and _size_key(v["size"]).removesuffix(".0") == one_size), None)
        if mine is None:
            sizes.append(mine := {"size": mapped["size"]})
        mine["quantity"] = after[one_size]
        total = max(0, total + after[one_size] - now.get(one_size, 0))
    else:
        total = after[""]
    return SimpleNamespace(quantity=total, sizes=sizes, note=note, last_import=last_import)


def _back_in_stock(item: InventoryItem, before: int, sold_for=None) -> None:
    """A sold-out item that the sheet has again can be sold again. Archived and shipped ones stay put."""
    if item.status == "sold" and before <= 0 < item.quantity:
        item.status, item.actual_sell_price = "in_stock", sold_for


def _release_external_ids(db: Session, user_id, external_ids: set[str]) -> None:
    """Release deleted rows' ids in one statement before inserting their replacements."""
    if external_ids:
        with db.no_autoflush:
            db.query(InventoryItem).filter(
                InventoryItem.user_id == user_id,
                InventoryItem.source == "spreadsheet",
                InventoryItem.external_id.in_(external_ids),
                InventoryItem.deleted_at.isnot(None),
            ).update({InventoryItem.external_id: None}, synchronize_session=False)


def _import_inventory_content(
    *,
    filename: str,
    content_type: str | None,
    content: bytes,
    dry_run: bool,
    source_name: str | None,
    db: Session,
    current_user: User,
) -> InventoryImportResult:
    rows = rows_from_bytes(content, detect_format(filename, content_type, content), content_type)
    parsed_rows = parse_inventory_rows(rows)
    touched: list[InventoryItem] = []
    changed: list[InventoryItem] = []

    result = {
        "dry_run": dry_run,
        "rows_seen": len(rows),
        "rows_importable": 0,
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "errors": [],
        "warnings": [],
        "sample_items": [],
    }

    matches = _ImportMatches(db, current_user.id, rows, direct=True)
    if not dry_run:
        lock_items(db, current_user.id, [item.id for item in matches.by_id.values()])  # a checkout may be selling them right now
    existing_count = len(matches.by_id)
    assigned = set()
    tier_limit = TIER_LIMITS.get(current_user.subscription_tier)

    for parsed_row in parsed_rows:
        issue = parsed_row.raw.get("__issue")
        # What needs the seller comes first: the app shows only the first few.
        if issue and parsed_row.payload:
            result["warnings"].insert(0, {"row": parsed_row.row_number, "message": issue})
        for warning in parsed_row.warnings:
            if warning != issue:
                result["warnings"].append({"row": parsed_row.row_number, "message": warning})

        if issue or not parsed_row.payload:
            if issue:
                result["errors"].append({
                    "row": parsed_row.row_number, "message": f"{issue} Not imported. Fix it in the sheet and import again.",
                })
            result["skipped"] += 1
            continue

        match, error = matches.direct(parsed_row)
        if error:
            result["skipped"] += 1
            result["errors"].append({"row": parsed_row.row_number, "message": error})
            continue
        result["rows_importable"] += 1
        if match:
            result["updated"] += 1
        else:
            if tier_limit is not None and existing_count + result["created"] >= tier_limit:
                result["skipped"] += 1
                result["errors"].append({
                    "row": parsed_row.row_number,
                    "message": f"Tier limit reached at {tier_limit} inventory items.",
                })
                continue
            result["created"] += 1

        if len(result["sample_items"]) < 5:
            result["sample_items"].append(parsed_row.payload)

        if dry_run:
            continue

        payload = dict(parsed_row.payload)
        raw_attrs = payload.pop("custom_attributes", {}) or {}
        stock = _sheet_stock(match, {**payload, "_variants": raw_attrs.get("variants")}, parsed_row.row_number)
        payload["last_import"] = stock.last_import
        if match:
            payload["quantity"] = stock.quantity
            raw_attrs.pop("variants", None)
            if stock.sizes:
                raw_attrs["variants"] = stock.sizes
            if _sizes_of(match) and not match.size:
                payload.pop("size", None)
            matches.unindex(match)
            if match.id in matches.claimed:
                match.external_id = parsed_row.external_id
                assigned.add(parsed_row.external_id)
            existing_attrs = match.custom_attributes or {}
            payload["custom_attributes"] = {**existing_attrs, **raw_attrs}
            if payload.get("status") == "in_stock" or stock.quantity:
                payload.pop("status", None)  # also what we assume when the sheet doesn't say
            before = match.quantity
            if before != stock.quantity and match.id:
                db.add(InventoryStockLedger(
                    inventory_item_id=match.id, user_id=current_user.id, delta_quantity=stock.quantity - before,
                    quantity_after=stock.quantity, event_type="import_adjust", source_type="import",
                ))
                changed.append(match)
            for field, value in payload.items():
                setattr(match, field, value)
            _back_in_stock(match, before, payload.get("actual_sell_price"))
            matches.index(match)
            db.add(match)
            touched.append(match)
        else:
            item = InventoryItem(
                user_id=current_user.id,
                source="spreadsheet",
                external_id=parsed_row.external_id,
                custom_attributes=raw_attrs,
                **payload,
            )
            db.add(item)
            assigned.add(parsed_row.external_id)
            matches.index(item)  # repeated SKU/UPC in this file
            touched.append(item)

    if not dry_run:
        _release_external_ids(db, current_user.id, assigned)
        if changed:
            _enqueue_import_stock_changes(db, current_user.id, changed)
        _remember_imported(db, current_user.id, touched)
        db.commit()

    return InventoryImportResult(**result)


@router.post("", response_model=ItemResponse, status_code=status.HTTP_201_CREATED)
def create_item(
    payload: ItemCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a new inventory item. Tier limit enforced (Free: 25 max)."""
    def already_made():
        return payload.client_request_id and db.query(InventoryItem).filter_by(
            user_id=current_user.id, client_request_id=payload.client_request_id).first()

    if item := already_made():
        return item
    enforce_item_limit(current_user, db)
    item = InventoryItem(
        user_id=current_user.id,
        client_request_id=payload.client_request_id,
        name=payload.name,
        category=payload.category,
        sku=payload.sku,
        upc=payload.upc,
        size=payload.size,
        color=payload.color,
        condition=payload.condition,
        serial_number=payload.serial_number,
        custom_attributes=payload.custom_attributes or {},
        buy_price=payload.buy_price,
        expected_sell_price=payload.expected_sell_price,
        actual_sell_price=payload.actual_sell_price,
        platform=payload.platform,
        photo_front_url=payload.photo_front_url,
        photo_back_url=payload.photo_back_url,
        quantity=payload.quantity,
        vendor_name=payload.vendor_name,
        notes=payload.notes,
    )
    db.add(item)
    try:
        db.flush()
    except IntegrityError:  # the same request arrived twice at once
        db.rollback()
        if item := already_made():
            return item
        raise
    _sheet_push(db, item)
    db.commit()
    analytics.track_first(db, current_user.id, "item_created")
    db.commit()
    db.refresh(item)
    return item


def _sheet_push(db: Session, item: InventoryItem) -> None:
    """Keep a linked Google Sheet row in step with an app-side edit."""
    from app.services.google_sheets import enqueue_sheet_push

    enqueue_sheet_push(db, item)


def _sort_order(sort: str) -> list:
    """ORDER BY for the list's sort menu; id breaks ties so pages never overlap."""
    price = InventoryItem.expected_sell_price
    orders = {
        "newest": [InventoryItem.created_at.desc()],
        "oldest": [InventoryItem.created_at.asc()],
        "price_high": [price.desc().nulls_last()],
        "price_low": [price.asc().nulls_last()],
        "profit": [(price - InventoryItem.buy_price).desc().nulls_last()],
        "qty": [InventoryItem.quantity.desc()],
        "name": [func.lower(InventoryItem.name).asc()],
    }
    return [*orders[sort], InventoryItem.id.asc()]


@router.get("", response_model=PaginatedItems)
def list_items(
    page: int = Query(1, ge=1, description="Page number"),
    per_page: int = Query(20, ge=1, le=100, description="Items per page"),
    q: Optional[str] = Query(
        None,
        max_length=200,
        description="Smart search: name, SKU, UPC, size ('sz 10'), color, card details, nicknames; typo tolerant",
    ),
    status_filter: Optional[str] = Query(None, alias="status", description="Filter by status"),
    source_filter: Optional[str] = Query(None, alias="source", description="Filter by source (e.g. lightspeed)"),
    available_only: bool = Query(False, description="Only items with quantity > 0 and status in (in_stock, listed)"),
    upc: Optional[str] = Query(None, max_length=50, description="Exact barcode (UPC/EAN) match, for scan-to-sell"),
    missing_cost: bool = Query(False, description="Only items with no buy price (profit can't be computed)"),
    missing_price: bool = Query(False, description="Only items with no selling price"),
    needs_match: bool = Query(False, description="Only items waiting for the seller to say which product they are"),
    sort: str = Query(
        "newest",
        pattern="^(newest|oldest|price_high|price_low|profit|qty|name)$",
        description="Order: newest, oldest (longest in stock), price_high, price_low, profit, qty, name",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List inventory items with pagination and optional search/filters."""
    base_query = db.query(InventoryItem).options(
        selectinload(InventoryItem.estimate_row),
    ).filter(
        InventoryItem.user_id == current_user.id,
        InventoryItem.deleted_at.is_(None),
    )

    if upc:
        code = upc.strip()
        # Scanners report UPC-A (12) as EAN-13 with a leading 0 and vice versa.
        variants = {code, f"0{code}"}
        if code.startswith("0") and len(code) > 1:
            variants.add(code[1:])
        base_query = base_query.filter(InventoryItem.upc.in_(sorted(variants)))

    if status_filter:
        base_query = base_query.filter(InventoryItem.status == status_filter)

    if source_filter:
        base_query = base_query.filter(InventoryItem.source == source_filter)

    if missing_cost:
        base_query = base_query.filter(InventoryItem.buy_price.is_(None))

    if needs_match:
        base_query = base_query.filter(InventoryItem.id.in_(estimates.waiting_for_answer(db, current_user.id)))

    if missing_price:
        base_query = base_query.filter(InventoryItem.expected_sell_price.is_(None))

    if available_only:
        base_query = base_query.filter(
            InventoryItem.status.in_(["in_stock", "listed"]),
            InventoryItem.quantity > 0,
        )

    if q and q.strip():
        # Rank in Python: typo tolerance, sizes and nicknames don't map to ILIKE.
        candidates = (
            base_query.options(defer(InventoryItem.photo_thumb)).order_by(InventoryItem.created_at.desc())
            .limit(SEARCH_CANDIDATE_LIMIT)
            .all()
        )
        ranked = smart_search.rank(candidates, q)
        total = len(ranked)
        items = ranked[(page - 1) * per_page : page * per_page]
        # Only this page needs its pictures.
        db.query(InventoryItem).options(undefer(InventoryItem.photo_thumb)).filter(
            InventoryItem.id.in_([i.id for i in items])).all()
        return PaginatedItems(
            items=items,
            total=total,
            page=page,
            per_page=per_page,
            pages=math.ceil(total / per_page) if total > 0 else 0,
        )

    total = base_query.count()
    items = (
        base_query
        .order_by(*_sort_order(sort))
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )
    return PaginatedItems(
        items=items,
        total=total,
        page=page,
        per_page=per_page,
        pages=math.ceil(total / per_page) if total > 0 else 0,
    )


@router.post("/import", response_model=InventoryImportResult)
def import_inventory_from_link(
    payload: InventoryImportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Import inventory from a public/read-only spreadsheet link.

    Supports Google Sheets read-only URLs by converting them to XLSX/CSV export URLs.
    """
    import_urls = _validate_import_host(payload.url)
    if payload.dry_run:
        import_urls = sorted(import_urls, key=lambda candidate: 0 if "format=csv" in candidate else 1)

    def read(filename, content_type, content):
        return _import_inventory_content(
            filename=filename, content_type=content_type, content=content,
            dry_run=payload.dry_run, source_name=payload.source_name, db=db, current_user=current_user,
        )

    # FastAPI runs this sync route in its thread pool. Release the auth transaction
    # before downloading and keep all parsing and session work on this thread.
    db.commit()
    return asyncio.run(_read_import_link(payload.url, import_urls, read))


PRIVATE_SHEET = "This sheet is private. In Google Sheets tap Share, choose Anyone with the link, then try again."
IMPORT_TIMEOUT = "That took too long. Please try again."
SHEET_TOO_LARGE = "This sheet is too large. Split it into smaller sheets and try again."


async def _read_import_link(url: str, import_urls: list[str], read, path: Path | None = None):
    last_error: HTTPException | None = None
    timeout = httpx.Timeout(120.0, connect=20.0)
    headers = {
        "Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/csv,*/*",
        "User-Agent": "VendoraSpreadsheetImport/1.0",
    }

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, headers=headers) as client:
        for import_url in import_urls:
            try:
                content, content_type, final_url = await _download_public_content(
                    client, import_url, path=path, max_bytes=MAX_XLSX_IMPORT_BYTES,
                )
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                detail = f"Spreadsheet link returned HTTP {code}."
                if path:
                    detail = {
                        401: PRIVATE_SHEET, 403: PRIVATE_SHEET,
                        404: "Sheet not found. Check the link and try again.",
                        413: SHEET_TOO_LARGE, 408: IMPORT_TIMEOUT, 504: IMPORT_TIMEOUT,
                    }.get(code, "Couldn't download this sheet. Check the link and try again.")
                last_error = HTTPException(status_code=400, detail=detail)
                continue
            except httpx.TimeoutException:
                last_error = HTTPException(status_code=400, detail=IMPORT_TIMEOUT)
                continue
            except httpx.HTTPError:
                last_error = HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Could not download the spreadsheet link.",
                )
                continue

            try:
                return read(urlparse(final_url).path, content_type, content)
            except HTTPException as exc:
                last_error = exc
                if "web page instead of spreadsheet data" in str(exc.detail):
                    if path:
                        last_error = HTTPException(status_code=400, detail=PRIVATE_SHEET)
                    continue
                if "Could not find an inventory header row" in str(exc.detail):
                    extra_urls = _sheet_tabs(url, path, content)
                    try:
                        discovery_content, _, _ = await _download_public_content(
                            client, url, max_bytes=MAX_CSV_IMPORT_BYTES, path=path,
                        )
                        extra_urls = _sheet_tabs(url, path, discovery_content)
                    except (httpx.HTTPError, HTTPException):
                        pass
                    for extra_url in extra_urls:
                        if extra_url not in import_urls:
                            import_urls.append(extra_url)
                    if extra_urls or (path and import_url != import_urls[-1]):
                        continue
                raise

    if last_error:
        raise last_error
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Could not download the spreadsheet link.",
    )


def _sheet_tabs(url: str, path: Path | None, content: bytes) -> list[str]:
    if not path:
        return google_sheet_candidate_csv_urls(url, content.decode("utf-8", errors="replace"))
    # Keep enough overlap for a tab identifier and its surrounding metadata.
    urls = []
    tail = ""
    with path.open(encoding="utf-8", errors="replace") as handle:
        while chunk := handle.read(1024 * 1024):
            text = tail + chunk
            for candidate in google_sheet_candidate_csv_urls(url, text):
                if candidate not in urls:
                    urls.append(candidate)
                    if len(urls) == 80:
                        return urls
            tail = text[-1024:]
    return urls


@router.post("/import/file", response_model=InventoryImportResult)
async def import_inventory_file(
    file: UploadFile = File(...),
    dry_run: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Import inventory from an uploaded CSV or XLSX spreadsheet."""
    filename = file.filename or "inventory.csv"
    max_bytes = MAX_XLSX_IMPORT_BYTES if filename.lower().endswith(".xlsx") else MAX_CSV_IMPORT_BYTES
    content = await _read_upload_limited(file, max_bytes)
    return _import_inventory_content(
        filename=filename,
        content_type=file.content_type,
        content=content,
        dry_run=dry_run,
        source_name="file-upload",
        db=db,
        current_user=current_user,
    )


@router.get("/market-price")
async def get_market_price(
    query: str = Query(..., description="Item name to look up"),
    upc: str | None = Query(None, description="UPC barcode if known"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Market price lookup. Queries UPC database + internal Resqlo history."""
    result: dict = {
        "query": query,
        "upc": upc,
        "product_info": None,
        "sources": [],
        "internal_history": {"avg_sold_price": None, "sample_count": 0},
    }

    # 1. UPC item lookup via free upcitemdb trial (no API key required)
    if upc:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                r = await client.get(
                    "https://api.upcitemdb.com/prod/trial/lookup",
                    params={"upc": upc},
                    headers={"User-Agent": "Vendora/1.0"},
                )
            if r.status_code == 200:
                items = r.json().get("items", [])
                if items:
                    i = items[0]
                    result["product_info"] = {
                        "title": i.get("title"),
                        "name": i.get("title"),
                        "brand": i.get("brand"),
                        "description": i.get("description"),
                        "image_url": (i.get("images") or [None])[0],
                        "category": i.get("category"),
                        "images": (i.get("images") or [])[:2],
                        "lowest_price": None,
                        "highest_price": None,
                    }
                    prices = [
                        float(o["price"])
                        for o in i.get("offers", [])
                        if o.get("price") and float(o.get("price", 0)) > 0
                    ]
                    if prices:
                        result["product_info"]["lowest_price"] = round(min(prices), 2)
                        result["product_info"]["highest_price"] = round(max(prices), 2)
                        result["sources"].append({
                            "source": "retail",
                            "label": "Retail prices",
                            "price": round(sum(prices) / len(prices), 2),
                            "low": round(min(prices), 2),
                            "high": round(max(prices), 2),
                            "avg": round(sum(prices) / len(prices), 2),
                            "count": len(prices),
                        })
        except Exception:
            logger.warning("Market price: retail lookup failed", exc_info=True)

    # 2. Internal history — avg sell price for similar-named items in user's account
    name_avg = (
        db.query(func.avg(InventoryItem.actual_sell_price))
        .filter(
            InventoryItem.user_id == current_user.id,
            InventoryItem.actual_sell_price.isnot(None),
            InventoryItem.name.ilike(f"%{query[:20]}%"),
        )
        .scalar()
    )
    if name_avg:
        sample_count = (
            db.query(func.count(InventoryItem.id))
            .filter(
                InventoryItem.user_id == current_user.id,
                InventoryItem.actual_sell_price.isnot(None),
                InventoryItem.name.ilike(f"%{query[:20]}%"),
            )
            .scalar()
            or 0
        )
        result["internal_history"] = {
            "avg_sold_price": round(float(name_avg), 2),
            "sample_count": sample_count,
        }
        result["sources"].append({
            "source": "vendora_history",
            "label": "Your avg sell price",
            "price": round(float(name_avg), 2),
            "avg": round(float(name_avg), 2),
        })

    # 3. eBay comps — active asks unless the keyset has sold data. Labelled by kind
    # so the app never shows asking prices as sold prices.
    from app.config import settings as _settings

    if _settings.EBAY_CLIENT_ID and _settings.EBAY_CLIENT_SECRET:
        try:
            from app.services.ebay_listing import fetch_comps

            comps = await fetch_comps(query)
            if comps.get("summary"):
                summ = comps["summary"]
                result["sources"].append({
                    "source": "ebay_sold" if comps["kind"] == "sold" else "ebay_active_asks",
                    "label": comps["label"],
                    "price": float(summ["median"]),
                    "low": float(summ["low"]),
                    "high": float(summ["high"]),
                    "count": comps["count"],
                })
        except Exception:
            logger.warning("Market price: eBay comps lookup failed", exc_info=True)

    return result


@router.get("/{item_id}/ebay-comps")
async def get_ebay_comps(
    item_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """eBay comps for an item. ``kind`` is "active_asks" (asking prices) unless
    the keyset has Marketplace Insights, in which case it is "sold"."""
    from app.services.ebay_listing import fetch_comps
    from app.services.feature_flags import require_market_pricing

    item = _get_active_item(item_id, current_user.id, db)
    require_market_pricing(current_user)
    brand = (item.custom_attributes or {}).get("brand") if isinstance(item.custom_attributes, dict) else None
    parts = [str(brand)] if brand and str(brand).lower() not in item.name.lower() else []
    parts.append(item.name)
    if item.size:
        parts.append(f"size {item.size}")
    cond = (item.condition or "").lower()
    condition = "used" if ("used" in cond or "pre" in cond) else ("new" if cond else None)
    result = await fetch_comps(" ".join(parts), condition=condition)
    result["item_id"] = str(item.id)
    return result


@router.get("/{item_id}/pricing-suggestion")
def get_pricing_suggestion(
    item_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Smart pricing suggestion using own sales history and buy price margin."""
    from app.services.feature_flags import require_market_pricing

    item = _get_active_item(item_id, current_user.id, db)
    require_market_pricing(current_user)

    category_avg = (
        db.query(func.avg(InventoryItem.actual_sell_price))
        .filter(
            InventoryItem.user_id == current_user.id,
            InventoryItem.actual_sell_price.isnot(None),
            InventoryItem.category == item.category,
            InventoryItem.id != item.id,
        )
        .scalar()
    ) if item.category else None

    name_avg = (
        db.query(func.avg(InventoryItem.actual_sell_price))
        .filter(
            InventoryItem.user_id == current_user.id,
            InventoryItem.actual_sell_price.isnot(None),
            InventoryItem.name.ilike(f"%{item.name[:15]}%"),
            InventoryItem.id != item.id,
        )
        .scalar()
    )

    margin_30 = round(float(item.buy_price) * 1.30, 2) if item.buy_price else None

    if name_avg:
        suggested = round(float(name_avg), 2)
        reason = "Based on your historical sales for similar items"
        confidence = "high"
        basis = "similar_items"
    elif category_avg:
        suggested = round(float(category_avg), 2)
        reason = f"Based on your {item.category} category average"
        confidence = "medium"
        basis = "category_average"
    elif margin_30:
        suggested = margin_30
        reason = "30% margin over your buy price"
        confidence = "low"
        basis = "cost_margin"
    else:
        suggested = None
        reason = "Add more sales data to unlock smart suggestions"
        confidence = "low"
        basis = "insufficient_data"

    return {
        "item_id": str(item.id),
        "current_expected": float(item.expected_sell_price) if item.expected_sell_price else None,
        "suggested_price": suggested,
        "reason": reason,
        "confidence": confidence,
        "basis": basis,
        "category_avg": round(float(category_avg), 2) if category_avg else None,
        "name_avg": round(float(name_avg), 2) if name_avg else None,
        "margin_30_percent": margin_30,
    }


class AgingItem(_PydBase):
    photo_front_url: str | None = None
    id: UUID
    name: str
    expected_sell_price: Optional[Decimal] = None
    buy_price: Optional[Decimal] = None
    days_old: int


class AgingResponse(_PydBase):
    days: int
    count: int
    items: list[AgingItem]


@router.get("/aging", response_model=AgingResponse)
def get_aging_items(
    days: int = Query(60, ge=7, le=730),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """In-stock/listed items older than `days`, oldest first (up to 100)."""
    from app.services.aging import aging_items

    now = datetime.now(timezone.utc)
    count, items = aging_items(db, current_user.id, days=days, now=now)
    return AgingResponse(
        days=days,
        count=count,
        items=[
            AgingItem(
                id=i.id, name=i.name, expected_sell_price=i.expected_sell_price, buy_price=i.buy_price,
                photo_front_url=i.photo_thumb,
                days_old=(now - (i.created_at if i.created_at.tzinfo else i.created_at.replace(tzinfo=timezone.utc))).days,
            )
            for i in items
        ],
    )
@router.get("/labels.pdf")
def get_price_labels(
    ids: str = Query(..., description="Comma-separated item ids (max 200)"),
    layout: Literal["thermal", "large", "sheet"] = Query("thermal"),
    style: Literal["price", "inventory", "label"] = Query("price", description="label: the one design the app prints now"),
    w: float = Query(2.25, ge=0.75, le=6), h: float = Query(1.25, ge=0.75, le=6),
    show: list[Literal["name", "variant", "price", "code"]] = Query(default=[]),
    per_unit: bool = Query(False, description="One label per unit in stock"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Printable price labels with a scan-to-sell QR code."""
    from app.services.labels import build_labels_pdf, expand

    try:
        wanted = list(dict.fromkeys(UUID(part.strip()) for part in ids.split(",") if part.strip()))
    except ValueError:
        raise HTTPException(status_code=422, detail="ids must be item UUIDs")
    if not wanted or len(wanted) > 200:
        raise HTTPException(status_code=422, detail="Pick between 1 and 200 items")
    found = {
        item.id: item for item in db.query(InventoryItem).filter(
            InventoryItem.id.in_(wanted), InventoryItem.user_id == current_user.id, InventoryItem.deleted_at.is_(None),
        ).all()
    }
    if not found:
        raise HTTPException(status_code=404, detail="Items not found")
    items = [found[i] for i in wanted if i in found]
    from app.services import units, variants
    from app.services.barcode_rules import shown_size
    from app.services.stock_locations import ensure_identifiers

    # Items with sizes print one label per size, each with its own code.
    sized = items if style == "label" else [i for i in items if variants.sized_rows(i)]
    ensure_identifiers(db, current_user.id, [i.id for i in (items if style == "inventory" else sized)])
    sizes = {}
    for item in sized:
        rows = variants.listing(db, item)
        sizes[item.id] = [(v.size, v.quantity, v.identifier) for v in rows if v.quantity] or [
            (v.size, 1, v.identifier) for v in rows]
        if item.track_units and per_unit:
            sizes[item.id] = [(shown_size(item, u.size_key), 1, u.code) for u in units.in_stock(db, item.id)]
    db.commit()
    if style == "label":
        from app.services.labels import MAX_LABELS, build_variant_labels_pdf, variant_label

        made = expand(items, per_unit, lambda item, size, code: variant_label(item, size, code, show), sizes, limit=None)
        if len(made) > MAX_LABELS:
            raise HTTPException(status_code=422, detail=f"One print holds up to {MAX_LABELS} labels. Pick fewer items.")
        pdf = build_variant_labels_pdf(made, w, h, layout == "sheet")
    elif style == "inventory":
        from app.services.labels import build_inventory_labels_pdf, inventory_label_for

        pdf = build_inventory_labels_pdf(expand(items, per_unit, inventory_label_for, sizes), layout)
    else:
        pdf = build_labels_pdf(expand(items, per_unit, sizes=sizes), layout)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="resqlo-labels.pdf"'})


@router.get("/{item_id}", response_model=ItemResponse)
def get_item(
    item_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get a single inventory item. Returns 404 if deleted or not owned."""
    item = _get_active_item(item_id, current_user.id, db)
    shown = ItemResponse.model_validate(item)
    if shown.estimate_hint == estimates.HINT_NOT_FOUND and stockx_service.is_configured() \
            and not stockx_service.is_connected(db, current_user.id):
        shown.estimate_hint = estimates.HINT_CONNECT
    return shown


@router.post("/{item_id}/estimate/answer", response_model=ItemResponse)
async def answer_estimate(
    item_id: UUID,
    payload: EstimateAnswer,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The seller says which product an item is, or that our match is wrong."""
    item = _get_active_item(item_id, current_user.id, db)
    if not await estimates.answer(db, item, payload.option_id):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This item changed. Refresh and try again.")
    return item


class LastSaleResponse(_PydBase):
    unit_price: Decimal
    sold_at: datetime
    quantity: int
    # Where the price came from: this item, another item with the same SKU,
    # or another item with the same name (case-insensitive).
    match: Literal["this_item", "same_sku", "same_name"]


@router.get("/{item_id}/last-sale", response_model=Optional[LastSaleResponse])
def last_sale(
    item_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """What this (or the same) product last sold for, to price with confidence at checkout."""
    from app.models.transaction import Transaction

    item = _get_active_item(item_id, current_user.id, db)
    sales = (
        db.query(Transaction)
        .join(InventoryItem, InventoryItem.id == Transaction.item_id)
        .filter(
            Transaction.user_id == current_user.id,
            Transaction.is_refund.is_(False),
            Transaction.status == "completed",
        )
        .order_by(Transaction.created_at.desc())
    )
    tiers: list[tuple[str, object]] = [("this_item", Transaction.item_id == item.id)]
    if item.sku and item.sku.strip():
        tiers.append(("same_sku", func.lower(InventoryItem.sku) == item.sku.strip().lower()))
    tiers.append(("same_name", func.lower(InventoryItem.name) == item.name.strip().lower()))
    for match, condition in tiers:
        txn = sales.filter(condition).first()
        if txn:
            qty = max(1, txn.quantity or 1)
            return LastSaleResponse(
                unit_price=(Decimal(txn.gross_amount) / qty).quantize(Decimal("0.01")),
                sold_at=txn.created_at,
                quantity=qty,
                match=match,
            )
    return None


@router.get("/{item_id}/activity", response_model=list[InventoryActivityEntry])
def get_item_activity(
    item_id: UUID,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return immutable stock/activity history for an item, newest first."""
    item = _get_active_item(item_id, current_user.id, db)
    return (
        db.query(InventoryStockLedger)
        .filter(InventoryStockLedger.inventory_item_id == item.id)
        .order_by(InventoryStockLedger.created_at.desc())
        .limit(limit)
        .all()
    )


@router.put("/{item_id}", response_model=ItemResponse)
def update_item(
    item_id: UUID,
    payload: ItemUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update an inventory item. Cannot update status here — use PATCH /status."""
    item = _get_active_item(item_id, current_user.id, db)
    db.refresh(item, with_for_update=True)

    data = payload.model_dump(exclude_unset=True)
    new_qty, seen_qty = data.pop("quantity", None), data.pop("expected_quantity", None)
    attrs, seen_sizes = data.pop("custom_attributes", None), data.pop("expected_variants", None)
    request_id = data.pop("client_request_id", None)
    for field, value in data.items():
        setattr(item, field, value)

    # An edit says what it changes; anything it leaves out stays. null takes a detail off.
    attrs = dict(attrs or {})
    sizes = attrs.pop("variants", None)
    if attrs:
        merged = {**(item.custom_attributes or {}), **attrs}
        item.custom_attributes = {k: v for k, v in merged.items() if v is not None}
    _apply_stock_edit(db, item, sizes, seen_sizes, new_qty, seen_qty, f"edit:{item.id}:{request_id}" if request_id else None)

    db.add(item)
    _sheet_push(db, item)
    db.commit()
    db.refresh(item)
    return item


def _edited_sizes(item: InventoryItem, sizes: list, seen: list | None, new_qty: int | None, seen_qty: int | None) -> list | None:
    """The sizes after this edit, on top of whatever happened since the screen was opened. None: no change to make."""
    from app.services.barcode_rules import size_key

    def by_key(rows):
        return {size_key(str(v.get("size") or "")): max(0, int(v.get("quantity") or 0)) for v in rows or [] if isinstance(v, dict)}

    rows = (item.custom_attributes or {}).get("variants") or []
    now, sent, before = by_key(rows), by_key(sizes), by_key(seen)
    if seen is None:
        if seen_qty is None or seen_qty == (item.quantity or 0) or sent == now:
            return sizes
        if new_qty == seen_qty:
            return None  # an older app repeating what it saw; only its other fields changed
        raise HTTPException(status_code=409, detail=f"'{item.name}' changed on another phone. Open it again to change its sizes.")
    edited = []
    for row in sizes:
        if isinstance(row, dict):
            key = size_key(str(row.get("size") or ""))
            edited.append({**row, "quantity": max(0, now.get(key, 0) + sent[key] - before.get(key, 0))})
    # A size added on another phone meanwhile is not one this edit removed.
    return edited + [v for v in rows if isinstance(v, dict) and (k := size_key(str(v.get("size") or ""))) not in sent and k not in before]


def _apply_stock_edit(
    db: Session, item: InventoryItem, sizes: list | None, seen_sizes: list | None,
    new_qty: int | None, seen_qty: int | None, request_key: str | None,
) -> None:
    """Apply a manual stock edit through the ledger, keeping status in step.

    With what the client saw, the edit is a change on top of the current (locked) stock,
    so a sale recorded since the client loaded the item isn't undone.
    """
    from app.models.inventory import InventoryStockLedger

    if sizes is None and new_qty is None:
        return
    if request_key and db.query(InventoryStockLedger.id).filter_by(idempotency_key=request_key).first():
        return
    current = item.quantity or 0
    target = current if new_qty is None else new_qty if seen_qty is None else max(0, current + (new_qty - seen_qty))
    old_attrs = item.custom_attributes or {}
    if sizes is not None:
        edited = _edited_sizes(item, sizes, seen_sizes, new_qty, seen_qty)
        if edited is None:
            return
        attrs = {k: v for k, v in old_attrs.items() if k not in ("variants", "check_sizes")}
        if edited:
            attrs["variants"] = edited
            target = sum(max(0, int(v.get("quantity") or 0)) for v in edited if isinstance(v, dict))
        if attrs != old_attrs:
            item.custom_attributes = attrs
    if target == current and (item.custom_attributes or {}) == old_attrs:
        return
    item.quantity = target
    if target == 0 and item.status in ("in_stock", "listed"):
        item.status = "sold"
    elif target > 0 and item.status == "sold":
        item.status = "in_stock"
        item.actual_sell_price = None
    db.add(InventoryStockLedger(
        inventory_item_id=item.id,
        user_id=item.user_id,
        delta_quantity=target - current,
        quantity_after=target,
        event_type="manual_adjust",
        source_type="manual",
        source_id=str(item.id),
        idempotency_key=request_key,
    ))
    from app.services.inventory import enqueue_stock_change

    enqueue_stock_change(db, item, source_type="manual")


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item(
    item_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Soft-delete an inventory item. Sets deleted_at = now().
    Item can be recovered within 30 days.
    """
    from app.services.inventory import enqueue_stock_change

    item = _get_active_item(item_id, current_user.id, db)
    item.deleted_at = datetime.now(timezone.utc)
    db.add(item)
    enqueue_stock_change(db, item, source_type="manual")
    db.commit()
    return None


class BulkDeleteRequest(_PydBase):
    item_ids: list[str]
    # When true, also try to remove the item from its original source (e.g. a
    # connected spreadsheet/POS). Read-only imports can't be written back to.
    delete_from_source: bool = False


class BulkDeleteResponse(_PydBase):
    deleted: int
    source_removed: int = 0
    source_unsupported: int = 0
    source_note: str = ""


def _uuids(ids: list[str]) -> list[UUID]:
    found = []
    for value in ids:
        try:
            found.append(UUID(value))
        except ValueError:
            pass  # no item has such an id
    return found


@router.post("/bulk-delete", response_model=BulkDeleteResponse)
def bulk_delete_items(
    payload: BulkDeleteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Soft-delete many inventory items at once (owned + active only).

    `delete_from_source` note: spreadsheet imports are read-only (a public
    Sheets URL or an uploaded file), so items sourced from a spreadsheet cannot
    be removed at the source from here — those are counted in `source_unsupported`.
    """
    if not payload.item_ids:
        raise HTTPException(status_code=400, detail="item_ids is required")

    removed: list[InventoryItem] = []
    source_unsupported = 0
    lock_items(db, current_user.id, _uuids(payload.item_ids[:500]))
    now = datetime.now(timezone.utc)
    for item_id in _uuids(payload.item_ids[:500]):
        item = (
            db.query(InventoryItem)
            .filter(
                InventoryItem.id == item_id,
                InventoryItem.user_id == current_user.id,
                InventoryItem.deleted_at.is_(None),
            )
            .first()
        )
        if not item:
            continue
        if payload.delete_from_source and item.source == "spreadsheet":
            source_unsupported += 1
        item.deleted_at = now
        db.add(item)
        removed.append(item)
    if removed:
        _enqueue_import_stock_changes(db, current_user.id, removed)
    db.commit()

    note = ""
    if payload.delete_from_source and source_unsupported:
        note = (
            f"{source_unsupported} item(s) came from a read-only spreadsheet import, "
            "so they were removed from Resqlo but can't be edited in your original sheet."
        )
    return BulkDeleteResponse(
        deleted=len(removed),
        source_removed=0,
        source_unsupported=source_unsupported,
        source_note=note,
    )


class PriceChange(_PydBase):
    # "set": price = value; "percent": price *= 1 + value/100; "amount": price += value
    mode: Literal["set", "percent", "amount"]
    value: Decimal


class BulkUpdateRequest(_PydBase):
    item_ids: list[str]
    list_price: Optional[PriceChange] = None
    buy_price: Optional[Decimal] = None
    category: Optional[str] = None
    platform: Optional[str] = None
    # Marking sold goes through the sell flow so a sale is recorded.
    status: Optional[Literal["in_stock", "listed"]] = None


class BulkSkipped(_PydBase):
    id: str
    reason: str


class BulkUpdateResponse(_PydBase):
    updated: int
    skipped: list[BulkSkipped] = []


def _apply_price_change(current: Optional[Decimal], change: PriceChange) -> Optional[Decimal]:
    if change.mode == "set":
        new = change.value
    elif current is None:
        return None
    elif change.mode == "percent":
        new = current * (1 + change.value / 100)
    else:
        new = current + change.value
    return max(Decimal("0"), new).quantize(Decimal("0.01"))


@router.post("/bulk-update", response_model=BulkUpdateResponse)
def bulk_update_items(
    payload: BulkUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Edit many inventory items at once (owned + active only).

    Items an edit can't apply to (no list price to adjust by %, a status
    transition the state machine forbids) are skipped and reported, not failed.
    """
    from app.services.inventory import validate_transition

    if not payload.item_ids:
        raise HTTPException(status_code=400, detail="item_ids is required")
    if payload.list_price and payload.list_price.mode == "set" and payload.list_price.value < 0:
        raise HTTPException(status_code=400, detail="Price can't be negative")
    if payload.buy_price is not None and payload.buy_price < 0:
        raise HTTPException(status_code=400, detail="Cost can't be negative")
    if not any([payload.list_price, payload.buy_price is not None, payload.category is not None,
                payload.platform is not None, payload.status]):
        raise HTTPException(status_code=400, detail="Nothing to update")

    updated = 0
    skipped: list[BulkSkipped] = []
    lock_items(db, current_user.id, _uuids(payload.item_ids[:500]))
    for item_id in payload.item_ids[:500]:
        try:
            item_uuid = UUID(item_id)
        except ValueError:
            skipped.append(BulkSkipped(id=item_id, reason="Not found"))
            continue
        item = (
            db.query(InventoryItem)
            .filter(
                InventoryItem.id == item_uuid,
                InventoryItem.user_id == current_user.id,
                InventoryItem.deleted_at.is_(None),
            )
            .first()
        )
        if not item:
            skipped.append(BulkSkipped(id=item_id, reason="Not found"))
            continue
        if payload.status and item.status != payload.status and not validate_transition(item.status, payload.status):
            skipped.append(BulkSkipped(id=item_id, reason=f"Can't move a {item.status} item to {payload.status}"))
            continue
        if payload.list_price:
            new_price = _apply_price_change(item.expected_sell_price, payload.list_price)
            if new_price is None:
                skipped.append(BulkSkipped(id=item_id, reason="No list price to adjust"))
                continue
            item.expected_sell_price = new_price
        if payload.buy_price is not None:
            item.buy_price = payload.buy_price
        if payload.category is not None:
            item.category = payload.category.strip() or None
        if payload.platform is not None:
            item.platform = payload.platform.strip() or None
        if payload.status:
            item.status = payload.status
        db.add(item)
        _sheet_push(db, item)
        updated += 1
    db.commit()
    return BulkUpdateResponse(updated=updated, skipped=skipped)


@router.patch("/{item_id}/photos", response_model=ItemResponse)
def update_item_photos(
    item_id: UUID,
    payload: PhotoUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update front/back photo (base64 data URL). Called after createItem succeeds."""
    item = _get_active_item(item_id, current_user.id, db)
    if payload.photo_front is not None:
        item.photo_front_url = payload.photo_front
    if payload.photo_back is not None:
        item.photo_back_url = payload.photo_back
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.patch("/{item_id}/status", response_model=ItemResponse)
def update_status(
    item_id: UUID,
    payload: StatusUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Transition item status. Enforces STATE_MACHINES.md transition rules."""
    item = _get_active_item(item_id, current_user.id, db)
    return transition_item(item, payload.status, db)


# ---------------------------------------------------------------------------
# Spreadsheet import endpoints
# ---------------------------------------------------------------------------

def _parse_csv_bytes(content: bytes) -> tuple[list[str], list[dict]]:
    """Return (headers, rows) from raw CSV bytes."""
    try:
        text = content.decode("utf-8-sig")  # handle BOM
    except UnicodeDecodeError:
        text = content.decode("cp1252", errors="replace")  # Excel-on-Windows CSV
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(status_code=400, detail="CSV file has no header row.")
    headers = list(reader.fieldnames)
    rows = list(reader)
    return headers, rows


# Item fields the preview/commit flow can write.
PREVIEW_FIELDS = {
    "name", "category", "sku", "upc", "size", "color", "condition", "buy_price",
    "expected_sell_price", "actual_sell_price", "quantity", "vendor_name", "notes",
    "platform", "photo_front_url", "photo_back_url", "status", "_import_id",
}


def _detect_mapping(headers: list[str]) -> dict[str, str]:
    """Map spreadsheet column names to item fields.

    Known exact names first, then the importer's wide alias list ("Style
    Code", "Retail", "On Hand", "Colour", ...). One column per field: a column
    named exactly like the field wins, otherwise the first one does.
    """
    mapping: dict[str, str] = {}
    exact: dict[str, bool] = {}
    for h in headers:
        if str(h).startswith("__"):
            continue
        key = str(h).strip().lower()
        canonical = IMPORT_HEADER_MAP.get(key) or resolve_field(h)
        if canonical not in PREVIEW_FIELDS:
            continue
        is_exact = normalize_header(h) == normalize_header(canonical)
        owner = next((col for col, c in mapping.items() if c == canonical), None)
        if owner is not None:
            if exact[owner] or not is_exact:
                continue
            del mapping[owner]
        mapping[h] = canonical
        exact[h] = is_exact
    return mapping


DECIMAL_FIELDS = {"buy_price", "expected_sell_price", "actual_sell_price"}
INT_FIELDS = {"quantity"}
PHOTO_URL_FIELDS = {"photo_front_url", "photo_back_url"}
# Database column sizes: longer values are trimmed instead of failing the commit.
_FIELD_MAX = {
    col.name: col.type.length
    for col in InventoryItem.__table__.columns
    if getattr(col.type, "length", None)
}


def _coerce_row(raw: dict, mapping: dict[str, str]) -> tuple[dict, Optional[str]]:
    """Map and coerce one spreadsheet row to item field values.

    Uses the importer's forgiving readers: "$1,200.00", "1.234,56 EUR",
    "2.0" or "3 pairs" quantities, IMAGE()/hyperlink photo cells. A row with
    no name is named by its SKU or UPC. A price or quantity that can't be
    read, a negative number, or no name at all flags the row for the seller
    to fix on the review screen; the rest of the import goes ahead. Returns
    (mapped_data, error_message); a flagged row keeps everything that could be
    read, so fixing one cell doesn't lose the others.
    """
    mapped: dict = {}
    errors: list[str] = []
    for csv_col, canonical in mapping.items():
        value = raw.get(csv_col)
        if isinstance(value, (list, dict)):
            continue
        raw_val = str(unescape_cell(value) or "").strip()
        if not raw_val:
            continue
        if canonical in DECIMAL_FIELDS:
            amount, warning = parse_money(raw_val)
            if amount is None:
                mapped[canonical] = raw_val[:40]
                errors.append(
                    "Prices can't be negative." if (warning or "").startswith("Negative")
                    else f"We couldn't read the price \"{raw_val[:40]}\" under \"{csv_col}\". Use a number like 120."
                )
                continue
            mapped[canonical] = float(amount)
        elif canonical in INT_FIELDS:
            quantity, warning = parse_quantity(raw_val)
            if warning:
                mapped[canonical] = raw_val[:40]
                errors.append(
                    "Quantity can't be negative." if warning.startswith("Negative")
                    else f"We couldn't read the count \"{raw_val[:40]}\" under \"{csv_col}\". Use a number like 3."
                )
                continue
            mapped[canonical] = quantity
        elif canonical in PHOTO_URL_FIELDS:
            url = extract_url(raw_val)
            if url:
                mapped[canonical] = url
        elif canonical == "status":
            if marked_gone(raw_val):  # any other word changes nothing
                mapped["_gone"] = raw_val.lower()[:40]
        else:
            limit = _FIELD_MAX.get(canonical)
            mapped[canonical] = raw_val[:limit] if limit else raw_val
    variants = raw.get("__variants")
    if isinstance(variants, list) and variants:
        mapped["_variants"] = [{**v, "quantity": 0} for v in variants] if "_gone" in mapped else variants
    if "_gone" in mapped and not errors:
        mapped["quantity"] = 0
    if raw.get("__tab"):
        mapped["_tab"] = raw["__tab"]
    if raw.get("__issue"):  # the reader already said what's wrong, with the tab and cells
        return mapped, raw["__issue"]
    if "name" not in mapped:
        fallback = mapped.get("sku") or mapped.get("upc")
        if fallback:
            mapped["name"] = fallback
        else:
            errors.insert(0, "This item has no name.")
    return mapped, (errors[0] if errors else None)


def _sizes_after_edit(raw: dict, quantity) -> list[dict] | None:
    """The card's size breakdown, kept when the seller renames or fixes a row.

    A new total only fits the sizes if one size takes the difference: the one
    whose count couldn't be read, or the only one there is.
    """
    variants = raw.get("__variants")
    if not isinstance(variants, list) or not variants or quantity is None:
        return None
    if quantity == 0:
        return [{**v, "quantity": 0} for v in variants]
    gap = quantity - sum(int(v["quantity"]) for v in variants)
    if gap == 0:
        return variants
    size = variants[0]["size"] if len(variants) == 1 else raw.get("__unread_size")
    fixed = [{**v, "quantity": int(v["quantity"]) + gap} if v["size"] == size else v for v in variants]
    fits = size is not None and all(int(v["quantity"]) >= 0 for v in fixed)
    return fixed if fits else None


# Imports must never fail for being "too big". Files up to the direct limit go
# in one request; anything larger is sent in chunks (Cloudflare caps a single
# request at 100 MB) and reassembled on disk, so the only ceiling is the
# spreadsheet parser's own limit.
DIRECT_IMPORT_UPLOAD_BYTES = 90 * 1024 * 1024
IMPORT_CHUNK_MAX_BYTES = 6 * 1024 * 1024
# .xlsx files are read from disk without opening their pictures, so photo-heavy
# sheets have no practical size limit; this ceiling only guards the server disk.
IMPORT_UPLOAD_MAX_BYTES = 20 * 1024 * 1024 * 1024
IMPORT_DISK_HEADROOM_BYTES = 2 * 1024 * 1024 * 1024
IMPORT_UPLOAD_DIR = Path(tempfile.gettempdir()) / "resqlo-import-uploads"
IMPORT_UPLOAD_TTL_SECONDS = 6 * 3600
SPREADSHEET_EXTENSIONS = (".csv", ".xlsx", ".txt")


def _check_import_filename(filename: str | None) -> str:
    name = (filename or "").strip() or "inventory.csv"
    lower = name.lower()
    if lower.endswith(".xls"):
        raise HTTPException(
            status_code=400,
            detail="Old .xls files can't be read. In Excel, choose File > Save As > .xlsx or .csv and import that.",
        )
    if not lower.endswith(SPREADSHEET_EXTENSIONS):
        raise HTTPException(status_code=400, detail="Choose a .csv or .xlsx spreadsheet.")
    return name


def _stringify_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        return value.isoformat() if (value.hour or value.minute or value.second) else value.date().isoformat()
    return str(value)


def _spreadsheet_headers_rows(filename: str, content: bytes) -> tuple[list[str], list[dict]]:
    """Headers + string rows from a CSV or XLSX file, for the preview mapper."""
    file_format = detect_format(filename, None, content)
    if file_format != "xlsx" and not content.strip():
        raise HTTPException(status_code=400, detail="CSV file has no header row.")
    return _headers_rows_from_table(_read_spreadsheet(lambda: rows_from_bytes(content, file_format)))


def _read_spreadsheet(read) -> list[dict]:
    try:
        return read()
    except HTTPException:
        raise
    except Exception as exc:  # openpyxl raises many types for damaged files
        raise HTTPException(
            status_code=400,
            detail="Couldn't read this spreadsheet. Re-save it as .xlsx or .csv and try again.",
        ) from exc


def _headers_rows_from_table(table: list[dict]) -> tuple[list[str], list[dict]]:
    headers: list[str] = []
    seen: set[str] = set()
    rows: list[dict] = []
    for row in table:
        clean: dict = {}
        for key, value in row.items():
            if key in {"__variants", "__tab", "__issue", "__unread_size", "__legacy_name"}:
                clean[key] = value  # what the reader found out about this row
                continue
            if str(key).startswith("__"):
                continue
            clean[key] = _stringify_cell(value)
            if key not in seen:
                seen.add(key)
                headers.append(key)
        rows.append(clean)
    if not headers:
        raise HTTPException(status_code=400, detail="Spreadsheet has no header row.")
    return headers, rows


@router.post("/imports/preview", response_model=ImportPreviewResponse, status_code=status.HTTP_201_CREATED)
async def preview_import(
    file: UploadFile = File(..., description="CSV or XLSX file to preview"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Upload a spreadsheet, parse it, detect column mapping, and return a preview.

    No inventory changes are made.  Call POST /imports/{job_id}/commit to apply.
    Files over the direct limit go through /imports/uploads in chunks.
    """
    filename = _check_import_filename(file.filename)
    content = await _read_upload_limited(file, DIRECT_IMPORT_UPLOAD_BYTES)
    return _build_import_preview(filename, content, db, current_user)


class ImportUploadStart(_PydBase):
    filename: str
    size: int


class ImportUploadChunk(_PydBase):
    index: int
    data: str  # base64


class ImportUploadFinish(_PydBase):
    filename: str


def _upload_path(user: User, upload_id: UUID) -> Path:
    # upload_id is a validated UUID; still confine the path to the upload dir.
    base = os.path.realpath(IMPORT_UPLOAD_DIR)
    full = os.path.normpath(os.path.join(base, f"{user.id}-{UUID(str(upload_id)).hex}.part"))
    if not full.startswith(base + os.sep):  # pragma: no cover - unreachable for a UUID
        raise HTTPException(status_code=400, detail="Invalid upload id.")
    return Path(full)


def _sweep_stale_uploads() -> None:
    if not IMPORT_UPLOAD_DIR.exists():
        return
    cutoff = time.time() - IMPORT_UPLOAD_TTL_SECONDS
    for stale in IMPORT_UPLOAD_DIR.iterdir():
        try:
            if stale.stat().st_mtime < cutoff:
                stale.unlink()
        except OSError:
            pass


def _check_import_space(size: int) -> None:
    if shutil.disk_usage(IMPORT_UPLOAD_DIR).free < size + IMPORT_DISK_HEADROOM_BYTES:
        raise HTTPException(
            status_code=507,
            detail="Resqlo is short on space for a file this big right now. Try again later or contact support.",
        )


@router.post("/imports/uploads", status_code=status.HTTP_201_CREATED)
async def start_import_upload(
    payload: ImportUploadStart,
    current_user: User = Depends(get_current_user),
):
    """Begin a chunked spreadsheet upload for files too big for one request."""
    name = _check_import_filename(payload.filename)
    # A CSV holds no pictures: 500 MB of text is millions of rows.
    limit = IMPORT_UPLOAD_MAX_BYTES if name.lower().endswith(".xlsx") else MAX_CSV_IMPORT_BYTES
    if payload.size > limit:
        limit_mb = limit // (1024 * 1024)
        hint = " Save it as .xlsx instead." if limit < IMPORT_UPLOAD_MAX_BYTES else ""
        raise HTTPException(status_code=413, detail=f"Spreadsheets over {limit_mb} MB can't be imported.{hint}")
    _sweep_stale_uploads()
    IMPORT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    _check_import_space(payload.size)
    upload_id = uuid.uuid4()
    _upload_path(current_user, upload_id).write_bytes(b"")
    return {"upload_id": str(upload_id), "chunk_bytes": IMPORT_CHUNK_MAX_BYTES}


@router.put("/imports/uploads/{upload_id}")
async def append_import_upload(
    upload_id: UUID,
    payload: ImportUploadChunk,
    current_user: User = Depends(get_current_user),
):
    """Append one chunk. Chunks arrive in order; a retried chunk is ignored."""
    path = _upload_path(current_user, upload_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Upload not found or expired. Pick the file again.")
    try:
        chunk = base64.b64decode(payload.data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Upload chunk is corrupted.") from exc
    if len(chunk) > IMPORT_CHUNK_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Upload chunk is too large.")
    counter = path.with_suffix(".idx")
    received = int(counter.read_text()) if counter.exists() else 0
    if payload.index < received:
        return {"received": received}
    if payload.index != received:
        raise HTTPException(status_code=409, detail=f"Expected chunk {received}.")
    if path.stat().st_size + len(chunk) > IMPORT_UPLOAD_MAX_BYTES:
        path.unlink(missing_ok=True)
        counter.unlink(missing_ok=True)
        raise HTTPException(status_code=413, detail="Spreadsheet is larger than Resqlo can import.")
    with path.open("ab") as handle:
        handle.write(chunk)
    counter.write_text(str(received + 1))
    return {"received": received + 1}


@router.post(
    "/imports/uploads/{upload_id}/preview",
    response_model=ImportPreviewResponse,
    status_code=status.HTTP_201_CREATED,
)
async def preview_import_upload(
    upload_id: UUID,
    payload: ImportUploadFinish,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Build the import preview from a completed chunked upload."""
    filename = _check_import_filename(payload.filename)
    path = _upload_path(current_user, upload_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Upload not found or expired. Pick the file again.")
    with path.open("rb") as handle:
        is_xlsx = filename.lower().endswith(".xlsx") or handle.read(2) == b"PK"
    if is_xlsx:
        # Photos take a while: build the preview in the background and let
        # the app poll GET /imports/{job_id} for progress.
        return _queue_import_preview(db, current_user.id, path, filename)
    try:
        if path.stat().st_size > MAX_CSV_IMPORT_BYTES:
            raise HTTPException(status_code=413, detail="CSV files over 500 MB can't be imported. Save it as .xlsx instead.")
        parsed = _spreadsheet_headers_rows(filename, path.read_bytes())
    finally:
        _remove_upload(path)
    return _build_import_preview(filename, b"", db, current_user, parsed=parsed)


@router.post("/imports/link", status_code=status.HTTP_202_ACCEPTED)
def preview_import_link(
    payload: InventoryImportRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    urls = _validate_import_host(payload.url)
    path = IMPORT_UPLOAD_DIR / f"{uuid.uuid4().hex}.part"
    return _queue_import_preview(db, current_user.id, path, "Spreadsheet", link=(payload.url, urls))


def _queue_import_preview(db: Session, user_id: UUID, path: Path, filename: str, link=None):
    job = InventoryImportJob(
        user_id=user_id, status="pending", source="spreadsheet", filename=filename,
        field_mapping={"_progress": {"done": 0, "total": 0}}, total_rows=0,
        rows_created=0, rows_updated=0, rows_skipped=0, rows_errored=0,
    )
    db.add(job)
    db.flush()
    job_id = job.id
    db.commit()
    # Only plain values cross into the worker, never request-session objects.
    _run_import_job(lambda session: _process_import_job(session, job_id, user_id, path, filename, link))
    return JSONResponse(status_code=202, content={"job_id": str(job_id), "status": "pending"})


def _remove_upload(path: Path) -> None:
    path.unlink(missing_ok=True)
    path.with_suffix(".idx").unlink(missing_ok=True)


def _run_import_job(work) -> None:
    """Run ``work(session)`` on a worker thread with its own DB session."""
    def runner():
        session = SessionLocal()
        try:
            work(session)
        finally:
            session.close()

    threading.Thread(target=runner, name="import-preview", daemon=True).start()


def _process_import_job(db: Session, job_id, user_id, path: Path, filename: str, link=None) -> None:
    last = {"at": 0.0}

    def progress(done: int, total: int) -> None:
        now = time.monotonic()
        if done != total and now - last["at"] < 1.0:
            return
        last["at"] = now
        job = db.get(InventoryImportJob, job_id)
        job.field_mapping = {"_progress": {"done": done, "total": total}}
        db.commit()

    def read_xlsx():
        return _headers_rows_from_table(
            _read_spreadsheet(lambda: xlsx_rows_from_path(str(path), on_progress=progress))
        )

    def read_link(name, content_type, prefix):
        _reject_html_download(prefix, content_type)
        if detect_format(name, content_type, prefix) == "xlsx":
            return "Spreadsheet.xlsx", read_xlsx()
        if path.stat().st_size > MAX_CSV_IMPORT_BYTES:
            raise HTTPException(status_code=413, detail=SHEET_TOO_LARGE)
        table = _read_spreadsheet(lambda: csv_rows_from_path(str(path)))
        return "Spreadsheet.csv", _headers_rows_from_table(table)

    try:
        if link:
            _sweep_stale_uploads()
            IMPORT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            filename, parsed = asyncio.run(_read_import_link(*link, read_link, path))
        else:
            parsed = read_xlsx()
        job = db.get(InventoryImportJob, job_id)
        user = db.get(User, user_id)
        _build_import_preview(filename, b"", db, user, parsed=parsed, job=job)
    except Exception as exc:  # report every failure on the job instead of losing it
        db.rollback()
        detail = exc.detail if isinstance(exc, HTTPException) else "Couldn't read this spreadsheet. Re-save it as .xlsx and try again."
        if link and isinstance(exc, HTTPException) and exc.status_code == 413:
            detail = SHEET_TOO_LARGE
        if not isinstance(exc, HTTPException):
            logger.exception("Import preview failed for job %s", job_id)
        job = db.get(InventoryImportJob, job_id)
        job.status = "failed"
        job.field_mapping = {"_error": str(detail)}
        db.commit()
    finally:
        _remove_upload(path)


def _build_import_preview(
    filename: str,
    content: bytes,
    db: Session,
    current_user: User,
    parsed: tuple[list[str], list[dict]] | None = None,
    job: InventoryImportJob | None = None,
) -> ImportPreviewResponse:
    headers, raw_rows = parsed or _spreadsheet_headers_rows(filename, content)
    file = SimpleNamespace(filename=filename)
    detected_mapping = _detect_mapping(headers)

    # Persist the job in 'pending' state
    new_job = job is None
    if new_job:
        job = InventoryImportJob(user_id=current_user.id, source="spreadsheet")
    job.status = "pending"
    job.filename = file.filename
    job.field_mapping = detected_mapping
    job.total_rows = len(raw_rows)
    job.rows_created = job.rows_updated = job.rows_skipped = job.rows_errored = 0
    db.add(job)
    db.flush()  # get job.id

    preview_rows: list[ImportRowResult] = []
    counts = {"create": 0, "update": 0, "skip": 0, "error": 0}

    matches = _ImportMatches(db, current_user.id, raw_rows)
    seen: dict[str, int] = {}
    coerced = [_coerce_row(raw, detected_mapping) for raw in raw_rows]
    by_id = {}
    for row_num, (mapped, _) in enumerate(coerced, start=1):
        item = matches.by_id.get((mapped.pop("_import_id", None) or "").strip().lower())
        if item and matches.free(item, ""):  # a copied row is a new item
            matches.take(item, None)
            by_id[row_num] = item
    matches.plan({n: mapped for n, (mapped, _) in enumerate(coerced, start=1) if n not in by_id})

    for row_num, (raw, (mapped, error)) in enumerate(zip(raw_rows, coerced), start=1):
        row_id = uuid.uuid4()
        existing = by_id.get(row_num)
        # Without a SKU or an id of our own, a second import would double the stock.
        if mapped.get("name") and not mapped.get("sku") and (mapped.get("_variants") or not mapped.get("upc")):
            tab = mapped.get("_tab", "") if mapped.get("_variants") else None
            mapped["_external_id"] = row_fingerprint(mapped, seen, tab=tab)
            while not existing and not mapped.get("upc") and (same := matches.by_external.get(mapped["_external_id"])) and same.id in matches.taken:
                mapped["_external_id"] = row_fingerprint(mapped, seen, tab=tab)  # that item is another row's
        match_key, match_value = "id", str(existing.id) if existing else None
        if not existing and (not error or row_num in matches.plans):
            existing, match_key, match_value, problem = matches.review(raw, mapped, row=row_num)
            error = error or problem
        if not error and (note := _sheet_stock(existing, mapped).note):
            mapped["_note"] = note

        if error:
            action = "error"
            counts["error"] += 1
            row_result = ImportRowResult(
                row_number=row_num, action=action, error_message=error,
                mapped_data=mapped or None,
                # Kept, so fixing the row still updates the item it came from.
                **({"inventory_item_id": existing.id, "match_key": match_key, "match_value": match_value} if existing else {}),
            )
        else:
            if existing:
                action = "update"
                counts["update"] += 1
                row_result = ImportRowResult(
                    row_number=row_num, action=action,
                    inventory_item_id=existing.id,
                    mapped_data=mapped,
                    match_key=match_key, match_value=match_value,
                )
            else:
                action = "create"
                counts["create"] += 1
                row_result = ImportRowResult(
                    row_number=row_num, action=action, mapped_data=mapped,
                )

        row_result.id = row_id
        preview_rows.append(row_result)

        db.add(InventoryImportRow(
            id=row_id,
            job_id=job.id,
            row_number=row_num,
            action=action,
            inventory_item_id=row_result.inventory_item_id,
            raw_data=_without_photos(raw),
            mapped_data=mapped or None,
            error_message=error,
            match_key=row_result.match_key,
            match_value=row_result.match_value,
        ))

    job.status = "previewed"
    job.rows_created = counts["create"]
    job.rows_updated = counts["update"]
    job.rows_skipped = counts["skip"]
    job.rows_errored = counts["error"]
    db.add(job)
    db.commit()

    return ImportPreviewResponse(
        job_id=job.id,
        status=job.status,
        filename=job.filename,
        detected_mapping=detected_mapping,
        rows=_slim_preview_rows(preview_rows),
        total_rows=job.total_rows,
        rows_to_create=counts["create"],
        rows_to_update=counts["update"],
        rows_to_skip=counts["skip"],
        rows_errored=counts["error"],
    )


PHOTO_FIELDS = ("photo_front_url", "photo_back_url")
# The review screen shows the first rows with their pictures; later rows keep
# their photos server-side (they still import) but are sent without them so a
# sheet with thousands of photos doesn't become a huge download to the phone.
PREVIEW_PHOTO_ROWS = 100


def _is_data_image(value) -> bool:
    return isinstance(value, str) and value.startswith("data:image/")


def _without_photos(raw: dict) -> dict:
    return {k: ("[photo]" if _is_data_image(v) else v) for k, v in raw.items()}


def _slim_preview_rows(rows: list[ImportRowResult]) -> list[ImportRowResult]:
    out = []
    flagged = 0
    for index, row in enumerate(rows):
        # A card without a name is recognised by its picture.
        flagged += row.action == "error"
        keep = row.action == "error" and flagged <= PREVIEW_PHOTO_ROWS
        if index >= PREVIEW_PHOTO_ROWS and not keep and row.mapped_data and any(_is_data_image(v) for v in row.mapped_data.values()):
            row = row.model_copy(update={
                "mapped_data": {k: v for k, v in row.mapped_data.items() if not _is_data_image(v)},
            })
        out.append(row)
    return out


@router.get("/imports/{job_id}/preview", response_model=ImportPreviewResponse)
def get_import_preview(
    job_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The preview of a job built in the background, once it's ready."""
    job = _get_previewed_job(job_id, current_user.id, db)
    rows = db.query(InventoryImportRow).filter(
        InventoryImportRow.job_id == job.id,
    ).order_by(InventoryImportRow.row_number).all()
    results = [_row_result(row) for row in rows]
    actions = [row.action for row in rows]
    return ImportPreviewResponse(
        job_id=job.id,
        status=job.status,
        filename=job.filename,
        detected_mapping=job.field_mapping or {},
        rows=_slim_preview_rows(results),
        total_rows=job.total_rows,
        rows_to_create=actions.count("create"),
        rows_to_update=actions.count("update"),
        rows_to_skip=actions.count("skip"),
        rows_errored=actions.count("error"),
    )


# Fields the review screen may edit on a previewed row. Same canonical names
# the CSV mapper produces; internal keys (``_import_id``) are not editable.
EDITABLE_IMPORT_FIELDS = {
    "name", "category", "sku", "upc", "size", "color", "condition", "quantity",
    "buy_price", "expected_sell_price", "actual_sell_price", "vendor_name",
    "notes", "platform", "photo_front_url", "photo_back_url",
}


def _get_previewed_job(job_id: UUID, user_id, db: Session) -> InventoryImportJob:
    job = db.query(InventoryImportJob).filter(
        InventoryImportJob.id == job_id,
        InventoryImportJob.user_id == user_id,
    ).first()
    if not job:
        raise HTTPException(status_code=404, detail="Import job not found.")
    if job.status != "previewed":
        raise HTTPException(
            status_code=400,
            detail=f"Job status is '{job.status}'. Only 'previewed' jobs can be changed.",
        )
    return job


def _remember_imported(db: Session, user_id, items: list[InventoryItem]) -> None:
    """Teach Smart Scan and the Resqlo catalog from imported items.

    A side benefit only: if it fails, the import itself still goes through.
    """
    try:
        with db.begin_nested():
            remember_items(db, user_id, items)
    except Exception:
        logger.warning("Import: scan memory update skipped", exc_info=True)


def _sku_key(sku: str) -> str:
    return (sku or "").strip().lower()


def _size_key(size) -> str:
    text = " ".join(str(size or "").lower().split())
    for prefix in ("us ", "size "):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text


def _match_existing(candidates: list[InventoryItem], size) -> Optional[InventoryItem]:
    """The existing item a row updates: same SKU *and* size.

    Stores often give every size of a shoe the same SKU (the style code), one
    row per size, so a SKU alone would make every size row overwrite one
    item. A row without a size matches only when that SKU is a single item.
    """
    if not candidates:
        return None
    wanted = _size_key(size)
    exact = [item for item in candidates if _size_key(item.size) == wanted]
    if exact:
        return exact[-1]
    if not wanted and len(candidates) == 1:
        return candidates[0]
    return None


def _new_card_id(row: InventoryImportRow, mapped: dict, db: Session) -> str | None:
    """The id for a row the seller just named; never one another row already has.

    None: another row has the same barcode, so they can't be told apart.
    """
    others = {
        (data or {}).get("_external_id") for (data,) in db.query(InventoryImportRow.mapped_data).filter(
            InventoryImportRow.job_id == row.job_id, InventoryImportRow.id != row.id,
        )
    }
    seen: dict[str, int] = {}
    tab = mapped.get("_tab", "") if (row.raw_data or {}).get("__variants") else None
    while (card_id := row_fingerprint(mapped, seen, tab=tab)) in others:
        if mapped.get("upc"):
            return None
        # each call counts one more card with this name
    return card_id


def _resolve_row_action(row: InventoryImportRow, mapped: dict, user_id, db: Session) -> None:
    """Re-run the preview's create/update decision for an edited row."""
    siblings = db.query(
        InventoryImportRow.raw_data, InventoryImportRow.inventory_item_id,
        InventoryImportRow.mapped_data["size"].as_string().label("size"),
    ).filter(
        InventoryImportRow.job_id == row.job_id, InventoryImportRow.id != row.id,
        InventoryImportRow.action != "skip",
    ).all()
    matches = _ImportMatches(db, user_id, [row.raw_data or {}, *(r.raw_data for r in siblings)])
    mine = matches.by_id.get(str(row.inventory_item_id))

    def explain(item):
        note = _sheet_stock(item, mapped).note
        row.mapped_data = {**{k: v for k, v in mapped.items() if k != "_note"}, **({"_note": note} if note else {})}

    if row.match_key == "id" and mine:
        row.action = "update"
        explain(mine)
        return
    matches.claimed.update(r.inventory_item_id for r in siblings)
    for r in siblings:
        if item := matches.by_id.get(str(r.inventory_item_id)):
            matches.take(item, r.size)
    matches.plan({row.id: mapped}, keep=mine)
    existing, key, value, error = matches.review(row.raw_data or {}, mapped, row=row.id)
    if error:
        row.action, row.error_message = "error", error
        return
    explain(existing)
    if existing:
        row.action, row.inventory_item_id = "update", existing.id
        row.match_key, row.match_value = key, value
        return
    row.action, row.inventory_item_id = "create", None
    row.match_key = row.match_value = None


def _recount_job(job: InventoryImportJob, db: Session) -> None:
    rows = db.query(InventoryImportRow.action).filter(InventoryImportRow.job_id == job.id).all()
    actions = [r[0] for r in rows]
    job.rows_created = actions.count("create")
    job.rows_updated = actions.count("update")
    job.rows_skipped = actions.count("skip")
    job.rows_errored = actions.count("error")


@router.patch("/imports/{job_id}/rows/{row_id}", response_model=ImportRowResult)
def update_import_row(
    job_id: UUID,
    row_id: UUID,
    payload: ImportRowUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Edit or discard one row of a previewed import before committing.

    Edits are validated with the same rules the CSV importer applies; a row
    that fails validation becomes an ``error`` row and is not imported unless
    fixed. ``skip: true`` discards the row; ``skip: false`` restores it.
    """
    job = _get_previewed_job(job_id, current_user.id, db)
    row = db.query(InventoryImportRow).filter(
        InventoryImportRow.id == row_id,
        InventoryImportRow.job_id == job.id,
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Import row not found.")

    if payload.data is not None:
        unknown = sorted(set(payload.data) - EDITABLE_IMPORT_FIELDS)
        if unknown:
            raise HTTPException(status_code=422, detail=f"Unknown field(s): {', '.join(unknown)}")
        kept_photos = {
            k: v for k, v in (row.mapped_data or {}).items()
            if (k in PHOTO_FIELDS and k not in payload.data and v) or k in {"_tab", "_external_id", "_gone"}
        }
        as_text = {k: "" if v is None else str(v) for k, v in payload.data.items()}
        mapped, error = _coerce_row(as_text, {k: k for k in as_text})
        if not error and mapped.get("quantity") is not None and mapped["quantity"] < 0:
            mapped, error = {}, "Quantity can't be negative."
        if not error and any(mapped.get(f) is not None and mapped[f] < 0 for f in DECIMAL_FIELDS):
            mapped, error = {}, "Prices can't be negative."
        row.error_message = error
        if error:
            row.action = "error"
            # Keep what the seller typed so they can fix it from the same sheet.
            row.mapped_data = {**{k: v for k, v in payload.data.items() if v not in (None, "")}, **kept_photos}
        else:
            mapped.update(kept_photos)
            if mapped.get("quantity") != 0:
                mapped.pop("_gone", None)  # the seller says there is stock
            sizes = _sizes_after_edit(row.raw_data or {}, mapped.get("quantity"))
            if sizes:
                mapped["_variants"] = sizes
            raw = row.raw_data or {}
            if not mapped.get("_external_id") and not mapped.get("sku") and (raw.get("__variants") or not mapped.get("upc")):
                mapped["_external_id"] = _new_card_id(row, mapped, db)
            row.mapped_data = mapped
            if mapped.get("_external_id", "") is None:
                del mapped["_external_id"]
                where = re.search(r"Look at .*$", raw.get("__issue") or "")
                row.action = "error"
                row.error_message = " ".join(filter(None, [
                    f"Another item in this import already has UPC {mapped['upc']}. Give this one its own UPC or remove it.",
                    where and where[0],
                ]))
            else:
                _resolve_row_action(row, mapped, current_user.id, db)

    if payload.skip is True:
        row.action = "skip"
    elif payload.skip is False and row.action == "skip":
        if row.error_message or not row.mapped_data:
            row.action = "error"
        else:
            _resolve_row_action(row, row.mapped_data, current_user.id, db)

    db.add(row)
    db.flush()
    _recount_job(job, db)
    db.add(job)
    db.commit()
    db.refresh(row)
    return _row_result(row)


def _row_result(row: InventoryImportRow) -> ImportRowResult:
    return ImportRowResult(
        id=row.id,
        row_number=row.row_number,
        action=row.action,
        inventory_item_id=row.inventory_item_id,
        mapped_data=row.mapped_data,
        match_key=row.match_key,
        match_value=row.match_value,
        error_message=row.error_message,
    )


def _enqueue_import_stock_changes(db: Session, user_id, items: list[InventoryItem]) -> None:
    """Batch the same provider checks as enqueue_stock_change for a multi-row import."""
    from app.models.google_sheets import GoogleSheetLink
    from app.models.inventory import InventoryExternalLink
    from app.models.provider_outbox import ProviderOutbox
    from app.services import google_sheets, outbox, stockx
    from app.services.inventory import enqueue_stock_change

    changed = {item.id: item for item in items}
    if len(changed) == 1:
        enqueue_stock_change(db, items[-1], source_type="import_job")
        return

    now = datetime.now(timezone.utc)
    pushes = {
        (outbox.EBAY, outbox.EBAY_SYNC_QUANTITY, item_id)
        for (item_id,) in db.query(InventoryExternalLink.inventory_item_id).filter(
            InventoryExternalLink.inventory_item_id.in_(changed), InventoryExternalLink.provider == outbox.EBAY,
            InventoryExternalLink.offer_id.isnot(None), InventoryExternalLink.listing_status == "active",
        )
    }
    if db.query(GoogleSheetLink.id).filter(GoogleSheetLink.user_id == user_id).first():
        pushes.update((google_sheets.PROVIDER, google_sheets.PUSH_ROW, item_id) for item_id in changed)
    listings = db.query(stockx.StockxListing).filter(
        stockx.StockxListing.inventory_item_id.in_(changed),
        stockx.StockxListing.status.in_(stockx.OPEN_LISTING_STATUSES),
    )
    deletes = {
        f"stockx:delete_listing:{listing.id}": listing.id for listing in listings
        if not stockx.remaining_for_size(changed[listing.inventory_item_id], listing.size)
    }
    if not pushes and not deletes:
        return

    db.flush()  # the item before its job, like every sale: the other way round two of them get stuck
    # Pending pushes read current stock when processed. A delist is unique for all time.
    for job in db.query(ProviderOutbox).filter(
        ProviderOutbox.user_id == user_id,
        ProviderOutbox.idempotency_key.in_(deletes)
        | ((ProviderOutbox.status == "pending") & ProviderOutbox.inventory_item_id.in_(changed)),
    ).order_by(ProviderOutbox.id).with_for_update().populate_existing():
        deletes.pop(job.idempotency_key, None)
        key = (job.provider, job.action, job.inventory_item_id)
        if key in pushes:
            pushes.remove(key)
            job.next_attempt_at = now
    for provider, action, item_id in pushes:
        db.add(ProviderOutbox(
            user_id=user_id, provider=provider, action=action, inventory_item_id=item_id,
            payload={"inventory_item_id": str(item_id)}, next_attempt_at=now,
            idempotency_key=f"{provider}:{action}:{item_id}:{uuid.uuid4().hex}",
        ))
    for key, listing_id in deletes.items():
        db.add(ProviderOutbox(
            user_id=user_id, provider=stockx.PROVIDER, action="delete_listing", idempotency_key=key,
            payload={"stockx_listing_id": str(listing_id)}, next_attempt_at=now,
        ))
    db.info["provider_outbox_pending"] = True


@router.post("/imports/{job_id}/commit", response_model=ImportCommitResponse)
def commit_import(
    job_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Apply a previewed import job.  Only callable once per job.

    Creates or updates InventoryItem records based on the previewed rows.
    """

    # One import per seller at a time: two at once would each miss what the other adds.
    db.query(User.id).filter(User.id == current_user.id).with_for_update(key_share=True).one()
    job = db.query(InventoryImportJob).filter(
        InventoryImportJob.id == job_id,
        InventoryImportJob.user_id == current_user.id,
    ).populate_existing().first()
    if not job:
        raise HTTPException(status_code=404, detail="Import job not found.")
    if job.status != "previewed":
        raise HTTPException(
            status_code=400,
            detail=f"Job status is '{job.status}'. Only 'previewed' jobs can be committed.",
        )

    import_rows = db.query(InventoryImportRow).filter(
        InventoryImportRow.job_id == job.id,
    ).order_by(InventoryImportRow.row_number).all()

    counts = {"create": 0, "update": 0, "skip": 0, "error": 0}
    touched: list[InventoryItem] = []

    matches = _ImportMatches(db, current_user.id, (r.raw_data or {} for r in import_rows if r.action != "skip"))
    for row in import_rows:  # also rows the seller removed: their item is not another row's
        if row.inventory_item_id and (item := matches.by_id.get(str(row.inventory_item_id))):
            matches.take(item, (row.mapped_data or {}).get("size"))
    matches.plan({row.id: row.mapped_data for row in import_rows if row.action == "create" and row.mapped_data})
    # A checkout may be selling these right now: count from what is really left.
    targets = {plan[0].id for plan in matches.plans.values()}
    for row in import_rows:
        mapped = row.mapped_data or {}
        if row.action == "update" and row.inventory_item_id:
            targets.add(row.inventory_item_id)
        elif row.action == "create":
            targets.update(i.id for i in (matches.by_external.get(mapped.get("_external_id")), *matches.by_upc.get(mapped.get("upc") or "", [])) if i)
    lock_items(db, current_user.id, targets)
    assigned = set()
    stock_changes = []
    for row in import_rows:
        if row.action in {"error", "skip"} or not row.mapped_data:
            counts["skip"] += 1
            continue

        mapped = row.mapped_data
        sheet_facts = {
            key: value for key, value in (("variants", mapped.get("_variants")), ("sheet_tab", mapped.get("_tab"))) if value
        }
        external_id = mapped.get("_external_id")
        if row.action == "create":
            # The same sheet may have been imported since this preview was made.
            same = matches.by_external.get(external_id)
            if not same and row.id in matches.plans:
                same = matches.plans[row.id][0]
            if not same and mapped.get("upc"):
                same, _ = matches.barcode(mapped)
                if same:
                    matches.take(same, mapped.get("size"))
            if same:
                row.action, row.inventory_item_id = "update", same.id
            elif external_id:
                assigned.add(external_id)

        sold = marked_gone(mapped.get("_gone")) == "sold"
        if row.action == "create":
            stock = _sheet_stock(None, mapped, row.row_number)
            item = InventoryItem(
                user_id=current_user.id,
                name=mapped.get("name", ""),
                category=mapped.get("category"),
                sku=mapped.get("sku"),
                upc=mapped.get("upc"),
                size=mapped.get("size"),
                color=mapped.get("color"),
                condition=mapped.get("condition"),
                buy_price=mapped.get("buy_price"),
                expected_sell_price=mapped.get("expected_sell_price"),
                actual_sell_price=mapped.get("actual_sell_price"),
                quantity=stock.quantity,
                last_import=stock.last_import,
                custom_attributes=sheet_facts,
                external_id=external_id,
                vendor_name=mapped.get("vendor_name"),
                notes=mapped.get("notes"),
                platform=mapped.get("platform"),
                photo_front_url=mapped.get("photo_front_url"),
                photo_back_url=mapped.get("photo_back_url"),
                source="spreadsheet",
                status="sold" if sold else "in_stock",
            )
            db.add(item)
            touched.append(item)
            counts["create"] += 1

        elif row.action == "update" and row.inventory_item_id:
            item = matches.by_id.get(str(row.inventory_item_id))
            if not item:
                counts["skip"] += 1
                continue

            if external_id and row.match_key == "external_id" and item.external_id != external_id:
                # A legacy match is provisional until the seller commits the preview.
                card, error = matches.card(external_id, row.raw_data or {}, mapped, planned=item)
                if error or card is not item:
                    counts["skip"] += 1
                    continue
                item.external_id = external_id
                assigned.add(external_id)

            # Write a ledger entry for quantity changes
            stock = _sheet_stock(item, mapped, row.row_number)
            new_qty, before = stock.quantity, item.quantity
            delta = new_qty - before
            if delta != 0:
                ledger = InventoryStockLedger(
                    inventory_item_id=item.id,
                    user_id=current_user.id,
                    delta_quantity=delta,
                    quantity_after=new_qty,
                    event_type="import_adjust",
                    source_type="import_job",
                    source_id=str(job.id),
                    idempotency_key=f"import:{job.id}:row:{row.row_number}:qty",
                )
                db.add(ledger)

            # Apply all mapped fields (skip internal import-only keys). A row about one size leaves the item its sizes.
            sized = _sizes_of(item) and not item.size
            for field, value in mapped.items():
                if not field.startswith("_") and field != "quantity" and not (sized and field == "size") and hasattr(item, field):
                    setattr(item, field, Decimal(str(value)) if field in DECIMAL_FIELDS and value is not None else value)
            item.quantity, item.last_import = new_qty, stock.last_import
            if sold and not new_qty and item.status in ("in_stock", "listed"):
                item.status = "sold"
            _back_in_stock(item, before, mapped.get("actual_sell_price"))
            attrs = item.custom_attributes or {}
            sheet_facts.pop("variants", None)
            if stock.sizes:
                sheet_facts["variants"] = stock.sizes
            elif delta and (row.raw_data or {}).get("__variants") and "_variants" not in mapped:
                # The seller's total no longer fits the breakdown in the sheet.
                attrs = {k: v for k, v in attrs.items() if k != "variants"}
            previous_sizes = (item.custom_attributes or {}).get("variants")
            item.custom_attributes = {**attrs, **sheet_facts}
            if delta or previous_sizes != item.custom_attributes.get("variants"):
                stock_changes.append(item)
            db.add(item)
            touched.append(item)
            counts["update"] += 1
        else:
            counts["skip"] += 1

    _release_external_ids(db, current_user.id, assigned)
    if stock_changes:
        _enqueue_import_stock_changes(db, current_user.id, stock_changes)

    # Rows with a barcode + name teach Smart Scan (never over seller-confirmed memory).
    _remember_imported(db, current_user.id, touched)

    job.status = "committed"
    job.rows_created = counts["create"]
    job.rows_updated = counts["update"]
    job.rows_skipped = counts["skip"]
    db.add(job)
    db.commit()

    return ImportCommitResponse(
        job_id=job.id,
        status="committed",
        rows_created=counts["create"],
        rows_updated=counts["update"],
        rows_skipped=counts["skip"],
        rows_errored=counts["error"],
    )


@router.get("/imports/{job_id}", response_model=ImportJobResponse)
def get_import_job(
    job_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get the status and summary of an import job."""
    job = db.query(InventoryImportJob).filter(
        InventoryImportJob.id == job_id,
        InventoryImportJob.user_id == current_user.id,
    ).first()
    if not job:
        raise HTTPException(status_code=404, detail="Import job not found.")
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=15)
    if job.status == "pending" and job.updated_at < cutoff:
        # Recheck in the UPDATE in case the worker just published progress.
        db.query(InventoryImportJob).filter(
            InventoryImportJob.id == job_id,
            InventoryImportJob.status == "pending",
            InventoryImportJob.updated_at < cutoff,
        ).update({"status": "failed", "field_mapping": {"_error": IMPORT_TIMEOUT}})
        db.commit()
    meta = job.field_mapping if isinstance(job.field_mapping, dict) else {}
    out = ImportJobResponse.model_validate(job)
    out.progress = meta.get("_progress") if job.status == "pending" else None
    out.error = meta.get("_error") if job.status == "failed" else None
    if out.progress is not None or out.error is not None:
        out.field_mapping = None
    return out
