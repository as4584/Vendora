"""Teach the app which products some photos show.

    python -m scripts.learn_photos photos.json

The file is a list of {photo, typed, certainty, name, brand, price, source, url,
image, priced_on}, where photo is a data:image URL. It comes from a seller's
own sheet, so it is never committed. Only a tiny color grid of each photo is
stored. Running it again updates what was learned before.
"""
import hashlib
import json
import sys
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy.orm import Session

from app.models.estimate import ItemEstimate, KnownPhoto
from app.services import known_photos


def learn(db: Session, entries: list[dict]) -> int:
    learned, now = set(), datetime.now(timezone.utc)
    for entry in entries:
        if entry["certainty"] not in ("sure", "likely", "described"):
            raise ValueError(f"Unknown certainty {entry['certainty']!r}")
        look = known_photos.look_of(entry.get("photo"))
        if look is None:
            continue
        typed = known_photos.typed_key(entry["typed"]) if entry.get("typed") else None
        id_ = hashlib.sha1(look + (typed or "").encode(), usedforsecurity=False).hexdigest()
        db.merge(KnownPhoto(
            id=id_, look=look, typed=typed, certainty=entry["certainty"], name=entry["name"][:255], brand=entry.get("brand"),
            price=Decimal(str(entry["price"])) if entry.get("price") else None, source=entry.get("source"),
            url=entry.get("url"), image=entry.get("image"),
            priced_on=date.fromisoformat(entry["priced_on"]) if entry.get("priced_on") else None, learned_at=now,
        ))
        learned.add(id_)
    # Look again at everything we couldn't settle, except what the seller answered.
    db.query(ItemEstimate).filter(
        ItemEstimate.status.in_(["ask", "no_match"]), ItemEstimate.chosen_title.is_(None),
    ).update({"checked_at": datetime(2000, 1, 1, tzinfo=timezone.utc), "queued": False}, synchronize_session=False)
    db.commit()
    return len(learned)


if __name__ == "__main__":
    from app.database import SessionLocal

    with open(sys.argv[1], encoding="utf-8") as file, SessionLocal() as session:
        print(learn(session, json.load(file)), "photos learned")
