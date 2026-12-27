"""Exact apparel matches against the brands' public Shopify catalogs."""
import asyncio
import gzip
import json
import zlib
from email.utils import parsedate_to_datetime
import re
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher, get_close_matches
from statistics import median
from urllib.parse import quote

import httpx

from app.models.estimate import BrandCatalog

from .price_types import Found, ItemFacts, LookupFailed, Option, Source

# Canonical hosts after storefront redirects. Short tab names only count in brand.
STORES = {
    "alo": ("Alo", "www.aloyoga.com", r"alo(?: yoga)?"),
    "denim": ("Denim Tears", "denimtears.com", r"denim tears?|cotton wreath"),
    "hellstar": ("Hellstar", "hellstar.com", r"hell ?star"),
    "sp5der": ("Sp5der", "kingspider.co", r"sp5der"),
    "gallery": ("Gallery Dept", "gallerydept.com", r"gallery dep(?:t|artment)"),
    "vale": ("Vale Forever", "www.valeforever.com", r"vale forever"),
    "purple": ("Purple Brand", "purple-brand.com", r"purple brand"),
    "bape": ("BAPE", "us.bape.com", r"bape|a bathing ape"),
    "essentials": ("Fear of God Essentials", "fearofgod.com", r"(?:fear of god |fog )?essentials"),
    "amiri": ("Amiri", "amiri.com", r"amiri"),
    "kith": ("Kith", "kith.com", r"kith"),
}
client = httpx.AsyncClient
INTERVAL = 25.0  # seconds between pages of one store; at this pace none of them turned us away
PAGES_AT_ONCE = 1  # the rest of a big catalog loads on later sweeps
REPLICA = re.compile(r"\b(?:1\s*:\s*1|reps?|replicas?|ua|aaa|(?:old|new) batch|(?:mirror|aaa) quality)\b", re.I)
SEASON = re.compile(r"\b(fw|ss|aw|fall winter|spring summer)[ -]?(?:20)?(\d\d)\b")
COLORS = set("""black white brown tan beige navy blue red green pink yellow orange purple grey
olive cream ivory grey silver gold burgundy khaki sage maroon charcoal indigo teal multi camo
lavender sand mint chocolate coral lilac mocha taupe""".split())
TYPES = set("""hoodie sweatpants shorts tee shirt jacket jeans pants crewneck parka puffer
coat sweater cardigan legging tank vest jersey joggers dress skirt polo pullover bra
bralette sock cap hat beanie visor bucket sneaker shoe slide slipper boot sandal runner bag tote backpack duffle wallet
belt scarf glove headband scrunchie onesie bodysuit romper jumpsuit top thong brief boxer underwear trouser capri
turtleneck longsleeve sweatshort sweatsuit tracksuit coverup towel mat blanket keychain sunglasses bandana balaclava
windbreaker bomber blazer overshirt henley flannel robe bikini swimsuit trunk""".split())
ALIASES = {
    "hoodies": "hoodie", "hoody": "hoodie", "tees": "tee", "tshirt": "tee",
    "sweatpant": "sweatpants", "sweats": "sweatpants", "pant": "pants", "jean": "jeans",
    "sweatshirt": "crewneck", "gray": "grey", "relax": "relaxed", "flared": "flare",
    "mens": "men", "womens": "women", "ladies": "women", "kid": "kids", "youth": "kids",
    "boys": "kids", "girls": "kids", "children": "kids", "levis": "levi",
}
# What the seller sees on the product, checked against the store's own description.
FEATURES = {"cuffed": "cuff", "relaxed": "relax", "oversized": "oversize", "fleece": "fleece", "cropped": "crop",
            "slim": "slim", "heavyweight": "heavyweight", "lightweight": "lightweight", "ribbed": "rib",
            "unisex": "unisex", "embroidered": "embroider", "baggy": "relax", "loose": "relax", "drawstring": "drawstring"}
# Plain color words for the names brands make up. The brand's own color tag comes first.
FAMILIES = {"espresso": "brown", "java": "brown", "mocha": "brown", "chocolate": "brown", "taupe": "brown", "tan": "brown",
            "heather": "grey", "charcoal": "grey", "gravel": "grey", "anthracite": "grey", "silver": "grey",
            "navy": "blue", "midnight": "blue", "indigo": "blue", "teal": "blue", "ivory": "white", "cream": "white",
            "bone": "white", "burgundy": "red", "maroon": "red", "ruby": "red", "bordeaux": "red", "coral": "pink",
            "olive": "green", "sage": "green", "khaki": "green", "mint": "green", "lilac": "purple", "lavender": "purple"}
GROUPS = {"men", "women", "kids", "baby", "toddler"}
PARTNERS = {"cpfm", "offset", "levi", "marvel", "evisu", "timberland", "nike", "adidas", "lisa"}
FINISHES = {"vintage", "washed", "heather", "light", "dark", "off", "deep", "bright", "faded"}
SHADES = {"heather", "athletic", "classic", "solid", "true"}  # don't change what color it is
USED = r"used|worn|pre[ -]?owned|second hand|like new|damaged|refurbished"
NOISE = set("the a new nwt authentic wholesale zips xs xxs s m l xl xxl 2xl 3xl 4xl size sizes sz qty and with in of".split())


def _plain(text):
    text = str(text or "")[:2000].lower().replace("'", "").replace("’", "")
    text = re.sub(r"\$\s*\d+(?:\.\d+)?", " ", text)
    text = re.sub(r"#\s*(\d+)", r" no\1 ", text)
    text = re.sub(r"\b(?:1/4|quarter)[ -]?zip\b", " quarterzip ", text)
    text = re.sub(r"\b(?:1/2|half)[ -]?zip\b", " halfzip ", text)
    text = SEASON.sub(lambda m: ("ss" if m[1].startswith("s") else "fw") + m[2], text)
    text = re.sub(r"\bt[ -]shirt\b", "tee", text)
    text = re.sub(r"\bbaby[ -](blue|pink)\b", r"baby\1 \1", text)
    text = re.sub(r"\blong[ -]sleeves?\b|\bl/s\b|\bls\b", "longsleeve", text)
    text = re.sub(r"\bcrew[ -]neck\b", "crewneck", text)
    text = re.sub(r"\boff[ -](black|white)\b", r"off\1", text)
    text = re.sub(r"\bcactus plant flea market\b", "cpfm", text)
    return " ".join(re.findall(r"[^\W_]+", text))


def _words(text):
    words = (ALIASES.get(w, w) for w in _plain(text).split())
    return frozenset(w[:-1] if w.endswith("s") and w[:-1] in TYPES else w for w in words) - NOISE


def _design(key, text):
    # Preserve the line name even when it supplied the brand signal.
    pattern = STORES[key][2].split("|cotton wreath")[0]
    words = _words(re.sub(rf"\b(?:{pattern})\b", " ", _plain(text)))
    if key == "denim" and "wreath" in words:
        words = words - {"cotton"}
    return words


@dataclass
class _Style:
    handle: str
    title: str
    words: frozenset
    color: frozenset
    group: frozenset
    image: str | None
    line: str = ""  # the title without its color
    family: frozenset = frozenset()  # plain color, from the brand when it says
    tagged: bool = False
    line_words: frozenset = frozenset()
    features: frozenset = frozenset()
    prices: dict = field(default_factory=dict)


@dataclass
class _Store:
    """One brand's catalog, and how to find things in it quickly."""
    lock: threading.Lock = field(default_factory=threading.Lock)
    loading: Future | None = None
    loaded: float = float("-inf")
    retry: float = 0
    next_request: float = 0
    styles: dict = field(default_factory=dict)
    day: str = ""  # when these prices were read
    page: int = 1  # next page to load, and what earlier pages held
    partial: list = field(default_factory=list)
    pending: BrandCatalog | None = None
    vocabulary: set = field(default_factory=set)
    spellings: list = field(default_factory=list)
    colors: set = field(default_factory=set)
    by_word: dict = field(default_factory=dict)

    def index(self, styles):
        self.styles, self.by_word = styles, {}
        for style in styles.values():
            for word in style.line_words:
                self.by_word.setdefault(word, []).append(style)
        self.vocabulary = set().union(*(s.words for s in styles.values()))
        self.colors = set().union(*(s.color for s in styles.values()))
        self.spellings = sorted(self.vocabulary | COLORS | GROUPS | TYPES | PARTNERS | set(FEATURES) | set(ALIASES))


_stores = {}


def _add(key, product, styles):
    title, handle = product["title"], product["handle"]
    vendor = _plain(product.get("vendor"))
    if key == "essentials" and "essentials" not in (vendor + " " + _plain(title)):
        return
    if key == "kith" and not re.search(r"\bkith\w*\b", vendor):
        return
    words = _design(key, title)
    if {"gift", "card"} <= words or "giftcard" in words or product.get("product_type") == "Internal":
        return
    metadata = _words(f"{handle} {product.get('product_type', '')} {vendor}")
    tags = product.get("tags") or []
    if isinstance(tags, list):
        tags = " ".join(tags)
    tag_words = _words(tags)
    metadata |= tag_words & PARTNERS
    metadata |= {w for w in tag_words if SEASON.fullmatch(w)}
    words |= metadata & PARTNERS
    words |= {w for w in metadata if SEASON.fullmatch(w)}
    group = (words | metadata) & GROUPS
    family = {m[1].lower().replace("gray", "grey") for t in (product.get("tags") or []) if isinstance(t, str)
              and (m := re.match(r"ColorGroup:\s*([A-Za-z]+)", t))}
    about = str(product.get("body_html") or "").lower()
    features = frozenset(f for f, stem in FEATURES.items() if stem in about)
    images = product.get("images") or []
    slots = {str(o["name"]).lower(): "option" + str(i)
             for i, o in enumerate(product.get("options") or [], 1)}
    for variant in product["variants"]:
        amount = Decimal(str(variant["price"]))
        if not amount.is_finite() or amount <= 0:
            continue
        color = variant.get(slots.get("color") or slots.get("colour")) or ""
        design = words | _words(color)
        identity = (handle, color)
        if identity not in styles:
            label = title
            if color and not _words(color) <= words:
                label += " - " + color
            image = variant.get("featured_image") or (images[0] if images else {})
            shade = _words(color) or design & COLORS
            line = title
            if not color:  # "ADG Hoodie White/Black": the color is the end of the title
                parts = title.split()
                cut = len(parts)
                while cut > 1 and _words(parts[cut - 1]) <= COLORS | FINISHES:
                    cut -= 1
                if _words(" ".join(parts[cut:])) & COLORS:
                    line, shade = " ".join(parts[:cut]).strip(" -"), _words(" ".join(parts[cut:]))
            elif title.lower().endswith(color.lower()) and len(color) < len(title):
                line = title[: -len(color)].strip(" -")
            styles[identity] = _Style(
                handle, label, design, shade, group, image.get("src"), line,
                frozenset(family) or frozenset(FAMILIES.get(w, w) for w in shade if w in FAMILIES or w in COLORS),
                bool(family), _design(key, line), features)
        styles[identity].prices[str(variant["id"])] = (variant.get(slots.get("size")), amount)


def _trim(product):
    row = {k: product[k] for k in ("title", "handle", "vendor", "product_type", "tags", "body_html") if k in product}
    row["options"] = [{"name": o["name"]} for o in product.get("options") or []]
    row["images"] = [{"src": i.get("src")} for i in (product.get("images") or [])[:1]]
    fields = ("id", "price", "option1", "option2", "option3")
    row["variants"] = []
    for variant in product["variants"]:
        kept = {k: variant[k] for k in fields if k in variant}
        if image := variant.get("featured_image"):
            kept["featured_image"] = {"src": image.get("src")}
        row["variants"].append(kept)
    return row


def _styles(key, rows):
    styles = {}
    for product in rows:
        _add(key, product, styles)
    return styles


def restore(db):
    missing = STORES.keys() - _stores.keys()
    if not missing:
        return
    rows = db.query(BrandCatalog).filter(BrandCatalog.key.in_(missing)).all()
    for row in rows:
        try:
            products = json.loads(gzip.decompress(row.data))
            styles = _styles(row.key, products)
            if styles:
                store = _Store()
                store.index(styles)
                age = datetime.now(timezone.utc) - row.loaded_at
                store.loaded = time.monotonic() - age.total_seconds()
                store.day = row.loaded_at.astimezone(timezone.utc).date().isoformat()
                _stores.setdefault(row.key, store)
        except (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError, AttributeError, InvalidOperation, RecursionError):
            continue
    db.rollback()
    for key in missing:
        _stores.setdefault(key, _Store())


def save(db):
    ready = [store for store in _stores.values() if store.pending is not None]
    if ready:
        for store in ready:
            db.merge(store.pending)
        db.commit()
        for store in ready:
            store.pending = None


def _delay(value):
    if not value:
        return 600
    try:
        seconds = int(value)
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return 600
    return max(60, min(seconds, 3600))


def _allowed(text, path):
    """Generic robots group, including Shopify wildcard and end-anchored rules."""
    generic = directives = False
    matches = [(0, True)]
    for line in text.splitlines():
        name, _, value = line.partition("#")[0].partition(":")
        name, value = name.strip().lower(), value.strip()
        if name == "user-agent":
            generic = value == "*" or (generic and not directives)
            directives = False
        elif generic and name in ("allow", "disallow") and value:
            directives = True
            pattern = re.escape(value.rstrip("$")).replace(r"\*", ".*")
            if re.match(pattern + ("$" if value.endswith("$") else ""), path):
                matches.append((len(value), name == "allow"))
    return max(matches)[1]


class StillLoading(LookupFailed):
    """Not a failure: the rest of the catalog comes on the next try."""


async def _load(key, store):
    domain = STORES[key][1]
    if store.next_request - time.monotonic() > INTERVAL:  # it turned us away: others may know the item
        raise LookupFailed(429, domain)
    if time.monotonic() < store.next_request:
        raise StillLoading(503, domain)  # other items need not wait for this store
    async with client(timeout=30, headers={"User-Agent": "Resqlo/1.0"}) as session:
        async def get(path):
            store.next_request = time.monotonic() + INTERVAL
            reply = await session.get("https://" + domain + path)
            reply.raise_for_status()
            return reply

        rules = (await get("/robots.txt")).text
        if "<html" in rules.lower():
            raise LookupFailed(502, domain)
        stop = store.page + PAGES_AT_ONCE
        for page in range(store.page, 21):
            if page >= stop:
                store.page = page
                raise StillLoading(503, domain)
            path = f"/products.json?limit=250&page={page}"
            if not _allowed(rules, path):
                store.page, store.partial = 1, []
                return {}
            rows = (await get(path)).json()["products"]
            if not isinstance(rows, list):
                raise LookupFailed(502, domain)
            if not rows:
                break
            store.partial.extend(_trim(product) for product in rows)
            store.page = page + 1
    return _styles(key, store.partial)


async def _catalog(key):
    store = _stores.setdefault(key, _Store())
    # The sweep and requests run on different loops. Only claiming a refresh needs the thread lock.
    while True:
        with store.lock:
            loading = store.loading
            if loading is None:
                if time.monotonic() - store.loaded < 86400:
                    return store
                store.loading = Future()
                break
        await asyncio.shield(asyncio.wrap_future(loading))
    try:
        old = store.styles or None  # an old list is better than none
        if time.monotonic() < store.retry:
            if old:
                return store
            raise LookupFailed(503, key)
        try:
            styles = await _load(key, store)
        except StillLoading:
            if old:
                return store
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, InvalidOperation, LookupFailed) as exc:
            reply = exc.response if isinstance(exc, httpx.HTTPStatusError) else None
            if isinstance(exc, httpx.TimeoutException) or (reply is not None and (
                reply.status_code == 429 or reply.status_code >= 500
            )):
                store.next_request = time.monotonic() + _delay(reply.headers.get("Retry-After") if reply else None)
                if old:
                    return store
                raise LookupFailed(reply.status_code if reply else 503, key) from exc
            if store.next_request - time.monotonic() > INTERVAL:  # still paused, nothing was asked
                if old:
                    return store
                raise
            store.retry = time.monotonic() + 3600
            store.page, store.partial = 1, []
            if old:
                return store
            if isinstance(exc, LookupFailed):
                raise
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else 502
            raise LookupFailed(status, key) from exc
        rows = store.partial
        store.page, store.partial = 1, []
        if not styles and old:
            return store
        store.index(styles)
        store.loaded = time.monotonic()
        now = datetime.now(timezone.utc)
        store.day = now.date().isoformat()
        if styles:
            store.pending = BrandCatalog(key=key, loaded_at=now, data=gzip.compress(json.dumps(rows).encode()))
        return store
    finally:
        with store.lock:
            store.loading.set_result(None)
            store.loading = None


def _answer(key, style, variant="", size=None):
    prices = style.prices
    if size and any(s for s, _ in prices.values()):
        selected = {i: p for i, p in prices.items() if _plain(p[0]) == _plain(size)}
        if not selected and len({p for _, p in prices.values()}) > 1:
            return None  # sizes cost different amounts, and this one isn't sold
        prices = selected or prices
    if variant:
        if variant not in prices:
            return None
        prices = {variant: prices[variant]}
    amounts = [p for _, p in prices.values()]
    if len(prices) == 1:
        variant = next(iter(prices))
    name, domain, _ = STORES[key]
    url = f"https://{domain}/products/{quote(style.handle)}"
    value = median(amounts)
    return Found(status="ok", kind="retail", low=min(amounts), high=max(amounts), value=value,
                 matched_title=style.title, matched_image=style.image, listing_count=1,
                 ref=f"brand:{key}:{style.handle}:{variant}",
                 sources=(Source(name + " official store", value, url, _stores[key].day),))


async def price(ref, size=None):
    """The price of a product the seller chose. size only matters where the choice didn't include one."""
    parts = str(ref).split(":")
    if len(parts) != 4 or parts[0] != "brand" or parts[1] not in STORES or not parts[2]:
        return None
    _, key, handle, variant = parts
    line = variant == "line" or variant.startswith("line-")
    if line:
        variant = variant.partition("-")[2]
    styles = [s for s in (await _catalog(key)).styles.values()
              if s.handle == handle and (not variant or variant in s.prices)]
    if line:
        answers = ((s, _answer(key, s, variant, size)) for s in styles)
        return next((_any_color(answer, s.line) for s, answer in answers if answer), None)
    if len(styles) == 1:
        return _answer(key, styles[0], variant)
    return None


def _alike(a, b):
    return SequenceMatcher(None, a, b).ratio()


def _any_color(found, line):
    base, variant = found.ref.rsplit(":", 1)
    return replace(found, matched_title=line, ref=base + (":line-" + variant if variant else ":line"))


def _well_known(store, wanted, size, key):
    """Only the brand and "sweatpants": offer the lines the brand makes most of, never pick one."""
    kind = wanted & TYPES
    made_up = store.colors | COLORS | set(FEATURES)
    if len(kind) != 1 or wanted - kind - GROUPS - made_up:
        return None
    lines = {}
    for style in sorted(store.styles.values(), key=lambda s: (s.title, s.handle)):
        if kind <= style.line_words and (not wanted & GROUPS and not style.group & {"kids", "baby", "toddler"} or wanted & GROUPS == style.group):
            lines.setdefault(style.line, []).append(style)
    top = sorted(lines, key=lambda t: (-len({s.color for s in lines[t]}), t))[:4]
    if not top or len({s.color for s in lines[top[0]]}) < 5:
        return None
    found = []
    for title in top:
        for style in lines[title]:
            if answer := _answer(key, style, size=size):
                found.append(_any_color(answer, title))
                break
    if not found:
        return None
    return Found(status="ask", kind="retail", options=tuple(
        Option(f.ref, f.matched_title, f.value, f.matched_image) for f in found))


def _left_out_a_word(store, wanted, size, key):
    """"Gold Venice Shorts" for "Venice Court Shorts - Gold": every typed word fits, so ask."""
    typed = wanted - GROUPS
    if len(typed - COLORS) < 2:
        return None  # fits half the catalog
    found = {}
    for style in {id(s): s for w in typed - COLORS for s in store.by_word.get(w, ())}.values():
        has = style.words | style.color | style.family | style.features
        if typed <= has and not (wanted & GROUPS and wanted & GROUPS != style.group) and not (
            style.group & {"kids", "baby", "toddler"} - wanted
        ):
            answer = _answer(key, style, size=size)
            if not answer:
                continue
            order = (len(style.line_words - typed), len(style.color - typed), style.title, style.handle)
            if order[0] <= 4 and (style.title not in found or order < found[style.title][0]):
                found[style.title] = (order, answer)
    best = sorted(found.values(), key=lambda f: f[0])[:4]
    return Found(status="ask", kind="retail", options=tuple(
        Option(a.ref, a.matched_title, a.value, a.matched_image) for _, a in best)) if best else None


def _same_line(wanted, style):
    """Same product, leaving color aside. Every word must be accounted for, on both sides."""
    if wanted & GROUPS and wanted & GROUPS != style.group:
        return False
    if not wanted & GROUPS and style.group & {"kids", "baby", "toddler"}:
        return False
    design = style.line_words - GROUPS
    # A season or collab the store knows about: must agree when typed, never has to be typed.
    known = {w for w in style.words if w in PARTNERS or SEASON.fullmatch(w)}
    asked = wanted - GROUPS - (COLORS | style.color) | wanted & design
    if not asked & design - TYPES and asked != design:
        return False  # "sweatpants black" alone names nothing
    missing = asked - design - known
    if any(word not in style.features for word in missing):
        return False
    extra = design - wanted - COLORS
    if not wanted & TYPES:
        extra -= TYPES  # "Accolade 1/4 Zip" is still the pullover
    return not extra and not (wanted & COLORS and (design & COLORS) - wanted)


def _find_line(store, wanted):
    plain = TYPES | COLORS | FINISHES | store.colors
    nearby = {id(s): s for word in (wanted - TYPES if wanted - plain else wanted) for s in store.by_word.get(word, ())}
    return sorted((s for s in nearby.values() if _same_line(wanted, s)), key=lambda s: (s.title, s.handle))


def _color_rank(wanted, style):
    """0 the exact color, 1 the brand's name for it, 2 a likely one, 3 another color."""
    colors = (wanted & (COLORS | style.color)) - style.line_words
    if not colors or colors == style.color - style.line_words:
        return 0
    if colors <= COLORS and style.family and colors <= style.family | style.color and not style.color - colors - SHADES:
        return 1
    if colors & style.family or (colors <= style.color):
        return 1 if style.tagged else 2
    return 3


async def look_up(item: ItemFacts) -> Found | None:
    raw = f"{item.brand or ''} {item.name or ''}"
    condition = (item.condition or "").lower().replace("_", " ")
    if re.search(rf"\b(fair|poor|good|like new|{USED})\b", condition):  # in the name, "Fair Isle" is a knit
        return None
    brand, name = _plain(item.brand), _plain(item.name)
    keys = [k for k, (_, _, pattern) in STORES.items()
            if re.search(rf"\b(?:{pattern})\b", brand + " " + name)]
    tab = re.sub(r"\b(?:wholesale|cheap|zips|shorts|ts)\b", "", brand).strip()
    if tab in STORES:
        keys.append(tab)
    if len(set(keys)) != 1:
        return None
    if REPLICA.search(raw):  # only now: UA is also Under Armour
        return Found(hint="We can only estimate authentic items.")
    key = keys[0]
    if tab and tab != key and not re.search(rf"\b(?:{STORES[key][2]})\b", tab):
        return None
    wanted = _design(key, name) | _words(item.color)
    store = await _catalog(key)
    known = set(store.spellings)
    used = re.search(rf"\b({USED})\b", raw.lower())
    if used and used[1] not in known:  # Purple sells "Worn Crystals" new
        return None
    fixed = set()
    for word in wanted:
        if re.fullmatch(r"no\d+", word) and word not in known:
            continue  # "#2" is the seller's own count, unless the store numbers its styles
        if word.isalpha() and len(word) >= 5 and word not in known:
            close = get_close_matches(word, store.spellings, 2, .82) or get_close_matches(word.rstrip("s"), store.spellings, 2, .82)
            # Two equally good readings is a coin toss: leave it.
            if close and close[0][0] == word[0] and (len(close) == 1 or _alike(word, close[0]) > _alike(word, close[1])):
                word = close[0]
        fixed.add(ALIASES.get(word, word))
    if key == "denim" and "wreath" in fixed:
        fixed.discard("cotton")
    line = _find_line(store, fixed)
    if not line:  # maybe "#2" was the seller's own count after all
        line = _find_line(store, {w for w in fixed if not re.fullmatch(r"no\d+", w)})
    # Words that are neither a known color nor part of any product: a color this brand made up and no longer sells.
    ranks = {id(s): _color_rank(fixed, s) for s in line}
    best = min(ranks.values(), default=3)
    if not line:
        return _well_known(store, fixed, item.size, key) or _left_out_a_word(store, fixed, item.size, key)
    if best == 3 and (len({s.color for s in line}) < 3 or len(fixed & COLORS) > 1):
        return None  # too little to say the color doesn't change the price
    chosen = [s for s in line if ranks[id(s)] == best]
    answers = {}
    for style in chosen:
        result = _answer(key, style, size=item.size)
        if result:
            answers.setdefault((style.title, style.group, result.value), result)
    if not answers:
        return None
    results = list(answers.values())
    first = results[0]
    sensible = not (item.cost and not item.cost / 4 <= first.value <= item.cost * 8)
    low, high = min(r.low for r in results), max(r.high for r in results)
    one_price = high <= low * Decimal("1.25")  # not worth a question
    # A collab the seller never mentioned could be the wrong product: check with them.
    unsaid = any((s.words & PARTNERS) - fixed - s.line_words for s in chosen)
    # "Black OG Logo": the hoodie or the shorts?
    unsaid = unsaid or (not fixed & TYPES and len({s.line_words & TYPES for s in line}) > 1)
    if one_price and sensible and best != 2 and not unsaid and len({s.line for s in chosen}) == 1:
        if len({s.color for s in chosen}) > 1:  # don't claim a color nobody mentioned
            first = _any_color(first, chosen[0].line)
        return replace(first, low=low, high=high, value=median(r.value for r in results))
    options, titles = [], [title for title, _, _ in answers]
    seen, distinct = set(), []
    for answer in answers.items():  # four choices: make them different prices first
        distinct.append((answer[1].value in seen, len(distinct), answer))
        seen.add(answer[1].value)
    for _, _, ((title, group, _), r) in sorted(distinct, key=lambda d: d[:2])[:4]:
        label = f"{title} ({', '.join(sorted(group))})" if group and titles.count(title) > 1 else title
        options.append(Option(r.ref, label, r.value, r.matched_image))
    return Found(status="ask", kind="retail", options=tuple(options))
