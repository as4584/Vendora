"""Phone photos must not make lists slow: 50 items is one quick download, not 100 MB."""
import base64
import io
import random

import pytest
from PIL import Image
from sqlalchemy import event

from app.models.inventory import InventoryItem
from app.services import photos

URL = "/api/v1/inventory"


def phone_photo(size=(1800, 1350), turned=False):
    """Noise compresses badly, like a real busy photo."""
    noise = Image.frombytes("RGB", (450, 338), random.Random(1).randbytes(450 * 338 * 3)).resize(size)
    out, exif = io.BytesIO(), Image.Exif()
    if turned:
        exif[0x0112] = 6
    noise.save(out, "JPEG", quality=95, exif=exif)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


def opened(url):
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))


def test_a_phone_photo_is_kept_sharp_but_small():
    big = phone_photo(turned=True)
    kept = photos.shrink(big)
    assert len(big) > photos.KEEP and len(kept) < len(big)
    assert opened(kept).size == (900, 1200)  # and the right way up
    assert max(opened(photos.thumb(kept)).size) == photos.THUMB_PX
    clear = io.BytesIO()
    Image.new("RGBA", (900, 900), (0, 0, 0, 0)).save(clear, "PNG")
    assert opened(photos.thumb("data:image/png;base64," + base64.b64encode(clear.getvalue()).decode())).getpixel((5, 5))[0] > 250


@pytest.mark.parametrize("value,little", [
    (None, None), ("", None), ("https://img.test/a.jpg", "https://img.test/a.jpg"), ("javascript:alert(1)", None),
    ("data:image/png;base64,AAAA", None), ("data:image/heic;base64," + "A" * (photos.KEEP + 4), None),
])
def test_links_and_unreadable_pictures_are_left_alone(value, little):
    assert (photos.shrink(value), photos.thumb(value)) == (value, little)


def test_lists_send_the_little_copy_and_the_item_the_real_one(client, auth_headers, db, test_user, engine_reads):
    photo = phone_photo()
    for i in range(3):
        made = client.post(URL, headers=auth_headers, json={"name": f"Blue lamp {i}", "quantity": 1}).json()
        saved = client.patch(f"{URL}/{made['id']}/photos", headers=auth_headers, json={"photo_front": photo, "photo_back": photo})
        assert saved.status_code == 200
    for params in ({}, {"q": "blue lamp"}):
        engine_reads.clear()
        rows = client.get(URL, headers=auth_headers, params=params).json()["items"]
        assert len(rows) == 3
        assert all(len(r["photo_front_url"]) < 80_000 and r["photo_back_url"] is None for r in rows)
        assert not any("photo_front_url" in sql for sql in engine_reads)
        assert sum("photo_thumb" in sql for sql in engine_reads) == 1
    full = client.get(f"{URL}/{made['id']}", headers=auth_headers).json()
    assert len(full["photo_front_url"]) > len(rows[0]["photo_front_url"]) and full["photo_back_url"]


def test_the_little_copy_follows_the_photo(db, test_user):
    item = InventoryItem(user_id=test_user.id, name="Lamp", photo_back_url="https://img.test/back.jpg")
    assert item.photo_thumb == "https://img.test/back.jpg"
    item.photo_front_url = "https://img.test/front.jpg"
    item.photo_back_url = "https://img.test/other.jpg"
    assert item.photo_thumb == "https://img.test/front.jpg"
    item.photo_front_url = None
    assert item.photo_thumb == "https://img.test/other.jpg"


def test_old_photos_are_shrunk_once(db, test_user, monkeypatch, capsys):
    from scripts import shrink_photos
    item = InventoryItem(user_id=test_user.id, name="Old", status="in_stock")
    db.add(item)
    db.commit()
    photo = phone_photo()
    db.query(InventoryItem).filter_by(id=item.id).update({"photo_front_url": photo, "photo_thumb": photo})
    db.commit()
    monkeypatch.setattr(shrink_photos, "SessionLocal", lambda: db)
    shrink_photos.main()
    db.expire_all()
    assert len(item.photo_front_url) < len(photo) and len(item.photo_thumb) < 80_000


@pytest.fixture()
def engine_reads(db):
    seen = []

    def note(_conn, _cursor, statement, *_):
        if statement.startswith("SELECT"):
            seen.append(statement.split("FROM")[0])
    engine = db.get_bind().engine
    event.listen(engine, "before_cursor_execute", note)
    yield seen
    event.remove(engine, "before_cursor_execute", note)
