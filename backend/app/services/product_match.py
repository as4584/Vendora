"""Works out which product a seller means, or that we should ask. See docs/features/ESTIMATED_VALUE.md."""
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from statistics import median
from typing import Optional

from .product_words import (
    ALIASES, CLOTHES, DAMAGED, EXCLUDE, FAMILIES, FILLER, GENERIC, MODEL_VARIANTS, NOISE, REWRITES, TRAITS,
)


@dataclass(frozen=True)
class Product:
    """One search result: a store product, or a single eBay listing."""
    title: str
    prices: tuple[tuple[str, Decimal], ...] = ()  # (store, price)
    brand: Optional[str] = None
    model: Optional[str] = None
    ean: Optional[str] = None
    image: Optional[str] = None
    sources: tuple = ()  # price_types.Source for each price, to show the seller


@dataclass(frozen=True)
class Understood:
    """A seller's messy item, cleaned up."""
    query: Optional[str]  # what to search; None when it can't identify a product
    words: frozenset[str] = frozenset()  # words that must be explained by a result
    barcode: Optional[str] = None  # only if its check digit is valid
    condition: Optional[str] = None  # new | used | None
    traits: dict = field(default_factory=dict, hash=False)  # color, cut, year... the seller mentioned


@dataclass(frozen=True)
class Verdict:
    kind: str  # sure | ask | none
    products: tuple[Product, ...] = ()  # sure: use their prices; ask: 2-4 different choices, best first
    reason: str = ""


def _barcode(value):
    digits = re.sub(r"[- ]", "", str(value or "").strip())
    if len(digits) not in (8, 12, 13, 14) or not digits.isascii() or not digits.isdigit():
        return None
    if len(set(digits)) == 1 or digits.startswith(("2", "02", "04")):
        return None
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(reversed(digits)))
    return digits if total % 10 == 0 else None


def _words(value):
    s = unicodedata.normalize("NFKD", str(value or "")[:10000].lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"https?://\S+|www\.\S+|<[^<>]{0,256}>", " ", s)
    s = s.replace("'", "").replace("’", "")
    for pattern, better in REWRITES:
        s = re.sub(pattern, better, s)
    s = re.sub(r"\b(?:like new|pre[ -]?owned|open box)\b", " ", s)
    s = re.sub(r"\b(?:sku|bin|stock id|inventory id)\b\s*[:#-]?\s*[\w-]+", " ", s)
    s = re.sub(r"\b\d{1,4}[/-]\d{1,2}[/-]\d{2,4}\b", " ", s)
    s = re.sub(r"(?:[$£€]|\b(?:paid|price|qty|quantity|sz|size|us|uk|eu)\s*[:#-]?)\s*\d+(?:\.\d+)?\b", " ", s)
    s = re.sub(r"\b(?:\d+x|x\d+|\d{1,2}(?:\.5)?[wymc]|\d+xl)\b", " ", s)
    s = re.sub(r"\b(\d+(?:\.\d+)?)\s*(?:-\s*)?(gb|tb|oz|ml|mm|inch|kg|lb|cm|fl oz|g|l)\b", r"\1\2", s)
    s = re.sub(r"\b(?:pack of|set of)\s+(\d+)\b|\b(\d{1,3})[ -]*(?:packs?|pk|count|ct|pcs|pieces|tablets|capsules|caplets|gummies|sheets|rolls|cans|bottles|bars)\b",
               lambda m: (m[1] or m[2]) + "pack", s)
    s = re.sub(r"\bnew\s+balance\b", "newbalance", s)
    s = re.sub(r"\b(air)[ -]+(pods?|tags?)\b|\b(play) (station)\b", lambda m: m[0].replace(" ", "").replace("-", ""), s)
    s = re.sub(r"\b(i phone|x box|mac book|smart watch|t shirt|off white)\b", lambda m: m[0].replace(" ", ""), s)
    s = re.sub(r"\b(iphone|ipad|jordan|galaxy|pixel|airpods|switch|ps)(?=\d)", r"\1 ", s)
    s = re.sub(r"\b(\d+)(pro|max|plus|mini|ultra)\b", r"\1 \2", s)
    s = re.sub(r"\bpro[ -]?max\b", "pro max", s)
    s = re.sub(r"\bwh[ -]?(\d+)xm(\d+)\b", r"wh \1xm\2", s)
    s = re.sub(r"\bstand (mixer|fan)\b", r"\1", s)
    s = re.sub(r"\b(\d+)v max\b", r"\1v", s)  # DeWalt's name for its batteries, not a "Max" model
    s = re.sub(r"\bblu[ -]ray\b", "bluray", s)
    s = re.sub(r"\b(psa|bgs|cgc|sgc)\s*(\d+(?:\.5)?)\b", r"\1\2", s)
    s = re.sub(r"\b(jordans?|retros?|aj|dunks?|yeezys?)\s*(\d{1,2})s\b", r"\1 \2", s)  # "jordan 4s", but not "iPhone 4s"
    s = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)?[ -]*gen(?:eration)?\b|\bgen(?:eration)?\s*(\d{1,2})\b", lambda m: (m[1] or m[2]) + "gen", s)
    s = re.sub(r"\bseries\s+([xs])\b", r"series\1", s)  # Xbox Series X is not a size
    s = re.sub(r"\b(one|iphone)\s+(x[sr]?|s)\b", r"\1 model\2", s)
    s = re.sub(r"\bsingle\b(?=\s+(?:can|bottle|pack|bar|unit)\b)", "1pack", s)
    words = re.findall(r"[^\W_]+(?:\.\d+)?", s)
    return dict.fromkeys(part for w in words for part in ALIASES.get(w, w).replace("new balance", "newbalance").replace("-", " ").split()
                         if part not in NOISE and part not in {"s", "m", "l", "x"})


def _traits(text) -> dict:
    """Details like color, cut, year and gender: {trait: values the text mentions}."""
    raw = str(text or "")[:2000].lower().replace("’", "'")
    words = _words(raw)
    found = {}
    for trait, values in TRAITS.items():
        found[trait] = {values[w] for w in words if w in values}
    found["year"] = set(re.findall(r"\b(20[0-2]\d)\b", raw)) | {w for w in words if re.fullmatch(r"(?:ss|fw)\d\d", w)}
    if re.search(r"\b(?:women'?s?|wmns|ladies)\b|\(w\)|\b\d{1,2}(?:\.5)?w\b", raw):
        found["gender"] = {"women"}
    elif re.search(r"\bmen'?s?\b", raw):
        found["gender"] = {"men"}
    if not words.keys() & CLOTHES:  # a shirt's size doesn't change its price; a watch's does
        found["body"] = set(re.findall(r"\b(small|medium|large)\b", raw)) | {f"{n}mm" for n in re.findall(r"\b(\d\d) ?mm\b", raw)}
    extras = re.split(r"\bwith\b|\bw/", raw, maxsplit=1)[1:]
    found["extras"] = {w for w in _words(extras[0]) if w not in GENERIC} if extras else set()
    return {trait: frozenset(values) for trait, values in found.items() if values}


def understand(name, *, brand=None, size=None, color=None, condition=None, barcode=None) -> Understood:
    try:
        raw = str(name or "")[:10000]
        state = f"{condition or ''} {raw}".lower().replace("_", " ")
        used = re.search(r"\b(used|pre[ -]?owned|worn|refurbished|like new|open box|second hand)\b", state)
        fresh = re.search(r"\b(new|sealed|bnib|nwt|unopened)\b", state)
        words = _words(raw) if raw.strip() else {}
        if brand and words:
            words = {**_words(brand), **words}
        telling = words.keys() - GENERIC
        query = " ".join(words) if any(not w.isdigit() and len(w) > 1 for w in telling) else None
        if len(telling) == 1 and re.fullmatch(r"\d{3,6}", next(iter(telling))) and not re.search(r"\b(?:item|test|misc)\b", raw.lower()):
            query = " ".join(words)
        return Understood(query, frozenset(words), _barcode(barcode), "used" if used else "new" if fresh else None,
                          {**_traits(color), **_traits(raw)})
    except Exception:
        return Understood(None)


def judge(item: Understood, products, *, cost: Optional[Decimal] = None) -> Verdict:
    try:
        return _judge(item, products, cost)
    except Exception:
        return Verdict("none")


def _families(words) -> dict:
    """Which choices a text spells out: storage, pack count, age group, format, edition..."""
    found: dict = {}
    for w in words:
        unit = re.fullmatch(r"\d+(?:\.\d+)?(gb|tb|oz|ml|mm|inch|kg|lb|pack|gen)", w)
        family = {"tb": "gb"}.get(unit[1], unit[1]) if unit else FAMILIES.get(w)
        if family:
            found.setdefault(family, set()).add(w)
    return found


def _is_code(word) -> bool:
    """BL610, 75192, 1000xm5, 501: a number that singles out one product."""
    return any(c.isdigit() for c in word) and len(word) >= 3 and not _families([word]) and not _is_spec(word)


def _is_spec(word) -> bool:
    return bool(re.fullmatch(r"\d+(?:\.\d+)?(?:w|v|hz|mah|mp|k|p|ft|cm|qt|g|l|th|nd|rd|st)", word)
                or re.fullmatch(r"(?:19|20)\d\d", word))


@dataclass(frozen=True)
class _Candidate:
    product: Product
    whole: bool  # every word the seller typed is there
    open_choices: frozenset  # storage, pack, age... in the title but not mentioned by the seller
    variant: frozenset  # Pro, Max, Lite... not mentioned by the seller
    codes: frozenset  # model numbers not mentioned by the seller
    unknown: frozenset  # words we can't account for
    scanned: bool
    traits: dict = field(default_factory=dict, hash=False)

    @property
    def plain(self) -> bool:
        return self.whole and not (self.open_choices or self.variant or self.unknown)

    @property
    def rank(self):
        return (not self.scanned, not self.whole, len(self.variant), len(self.unknown), len(self.codes),
                len(self.open_choices), not self.product.prices, len(self.product.title), self.product.title)

    @property
    def identity(self):
        return self.open_choices | self.variant | (self.codes or self.unknown)


def _weigh(item, product) -> Optional[_Candidate]:
    """None when the product is clearly something else."""
    raw = str(product.title)[:2000].lower()
    code = _barcode(product.ean)
    scanned = bool(item.barcode and code and code.lstrip("0") == item.barcode.lstrip("0"))
    wanted, names = item.words, item.words - GENERIC
    title = frozenset(_words(raw))
    if (title & DAMAGED) - wanted or re.search(r"\b(?:not working|box only|case only|pick your|you pick)\b", raw):
        return None
    if item.condition != "used" and re.search(r"\b(?:used|worn|pre[ -]?owned|open box|like new|restored)\b", raw):
        return None
    # "Case FOR iPhone 13", "NHL 24 (Xbox)": what it is comes first, what it goes with comes after.
    subject = re.split(r"\bfor\b|\bfits\b|\bcompatible\b", raw)[0]
    if not scanned and names and not names & frozenset(_words(re.sub(r"\([^)]*\)", " ", subject))):
        return None
    # "AirPods Pro WITH charging case": extras that come along don't change what it is.
    main = frozenset(_words(re.split(r"\bwith\b|\bw/", raw)[0])) or title
    if (main - wanted) & EXCLUDE:
        return None
    traits = _traits(raw)
    for w in wanted:  # GA-2100-1A1 and GA-2100-1A4 are different watches
        if _is_code(w) and (rest := re.search("-?".join(map(re.escape, w)) + r"-(\w+)", raw)) and rest[1] not in wanted:
            traits["suffix"] = frozenset([rest[1]])
    if not scanned and any(
        trait != "extras" and trait in item.traits and not values & item.traits[trait] for trait, values in traits.items()
    ):
        return None  # seller said black, this is white
    if not scanned and "extras" in item.traits and any(
        any(c.isdigit() for c in w) and w not in wanted for w in traits.get("extras", ())
    ):
        return None
    label = frozenset(_words(product.brand)) | frozenset(_words(product.model))
    evidence = title | label
    joined = " ".join(_words(raw)).replace(" ", "")

    evidence |= {w[:-3] for w in title if re.fullmatch(r"\d+gen", w)}  # "AirPods Pro 2" is the 2nd generation

    missing = set()
    for w in wanted - evidence:
        glued = any(c.isdigit() for c in w) and (
            (len(w) >= 4 and re.search(rf"(?<!\d){re.escape(w)}(?![a-z]*\d)", joined)) or any(a + w in evidence for a in wanted if a.isalpha() and len(a) <= 4))
        if not glued:
            missing.add(w)
    missing = {w for w in missing if not (w.isalpha() and any(w + d in evidence for d in wanted if d[0].isdigit()))}
    theirs, ours = _families(evidence), _families(wanted)
    if not scanned:
        if any(f in theirs and not theirs[f] & ours[f] for f in ours):
            return None  # seller said 128GB, this is 256GB
        if "grade" in theirs and "grade" not in ours:
            return None  # a graded card is worth many times an ungraded one
        if any(any(c.isdigit() for c in w) for w in missing) or missing & (EXCLUDE | MODEL_VARIANTS):
            return None
        found = names - missing
        if not found or len(found) * 2 <= len(names) or (all(w.isdigit() for w in found) and found != names):
            return None
    extra = main - wanted - label
    if scanned:
        # A valid barcode settles it unless the name plainly says something else.
        agrees = not names or bool(names - missing)
        clash = any(f in theirs and not theirs[f] & ours[f] for f in ours) or any(
            w in MODEL_VARIANTS or any(c.isdigit() for c in w) for w in missing)
        return _Candidate(product, agrees and not clash, *[frozenset()] * 4, scanned=True, traits=traits)
    extra = {w for w in extra if not (w.endswith("gen") and w[:-3] in wanted)}
    chosen = {w for words in _families(extra).values() for w in words}
    variant = extra & MODEL_VARIANTS
    # From the title alone: stores file the same shoe under different model fields.
    numbers = {w for w in main - wanted - chosen if any(c.isdigit() for c in w) and not _is_spec(w)}
    if any(len(w) >= 5 for w in numbers):  # a style code beats stray sizes and quantities
        numbers = {w for w in numbers if len(w) >= 5}
    # The seller gave the exact model number, so the rest of the title is only description.
    # 350, 990 and 501 are whole model lines, not one product.
    exact = any(_is_code(w) and (len(w) >= 5 or (sum(map(str.isdigit, w)) >= 3 and (wanted & CLOTHES or not re.fullmatch(r"\d{3}", w)))) for w in wanted)
    unknown = {w for w in extra - chosen - variant - numbers - GENERIC - FILLER if w.isalpha()}
    return _Candidate(
        product, not (missing - GENERIC if exact else missing),
        open_choices=frozenset(w for w in chosen if (f := next(iter(_families([w])))) not in ours
                               and not (exact and f in ("oz", "ml", "mm", "inch", "kg", "lb"))),
        variant=frozenset(variant), codes=frozenset(() if exact else numbers),
        unknown=frozenset(() if exact else unknown), scanned=False, traits=traits)


def _judge(item, products, cost):
    if not item.query and not item.barcode:
        return Verdict("none")
    weighed = [_weigh(item, p) for p in products if isinstance(p, Product) and p.title]
    candidates = sorted((c for c in weighed if c), key=lambda c: c.rank)
    if not candidates:
        return Verdict("none")
    scanned = [c for c in candidates if c.scanned]
    if scanned:
        candidates = scanned
    elif any(c.whole for c in candidates):
        candidates = [c for c in candidates if c.whole]
    plain = [c for c in candidates if (c.whole if c.scanned else c.plain)]
    still_open = any(c.open_choices for c in candidates if not c.variant and not c.unknown)
    # "iPhone 13" when there is also a Pro: people leave that off, so check.
    detailed = any(_is_code(w) or w in MODEL_VARIANTS for w in item.words) or _families(item.words)
    still_open = still_open or (not detailed and any(c.variant and not c.unknown for c in candidates))
    # A brand and a kind of thing ("Nike shoes", "iPhone") fits hundreds of products.
    names = item.words - GENERIC
    vague = not scanned and not any(_is_code(w) for w in names) and (
        len(names) < 2 or (len(names) == 2 and any(c.codes for c in plain)))
    differ = [] if scanned else _differences(item, plain, [c for c in candidates if c.whole and not c.variant])
    if not plain or vague or still_open or differ or len({c.codes for c in plain if c.codes}) > 1:
        return Verdict("ask", _choices(candidates, differ), "Several products fit")
    sure = tuple(c.product for c in plain)
    prices = [Decimal(str(p)) for product in sure for _s, p in product.prices if Decimal(str(p)) > 0]
    if cost and prices and not cost / 4 <= median(prices) <= cost * 8:
        return Verdict("ask", _choices(plain), "Price differs from cost")
    return Verdict("sure", sure)


def _differences(item, plain, similar) -> list:
    """Details the seller left out in which the results differ, so one price can't fit all."""
    found = []
    for trait in ("color", "extras", "cut", "bracelet", "year", "gender", "body", "suffix"):
        if trait in item.traits:
            continue
        stated = {c.traits[trait] for c in plain if trait in c.traits}
        if trait == "gender" and stated == {frozenset(["women"])} and any(trait not in c.traits for c in plain):
            stated.add(frozenset(["men"]))  # men's is usually left unsaid
        if trait == "color" and stated and any(c.unknown and c.traits.get(trait) not in stated for c in similar):
            stated.add(None)  # the other one has a fancy color name
        if len(stated) < 2 or (trait in ("color", "extras") and _same_price(trait, similar)):
            continue
        found.append(trait)
    return found


def _same_price(trait, candidates) -> bool:
    """A black and a silver one at the same price: no need to bother the seller."""
    by_value: dict = {}
    for c in candidates:
        prices = [Decimal(str(p)) for _s, p in c.product.prices if Decimal(str(p)) > 0]
        by_value.setdefault(c.traits.get(trait), []).extend(prices)
    middles = [median(p) for p in by_value.values() if p]
    return len(middles) == len(by_value) and max(middles) <= min(middles) * Decimal("1.25")


def _choices(candidates, differ=()) -> tuple[Product, ...]:
    """Up to four genuinely different products, best first."""
    seen: dict = {}
    for c in candidates:
        seen.setdefault((c.identity, *(c.traits.get(trait) for trait in differ)), c.product)
    by_title: dict = {}
    for product in seen.values():
        by_title.setdefault(" ".join(product.title.casefold().split()), product)
    return tuple(by_title.values())[:4]
