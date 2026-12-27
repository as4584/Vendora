"""Item photos are data URLs in the database. Keep them small enough for store wifi.

A phone photo arrives at 2-4 MB. ``shrink`` stores a sharp but sensible size, and
``thumb`` makes the little copy lists use, so 50 rows are one quick download.
"""
import base64
import io
import re
from typing import Optional

from PIL import Image, ImageOps

FULL_PX = 1200  # still well above what eBay asks for
THUMB_PX = 320
KEEP = 400_000  # characters; anything smaller is left exactly as it came
MAX_PIXELS = 60_000_000
_DATA = re.compile(r"data:image/[\w.+-]+;base64,")


def _resized(url: str, side: int, quality: int) -> Optional[str]:
    try:
        with Image.open(io.BytesIO(base64.b64decode(url[url.index(",") + 1:]))) as image:
            if image.width * image.height > MAX_PIXELS:
                return None
            image.draft("RGB", (side * 2, side * 2))  # JPEG: decode at a smaller size
            image = ImageOps.exif_transpose(image)
            image.thumbnail((side, side), Image.Resampling.LANCZOS)
            if image.mode != "RGB":
                rgba = image.convert("RGBA")
                image = Image.new("RGB", rgba.size, "white")
                image.paste(rgba, mask=rgba.getchannel("A"))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=quality, optimize=True)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


def shrink(url: Optional[str]) -> Optional[str]:
    """The photo to keep. Links, small pictures and anything unreadable stay as they are."""
    if not url or len(url) <= KEEP or not _DATA.match(url):
        return url
    smaller = _resized(url, FULL_PX, 82)
    return smaller if smaller and len(smaller) < len(url) else url


def thumb(url: Optional[str]) -> Optional[str]:
    """The little copy for lists. Links stay links; an unreadable picture has none."""
    if not url or not _DATA.match(url):
        return url if url and url.startswith(("https://", "http://")) else None
    small = _resized(url, THUMB_PX, 75)
    return url if small and len(url) <= len(small) else small
