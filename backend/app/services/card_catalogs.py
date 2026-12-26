"""Pokémon, Magic and Yu-Gi-Oh! singles: which exact card is it, and what is it worth?

Names are matched against the complete public card lists, so any card works and
typos are forgiven. The printing decides the price, so when several fit we ask.
See docs/features/ESTIMATED_VALUE.md.
"""
import asyncio
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from difflib import get_close_matches
from typing import Optional
from urllib.parse import quote_plus

import httpx

from .price_types import Found, ItemFacts, LookupFailed, Option, Source

POKE = "https://api.tcgdex.net/v2/en"
MTG = "https://api.scryfall.com"
YGO = "https://db.ygoprodeck.com/api/v7"
CATALOG_MAX_AGE = 24 * 3600
MARKET = "TCGplayer market price"

NUMBER = "Add the number printed at the bottom of the card, like 199/165."
MAGIC_SET = "Add the set and the number at the bottom of the card, like Modern Horizons 2 138."
YGO_CODE = "Add the code printed under the picture, like LOB-001."
RAW = "We can only estimate ungraded English cards in near mint condition. Add your own price for this one."
OTHER_GAMES = "We can only estimate Pokémon, Magic and Yu-Gi-Oh! cards so far. Add your own price for this one."
UNKNOWN = "We couldn't find this card. Check the name and add the number printed at the bottom."

client = httpx.AsyncClient
_next_search = 0.0

# ─── What sellers write ──────────────────────────────────────────────────────

SEALED = re.compile(
    r"\b(box(?:es)?|etb|elite trainer|tins?|booster|blister|packs?|bundle|decks?|case|sleeves?|binder|album|playmat|coin|"
    r"collection box|display|dice|plush\w*|toys?|figures?|figurine|funko|shirts?|tee|hoodie|jacket|hat|cap|socks|poster|sticker|"
    r"video ?games?|nintendo|switch|gameboy|ds|3ds|console|controller|dvd|book|comic|manga|keychain|pin|mug|costume|backpack|"
    r"shoes?|sneakers?|lego|puzzle|blanket|lamp|candle|perfume|energy drink|gift card|sim card|sd card|memory card|graphics card|"
    r"business cards?|greeting cards?|birthday card|playing cards)\b")
SPECIAL = re.compile(
    r"\b(psa|bgs|cgc|sgc|graded|slab(?:bed)?|signed|autograph\w*|auto|damaged|heavily played|moderately played|lightly played|"
    r"mp|hp|dmg|creased|poor|proxy|custom|replica|fake|misprint|error|shadowless|"
    r"japanese|jpn?|korean|chinese|german|french|spanish|italian|portuguese|foreign|code card|online code|lots?|bulk|playset)\b")
OTHERS = re.compile(
    r"\b(one piece|lorcana|digimon|dragon ball|weiss|flesh and blood|star wars unlimited|union arena|gundam|"
    r"topps|panini|prizm|bowman|fleer|donruss|upper deck|skybox|hoops|score|leaf|rookie|rc|nba|nfl|mlb|nhl)\b"
    r"|\b(?:op|st|eb|prb)\d\d-\d{3}\b")
GAMES = {
    "pokemon": re.compile(r"\b(pokemon|pkmn|poke|ptcg)\b"),
    "mtg": re.compile(r"\b(mtg|magic the gathering|magic cards?)\b"),
    "ygo": re.compile(r"\b(yu ?gi ?oh|ygo|yugi)\b"),
}
CARD = re.compile(r"\b(cards?|tcg|ccg|singles?|holo\w*|foil|reverse|vmax|vstar|gx|ex|v|1st edition|first edition|full art|alt art|"
                  r"secret rare|ultra rare|illustration rare|sir|psa|bgs|cgc|sgc|near mint|nm)\b")
FILLER = set("""
pokemon pkmn poke ptcg mtg magic the gathering yu gi oh yugioh ygo yugi trading cards card tcg ccg single singles game
near mint nm m condition new fresh pack english en eng holo holofoil holographic foil foils nonfoil normal reverse rev etched regular
edition ed 1st first unlimited rare rares common uncommon super ultra secret hyper rainbow gold illustration special full alternate alt art fa sir ir ur sr
from of and a in with number no num set series great nice good beautiful original authentic real vintage old og promo i my very excellent
""".split())
NO_PRICE = "We know this card but there is no current price for it. Add your own price."
NICKNAMES = {"moonbreon": "umbreon vmax 215/203", "zard": "charizard"}
# Said about the rare versions of a card. If the number is of a normal one, something is off.
FANCY = re.compile(r"\b(rainbow|gold|secret|alt(?:ernate)? art|full art|fa|sir|special illustration|hyper)\b")
EDITION_WORDS = {"alpha": "lea", "beta": "leb", "unlimited": "2ed", "revised": "3ed"}


def _plain(text) -> str:
    """Lowercase letters and digits with single spaces."""
    text = unicodedata.normalize("NFKD", str(text or "")[:2000].lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("'", "").replace("’", "").replace("&", " and ")
    return " ".join(re.findall(r"[^\W_]+", text))


# ─── Sites ───────────────────────────────────────────────────────────────────

async def _get(url: str, timeout: float = 15, **params):
    """Reply as JSON, None when there is no such thing, LookupFailed for anything unexpected."""
    global _next_search
    site = url.split("/")[2]
    headers = {"User-Agent": "Resqlo/1.0", "Accept": "application/json"}
    if site == "api.scryfall.com":  # they allow two searches a second
        wait, _next_search = _next_search - time.monotonic(), max(_next_search, time.monotonic()) + 0.55
        if wait > 0:
            await asyncio.sleep(wait)
    try:
        async with client(timeout=timeout) as session:
            reply = await session.get(url, params=params, headers=headers)
        if reply.status_code in (400, 404):
            return None
        reply.raise_for_status()
        return reply.json()
    except httpx.HTTPStatusError as exc:
        raise LookupFailed(exc.response.status_code, site) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise LookupFailed(502, site) from exc


@dataclass
class _Names:
    """Every name in one catalog, findable inside messy text."""
    entries: dict = field(default_factory=dict)  # plain name -> whatever belongs to it
    first: dict = field(default_factory=dict)  # first word -> longest name in words
    words: dict = field(default_factory=dict)  # first letter -> words, for typos

    def add(self, name: str, entry) -> None:
        plain = _plain(name)
        if not plain:
            return
        self.entries.setdefault(plain, []).append(entry)
        words = plain.split()
        self.first[words[0]] = max(self.first.get(words[0], 0), len(words))
        for word in words:
            if len(word) >= 5:
                self.words.setdefault(word[0], set()).add(word)

    def find(self, words: list) -> Optional[tuple]:
        """(start, end) of the longest name in *words*."""
        best = None
        for start, word in enumerate(words):
            for size in range(min(self.first.get(word, 0), len(words) - start), 0, -1):
                if best and size <= best[1] - best[0]:
                    break
                if " ".join(words[start:start + size]) in self.entries:
                    best = (start, start + size)
                    break
        return best

    def containing(self, words: list) -> list:
        """Full names that contain these words side by side: "ash blossom" -> "ash blossom and joyous spring"."""
        phrase = " ".join(words)
        return [name for name in self.entries if f" {phrase} " in f" {name} "] if len(phrase) >= 5 else []

    def corrected(self, words: list) -> list:
        """Fix typos in words this catalog doesn't know: charzard -> charizard."""
        fixed = []
        for word in words:
            known = self.words.get(word[0], ())
            if len(word) >= 5 and word.isalpha() and word not in known and word not in FILLER:
                word = next(iter(get_close_matches(word, sorted(known), 1, 0.82)), word)
            fixed.append(word)
        return fixed


@dataclass
class _Catalog:
    loaded: float
    names: _Names
    sets: _Names = field(default_factory=_Names)
    codes: dict = field(default_factory=dict)


_catalogs: dict = {}
_broken_until: dict = {}  # game -> when to try loading its list again


async def _catalog(game: str) -> _Catalog:
    """The whole card list, kept in memory for a day. An old list is better than none."""
    have = _catalogs.get(game)
    if have and time.monotonic() - have.loaded < CATALOG_MAX_AGE:
        return have
    if time.monotonic() < _broken_until.get(game, 0):
        if have:
            return have
        raise LookupFailed(503, game)
    try:
        _catalogs[game] = await {"pokemon": _load_pokemon, "mtg": _load_magic, "ygo": _load_ygo}[game]()
    except (LookupFailed, KeyError, TypeError, AttributeError) as exc:
        _broken_until[game] = time.monotonic() + 600
        if not have:
            raise exc if isinstance(exc, LookupFailed) else LookupFailed(502, game) from exc
    return _catalogs[game]


async def _load_pokemon() -> _Catalog:
    cards, sets = await _get(POKE + "/cards", 60), await _get(POKE + "/sets", 60)
    if not cards or not sets:
        raise LookupFailed(502, "tcgdex")
    catalog = _Catalog(time.monotonic(), _Names())
    physical = {s["id"]: s for s in sets if not s["id"][0].isupper()}  # A1, B1, P-A: the phone game
    for each in physical.values():
        catalog.sets.add(each["name"], each["id"])
        catalog.codes[each["id"]] = each
    for card in cards:
        set_id = card["id"].rsplit("-", 1)[0]
        if set_id in physical:
            catalog.names.add(card["name"], {"id": card["id"], "number": str(card["localId"]).lower(), "set": set_id})
    return catalog


async def _load_magic() -> _Catalog:
    names, sets = await _get(MTG + "/catalog/card-names", 60), await _get(MTG + "/sets", 60)
    if not names or not sets:
        raise LookupFailed(502, "scryfall")
    catalog = _Catalog(time.monotonic(), _Names())
    for name in names["data"]:
        catalog.names.add(name, name)
        if " // " in name:
            catalog.names.add(name.split(" // ")[0], name)
    for each in sets["data"]:
        if not each.get("digital") and each.get("set_type") not in ("token", "memorabilia", "minigame"):
            catalog.sets.add(each["name"], each["code"])
            catalog.codes[each["code"]] = each["name"]
    return catalog


async def _load_ygo() -> _Catalog:
    reply = await _get(YGO + "/cardinfo.php", 90)
    if not reply:
        raise LookupFailed(502, "ygoprodeck")
    catalog = _Catalog(time.monotonic(), _Names())
    for card in reply["data"]:
        for printing in card.get("card_sets") or []:
            row = {
                "name": card["name"], "code": printing["set_code"], "set": printing["set_name"],
                "rarity": printing["set_rarity"], "price": printing["set_price"],
                "image": next((i.get("image_url_small") for i in card.get("card_images") or []), None),
            }
            catalog.names.add(card["name"], row)
            catalog.codes.setdefault(row["code"].upper(), []).append(row)
        if not card.get("card_sets"):
            catalog.names.add(card["name"], None)
    return catalog


# ─── One card, one finish, one price ─────────────────────────────────────────

def _priced(ref, title, image, amount, url, date=None) -> Optional[Found]:
    try:
        value = Decimal(str(amount)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    if not 0 < value < 100000000:  # "0.00" means unknown
        return None
    return Found("ok", "market", value, value, value, 1, title, image, ref,
                 (Source(MARKET, value, url, str(date)[:10] if date else None),))


FINISHES = {"holofoil": "holo", "normal": "", "reverse-holofoil": "reverse holo", "1st-edition-holofoil": "1st edition holo",
            "1st-edition-normal": "1st edition", "1st-edition": "1st edition", "unlimited-holofoil": "unlimited holo",
            "unlimited": "unlimited", "unlimited-normal": "unlimited"}


def _pokemon_prices(card: dict) -> dict:
    prices = (card.get("pricing") or {}).get("tcgplayer") or {}
    found = {}
    for finish, entry in prices.items():
        if not isinstance(entry, dict) or ":" in finish:
            continue
        title = f"{card['name']} {card['localId']} {card['set']['name']}"
        label = FINISHES.get(finish, finish.replace("-", " "))
        url = (f"https://www.tcgplayer.com/product/{entry['productId']}" if entry.get("productId") else
               "https://www.tcgplayer.com/search/pokemon/product?q=" + quote_plus(title))
        image = f"{card['image']}/low.webp" if card.get("image") else None
        found[finish] = _priced(f"pokemon:{card['id']}:{finish}", f"{title}{f' ({label})' if label else ''}", image,
                                entry.get("marketPrice"), url, prices.get("updated"))
    return {finish: price for finish, price in found.items() if price}


def _magic_prices(card: dict) -> dict:
    prices = card.get("prices") or {}
    title = f"{card['name']} ({card['set_name']} {card['collector_number']})"
    faces = card.get("card_faces") or [{}]
    image = (card.get("image_uris") or faces[0].get("image_uris") or {}).get("small")
    product = card.get("tcgplayer_id")
    url = (f"https://www.tcgplayer.com/product/{product}" if product else
           "https://www.tcgplayer.com/search/magic/product?q=" + quote_plus(title))
    today = datetime.now(timezone.utc).date().isoformat()
    found = {finish: _priced(f"mtg:{card['id']}:{finish}", title + (f" {finish}" if finish != "normal" else ""), image,
                             prices.get(key), url, today)
             for finish, key in (("normal", "usd"), ("foil", "usd_foil"), ("etched", "usd_etched"))}
    return {finish: price for finish, price in found.items() if price}


def _ygo_price(row: dict) -> Optional[Found]:
    title = f"{row['name']} {row['code']} ({row['rarity']})"
    return _priced(f"ygo:{row['code']}:{row['rarity']}", title, row.get("image"), row["price"],
                   "https://www.tcgplayer.com/search/yugioh/product?q=" + quote_plus(f"{row['name']} {row['code']}"))  # they don't say when it was updated


# ─── Which card is it? ───────────────────────────────────────────────────────

def _answer(prices: list, hint: str, certain: bool) -> Found:
    prices = list({p.ref: p for p in prices}.values())
    if not prices or len(prices) > 4:
        return Found(hint=hint)
    if len(prices) == 1 and certain:
        return prices[0]
    return Found("ask", options=tuple(Option(p.ref, p.matched_title, p.value, p.matched_image) for p in prices))


def _numbers(text: str) -> tuple:
    """(card number, set total) printed on the card, from "199/165", "#25" or "GG69/GG70"."""
    pair = re.search(r"\b([a-z]{0,4}\d{1,3}[a-z]?)\s*/\s*([a-z]{0,4}\d{1,3})\b", text)
    if pair:
        return pair[1], pair[2]
    single = re.search(r"#\s*([a-z]{0,5}\d{1,4}[a-z]?)\b|\b(?:no|num|number)\.?\s*(\d{1,4})\b", text)
    return (single[1] or single[2], None) if single else (None, None)


def _same_number(a: str, b: str) -> bool:
    def tidy(n):
        return re.sub(r"(?<![0-9])0+(?=\d)", "", n)
    return tidy(a) == tidy(b)


def _leftover(words) -> list:
    return [w for w in words if w not in FILLER]


async def _find_pokemon(catalog: _Catalog, text: str, words: list, span: tuple) -> Found:
    name, rest = " ".join(words[span[0]:span[1]]), words[:span[0]] + words[span[1]:]
    cards = catalog.names.entries[name]
    number, total = _numbers(text)
    if number:
        used = {number.lstrip("0"), number, *([total, total.lstrip("0")] if total else [])}
        rest = [w for w in rest if w not in used]
    sure = True
    where = catalog.sets.find(rest)
    # "Pikachu 151": the number 151, or the set called 151? Look at both.
    if where and not (number is None and " ".join(rest[slice(*where)]).isdigit()):
        ids = set(catalog.sets.entries[" ".join(rest[slice(*where)])])
        cards = [c for c in cards if c["set"] in ids]
        rest = rest[:where[0]] + rest[where[1]:]
        if not number:  # "Umbreon VMAX Evolving Skies 215"
            number = next((w for w in rest if any(c.isdigit() for c in w) and w != "1st"), None)
            rest = [w for w in rest if w != number]
        if number:
            cards = [c for c in cards if _same_number(c["number"], number)]
    elif number:
        def printed(card):
            size = catalog.codes[card["set"]].get("cardCount", {}).get("official")
            return _same_number(card["number"], number) and (not (total and total.isdigit()) or size == int(total))
        exact = [c for c in cards if printed(c)]
        if not exact:  # "umbreon 161/131" is really called Umbreon ex
            sure = False
            exact = [c for full in catalog.names.containing(name.split()) for c in catalog.names.entries[full] if printed(c)]
        cards = exact
    else:
        loose = next((w for w in rest if any(c.isdigit() for c in w) and w != "1st" and not re.fullmatch(r"(19|20)\d\d", w)), None)
        if loose:
            named = set(catalog.sets.entries.get(loose, ()))
            cards = [c for c in cards if _same_number(c["number"], loose) or c["set"] in named]
            rest = [w for w in rest if w != loose]
    if not cards:
        return Found(hint=UNKNOWN)
    if len(cards) > 4:
        return Found(hint=NUMBER)
    first = bool(re.search(r"\b(1st|first) ed(ition)?\b", text))
    prices = []
    for card in cards:
        full = await _get(f"{POKE}/cards/{card['id']}")
        found = _pokemon_prices(full) if full else {}
        if first:
            found = {f: p for f, p in found.items() if f.startswith("1st")}
        elif "unlimited" in words:
            found = {f: p for f, p in found.items() if not f.startswith("1st")}
        if re.search(r"\brev(erse)?\b", text):
            found = {f: p for f, p in found.items() if "reverse" in f}
        elif re.search(r"\bholo\w*\b", text):
            found = {f: p for f, p in found.items() if "holo" in f and "reverse" not in f}
        elif re.search(r"\b(non ?holo|normal|regular)\b", text):
            found = {f: p for f, p in found.items() if "holo" not in f}
        prices += found.values()
    if not prices:
        return Found(hint=NO_PRICE)
    if FANCY.search(text) and any(
        c["number"].isdigit() and int(c["number"]) <= catalog.codes[c["set"]].get("cardCount", {}).get("official", 0) for c in cards
    ):
        sure = False
    # Another printing without a known price could still be the one they have.
    return _answer(prices, NUMBER, certain=sure and len(cards) == 1 and not _leftover(rest))


async def _find_magic(catalog: _Catalog, text: str, words: list, span: tuple, sure_game: bool) -> Found:
    name, rest = " ".join(words[span[0]:span[1]]), words[:span[0]] + words[span[1]:]
    code = None
    where = catalog.sets.find(rest)
    if where and (where[1] - where[0] > 1 or sure_game):
        code = catalog.sets.entries[" ".join(rest[slice(*where)])][0]
        rest = rest[:where[0]] + rest[where[1]:]
    else:
        for word in rest:
            if word in EDITION_WORDS or (word in catalog.codes and word not in FILLER):
                code = EDITION_WORDS.get(word, word)
                rest = [w for w in rest if w != word]
                break
    number, total = _numbers(text)
    number = number or next((w for w in rest if w.isdigit() and not re.fullmatch(r"(19|20)\d\d", w)), None)
    if number:
        rest = [w for w in rest if w not in (number, number.lstrip("0"), total)]
    query = f'!"{catalog.names.entries[name][0]}" lang:en game:paper' + (f" set:{code}" if code else "")
    reply = await _get(MTG + "/cards/search", q=query, unique="prints")
    cards = [c for c in (reply or {}).get("data") or [] if not number or _same_number(str(c["collector_number"]), number)]
    if not cards:
        return Found(hint=UNKNOWN)
    if (reply.get("has_more") and not number) or len(cards) > 8:
        return Found(hint=MAGIC_SET)
    prices = []
    for card in cards:
        found = _magic_prices(card)
        if re.search(r"\bnon ?foil\b", text):
            found.pop("foil", None), found.pop("etched", None)
        elif re.search(r"\betched\b", text):
            found = {f: p for f, p in found.items() if f == "etched"}
        elif re.search(r"\bfoil\b", text):
            found = {f: p for f, p in found.items() if f == "foil"}
        prices += found.values()
    return _answer(prices, MAGIC_SET, certain=len(cards) == 1 and not _leftover(rest)) if prices else Found(hint=NO_PRICE)


def _find_ygo(rows: list, text: str, words: list, by_code: bool) -> Found:
    if re.search(r"\b(1st|first) ed(ition)?\b", text):
        return Found(hint="We can't tell first editions apart yet. Add your own price for this one.")
    rows = [r for r in rows if r]
    if not by_code:
        named = [r for r in rows if (plain := _plain(r["set"])) and f" {plain} " in f" {' '.join(words)} "]
        rows = named or rows
    exact = [r for r in rows if f" {_plain(r['rarity'])} " in f" {' '.join(words)} "]
    if exact:
        longest = max(len(r["rarity"]) for r in exact)  # "Quarter Century Secret Rare" also says "Secret Rare"
        rows = [r for r in exact if len(r["rarity"]) == longest]
    if len(rows) > 4:
        return Found(hint=YGO_CODE)
    prices = [p for p in map(_ygo_price, rows) if p]
    if rows and not prices:
        return Found(hint=NO_PRICE)
    known = {w for r in rows for w in _plain(f"{r['name']} {r['set']} {r['rarity']}").split()}
    return _answer(prices, YGO_CODE, certain=by_code and len(rows) == 1 and not set(_leftover(words)) - known)


async def _partly_named(games: list, words: list) -> Found:
    """The game is clear but only part of the name was typed."""
    for game in games:
        catalog = await _catalog(game)
        wanted = _leftover(catalog.names.corrected(words))
        full = catalog.names.containing(wanted) if wanted else []
        if len(full) == 1:
            span = (0, len(full[0].split()))
            if game == "ygo":
                return _find_ygo(catalog.names.entries[full[0]], full[0], full[0].split(), by_code=False)
            found = await (_find_pokemon(catalog, full[0], full[0].split(), span) if game == "pokemon" else
                           _find_magic(catalog, full[0], full[0].split(), span, True))
            return _answer([found], NUMBER, certain=False) if found.status == "ok" else found
    return Found(hint=UNKNOWN)


async def _unlabelled(text: str) -> Optional[Found]:
    """Nothing says "card", so every word has to fit: "Charizard base set", "ragavan mh2", "pikachu 25"."""
    words = _plain(text).split()
    if not 2 <= len(words) <= 9:
        return None
    for game in ("pokemon", "mtg"):
        try:
            catalog = await _catalog(game)
        except LookupFailed:
            continue  # most things aren't cards: don't hold them all up
        for name in (words, catalog.names.corrected(words)):
            span = catalog.names.find(name)
            if not span and game == "mtg":  # "ragavan" for "Ragavan, Nimble Pilferer"
                full = catalog.names.containing(name[:1]) if name[-1] in catalog.codes else []
                if len(full) == 1 and len(name) == 2:
                    name, span = [*full[0].split(), name[-1]], (0, len(full[0].split()))
            if not span:
                continue
            rest = name[:span[0]] + name[span[1]:]
            where = catalog.sets.find(rest)
            left = rest[:where[0]] + rest[where[1]:] if where else rest
            in_set = where and (where[1] - where[0] > 1 or (game == "pokemon" and " ".join(rest[slice(*where)]).isalpha()))
            if game == "mtg" and not in_set:
                codes = [w for w in rest if w in EDITION_WORDS or (w in catalog.codes and any(c.isdigit() for c in w))]
                in_set, left = bool(codes) and len(name) > 2, [w for w in rest if w not in codes]
            if in_set and all(w.isdigit() for w in left):
                find = _find_pokemon(catalog, text, name, span) if game == "pokemon" else _find_magic(catalog, text, name, span, True)
                return await find
            if game == "pokemon" and len(rest) == 1 and rest[0].isdigit() and len(rest[0]) <= 3:
                found = await _find_pokemon(catalog, text, name, span)
                found = _answer([found], NUMBER, certain=False) if found.status == "ok" else found
                return found if found.status == "ask" else None
    return None


async def _identify(item: ItemFacts) -> Optional[Found]:
    raw = unicodedata.normalize("NFKD", " ".join(str(v) for v in (item.name, item.brand) if v)[:500].lower())
    text = "".join(c for c in raw if not unicodedata.combining(c))
    text = re.sub(r"\bpack fresh\b|\$\s*\d+(?:\.\d+)?", " ", text)
    for nickname, name in NICKNAMES.items():
        text = re.sub(rf"\b{nickname}\b", name, text)
    context = _plain(f"{text} {item.category or ''}")
    if SEALED.search(re.sub(r"\btrading card games?\b", " ", context)):
        return None
    games = [game for game, words in GAMES.items() if words.search(context)]
    code = re.search(r"\b([a-z0-9]{2,5}-(?:[a-z]{1,2})?\d{2,3})\b", text)
    number, total = _numbers(text)
    if OTHERS.search(text) and not games:
        is_card = CARD.search(context) or re.search(r"\b(?:op|st|eb|prb)\d\d-\d{3}\b|#\s?\d|\b(?:rookie|rc|auto|prizm|refractor)\b", text)
        return Found(hint=OTHER_GAMES) if is_card else None
    signal = bool(games or CARD.search(context) or total)
    if not signal and not code:
        return await _unlabelled(text)

    if code and (not games or "ygo" in games) and not total:
        catalog = await _catalog("ygo")
        wanted = code[1].upper()
        found = catalog.codes.get(wanted) or catalog.codes.get(re.sub(r"-(\d)", r"-EN\1", wanted))
        if found:
            if SPECIAL.search(context):
                return Found(hint=RAW)
            words = catalog.names.corrected(_plain(text.replace(code[1], " ")).split())
            typed = catalog.names.find(words)
            says = " ".join(words[slice(*typed)]) if typed else None
            if says and says != _plain(found[0]["name"]) and says not in _plain(found[0]["name"]):
                return Found(hint="The name and the code are for different cards. Check both.")
            return _find_ygo(found, text, words, by_code=True)
    if not signal:
        return await _unlabelled(text)

    best = None
    for game in games or ("pokemon", "mtg", "ygo"):
        catalog = await _catalog(game)
        words = _plain(text).split()
        for attempt in (words, catalog.names.corrected(words)):
            span = catalog.names.find([w if games or w not in FILLER else "" for w in attempt])
            if span and (best is None or span[1] - span[0] > best[3][1] - best[3][0]):
                best = (game, catalog, attempt, span)
            if span:
                break
    if best is None:
        return await _partly_named(games, _plain(text).split()) if games else None
    game, catalog, words, span = best
    if not games and span[1] - span[0] == 1 and game != "pokemon":
        return None  # one everyday word that also happens to be a Magic card
    if not games and not total and len(_leftover(words[:span[0]] + words[span[1]:])) > 4:
        return None  # a long description of something else
    if SPECIAL.search(context):
        return Found(hint=RAW)
    if game == "pokemon":
        return await _find_pokemon(catalog, text, words, span)
    if game == "mtg":
        return await _find_magic(catalog, text, words, span, bool(games))
    return _find_ygo(catalog.names.entries[" ".join(words[slice(*span)])], text, words, by_code=False)


async def look_up(item: ItemFacts) -> Optional[Found]:
    """None: not a trading card. Otherwise the price, a question, or how to help us."""
    try:
        found = await _identify(item)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise LookupFailed(502, "card catalog") from exc
    if found and re.search(r"\b(used|worn|played|damaged|poor|fair|acceptable)\b", (item.condition or "").lower()):
        return Found(hint=RAW)
    if found and found.status == "ok" and item.cost and not item.cost / 4 <= found.value <= item.cost * 8:
        return _answer([found], UNKNOWN, certain=False)
    return found


async def price(ref: str) -> Optional[Found]:
    """Price exactly the card the seller chose. None when it no longer exists."""
    parts = str(ref).split(":")
    if len(parts) != 3 or not re.fullmatch(r"[\w.-]+", parts[1]):
        return None
    game, key, variant = parts
    try:
        if game == "ygo":
            rows = (await _catalog("ygo")).codes.get(key.upper(), [])
            return next((_ygo_price(r) for r in rows if r["rarity"] == variant), None)
        if game == "pokemon":
            card = await _get(f"{POKE}/cards/{key}")
            return _pokemon_prices(card).get(variant) if card else None
        if game == "mtg":
            card = await _get(f"{MTG}/cards/{key}")
            return _magic_prices(card).get(variant) if card else None
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise LookupFailed(502, "card catalog") from exc
    return None
