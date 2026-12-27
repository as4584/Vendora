"""The seller's own clock: 'today', a month and a tax year start at their midnight, not London's."""
from datetime import timezone, tzinfo
from zoneinfo import ZoneInfo

from fastapi import Query


def seller_zone(tz: str | None = Query(None, max_length=64, description="Time zone, like America/New_York")) -> tzinfo:
    try:
        return ZoneInfo(tz) if tz else timezone.utc
    except (KeyError, ValueError, OSError):  # not a real zone
        return timezone.utc
