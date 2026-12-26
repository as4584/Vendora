"""Estimated value for items with no price.

Specialist catalogs (trading cards, StockX) are asked first. Everything else
waits its turn for eBay listings or store prices, which are strictly limited.

Never guess silently: product_match decides whether we know which product an
item is. If not, the seller is asked "Which one is it?" or sees nothing.
Rules and wording: docs/features/ESTIMATED_VALUE.md.
"""
import hashlib
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from statistics import median, quantiles
from typing import Optional

import httpx
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session, aliased, undefer

from app.config import settings
from app.models.estimate import ItemEstimate
from app.models.inventory import InventoryItem
from app.services import brand_stores, card_catalogs, ebay_listing, known_photos, stockx_prices
from app.services.price_types import Found, ItemFacts, LookupFailed, Source
from app.services.product_match import Product, Understood, judge, understand

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(days=14)
MIN_LISTINGS = 5
MIN_STORES = 2  # stores publish one firm price each, so fewer are needed
MAX_SPREAD = Decimal("2.5")
STORE_PRICE_MAX_AGE = 3 * 365 * 86400
STORE_API = "https://api.upcitemdb.com/prod/trial/"
# Free plan: 100 lookups a day for the whole server. Barcode scanning uses the
# same allowance, so background work stops while there is still plenty left.
STORE_RESERVE = 40
RATE_LIMIT_PAUSE = timedelta(hours=1)
_paused_until: Optional[datetime] = None
SPECIALIST_LOOKUPS = 10  # per sweep
SPECIALIST_SECONDS = 25
RETRY_AFTER = timedelta(hours=1)
_later: dict = {}  # item id -> when to try again after a price site failed on it
LONG_AGO = datetime(2000, 1, 1, tzinfo=timezone.utc)
MAX_PRICE = Decimal("99999999.99")
HINT_NAME = "Add the brand and model, like Ninja BL610, so we can tell what this is."
HINT_NOT_FOUND = "We couldn't find a price for this yet. Adding the style code or barcode helps."
HINT_CONNECT = "No price for this yet. Connect StockX in Settings to check more brands, or add your own price."
HINT_LATER = "We couldn't check the price just now. We'll try again soon."
HINT_USED = "We can only estimate new items so far. Add your own price for this one."


# Words on spreadsheet tabs that don't name a brand.
TAB_WORDS = re.compile(
    r"\b(wholesale|cheap|stock|inventory|items?|products?|sheet|list|tab|main|new|old|sale|sold|archive|copy|misc|other|warehouse|"
    r"clothes|clothing|baby|kids|mens|womens|shoes|sneakers|hoodies?|tees?|ts|zips?|shorts?|pants|sweats|hats?|accessories|cards?|"
    r"january|february|march|april|may|june|july|august|september|october|november|december|week|day|q[1-4])\b|\b\d+\b|[^\w\s&'-]", re.I)
REPLICA = re.compile(r"\b1\s?:\s?1\b|\breplicas?\b|\breps\b|\b(?:old|new) batch\b|\bmirror quality\b|\baaa quality\b", re.I)
HINT_REPLICA = "We can only estimate authentic items. Add your own price for this one."


def _brand(item) -> Optional[str]:
    """The brand, or the spreadsheet tab the item came from when that looks like one."""
    more = item.custom_attributes if isinstance(item.custom_attributes, dict) else {}
    if more.get("brand"):
        return str(more["brand"])
    tab = " ".join(TAB_WORDS.sub(" ", str(more.get("sheet_tab") or "")).split())
    return tab if 1 <= len(tab.split()) <= 4 else None


def _is_replica(item) -> bool:
    more = item.custom_attributes if isinstance(item.custom_attributes, dict) else {}
    tab = str(more.get("sheet_tab") or "")
    # Excel can't keep the colon: the tab "Chrome Hearts 1:1" arrives as "Chrome Hearts 11".
    if re.search(r"[a-z] 11$", tab.strip(), re.I) and not re.search(r"jordan|\baj|\bj\b|nike|retro|iphone|size|sz|batch|part|page|sheet|week|box|drop", tab, re.I):
        return True
    return bool(REPLICA.search(f"{item.name} {more.get('brand') or ''} {more.get('sheet_tab') or ''}"))


def _size(item) -> Optional[str]:
    """The item's size, or all the sizes it comes in."""
    variants = (item.custom_attributes or {}).get("variants") if isinstance(item.custom_attributes, dict) else None
    sizes = [str(v.get("size") or "").strip() for v in variants if isinstance(v, dict)] if isinstance(variants, list) else []
    return item.size or " / ".join(sorted({s for s in sizes if s})) or None


def fingerprint(item) -> str:
    """Changes when the seller edits anything that could make it a different product."""
    parts = [" ".join(str(v or "").lower().split()) for v in
             (item.name, _brand(item), _size(item), item.color, item.condition, item.upc,
              None if item.sku == getattr(item, "generated_sku", None) else item.sku, item.category,
              "replica" if _is_replica(item) else "")]
    return hashlib.sha1("\x1f".join(parts).encode("utf-8", "replace"), usedforsecurity=False).hexdigest()


# Conditions that mean "not new" besides the words product_match already knows.
WORN = re.compile(r"\b(good|fair|poor|acceptable|excellent|damaged)\b", re.I)


def _facts(item) -> ItemFacts:
    return ItemFacts(name=item.name or "", brand=_brand(item), size=_size(item), color=item.color,
                     condition="used" if WORN.search(item.condition or "") else item.condition,
                     category=item.category, sku=None if item.sku == item.generated_sku else item.sku, barcode=item.upc,
                     cost=item.buy_price)


def _understand(facts: ItemFacts) -> Understood:
    return understand(facts.name, brand=facts.brand, size=facts.size, color=facts.color,
                      condition=facts.condition, barcode=facts.barcode)


# ─── Price sources ───────────────────────────────────────────────────────────

def current_source() -> str:
    """eBay once real keys exist (its sandbox is invented listings); store prices until then."""
    real = settings.EBAY_ENV == "production" and settings.EBAY_CLIENT_ID and settings.EBAY_CLIENT_SECRET
    return "ebay" if real else "store"


def _searchable(item: Understood, source: str) -> bool:
    if source == "ebay":
        return bool(item.query)
    # Stores only sell new: that price would overstate something used.
    return item.condition != "used" and bool(item.query or item.barcode)


def _store_product(raw: dict) -> Product:
    """One upcitemdb product, keeping only recent US prices for new goods."""
    oldest = time.time() - STORE_PRICE_MAX_AGE
    sources: dict[str, Source] = {}
    for offer in raw.get("offers") or []:
        store = (offer.get("merchant") or "").strip().lower()
        if (
            (offer.get("price") or 0) > 0
            and (offer.get("currency") or "USD") == "USD"
            and not re.search(r"canada|\.ca\b|\.uk\b|onbuy", store)
            and (offer.get("condition") or "New") == "New"
            and (offer.get("updated_t") or 0) >= oldest
        ):
            sources.setdefault(store, Source(
                name=(offer.get("merchant") or "").strip() or "Store", price=Decimal(str(offer["price"])),
                url=offer.get("link") or None,
                date=datetime.fromtimestamp(offer["updated_t"], timezone.utc).date().isoformat(),
            ))
    return Product(
        title=(raw.get("title") or "").replace("�", "").strip(), prices=tuple((store, s.price) for store, s in sources.items()),
        sources=tuple(sources.values()),
        brand=raw.get("brand") or None, model=raw.get("model") or None, ean=raw.get("ean") or None,
        image=next(iter(raw.get("images") or []), None),
    )


async def _ask_store(path: str, params: dict) -> list[Product]:
    global _paused_until
    if _paused_until and datetime.now(timezone.utc) < _paused_until:  # the barcode lookup used up our share
        raise LookupFailed(429, "store")
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(STORE_API + path, params=params, headers={"User-Agent": "Vendora/1.0"})
    if int(resp.headers.get("X-RateLimit-Remaining") or 100) <= STORE_RESERVE:
        _paused_until = datetime.now(timezone.utc) + RATE_LIMIT_PAUSE
    if resp.status_code in (400, 404):  # unknown code or name
        return []
    if resp.status_code != 200:
        raise LookupFailed(resp.status_code, "store")
    return [_store_product(p) for p in resp.json().get("items") or [] if p.get("title")]


async def _ask_ebay(query: str, condition: Optional[str]) -> tuple[str, list[Product]]:
    try:
        comps = await ebay_listing.fetch_comps(query, condition=condition, limit=50)
    except ebay_listing.EbayApiError as exc:
        if exc.ebay_status == 400 and exc.detail["error"] == "ebay_comps_failed":
            return "active_asks", []  # eBay refuses this one search text
        raise LookupFailed(exc.ebay_status, "ebay") from exc
    today = datetime.now(timezone.utc).date().isoformat()
    return comps["kind"], [
        Product(title=r["title"], prices=((f"listing {i}", Decimal(r["price"])),), image=r.get("image_url"),
                sources=(Source(name=f"eBay: {r['title']}"[:120], price=Decimal(r["price"]), url=r.get("url"), date=today),))
        for i, r in enumerate(comps["items"]) if r.get("title")
    ]


# ─── From products to an answer ──────────────────────────────────────────────

def _https(url: Optional[str]) -> Optional[str]:
    url = re.sub(r"^http://", "https://", url or "")  # phones refuse plain http
    return url if url.startswith("https://") and len(url) <= 1000 else None


def _cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def _believable(products) -> dict[str, Decimal]:
    """One price per store, without the wild ones."""
    per_store: dict[str, Decimal] = {}
    for product in products:
        for store, price in product.prices:
            if price > 0:
                per_store.setdefault(store, price)  # many listings from one store count once
    if not per_store:
        return {}
    middle = median(per_store.values())
    return {s: p for s, p in per_store.items() if middle / 3 <= p <= middle * 3}


def price_range(products, minimum: int) -> Optional[dict]:
    """Typical price range, or None when prices are too few or disagree too much."""
    prices = list(_believable(products).values())
    if not prices or len(prices) < minimum:
        return None
    low, value, high = quantiles(prices, n=4, method="inclusive") if len(prices) > 1 else prices * 3
    if high > low * MAX_SPREAD:
        return None
    return {"low": _cents(low), "value": _cents(value), "high": _cents(high), "listing_count": len(prices)}


def _priced(products, kind: str, minimum: int) -> Found:
    prices = price_range(products, minimum)
    if not prices:
        return Found()
    used = _believable(products)
    sources: dict[str, Source] = {}
    for product in products:
        for (store, _price), source in zip(product.prices, product.sources):
            if store in used:
                sources.setdefault(store, source)
    return Found(status="ok", kind=kind, matched_title=products[0].title[:255], sources=tuple(sources.values()),
                 matched_image=next((i for i in map(lambda p: _https(p.image), products) if i), None), **prices)


def _source_row(source: Source) -> dict:
    return {"name": source.name[:120], "price": str(_cents(source.price)), "url": _https(source.url), "date": source.date}


def _option(product: Product, kind: str) -> dict:
    prices = [p for _s, p in product.prices if p > 0]
    return {
        "id": _short_id(f"{product.ean}|{product.title}"),
        "title": product.title[:255], "image_url": _https(product.image),
        "price": str(_cents(median(prices))) if prices else None,
        "ean": product.ean, "kind": kind, "prices": [[s, str(p)] for s, p in product.prices],
        "sources": [_source_row(s) for s in product.sources],
    }


def _short_id(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:12]


def decide(item: Understood, products: list[Product], kind: str, cost: Optional[Decimal]) -> tuple[Found, list]:
    """What we learned, and the options to choose from when we have to ask."""
    verdict = judge(item, products, cost=cost)
    if verdict.kind == "sure":
        return _priced(verdict.products, kind, MIN_STORES if kind == "store" else MIN_LISTINGS), []
    if verdict.kind == "ask":
        # Asking and then having no price to show would waste the seller's tap.
        options = [_option(p, kind) for p in verdict.products if any(price > 0 for _s, price in p.prices)]
        if options:
            return Found(status="ask"), options[:4]
    return Found(hint=HINT_NOT_FOUND), []


def _columns(found: Found, options: Optional[list] = None) -> dict:
    """A Found as ItemEstimate columns. Anything incomplete or absurd becomes "no idea"."""
    range_ = (found.low, found.value, found.high)
    if found.status == "ok" and not (
        all(p is not None and p.is_finite() for p in range_) and 0 < found.low <= found.value <= found.high <= MAX_PRICE
    ):
        found = Found()
    if found.status == "ask":
        options = options or [
            {"id": _short_id(o.ref), "ref": o.ref, "title": o.title[:255], "image_url": _https(o.image),
             "price": str(_cents(o.price)) if o.price else None}
            for o in found.options[:4]
        ]
        if not options:
            found = Found()
    if found.status == "no_match" and not found.hint:
        found = Found(hint=HINT_NOT_FOUND)
    return {
        "status": found.status, "kind": found.kind, "low": found.low, "value": found.value, "high": found.high,
        "listing_count": found.listing_count, "matched_title": (found.matched_title or "")[:255] or None,
        "matched_image": _https(found.matched_image), "ref": found.ref, "hint": (found.hint or "")[:200] or None,
        "sources": [_source_row(s) for s in found.sources[:20]] or None,
        "options": options if found.status == "ask" else None,
    }


async def _look_up(item: Understood, source: str, cost: Optional[Decimal], chosen: Optional[tuple]) -> tuple[Found, list]:
    """Ask eBay or the stores."""
    if chosen:
        title, ean = chosen[:2]
        if source == "ebay":
            kind, products = await _ask_ebay(title, item.condition)
            return decide(understand(title, condition=item.condition), products, kind, None)
        products = await (_ask_store("lookup", {"upc": ean}) if ean else
                          _ask_store("search", {"s": title, "match_mode": 1, "type": "product"}))
        same = [p for p in products if (p.ean == ean if ean else p.title[:255] == title)]
        return _priced(same, "store", 1), []
    if source == "ebay":
        kind, products = await _ask_ebay(item.query, item.condition)
        return decide(item, products, kind, cost)
    if item.barcode:
        found = decide(item, await _ask_store("lookup", {"upc": item.barcode}), "store", cost)
        if found[0].status != "no_match" or not item.query:
            return found
    return decide(item, await _ask_store("search", {"s": item.query, "match_mode": 1, "type": "product"}), "store", cost)


async def _price_ref(db: Session, user_id, ref: str, title: str, facts: ItemFacts) -> Found:
    """Price exactly the product the seller chose."""
    if ref.startswith("photo:"):
        known = known_photos.get(db, ref)
        db.rollback()
        return await _price_known(db, user_id, facts, known) if known else Found()
    if ref.startswith("stockx:"):
        found = await stockx_prices.price(db, user_id, ref, title)
    else:
        found = await (brand_stores.price(ref, facts.size) if ref.startswith("brand:") else card_catalogs.price(ref))
    return found or Found()


async def _ask_specialists(db: Session, user_id, facts: ItemFacts) -> Optional[Found]:
    """None when no specialist can say anything about this item."""
    found = await card_catalogs.look_up(facts)
    if found is None:
        store = down = None
        try:  # in memory, so first: while it is still loading, no StockX request is wasted
            store = await brand_stores.look_up(facts)
        except brand_stores.StillLoading:
            raise
        except LookupFailed as exc:
            down = exc
        try:
            found = await stockx_prices.look_up(db, user_id, facts)
        except LookupFailed:
            if not (store and store.status == "ok"):
                raise
        # A brand's own store may be sure where StockX has to ask.
        if store and (found is None or found.status != "ok" and store.status == "ok"
                      or found.status == "no_match" and store.status == "ask"):
            found = store
        if found is None and down:
            raise down
    return found if found and (found.status != "no_match" or found.hint) else None


async def _price_known(db: Session, user_id, facts: ItemFacts, known: known_photos.Known) -> Found:
    """Price what the photo shows, under its real name."""
    found = None
    listed = known_photos.listed_price(known) if _understand(facts).condition != "used" else None
    try:
        found = await _ask_specialists(db, user_id, known_photos.facts(known, facts))
    except (LookupFailed, brand_stores.StillLoading):
        if not listed:
            raise
    return found if found and found.status == "ok" else listed or known_photos.unpriced(known)


async def _identify(db: Session, user_id, facts: ItemFacts, known: Optional[known_photos.Known]) -> Optional[Found]:
    """The photo and the typed name together."""
    if known and known.certainty == "sure":
        return await _price_known(db, user_id, facts, known)
    try:
        found = await _ask_specialists(db, user_id, facts)
    except LookupFailed:
        if not (known and known.certainty == "likely" and known.price):
            raise
        found = None  # the seller can still say yes to the listing their photo matched
    if known is None or found and found.status == "ok":
        return found
    if known.certainty == "likely":
        return known_photos.ask(known, found)
    return found if found and found.status == "ask" else known_photos.unpriced(known)


# ─── Background sweep ────────────────────────────────────────────────────────

def _wants_estimate():
    return (
        InventoryItem.deleted_at.is_(None),
        InventoryItem.expected_sell_price.is_(None),
        InventoryItem.status.in_(["in_stock", "listed"]),
        InventoryItem.quantity > 0,
    )


def _in_turn(db: Session, count: int, *conditions) -> list:
    """Item ids: one per seller, then a second each, and so on. Items never priced go first."""
    priced = case((ItemEstimate.value.is_not(None), 1), else_=0)
    turn = func.row_number().over(partition_by=InventoryItem.user_id, order_by=(priced, InventoryItem.created_at))
    query = (
        db.query(InventoryItem.id, turn.label("turn"))
        .outerjoin(ItemEstimate, ItemEstimate.item_id == InventoryItem.id)
        .filter(*_wants_estimate(), *conditions)
    )
    if _later:
        query = query.filter(InventoryItem.id.not_in(list(_later)))
    return [row[0] for row in query.order_by(priced, "turn", InventoryItem.created_at).limit(count)]


def _due(db: Session, now: datetime, count: int, source: str) -> list:
    """New, changed and outdated items."""
    return _in_turn(db, count, or_(
        ItemEstimate.item_id.is_(None),
        ItemEstimate.item_updated_at != InventoryItem.updated_at,
        and_(ItemEstimate.status != "dismissed", ItemEstimate.queued.is_(False),
             or_(ItemEstimate.checked_at < now - STALE_AFTER, ItemEstimate.source != source)),
    ))


def _queued(db: Session, count: int) -> list:
    """Items no specialist knew, waiting for eBay or the stores."""
    return _in_turn(db, count, ItemEstimate.queued.is_(True), ItemEstimate.item_updated_at == InventoryItem.updated_at)


def _copy_from_twin(db: Session, item: InventoryItem, print_: str, source: str, now: datetime, any_seller: bool) -> bool:
    """The same item typed twice gets the same answer without asking or searching again.

    Public prices may come from another seller's identical item. What a seller
    chose, dismissed or got through their own StockX account never does.
    """
    other = aliased(InventoryItem)
    mine = ItemEstimate.user_id == item.user_id
    # Other hints can name what a seller's own StockX account found.
    public = and_(or_(ItemEstimate.status == "ok", ItemEstimate.hint == HINT_NOT_FOUND), ItemEstimate.chosen_title.is_(None), ItemEstimate.ref.is_(None))
    twin = (
        db.query(ItemEstimate).join(other, other.id == ItemEstimate.item_id)
        .filter(
            or_(mine, public) if any_seller else mine,
            ItemEstimate.fingerprint == print_, ItemEstimate.source == source, ItemEstimate.queued.is_(False),
            ItemEstimate.known_photo.is_(None),  # that answer came from its photo, not its name
            ItemEstimate.item_id != item.id, other.deleted_at.is_(None), ItemEstimate.checked_at >= now - STALE_AFTER,
            other.buy_price.is_not_distinct_from(item.buy_price),  # cost is part of the sanity check
        ).order_by(case((mine, 0), else_=1)).first()
    )
    if twin is None:
        return False
    copied = {c.key: getattr(twin, c.key) for c in ItemEstimate.__table__.columns}
    mine = db.query(ItemEstimate).filter_by(item_id=item.id).populate_existing().with_for_update().first()
    if mine is not None and mine.fingerprint == print_ and (mine.status == "dismissed" or mine.chosen_title):
        db.rollback()
        return True  # the seller answered while we were looking
    photo = db.query(InventoryItem.photo_front_url).filter_by(id=item.id).scalar()
    db.merge(ItemEstimate(**{**copied, "item_id": item.id, "user_id": item.user_id, "item_updated_at": item.updated_at,
                              "photo_key": known_photos.key(photo)}))
    db.commit()
    return True


def _still_unpriced(item) -> bool:
    return item is not None and not item.deleted_at and item.expected_sell_price is None and (item.quantity or 0) > 0


def _odd_for_cost(row, item) -> bool:
    """The seller added what they paid, and our estimate no longer looks right."""
    return bool(row.status == "ok" and not row.chosen_title and item.buy_price
                and not item.buy_price / 4 <= row.value <= item.buy_price * 8)


def _chosen(row: Optional[ItemEstimate], print_: str) -> Optional[tuple]:
    same = row is not None and row.fingerprint == print_ and row.chosen_title
    return (row.chosen_title, row.chosen_ean, row.chosen_ref) if same else None


async def run_due(db: Session, limit: int = 2) -> int:
    """One round of background work. Returns how many eBay or store lookups were made.

    Two a minute stays well inside eBay's default 5,000 calls a day, which the
    seller-facing price tools share. Store prices go one at a time.
    """
    now = datetime.now(timezone.utc)
    for item_id in [i for i, until in _later.items() if until <= now]:
        del _later[item_id]
    source = current_source()
    await _specialist_round(db, now, source)
    return await _general_round(db, now, source, min(limit, 1) if source == "store" else limit)


async def _specialist_round(db: Session, now: datetime, source: str) -> None:
    brand_stores.restore(db)
    try:
        await _check_specialists(db, now, source)
    finally:
        db.rollback()
        brand_stores.save(db)


async def _check_specialists(db: Session, now: datetime, source: str) -> None:
    """Free catalogs for every due item; the rest join the queue for limited lookups."""
    started, lookups = time.monotonic(), 0
    for item_id in _due(db, now, 200, source):
        if lookups >= SPECIALIST_LOOKUPS or time.monotonic() - started > SPECIALIST_SECONDS:
            return
        item = db.get(InventoryItem, item_id, populate_existing=True, options=[undefer(InventoryItem.photo_front_url)])
        if not _still_unpriced(item):
            continue
        print_ = fingerprint(item)
        row = db.get(ItemEstimate, item_id, populate_existing=True)
        photo = known_photos.key(item.photo_front_url)
        if row is not None and not _odd_for_cost(row, item) and row.fingerprint == print_ and (
            row.status == "dismissed" or row.photo_key == photo
            and (row.queued or (row.source == source and row.checked_at >= now - STALE_AFTER))
        ):
            row.item_updated_at = item.updated_at  # something unrelated changed
            db.commit()
            continue
        known = known_photos.find(db, item)
        chosen = _chosen(row, print_)
        if chosen and known and row.photo_key != photo and known.name.lower() != chosen[0].lower():
            chosen = None  # the new photo shows another product
            db.query(ItemEstimate).filter_by(item_id=item_id, chosen_title=row.chosen_title).update(
                {"chosen_title": None, "chosen_ean": None, "chosen_ref": None})
            db.commit()
        if not known and not chosen and _copy_from_twin(db, item, print_, source, now, any_seller=False):
            continue
        saw = (photo, known.id if known else None)
        if _is_replica(item):  # a real one's price would be misleading
            _save(db, item_id, print_, source, _columns(Found(hint=HINT_REPLICA)), chosen, saw)
            continue
        facts, user_id = _facts(item), item.user_id
        seen_before = row is not None and (row.fingerprint, row.photo_key) == (print_, photo)
        db.rollback()  # never hold a transaction open while waiting on the network
        asked = time.monotonic()
        try:
            if chosen:
                found = await _price_ref(db, user_id, chosen[2], chosen[0], facts) if chosen[2] else None
            else:
                found = await _identify(db, user_id, facts, known)
            db.rollback()
            if found is None and not chosen and not _searchable(_understand(facts), source):
                found = Found(hint=HINT_USED if _understand(facts).query else HINT_NAME)
            _save(db, item_id, print_, source, _columns(found) if found else None, chosen, saw)
        except Exception as exc:  # noqa: BLE001 - one bad reply must not stop the others
            db.rollback()
            if not isinstance(exc, brand_stores.StillLoading):  # that one is ready within minutes
                logger.warning("estimates: a price catalog failed", exc_info=not isinstance(exc, LookupFailed))
                _later[item_id] = now + RETRY_AFTER
            if not seen_before:  # nothing to show yet: say why
                _save(db, item_id, print_, source, _columns(Found(hint=HINT_LATER)), None, saw, checked_at=LONG_AGO)
        lookups += time.monotonic() - asked > 0.02  # answered without the network: free


async def _general_round(db: Session, now: datetime, source: str, limit: int) -> int:
    global _paused_until
    lookups = 0
    for item_id in _queued(db, 50):
        if lookups >= limit or (_paused_until and now < _paused_until):
            break
        item = db.get(InventoryItem, item_id, populate_existing=True)
        row = db.get(ItemEstimate, item_id, populate_existing=True)
        if not _still_unpriced(item) or row is None:
            continue
        print_ = fingerprint(item)
        chosen = _chosen(row, print_)
        if not chosen and _copy_from_twin(db, item, print_, source, now, any_seller=True):
            continue
        understood, cost = _understand(_facts(item)), item.buy_price
        db.rollback()
        if not chosen and not _searchable(understood, source):
            _save(db, item_id, print_, source, _columns(Found(hint=HINT_NAME)), chosen)
            continue
        lookups += 1
        try:
            found, options = await _look_up(understood, source, cost, chosen)
            _save(db, item_id, print_, source, _columns(found, options), chosen)
        except Exception as exc:  # noqa: BLE001 - try again later
            db.rollback()
            if isinstance(exc, LookupFailed) and exc.status == 429:
                _paused_until = now + RATE_LIMIT_PAUSE
            else:
                _later[item_id] = now + RETRY_AFTER
            logger.warning("estimates stopped: %s lookup failed", source, exc_info=not isinstance(exc, LookupFailed))
            break
        _tell_twins(db, item_id, print_, source, now)
    return lookups


def _tell_twins(db: Session, item_id, print_: str, source: str, now: datetime) -> None:
    """The seller's identical items don't need to wait their turn."""
    candidates = (
        db.query(
            InventoryItem.id, InventoryItem.name, InventoryItem.size, InventoryItem.color, InventoryItem.condition,
            InventoryItem.custom_attributes, InventoryItem.upc, InventoryItem.sku, InventoryItem.category,
            InventoryItem.user_id, InventoryItem.buy_price, InventoryItem.updated_at,
        ).join(ItemEstimate, ItemEstimate.item_id == InventoryItem.id)
        .filter(ItemEstimate.fingerprint == print_, ItemEstimate.queued.is_(True), ItemEstimate.item_id != item_id,
                ItemEstimate.user_id == db.query(InventoryItem.user_id).filter(InventoryItem.id == item_id).scalar_subquery(),
                *_wants_estimate())
        .order_by(InventoryItem.id)
    )
    last_id = None
    for _ in range(20):
        page = candidates if last_id is None else candidates.filter(InventoryItem.id > last_id)
        waiting = page.limit(25).all()
        for twin in waiting:
            if fingerprint(twin) == print_:
                _copy_from_twin(db, twin, print_, source, now, any_seller=False)
        if len(waiting) < 25:
            break
        last_id = waiting[-1].id


def _save(db: Session, item_id, print_: str, source: str, columns: Optional[dict], chosen: Optional[tuple],
          saw: Optional[tuple] = None, checked_at: Optional[datetime] = None) -> None:
    """Store what we learned. columns=None: nothing yet, wait for eBay or the stores.

    saw: the photo we looked at and what we recognised; None keeps what the row says.
    """
    item = (
        db.query(InventoryItem).options(undefer(InventoryItem.photo_front_url))
        .filter(InventoryItem.id == item_id, *_wants_estimate())
        .populate_existing().with_for_update().first()
    )
    row = db.get(ItemEstimate, item_id, populate_existing=True) if item else None
    same = row is not None and row.fingerprint == print_
    photo, known = saw or ((row.photo_key, row.known_photo) if row else (None, None))
    if item is not None and known_photos.key(item.photo_front_url) != photo:  # a new photo: look again
        db.rollback()
        return
    # Priced, sold, deleted, renamed or answered by the seller while we were looking.
    if item is None or fingerprint(item) != print_ or (same and (row.status == "dismissed" or _chosen(row, print_) != chosen)):
        db.rollback()
        return
    if columns is None and same:  # keep showing the old estimate until there is a new one
        row.queued, row.item_updated_at, row.photo_key, row.known_photo = True, item.updated_at, photo, known
        db.commit()
        return
    title, ean, ref = chosen or (None, None, None)
    db.merge(ItemEstimate(
        item_id=item.id, user_id=item.user_id, fingerprint=print_, source=source, queued=columns is None,
        chosen_title=title, chosen_ean=ean, chosen_ref=ref, photo_key=photo, known_photo=known,
        checked_at=checked_at or datetime.now(timezone.utc), item_updated_at=item.updated_at, **(columns or _columns(Found())),
    ))
    db.commit()


def recheck(db: Session, user_id) -> None:
    """The seller connected a new price source: look at their items again."""
    db.query(ItemEstimate).filter(
        ItemEstimate.user_id == user_id, ItemEstimate.status != "dismissed",
        or_(ItemEstimate.chosen_title.is_(None), ItemEstimate.chosen_ref.like("stockx:%")),
    ).update({"checked_at": LONG_AGO, "queued": False}, synchronize_session=False)
    db.commit()


# ─── What the seller sees and does ───────────────────────────────────────────

async def answer(db: Session, item: InventoryItem, option_id: Optional[str]) -> bool:
    """Record which product it is (None: none of these). False if the question is out of date."""
    item_id, user_id, print_ = item.id, item.user_id, fingerprint(item)
    row = db.get(ItemEstimate, item_id, populate_existing=True)
    if row is None or row.fingerprint != print_ or row.status not in ("ok", "ask"):
        return False
    facts, known = _facts(item), row.known_photo
    change = {**_columns(Found(status="dismissed")), "chosen_title": None, "chosen_ean": None, "chosen_ref": None}
    if option_id is not None:
        option = next((o for o in row.options or [] if o["id"] == option_id), None)
        if option is None:
            return False
        change |= {"chosen_title": option["title"], "chosen_ean": option.get("ean"), "chosen_ref": option.get("ref")}
        if option.get("ref"):
            db.rollback()  # never hold a transaction open while waiting on the network
            db.info["estimate_sweep"] = True  # so StockX doesn't either
            try:
                change |= {**_columns(await _price_ref(db, user_id, option["ref"], option["title"], facts)),
                           "checked_at": datetime.now(timezone.utc)}
            except LookupFailed:  # keep the answer, get the price on the next sweep
                change |= {**_columns(Found(hint=HINT_LATER)), "checked_at": LONG_AGO}
            finally:
                db.info.pop("estimate_sweep", None)
            db.rollback()
        else:
            product = Product(
                title=option["title"], ean=option["ean"], image=option["image_url"],
                prices=tuple((s, Decimal(p)) for s, p in option["prices"]),
                sources=tuple(Source(**{**s, "price": Decimal(s["price"])}) for s in option["sources"]))
            change |= _columns(_priced([product], option["kind"], 1))
    rows = (
        db.query(ItemEstimate)
        .filter(ItemEstimate.user_id == user_id, ItemEstimate.fingerprint == print_)
        .order_by(ItemEstimate.item_id).populate_existing().with_for_update().all()
    )
    mine = next((r for r in rows if r.item_id == item_id), None)
    if mine is None or mine.status not in ("ok", "ask") or (
        option_id is not None and all(o["id"] != option_id for o in mine.options or [])
    ):
        db.rollback()
        return False
    was = mine.status
    for each in rows:  # identical items get the same answer
        if each.item_id == item_id or each.status == was and each.known_photo == known:
            for key, value in change.items():
                setattr(each, key, value)
            each.queued = False
    db.commit()
    db.refresh(item)
    return True


def _current(db: Session, user_id, status: str) -> list:
    """Estimates of unpriced stock that still describe the item as it is now."""
    rows = (
        db.query(
            InventoryItem.id, InventoryItem.name, InventoryItem.size, InventoryItem.color, InventoryItem.condition,
            InventoryItem.custom_attributes, InventoryItem.upc, InventoryItem.sku, InventoryItem.category,
            InventoryItem.quantity, ItemEstimate.value, ItemEstimate.fingerprint,
        )
        .join(ItemEstimate, ItemEstimate.item_id == InventoryItem.id)
        .filter(InventoryItem.user_id == user_id, ItemEstimate.status == status, *_wants_estimate())
        .all()
    )
    return [r for r in rows if r.fingerprint == fingerprint(r)]


def waiting_for_answer(db: Session, user_id) -> list:
    """Ids of the items we need to ask about."""
    return [r.id for r in _current(db, user_id, "ask")]


def totals(db: Session, user_id) -> dict:
    """Estimated worth of the seller's unpriced stock."""
    estimated = _current(db, user_id, "ok")
    return {
        "estimated_value": sum((r.value * r.quantity for r in estimated), Decimal("0.00")),
        "items_estimated": len(estimated),
        "items_to_match": len(waiting_for_answer(db, user_id)),
    }
