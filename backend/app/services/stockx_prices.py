"""StockX estimates for the seller's connected account."""
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import quote, quote_plus

import httpx
from fastapi import HTTPException

from .price_types import Found, ItemFacts, LookupFailed, Option, Source
from .product_match import Product, judge, understand
from .stockx_apparel import KINDS, pick, search_text
from .stockx import StockxAPIError, find_variant, money, stockx_service, variant_size

SIZE_HINT = "Add the size to see what it sells for"
SIZES_HINT = "This comes in several sizes and each sells for a different price. Give each size its own item to see them."
CONNECT_HINT = "Connect StockX again in Settings to see what this sells for."
MAX_SPREAD = Decimal("2.5")
CLOTHES_SPREAD = 2  # asking over twice the offers: the middle would be a guess
ALL_SIZES = "all"
MAX_RETAIL = Decimal(100_000)
ID = re.compile(r"[A-Za-z0-9_-]+")


@dataclass(frozen=True, kw_only=True)
class _Listing(Product):
    # StockX can give different styles the same title, brand and picture.
    product_id: str


async def _call(lost, method, *args):
    """lost: the answer when the seller has to connect StockX again. None: StockX doesn't have this."""
    if not stockx_service.has_room():
        raise LookupFailed(429, "StockX")
    try:
        return await method(*args)
    except (StockxAPIError, HTTPException) as exc:
        if isinstance(exc, HTTPException) and exc.status_code in (401, 409):
            return lost
        if exc.status_code in (400, 404, 422):  # asking again won't help
            return None
        raise LookupFailed(exc.status_code, "StockX") from exc
    except (httpx.RequestError, ArithmeticError, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise LookupFailed(502, "StockX") from exc


def _size(text):
    text = re.sub(r"\b(size|sz|us)\b", "", str(text or "").lower()).strip()
    text = re.sub(r"women'?s", "w", text)
    text = re.sub(r"men'?s", "m", text)
    match = re.fullmatch(r"([mwcy]?)\s*(\d{1,2}(?:\.\d+)?)\s*([mwcy]?)", text)
    if match:
        return match[1] + match[3] or "m", match[2]
    return "", text


def _variant(rows, size, title):
    if not size:
        return find_variant(rows, None)
    group, number = _size(size)
    if not group:
        return next((v for v in rows if _size(variant_size(v)) == ("", number)), None)
    matches = []
    for row in rows:
        default = (row.get("sizeChart") or {}).get("defaultConversion") or {}
        label = variant_size(row)
        if re.fullmatch(r"\d+(?:\.\d+)?", label):
            label = f"{default.get('type', '')} {label}"
            if not default.get("type") and re.search(r"\bwomen'?s\b", title, re.I):
                label = "W" + label.strip()
            elif not default.get("type") and re.search(r"\b(GS|kids|youth)\b", title, re.I):
                label = "Y" + label.strip()
        if _size(label)[0] == group:
            matches.append(row)
    return find_variant(matches, number)


def _url(row):
    if row.get("urlKey"):
        return "https://stockx.com/" + quote(row["urlKey"], safe="-")
    return "https://stockx.com/search?s=" + quote_plus(row.get("styleId") or row["title"])


async def _market(db, user_id, product, variant, row):
    data = await stockx_service.market_data(db, user_id, product, variant)
    if data.get("stale"):
        raise LookupFailed(503, "StockX")
    bid, ask, sale = (data.get(k) for k in ("highest_bid", "lowest_ask", "last_sale"))
    if not bid or not ask or not 0 < bid <= ask:
        return Found(hint="StockX doesn't have both a buyer and a seller for this size right now.")
    if sale and sale > ask * MAX_SPREAD:
        sale = None  # nobody pays that while another one is for sale at this price
    value = sale if sale and sale > 0 else ((bid + ask) / 2).quantize(Decimal("0.01"))
    low, high = min(bid, value), max(ask, value)
    if high > low * MAX_SPREAD and sale and sale > 0:
        low, high = sale, max(ask, sale)  # people place joke bids; the last real sale says more
    if high > low * MAX_SPREAD:
        return Found(hint="StockX buyers and sellers are too far apart to say what this is worth.")
    fetched = data.get("fetched_at")
    date = fetched.date().isoformat() if fetched else None
    sources = [Source("StockX " + name, amount, _url(row), date)
               for name, amount in (("highest bid", bid), ("lowest ask", ask), ("last sale", sale))
               if amount and amount > 0]
    return Found("ok", "market", low, value, high, len(sources), row.get("title"),
                 row.get("imageUrl"), f"stockx:{product}:{variant}", tuple(sources))


def _retail(row):
    value = money((row.get("productAttributes") or {}).get("retailPrice"))
    return value if value and 0 < value < MAX_RETAIL else None


async def _clothes(db, user_id, row):
    """Clothes cost about the same in every size, and one size alone often has no offers."""
    product = row["productId"]
    sizes = await stockx_service.product_market(db, user_id, product)
    bids = sorted(s["highest_bid"] for s in sizes if s["highest_bid"] and s["highest_bid"] > 0)
    asks = [s["lowest_ask"] for s in sizes if s["lowest_ask"] and s["lowest_ask"] > 0]
    # A real offer three quarters up: above the lowball ones, below the one odd high one.
    bid = bids[3 * (len(bids) - 1) // 4] if bids else None
    ask, retail = min(asks, default=None), _retail(row)
    seen = [("buyers offer", bid), ("lowest ask", ask)]
    meet = bid and ask and max(bid, ask) <= min(bid, ask) * CLOTHES_SPREAD
    if meet:
        kind, value = "market", (bid + ask) / 2
    elif retail and not (len(bids) == 1 and not ask and bid > retail * MAX_SPREAD):
        # Buyers and sellers don't meet: the price it came out at, unless buyers already
        # offer more or someone sells it for less.
        value = retail
        if not (bid and ask and bid > ask):  # when they contradict each other, neither counts
            value = max(retail, bid or retail)
            value = min(value, ask or value)
        kind = "retail" if value == retail else "market"
        seen.append(("retail price", retail))
    else:  # one side alone is a lowball offer or a hopeful price
        why = "has too few offers to say what it's worth" if bid or ask else "has no price for it right now"
        return Found(hint=f"This is {row['title'][:120]}, but StockX {why}.")
    cent = Decimal("0.01")
    amounts = [bid, ask, value] if meet else [value]
    today = datetime.now(timezone.utc).date().isoformat()
    sources = tuple(Source("StockX " + name, amount.quantize(cent), _url(row), today) for name, amount in seen if amount)
    return Found("ok", kind, min(amounts).quantize(cent), value.quantize(cent), max(amounts).quantize(cent), len(sources),
                 row["title"], row.get("imageUrl"), f"stockx:{product}:{ALL_SIZES}", sources)


async def _clothes_again(db, user_id, product, title):
    row = await stockx_service.get_product(db, user_id, product)
    return await _clothes(db, user_id, {**row, "productId": product, "title": row.get("title") or title or product})


async def price(db, user_id, ref, title=None):
    parts = str(ref).split(":")
    if len(parts) != 3 or parts[0] != "stockx" or not all(ID.fullmatch(p) for p in parts[1:]):
        return None
    lost = Found(hint=CONNECT_HINT)
    if not stockx_service.is_connected(db, user_id):
        return lost
    _, product, variant = parts
    if variant == ALL_SIZES:
        return await _call(lost, _clothes_again, db, user_id, product, title)
    return await _call(lost, _market, db, user_id, product, variant, {"title": title or product})


def _code(text):
    return re.sub(r"[-\s]", "", str(text or "")).upper()


def _style_code(text):
    """The text as a style code, or None: "2024", "BLACK" and "100" say nothing about the product."""
    code = _code(text)
    return code if 5 <= len(code) <= 64 and re.search(r"\d", code) else None


def _proves(item, wanted, row):
    """The seller typed this product's own style code."""
    code = _style_code(row.get("styleId"))
    if not code:
        return False
    if code == _code(item.sku):  # a plain number may be the seller's own count, so a word must agree too
        return not code.isdigit() or not wanted.words or bool(wanted.words & understand(row["title"]).words)
    return bool(re.search(r"(?<![a-zA-Z0-9])" + r"[-\s]*".join(map(re.escape, code)) + r"(?![a-zA-Z0-9])", str(item.name), re.I))


async def look_up(db, user_id, item: ItemFacts):
    wanted = understand(item.name, brand=item.brand, color=item.color, condition=item.condition)
    if wanted.condition == "used" or understand(item.name).condition == "used":
        return None
    if not (wanted.query or item.sku) or not stockx_service.is_configured() or not stockx_service.is_connected(db, user_id):
        return None
    return await _call(None, _lookup, db, user_id, item, wanted)


def _agrees(colors, row):
    attrs = row.get("productAttributes") or {}
    listed = understand(row["title"], condition=row.get("condition") or attrs.get("condition"))
    if listed.condition == "used":
        return False
    if colors:
        for source in (listed, understand(attrs.get("colorway")), understand(attrs.get("color"))):
            other = source.traits.get("color")
            if other and not colors & other:
                return False
    return True


def _checked(result, item, product):
    if result.value and item.cost and not item.cost / 4 <= result.value <= item.cost * 8:
        return Found("ask", options=(Option(result.ref, product.title, result.value, product.image),))
    return result


async def _lookup(db, user_id, item, wanted):
    said = search_text(item.name, item.brand) or wanted.query
    rows = []
    if _style_code(item.sku):  # StockX answers something for any text, so only the exact code counts
        rows = [row for row in await stockx_service.search(db, user_id, item.sku) if _proves(item, wanted, row)]
    if not rows and said:
        rows = await stockx_service.search(db, user_id, said)
    colors = understand(item.color).traits.get("color") if item.color else wanted.traits.get("color")
    rows = [row for row in rows if _agrees(colors, row)]
    products = {}
    exact = []
    for row in rows:
        product = _Listing(row["title"], brand=row.get("brand"), image=row.get("imageUrl"), product_id=row["productId"])
        products[product] = row
        if _proves(item, wanted, row):
            exact.append(product)
    kind, choices = "sure", exact
    if not exact:
        # Clothes go by StockX's own words and colors; shoes and the rest by model.
        clothes = [row for row in rows if row.get("productType") == "streetwear"]
        kind, picked = pick(item.name, clothes, brand=item.brand, color=item.color)
        choices = [p for row in picked for p, r in products.items() if r is row]
        if not choices and not wanted.words & KINDS:
            verdict = judge(wanted, [p for p, row in products.items() if row.get("productType") != "streetwear"])
            kind, choices = verdict.kind, verdict.products
    if not choices:
        return None
    options = []
    for product in choices[:4]:
        row = products[product]
        pid = row["productId"]
        if not ID.fullmatch(pid):
            raise LookupFailed(502, "StockX")
        if row.get("productType") == "streetwear":
            if len(choices) == 1 and kind == "sure":
                return _checked(await _clothes(db, user_id, row), item, product)
            options.append(Option(f"stockx:{pid}:{ALL_SIZES}", product.title, image=product.image))
            continue
        variants = await stockx_service.get_variants(db, user_id, pid)
        variant = _variant(variants, item.size, product.title)
        if not variant:
            continue
        vid = variant["variantId"]
        if not ID.fullmatch(vid):
            raise LookupFailed(502, "StockX")
        if len(choices) == 1 and kind == "sure":
            return _checked(await _market(db, user_id, pid, vid, row), item, product)
        options.append(Option(f"stockx:{pid}:{vid}", product.title, image=product.image))
    if options:
        return Found("ask", options=tuple(options))
    if not item.size:
        return Found(hint=SIZE_HINT)
    return Found(hint=SIZES_HINT if " / " in item.size else
                 f"StockX doesn't list size {item.size[:20]} for this. Write it like 10, 8W or 5Y.")
