"""Recognising products by photo. All pictures and names here are made up."""
import asyncio
import base64
import io
import random
from decimal import Decimal

import pytest
from PIL import Image, ImageDraw

from app.models.estimate import ItemEstimate, KnownPhoto
from app.models.inventory import InventoryItem
from app.services import estimates, known_photos
from app.services.brand_stores import look_up as brand_lookup
from app.services.price_types import Found, LookupFailed, Option, Source
from scripts.learn_photos import learn

REAL = "Acme Rocket Hoodie Black"


def picture(seed=1, color="black"):
    rng, image = random.Random(seed), Image.new("RGB", (400, 480), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((80, 60, 320, 440), fill=color)
    for _ in range(6):
        x, y = rng.randint(90, 250), rng.randint(80, 380)
        draw.ellipse((x, y, x + 60, y + 50), fill=tuple(rng.randint(0, 255) for _ in range(3)))
    return image


def url(image, size=None, quality=90, kind="JPEG"):
    out = io.BytesIO()
    (image.resize(size) if size else image).save(out, kind, **({"quality": quality} if kind == "JPEG" else {}))
    return f"data:image/{kind.lower()};base64," + base64.b64encode(out.getvalue()).decode()


def entry(image, typed="rocket blk", certainty="sure", name=REAL, **more):
    return {"photo": url(image), "typed": typed, "certainty": certainty, "name": name, "brand": "Acme", "price": 120,
            "source": "Acme store", "url": "https://acme.test/rocket", "image": "https://acme.test/r.jpg", "priced_on": "2026-12-25", **more}


@pytest.fixture(autouse=True)
def world(monkeypatch):
    say = type("World", (), {"stockx": {}, "asked": [], "stores": []})()

    async def nothing(_item):
        return None

    async def stockx(_db, _user, item):
        say.asked.append(item.name)
        found = say.stockx.get(item.name)
        if isinstance(found, Exception):
            raise found
        return found

    async def stores(_path, params):
        say.stores.append(params)
        return []

    monkeypatch.setattr(estimates.card_catalogs, "look_up", nothing)
    monkeypatch.setattr(estimates.brand_stores, "look_up", nothing)
    monkeypatch.setattr(estimates.stockx_prices, "look_up", stockx)
    monkeypatch.setattr(estimates, "_ask_store", stores)
    monkeypatch.setattr(estimates, "current_source", lambda: "store")
    monkeypatch.setattr(estimates, "_paused_until", None)
    monkeypatch.setattr(estimates, "_later", {})
    known_photos._cache.clear()
    yield say
    known_photos._cache.clear()


@pytest.fixture
def add(db, test_user):
    def make(name, photo, **more):
        item = InventoryItem(user_id=test_user.id, name=name, quantity=2, status="in_stock", photo_front_url=photo, **more)
        db.add(item)
        db.commit()
        return item
    return make


def sweep(db):
    db.commit()
    asyncio.run(estimates.run_due(db))


def row(db, item):
    return db.get(ItemEstimate, item.id, populate_existing=True)


def test_a_known_photo_gives_the_real_name_and_a_sourced_price(db, add):
    learn(db, [entry(picture())])
    item = add("rocket blk", url(picture(), (250, 300), 60))  # smaller and saved again
    sweep(db)
    got = row(db, item)
    assert (got.status, got.value, got.matched_title) == ("ok", Decimal("120"), REAL)
    assert got.sources == [{"name": "Acme store", "price": "120.00", "url": "https://acme.test/rocket", "date": "2026-12-25"}]
    db.refresh(item)
    assert item.name == "rocket blk" and item.expected_sell_price is None and item.quantity == 2


def test_market_price_under_the_real_name_beats_the_listing(db, add, world):
    learn(db, [entry(picture())])
    world.stockx[REAL] = Found("ok", "market", *[Decimal("150")] * 3, 1, REAL, None, "stockx:1:all", (Source("StockX", Decimal("150")),))
    item = add("rocket blk", url(picture()))
    sweep(db)
    assert row(db, item).value == 150 and world.asked == [REAL]


def test_price_site_down_still_shows_the_listing_price(db, add, world):
    learn(db, [entry(picture())])
    world.stockx[REAL] = LookupFailed(500, "stockx")
    item = add("rocket blk", url(picture()))
    sweep(db)
    assert row(db, item).value == 120


def test_no_price_anywhere_names_it_and_failure_retries(db, add, world):
    learn(db, [entry(picture(), price=None)])
    item = add("rocket blk", url(picture()))
    sweep(db)
    assert row(db, item).status == "no_match" and REAL in row(db, item).hint
    world.stockx[REAL] = LookupFailed(500, "stockx")
    other = add("Rocket  BLK", url(picture()))
    sweep(db)
    assert row(db, other).hint == estimates.HINT_LATER


@pytest.mark.parametrize("typed", ["Rocket Hoodie White", "Something Else"])
def test_photo_and_typed_name_disagree_so_the_seller_is_asked(db, add, client, auth_headers, typed):
    learn(db, [entry(picture())])
    item = add(typed, url(picture()))
    sweep(db)
    got = row(db, item)
    assert got.status == "ask" and [o["title"] for o in got.options] == [REAL]
    resp = client.post(f"/api/v1/inventory/{item.id}/estimate/answer", json={"option_id": got.options[0]["id"]}, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    assert (row(db, item).status, row(db, item).value) == ("ok", Decimal("120"))


def test_likely_photo_is_offered_before_what_the_name_could_be(db, add, world):
    learn(db, [entry(picture(), certainty="likely")])
    world.stockx["rocket blk"] = Found("ask", options=(Option("stockx:2", "Acme Rocket Tee"), Option("stockx:3", REAL.upper())))
    item = add("rocket blk", url(picture()))
    sweep(db)
    assert [o["title"] for o in row(db, item).options] == [REAL, "Acme Rocket Tee"]


@pytest.mark.parametrize("price", [120, None])
def test_a_store_that_is_down_does_not_hide_the_listing_a_photo_matched(db, add, world, price):
    learn(db, [entry(picture(), certainty="likely", price=price)])
    world.stockx["rocket blk"] = LookupFailed(429, "brand store")
    item = add("rocket blk", url(picture()))
    sweep(db)
    if price:
        assert [(o["title"], o["price"]) for o in row(db, item).options] == [(REAL, "120.00")]
    else:
        assert row(db, item).status != "ask"  # a yes would lead nowhere: wait for the store


def test_unbranded_goods_get_a_description_and_no_price(db, add, world):
    learn(db, [entry(picture(), typed="Style 9", certainty="described", name="blue baby set, bear print", price=None)])
    item = add("Style 9", url(picture()))
    sweep(db)
    assert row(db, item).hint.startswith("Looks like: blue baby set, bear print") and row(db, item).value is None
    assert world.stores == []


def test_other_photos_and_the_same_design_in_another_color_are_not_recognised(db, add):
    learn(db, [entry(picture())])
    for photo in (url(picture(2)), url(picture(1, "navy")), "https://x.test/a.jpg", "data:image/png;base64,AAAA", None):
        assert known_photos.find(db, add("rocket blk", photo)) is None
    assert known_photos.find(db, add("rocket blk", url(picture()), upc="012345678905")) is None


def test_two_products_sharing_one_picture_go_by_the_typed_name(db, add):
    learn(db, [entry(picture(), "rocket pants"), entry(picture(), "web pants", name="Acme Web Pants Black")])
    assert known_photos.find(db, add("Web pants!", url(picture()))).name == "Acme Web Pants Black"
    assert known_photos.find(db, add("Acme black", url(picture()))).certainty == "likely"


def test_twins_by_name_do_not_share_a_photo_answer(db, add):
    learn(db, [entry(picture())])
    first = add("rocket blk", url(picture()))
    sweep(db)
    second = add("rocket blk", url(picture(5)))
    sweep(db)
    assert row(db, first).value == 120 and row(db, second).value is None


def test_a_new_photo_and_newly_learned_photos_are_looked_at_again(db, add):
    item = add("rocket blk", url(picture()))
    sweep(db)
    assert row(db, item).value is None
    assert learn(db, [entry(picture()), {**entry(picture()), "photo": "nope"}]) == 1
    sweep(db)
    assert row(db, item).value == 120
    item.photo_front_url = url(picture(7))
    sweep(db)
    assert row(db, item).value is None
    learn(db, [entry(picture(), price=99)])  # again: updated, not doubled
    assert [r.price for r in db.query(KnownPhoto)] == [99]


@pytest.mark.parametrize("replacement", ["other", "same", "unknown"])
def test_new_photo_reopens_only_a_different_product(db, add, replacement):
    other = "Acme Comet Pants Red"
    new = picture(2, "red" if replacement == "other" else "black")
    entries = [entry(picture(), certainty="likely")]
    if replacement != "unknown":
        entries.append(entry(new, name=other if replacement == "other" else REAL, price=45, certainty="likely"))
    learn(db, entries)
    item = add("rocket blk", url(picture()))
    sweep(db)
    assert asyncio.run(estimates.answer(db, item, row(db, item).options[0]["id"]))
    assert row(db, item).value == 120
    item.photo_front_url = url(new)
    sweep(db)
    got = row(db, item)
    assert got.photo_key == known_photos.key(item.photo_front_url)
    if replacement == "other":
        assert (got.status, got.chosen_title, got.chosen_ref, got.value) == ("ask", None, None, None)
        assert got.options[0]["title"] == other
        assert asyncio.run(estimates.answer(db, item, got.options[0]["id"]))
        assert row(db, item).value == 45
    else:
        assert (got.chosen_title, got.value) == (REAL, 120)


def test_used_in_name_survives_photo_recognition(db, add, monkeypatch):
    name = "Alo Moonbeam Hoodie"
    store = estimates.brand_stores._Store()
    store.index(estimates.brand_stores._styles("alo", [
        dict(title="Moonbeam Hoodie", handle="moonbeam", variants=[dict(id=1, price="148")]),
    ]))

    async def catalog(key):
        assert key == "alo"
        return store

    monkeypatch.setattr(estimates.brand_stores, "_catalog", catalog)
    monkeypatch.setattr(estimates.brand_stores, "look_up", brand_lookup)
    learn(db, [entry(picture(), typed="Used " + name, name=name, brand="Alo", price=148)])
    item = add("Used " + name, url(picture()))
    assert asyncio.run(brand_lookup(estimates._facts(item))) is None
    sweep(db)
    got = row(db, item)
    assert got.known_photo and got.value is None and got.status == "no_match"


def test_replicas_used_and_answered_items(db, add):
    learn(db, [entry(picture())])
    fake, worn = add("rocket blk 1:1", url(picture())), add("rocket blk", url(picture()), condition="Used - good")
    sweep(db)
    assert row(db, fake).hint == estimates.HINT_REPLICA and row(db, worn).value is None


def test_transparent_pictures_and_bad_certainty(db, add):
    learn(db, [entry(picture())])
    assert known_photos.find(db, add("rocket blk", url(picture().convert("RGBA"), kind="PNG"))).name == REAL
    assert known_photos.get(db, "photo:gone") is None
    with pytest.raises(ValueError):
        learn(db, [entry(picture(), certainty="maybe")])
