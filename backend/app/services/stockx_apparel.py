"""Which StockX clothing listing a seller means. See docs/features/ESTIMATED_VALUE.md.

StockX titles read "<brand> <line> (<season>) <color>" and the color also comes on
its own, so a listing can be checked word by word. Only a listing that agrees on
every word is an answer; one that says more than the seller did is a question.
"""
import re
from difflib import SequenceMatcher, get_close_matches
from unicodedata import normalize

from .brand_stores import _plain, ALIASES, COLORS, FAMILIES, FEATURES, FINISHES, GROUPS, NOISE, SEASON, SHADES, STORES, TYPES

SMALL = NOISE | set("x by for new no men mens and ss fw batch wholesale cheap zips tszips zipsshorts ts".split())
SAME = {"blk": "black", "wht": "white", "whte": "white", "gry": "grey", "atl": "atlanta", "wmns": "women", "wmen": "women", "essential": "essentials"}
SIZES = {"s", "m", "l", "xs", "xl"}
SIZE_WORDS = {"small", "medium", "large", "xlarge"}
CLOTH = {"fleece", "cotton", "jersey"}  # often left off a title, so worth a question
# Loose names for the same piece: never the answer, but worth a question.
KIN = {"hoodie": {"sweatshirt"}, "crewneck": {"sweatshirt"}, "sweatshirt": {"hoodie", "crewneck"},
       "pants": {"sweatpants"}, "sweatpants": {"pants"}, "shorts": {"sweatshorts"}, "sweatshorts": {"shorts"}}
NOTES = re.compile(r"\([^)]*batch[^)]*\)|\b(?:old|new) batch\b|\b(?:size|sz)\b[\s:]*[\w/.]+|\b(?:qty\s*\d+|x\d+)\b", re.I)
NUMBER = re.compile(r"no\d")
PIECES = [(r"\bzip[ -]?up\b", "zip"), (r"\bpull over\b", "pullover"), (r"\bfullzip\b", "full zip"),
          (r"\bsweat (pants?|shorts?)\b", r"sweat\1"), (r"\bshort sleeves?\b", "shortsleeve"), (r"\bt shirts\b", "tee"), (r"\bhooded\b", "hoodie"),
          (r"\boff (?:whte?|wht)\b", "offwhite"), (r"\boff blk\b", "offblack")]
# Brands StockX files under a longer name than sellers write, and words that then say nothing.
BRANDS = [(rf"\b(?:{pattern.split('|cotton wreath')[0]})\b", key) for key, (_, _, pattern) in STORES.items()]
TABS = {"vale": "vale", "gallery": "gallery", "purple": "purple", "essentials": "essentials", "denim": "denim"}
FILLER = {"vale": {"vale", "forever"}, "sp5der": {"sp5"}, "denim": {"cotton"},
          "essentials": {"fear", "god", "fog"}, "alo": {"yoga"}}


def _word(word):
    word = SAME.get(word, word)
    if word != "sweatshirt":  # StockX calls hoodies that too, so it is not simply a crewneck
        word = ALIASES.get(word, word)
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return {"sweatpant": "sweatpants", "pant": "pants", "short": "shorts", "sweatshort": "sweatshorts"}.get(word, word)


KINDS = {_word(t) for t in TYPES} | {"sweatshorts", "sweatpants", "sweatshirt", "zip"}
PLURAL_SAFE = {_word(c) for c in COLORS}


def _list(text):
    text = _plain("".join(c for c in normalize("NFKD", str(text or "")) if not "\u0300" <= c <= "\u036f"))
    for pattern, word in PIECES:
        text = re.sub(pattern, word, text)
    words = [w for w in (_word(w) for w in text.split()) if w not in SMALL]
    if {"hoodie", "crewneck"} & set(words):  # "Hooded Sweatshirt", "Crewneck Sweatshirt"
        words = [w for w in words if w != "sweatshirt"]
    return ["babymilo" if w == "baby" and "milo" in words else w for w in words]  # a bear, not a baby's size


def _pattern(key):
    return next(p for p, k in BRANDS if k == key)


def _without_brand(key, text, label=""):
    """The brand as a phrase, once: "Cactus Tears" by Denim Tears keeps its own name."""
    pattern = _pattern(key) if key else rf"\b{re.escape(_plain(label))}s?\b"
    if key == "bape":
        pattern = rf"\bbape a bathing ape\b|{pattern}"
    return re.sub(pattern, " ", _plain(text), count=0 if key == "sp5der" else 1) if _plain(label) or key else text


def brand_of(name, brand=None):
    """(key, search name) of the brand, from the item or its spreadsheet tab."""
    both = _plain(f"{brand or ''} {name or ''}")
    found = {key for pattern, key in BRANDS if re.search(pattern, both)}
    if not found:
        found = {TABS[w] for w in _plain(brand).split() if w in TABS}
        if not brand and _plain(name).startswith("vale "):
            found = {"vale"}
    if len(found) == 1:
        key = found.pop()
        return key, STORES[key][0]
    return None, " ".join(w for w in str(brand or "").split() if _plain(w) not in SMALL)


def search_text(name, brand=None):
    """What to ask StockX: the brand it knows, then the seller's words without counts and notes."""
    key, label = brand_of(name, brand)
    said = re.sub(r"\([^)]*batch[^)]*\)|[^\w\s/&.'*-]", " ", str(name or ""), flags=re.I)
    if label and not (key and re.search(_pattern(key), _plain(name))) and _plain(label) not in _plain(name):
        said = label + " " + said
    return " ".join(said.split())[:100]


def _bare(key, words):
    filler = FILLER.get(key, ()) if key != "denim" or "wreath" in words else ()
    return [w for w in words if w not in filler]


def _split(title, color):
    """(line, color) of a title. The color field sometimes says more than the title shows."""
    spaced = re.escape(color).replace("/", r"[\s/]*").replace(r"\ ", r"[\s/]+")
    if color and (cut := re.search(rf"[\s/]+{spaced}\s*$", title, re.I)):
        return title[:cut.start()], color
    parts, known = re.split(r"[\s/]+", title), set(_list(color)) | PLURAL_SAFE
    end = len(parts)
    while end > 1 and set(_list(parts[end - 1])) & known:
        end -= 1
    return " ".join(parts[:end]), " ".join(parts[end:]) or color


class _Listing:
    def __init__(self, row, key):
        self.row, self.title = row, str(row.get("title") or "")
        label = str(row.get("brand") or "")
        self.key, _ = brand_of("" if _plain(label) != "fear of god" else self.title, label)
        self.brand = set(_list(label))
        line, color = _split(self.title, str((row.get("productAttributes") or {}).get("color") or ""))
        if key and " x " in self.title.lower() and re.search(_pattern(key), _plain(self.title)):
            self.key = key  # "Travis Scott x Sp5der" is filed under either
        words = _bare(key, _list(_without_brand(key, line, label)))
        self.order = words + _list(color)
        self.season = {w for w in self.order if SEASON.fullmatch(w)}
        self.shown = self.title, " ".join(_list(color))  # some titles leave the color out
        self.color = [w for w in _list(color) if w not in self.season]
        self.letters = SIZES & set(_plain(line.replace("'", " x")).split())  # the S in "S Logo"
        self.recount(set(words))

    def recount(self, line):
        self.line, self.words = line, line | set(self.color) | self.season


def _near(word, known):
    """(the known word this is a slip of, whether that was a guess)."""
    found = set()
    for typed in (word, word + "s"):  # "shotrs" lost its s in _word
        for other in get_close_matches(typed, known, 3, .8) if typed.isalpha() and len(typed) >= 4 else ():
            swapped, doubled = sorted(other) == sorted(typed), set(other) == set(typed)
            kind = _word(other) in KINDS
            ratio = SequenceMatcher(None, typed, other).ratio()
            if other[0] == word[0] and (doubled or kind or ratio >= .83):
                found.add(((swapped, doubled, kind, ratio), _word(other)))
    if not found:
        return None, False
    best = max(found)
    # "sweat" may be pants, shorts or a shirt
    return best[1], word == "sweat" or not any(best[0][:3]) or sum(f[0] == best[0] for f in found) > 1


def _spell(words, listings, filler=()):
    """(words as StockX spells them, whether one of them was a guess)."""
    names = set().union(*(x.words | x.brand for x in listings)) | KINDS | PLURAL_SAFE | set(filler)
    known = names | {"tshirt", "sweats"}
    pairs = {a + b: [a, b] for x in listings for a, b in zip(x.order, x.order[1:])}
    fixed, guess, skip = [], False, False
    for word, after in zip(words, words[1:] + [""]):
        if skip:
            skip = False
            continue
        both = word + after
        joined, sure_of_it = (both, True) if both in names else (None, False)
        if word in names or word in pairs and not joined:
            fixed += [word] if word in names else pairs[word]  # "eggshell" for "Egg Shell"
            continue
        found, guessed = _near(word, known)
        if not found and after and not joined:  # "Play Boy" for "Playboi"
            joined, _ = _near(both, {w for w in known if abs(len(w) - len(both)) < 2})
        if joined and not found:
            fixed.append(joined)
            guess, skip = guess or not sure_of_it, True
        else:
            fixed.append(found or word)
            guess |= guessed
    return fixed, guess


def _same_brand(rows, name, brand, label):
    """The listings of a brand without a store of its own, with that brand out of their names."""
    typed = _list(name)
    tab, brands = set(_list(label)), set().union(*(x.brand for x in rows))
    if not label and not any(x.brand and x.brand <= set(typed) for x in rows):
        typed = [w if w in brands else _near(w, brands)[0] or w for w in typed]
    listings = [x for x in rows if x.brand and x.brand <= tab | set(typed)]
    if not listings:
        return [], typed
    # "Supreme New Era Beanie" is Supreme's, whoever else sells one.
    listings.sort(key=lambda x: -1 if x.brand <= tab else min(typed.index(w) for w in x.brand if w in typed))
    first = listings[0]
    initials = "".join(w[0] for w in _plain(first.row["brand"]).split())
    own = first.brand | ({initials} if len(initials) > 1 else set())
    listings = [x for x in listings if x.brand == first.brand]
    for x in listings:
        x.recount(x.line - own)
    return listings, [w for w in typed if w not in own]


def pick(name, rows, *, brand=None, color=None):
    """("sure", [row]) | ("ask", up to 4 rows) | ("none", [])."""
    key, label = brand_of(name, brand)
    said = NOTES.sub(" ", f"{name or ''} {color or ''}")
    listings = [x for x in (_Listing(r, key) for r in rows) if x.title]
    everything = set(_list(f"{brand or ''} {name or ''}"))
    if key == "essentials" and any(not x.key and x.brand - FILLER[key] and x.brand <= everything for x in listings):
        key, label = None, brand  # Jordan and adidas have Essentials too
        listings = [_Listing(x.row, None) for x in listings]
    if key:
        listings = [x for x in listings if x.key == key]
        typed, named = _bare(key, _list(_without_brand(key, said))), re.search(_pattern(key), _plain(name))
        if key == "essentials" and not named:
            typed = [w for w in typed if w != "essential"]  # "Essential Hoodie" is the brand, not the line
    else:
        listings, typed = _same_brand(listings, said, brand, label)
    if not listings or not typed:
        return "none", []
    anywhere = set().union(*(x.words for x in listings))
    if key and brand_of("", brand)[0] != key:  # the tab names a partner: adidas, for "x Sp5der Tee"
        typed += [w for w in _list(brand) if w in anywhere and w not in typed]
    order, guess = _spell(typed, listings, FILLER.get(key, ()))
    fixed = " ".join(order)
    if key and not named:
        fixed = _without_brand(key, fixed)  # "Galery Dept" now reads as the brand
    order = _bare(key, _list(fixed))
    own = set(_list(label))
    order = [w for w in order if w in anywhere or w not in SIZE_WORDS | own]
    wanted = set(order)
    letters = SIZES & set(_plain(said).split())
    hues = PLURAL_SAFE | set().union(*(x.color for x in listings))
    lines = set().union(*(x.line for x in listings))
    design = {w for w in wanted if w not in KINDS | GROUPS | PLURAL_SAFE and (w in lines or w not in hues)}
    named_design = {w for w in design if len(w) > 1 and not w.isdigit()}
    if not named_design and not (wanted & KINDS and wanted & hues):
        return "none", []  # "Purple", "#4": fits half the brand
    exact, close, rival = [], [], False
    for x in listings:
        if (x.line & GROUPS) - wanted - {"men"}:
            continue
        missing = wanted - x.words
        said_colors = [w for w in order if w in x.color or (w in PLURAL_SAFE and w not in x.line)]
        family = {FAMILIES.get(w, w) for w in x.color}
        shade = {w for w in missing if w in PLURAL_SAFE and w in family
                 or w in FINISHES and wanted & set(x.color) & PLURAL_SAFE and not FINISHES & set(x.color)}
        kin = {w for w in missing if KIN.get(w, set()) & x.words - wanted}
        # Cloth, fit, season and the seller's own numbering, where StockX's title doesn't go into it.
        soft = {w for w in missing if SEASON.fullmatch(w) and not x.season or w in CLOTH | SIZE_WORDS
                or w not in anywhere and (w in FEATURES or NUMBER.fullmatch(w) and not any(map(NUMBER.fullmatch, x.words)))}
        missing -= shade | kin
        if x.color and wanted & x.line & PLURAL_SAFE - {"camo"} and not wanted & (set(x.color) | family):
            continue  # "Black Wreath Hoodie Purple" is a purple hoodie
        extra = x.line - wanted - set().union(*(KIN[w] for w in kin)) | x.letters - letters
        hidden = [w for w in x.color if w not in wanted and w not in SHADES]
        if missing:
            # One word StockX doesn't know ("LA"), never one that tells two of its listings apart.
            odd = missing - soft
            if len(odd) > 1 or len(soft) > 2 or not named_design & x.words and (odd or extra or hidden):
                continue
            if odd:
                word = next(iter(odd))
                if word in hues | KINDS | GROUPS | anywhere or any(c.isdigit() for c in word):
                    continue
                if len(named_design & x.words) < (1 if len(word) <= 2 else 2):
                    continue
        if (hidden or kin) and not named_design & x.words:
            continue  # "white sweatpants" is not the black pair with white piping
        turned = len(set(said_colors)) > 1 and [w for w in x.color if w in said_colors] != list(dict.fromkeys(said_colors))
        more = extra - x.season
        if not (missing or shade or kin or hidden or turned) and more <= everything:
            exact.append(x)
            rival |= bool(more)  # "Essentials Fleece Sweatpants": the brand, or the "Fleece Essential Sweatpants"?
        elif len(more) <= 4:
            close.append(((len(missing) + len(kin), len(extra) + len(shade) + len(hidden) + turned, len(x.title), x.title), x))
    exact.sort(key=lambda x: len(x.season - wanted))
    # A season the seller didn't mention is a question, even about the only one found.
    if len({x.shown for x in exact}) == 1 and named_design and not guess and not rival and exact[0].season <= wanted:
        return "sure", [exact[0].row]
    ranked, titles = [], set()
    for x in exact + [x for _, x in sorted(close, key=lambda c: c[0])]:
        if x.shown not in titles:
            titles.add(x.shown)
            ranked.append(x.row)
    return ("ask", ranked[:4]) if ranked else ("none", [])
