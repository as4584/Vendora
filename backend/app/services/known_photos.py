"""Products recognised by their photo. See docs/features/ESTIMATED_VALUE.md.

The table is filled privately with scripts/learn_photos.py; nothing here sends
a photo anywhere.
"""
import base64
import binascii
import hashlib
import io
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Optional

from PIL import Image
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.estimate import KnownPhoto
from app.services.brand_stores import COLORS, FAMILIES, TYPES
from app.services.product_match import understand
from app.services.price_types import Found, ItemFacts, Option, Source

GRID = 12
# Worst cell difference (0-255). Resized and recompressed copies of 450 real
# product photos stayed within 10; different products started at 12.
SAME = 9
MAX_PHOTO = 8_000_000
_cache: dict = {}


@dataclass(frozen=True)
class Known:
    id: str
    look: bytes
    typed: Optional[str]
    certainty: str  # sure | likely | described
    name: str
    brand: Optional[str]
    price: Optional[Decimal]
    source: Optional[str]
    url: Optional[str]
    image: Optional[str]
    priced_on: Optional[str]


def key(photo: Optional[str]) -> Optional[str]:
    """Changes when the item gets another photo."""
    return hashlib.sha1(photo.encode("utf-8", "replace"), usedforsecurity=False).hexdigest() if photo else None


def look(image: Image.Image) -> bytes:
    """The picture as a tiny grid of colors, the same after resizing or saving again."""
    if image.mode in ("P", "LA", "RGBA"):
        image = image.convert("RGBA")
        white = Image.new("RGBA", image.size, "white")
        image = Image.alpha_composite(white, image)
    small = image.convert("RGB").resize((128, 128), Image.Resampling.BILINEAR)
    return small.resize((GRID, GRID), Image.Resampling.BOX).tobytes()


def look_of(photo: Optional[str]) -> Optional[bytes]:
    """None for links and anything that isn't a readable picture."""
    match = re.match(r"data:image/[\w.+-]+;base64,", photo or "")
    if not match or len(photo) > MAX_PHOTO:
        return None
    try:
        with Image.open(io.BytesIO(base64.b64decode(photo[match.end():]))) as image:
            return look(image)
    except (OSError, ValueError, SyntaxError, binascii.Error, Image.DecompressionBombError):
        return None


def typed_key(name: Optional[str]) -> str:
    words = " ".join(re.findall(r"\w+", (name or "").lower()))
    return hashlib.sha1(words.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()


def _all(db: Session) -> list[Known]:
    version = tuple(db.query(func.count(KnownPhoto.id), func.max(KnownPhoto.learned_at)).one())
    if _cache.get("version") != version:
        _cache["rows"] = [
            Known(r.id, bytes(r.look), r.typed, r.certainty, r.name, r.brand, r.price, r.source, r.url, r.image,
                  r.priced_on.isoformat() if r.priced_on else None)
            for r in db.query(KnownPhoto).order_by(KnownPhoto.id)
        ]
        _cache["version"] = version
    return _cache["rows"]


def _distance(a: bytes, b: bytes) -> int:
    return max(abs(x - y) for x, y in zip(a, b))


def _colors(text: str) -> set[str]:
    found = {"grey" if w == "gray" else w for w in re.findall(r"[a-z]+", text.lower())}
    return {FAMILIES.get(w, w) for w in found if w in COLORS or w in FAMILIES} - {"camo", "multi"}


def _disagrees(typed: str, real: str) -> bool:
    """The seller's words describe something else than the photo."""
    mine, theirs = _colors(typed), _colors(real)
    if mine and theirs and not mine & theirs:
        return True
    plain = COLORS | set(FAMILIES) | TYPES | {"the", "and", "x", "of"}
    words = [set(re.findall(r"[a-z0-9]{2,}", t.lower())) - plain for t in (typed, real)]
    return not words[0] & words[1]


def find(db: Session, item) -> Optional[Known]:
    """What we learned about this item's photo. "likely" means: ask the seller."""
    if item.upc or not (rows := _all(db)) or not (mine := look_of(item.photo_front_url)):
        return None  # a barcode says more than a picture
    near = [r for r in rows if _distance(mine, r.look) <= SAME]
    typed = typed_key(item.name)
    if same_name := [r for r in near if r.typed == typed]:
        return min(same_name, key=lambda r: _distance(mine, r.look))
    if not near:
        return None
    best = min(near, key=lambda r: _distance(mine, r.look))
    if best.certainty == "sure" and (len({r.name for r in near}) > 1 or _disagrees(item.name or "", best.name)):
        return replace(best, certainty="likely")
    return best


def get(db: Session, ref: str) -> Optional[Known]:
    return next((r for r in _all(db) if r.id == ref.removeprefix("photo:")), None)


def facts(known: Known, typed: ItemFacts) -> ItemFacts:
    """The item under its real name, for the price catalogs."""
    used = understand(typed.name, condition=typed.condition).condition == "used"  # "Used Alo hoodie"
    return replace(typed, name=known.name, brand=known.brand, color=None, sku=None, condition="used" if used else typed.condition)


def listed_price(known: Known) -> Optional[Found]:
    """The price on the listing the photo was matched to, on the day it was checked."""
    if not known.price:
        return None
    return Found(
        status="ok", kind="retail", low=known.price, value=known.price, high=known.price, listing_count=1,
        matched_title=known.name[:255], matched_image=known.image, ref=f"photo:{known.id}",
        sources=(Source(name=known.source or "Store", price=known.price, url=known.url, date=known.priced_on),),
    )


def ask(known: Known, found: Optional[Found]) -> Found:
    """Offer what the photo looks like first, then what the typed name could be."""
    first = Option(ref=f"photo:{known.id}", title=known.name, price=known.price, image=known.image)
    others = [o for o in (found.options if found and found.status == "ask" else ()) if o.title.lower() != known.name.lower()]
    return Found(status="ask", options=(first, *others[:3]))


def unpriced(known: Known) -> Found:
    if known.certainty == "described":
        return Found(hint=f"Looks like: {known.name[:90]}. We found no listing for it, so add your own price.")
    return Found(hint=f"This is {known.name[:110]}. We found no price for it yet, so add your own.")
