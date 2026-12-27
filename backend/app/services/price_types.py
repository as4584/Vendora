"""Shared shapes for everything that can price an item. See docs/features/ESTIMATED_VALUE.md."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional


@dataclass(frozen=True)
class ItemFacts:
    """What the seller typed, untouched."""
    name: str
    brand: Optional[str] = None
    size: Optional[str] = None
    color: Optional[str] = None
    condition: Optional[str] = None
    category: Optional[str] = None
    sku: Optional[str] = None
    barcode: Optional[str] = None
    cost: Optional[Decimal] = None


@dataclass(frozen=True)
class Source:
    """One place a price came from, shown to the seller."""
    name: str  # "TCGplayer market price", "Target"
    price: Decimal  # USD
    url: Optional[str] = None  # https page the seller can open
    date: Optional[str] = None  # YYYY-MM-DD the source last updated it


@dataclass(frozen=True)
class Option:
    """One answer to "Which one is it?"."""
    ref: str  # lets us price exactly this again later: "pokemon:swsh7-215:holofoil"
    title: str
    price: Optional[Decimal] = None
    image: Optional[str] = None


@dataclass(frozen=True)
class Found:
    status: str = "no_match"  # ok | ask | no_match
    kind: Optional[str] = None  # active_asks | sold | store | market
    low: Optional[Decimal] = None
    value: Optional[Decimal] = None
    high: Optional[Decimal] = None
    listing_count: int = 0
    matched_title: Optional[str] = None
    matched_image: Optional[str] = None
    ref: Optional[str] = None  # what was priced
    sources: tuple[Source, ...] = ()
    options: tuple[Option, ...] = ()  # ask only, 1-4, best first
    hint: Optional[str] = None  # no_match only: one plain sentence on how to fix it


class LookupFailed(Exception):
    """The price site is down or limiting us. Try again later; store nothing."""

    def __init__(self, status: int, site: str = ""):
        super().__init__(f"{site} status {status}")
        self.status = status
        self.site = site


__all__ = ["ItemFacts", "Source", "Option", "Found", "LookupFailed"]
