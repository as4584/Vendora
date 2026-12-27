"""What an unpriced item is probably worth. Never the seller's own price.

See docs/features/ESTIMATED_VALUE.md.
"""
from sqlalchemy import JSON, Boolean, Column, Date, DateTime, ForeignKey, Integer, LargeBinary, Numeric, String, Uuid

from app.models.base import Base


class ItemEstimate(Base):
    __tablename__ = "item_estimates"

    item_id = Column(Uuid, ForeignKey("inventory_items.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(10), nullable=False)  # ok | ask | no_match | dismissed
    low = Column(Numeric(10, 2), nullable=True)
    value = Column(Numeric(10, 2), nullable=True)
    high = Column(Numeric(10, 2), nullable=True)
    listing_count = Column(Integer, nullable=False, default=0)
    kind = Column(String(12), nullable=True)  # active_asks | sold | store | market | retail
    ref = Column(String(200), nullable=True)  # the exact catalog product, e.g. pokemon:swsh7-215:holofoil
    sources = Column(JSON, nullable=True)  # [{name, price, url, date}]: where the price came from
    hint = Column(String(200), nullable=True)  # no_match: how to help us recognise it
    queued = Column(Boolean, nullable=False, default=False)  # waiting for a limited eBay or store lookup
    source = Column(String(10), nullable=False)  # ebay | store: who was asked, match or not
    # Hash of what the seller typed. If the item no longer matches, this row says nothing about it.
    fingerprint = Column(String(40), nullable=False, index=True)
    matched_title = Column(String(255), nullable=True)
    matched_image = Column(String(1000), nullable=True)
    options = Column(JSON, nullable=True)  # ask: the products to choose from, with their prices
    # What the seller picked. Kept across refreshes so nobody is asked twice.
    chosen_title = Column(String(255), nullable=True)
    chosen_ean = Column(String(14), nullable=True)
    chosen_ref = Column(String(200), nullable=True)
    photo_key = Column(String(40), nullable=True)  # the photo we looked at
    known_photo = Column(String(40), nullable=True)  # what we recognised it as
    checked_at = Column(DateTime(timezone=True), nullable=False)
    # The item's updated_at when last looked at, so untouched items are skipped cheaply.
    item_updated_at = Column(DateTime(timezone=True), nullable=False)

    @property
    def source_name(self):
        """Short name of where the price came from."""
        if self.ref and self.ref.startswith("brand:"):
            return self.sources[0]["name"] if self.sources else None
        if self.ref:
            return "StockX" if self.ref.startswith("stockx:") else "TCGplayer"
        return {"store": "US stores", "active_asks": "eBay asking prices", "sold": "eBay sales"}.get(self.kind)


class BrandCatalog(Base):
    __tablename__ = "brand_catalogs"

    key = Column(String(20), primary_key=True)
    loaded_at = Column(DateTime(timezone=True), nullable=False)
    data = Column(LargeBinary, nullable=False)


class KnownPhoto(Base):
    """A product photo we have already identified. Shared by all sellers: it says nothing about who had it."""
    __tablename__ = "known_photos"

    id = Column(String(40), primary_key=True)
    look = Column(LargeBinary, nullable=False)  # known_photos.look(): a tiny color grid, not the picture
    typed = Column(String(40), nullable=True)  # hash of the name it was typed under, to tell shared pictures apart
    certainty = Column(String(10), nullable=False)  # sure | likely | described
    name = Column(String(255), nullable=False)
    brand = Column(String(100), nullable=True)
    price = Column(Numeric(10, 2), nullable=True)
    source = Column(String(80), nullable=True)
    url = Column(String(1000), nullable=True)
    image = Column(String(1000), nullable=True)
    priced_on = Column(Date, nullable=True)
    learned_at = Column(DateTime(timezone=True), nullable=False)
