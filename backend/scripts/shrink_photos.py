"""Shrink photos saved before the app did it on its own. Safe to run again: python -m scripts.shrink_photos"""
from sqlalchemy import func, or_

from app.database import SessionLocal
from app.main import app  # noqa: F401 - loads every model
from app.models.inventory import InventoryItem
from app.services import photos

BIG_THUMB = 60_000


def main() -> None:
    db = SessionLocal()
    ids = [i for (i,) in db.query(InventoryItem.id).filter(or_(
        func.length(InventoryItem.photo_front_url) > photos.KEEP, func.length(InventoryItem.photo_back_url) > photos.KEEP,
        func.length(InventoryItem.photo_thumb) > BIG_THUMB))]
    before = after = 0
    for item_id in ids:
        front, back = db.query(InventoryItem.photo_front_url, InventoryItem.photo_back_url).filter_by(
            id=item_id).with_for_update().one()
        small = {"photo_front_url": photos.shrink(front), "photo_back_url": photos.shrink(back)}
        small["photo_thumb"] = photos.thumb(small["photo_front_url"] or small["photo_back_url"])
        db.query(InventoryItem).filter_by(id=item_id).update(small, synchronize_session=False)
        db.commit()
        before += len(front or "") + len(back or "")
        after += sum(len(v or "") for v in small.values())
    print(f"{len(ids)} items: {before / 1e6:.1f} MB to {after / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
