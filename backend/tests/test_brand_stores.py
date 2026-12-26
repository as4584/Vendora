import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.services import brand_stores as stores
from app.services.price_types import ItemFacts, LookupFailed


@pytest.fixture
def shop(monkeypatch):
    requests = []
    rows = []
    for path in Path(__file__).with_name("data").joinpath("brand_stores").glob("*.json"):
        rows.extend(json.loads(path.read_text()))

    def respond(request):
        assert request.headers["user-agent"] == "Resqlo/1.0"
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        assert request.url.path == "/products.json"
        return httpx.Response(200, json={"products": rows if request.url.params["page"] == "1" else []})

    factory = httpx.AsyncClient
    monkeypatch.setattr(stores, "client", lambda **kw: factory(transport=httpx.MockTransport(respond), **kw))
    monkeypatch.setattr(stores, "_stores", {})
    monkeypatch.setattr(stores, "INTERVAL", 0)
    monkeypatch.setattr(stores, "PAGES_AT_ONCE", 50)
    return rows, requests


def lookup(name, brand=None, **kw):
    return asyncio.run(stores.look_up(ItemFacts(name, brand, **kw)))


@pytest.mark.parametrize("brand,name", [
    ("ALO", "Accolade Staight Leg"), ("Alo", "Accolade straight leg icy sage"),
    ("Alo Yoga", "Accolade Crewneck Pullover"), ("Alo", "Accolad straight leg"),
    ("HELLSTAR", "Black Uniform Sweatpants"), (None, "Hellstar Uniform Sweatpant"),
    ("Vale Wholesale", "Passport Jacket White"), ("GALLERY", "Black G Patch Flare Sweatpants"),
    ("ESSENTIALS Wholesale", "Cropped Relaxed Panelled Hoodie Vanilla Heather Seal"),
    ("AMIRI", "Hollywood Label Regular Tee Walnut Brown"), ("Amiri", "Rib Skate T-Shirt Port"),
    ("BAPE ZIPS/Shorts", "ABC camo double shark full zip hoodie blue"),
    ("PURPLE BRAND", "Foil Rhinestone Cut Off Shorts"),
    ("SP5DER", "Evisu OG Web Seagull Hoodie Black"),
    ("DENIM TEAR", "Embossed Cotton Wreath Leather Parka Black"),
    (None, "Embossed Cotton Wreath Leather Parka Black"),
    ("Kith", "New Balance Plush Fleece Williams III Hoodie Black"),
])
def test_catalog(shop, brand, name):
    result = lookup(name, brand)
    if brand == "BAPE ZIPS/Shorts":
        assert result.status == "ask"
        return
    assert result.status == "ok" and result.kind == "retail"
    assert result.low == result.value == result.high > 0
    assert result.matched_image and result.sources[0].url.endswith(result.ref.split(":")[2])
    assert asyncio.run(stores.price(result.ref)) == result
    assert len(shop[1]) == 3


@pytest.mark.parametrize("brand,name", [
    (None, "Accolade Straight Leg"), ("Nike", "Cotton Wreath Hoodie"),
    ("ALO", "Accolade Straight Leg Navy"), ("ALO", "Accolade Straight Leg Shorts"),
    ("ALO", "Kids Accolade Straight Leg"), ("ALO", "Accolade Straight Leg FW20"),
    ("ALO", "Accolade Straight Leg CPFM"), ("ALO", "Accolade Straight Leg Offset"),
    ("ALO", "Accolade Straight Leg Levi's"), ("ALO", "Accolade Straight Leg Marvel"),
    ("ALO", "Hoodie Accolade Black $125"), ("ALO", "Straight Leg"),
    ("HELLSTAR", "Hellstar sweatpants red"), ("HELLSTAR", "Black Sweatpants"),
    ("SP5DER", "OG WEB HOODIE BLACK"), 
    ("GALLERY", "Black Flare Sweatpants"), ("AMIRI", "AMIRI #1"),
    ("Vale Wholesale", "Bling Tee\nCamel/Black"), ("BAPE ZIPS/Shorts", "CAMO FULL ZIP BLUE"),
    ("BAPE", "Womens ABC camo double shark full zip hoodie blue"),
    ("ESSENTIALS Wholesale", "Hoodie (FW20)\nOff-Black"), ("DENIM TEAR", "Mono Black Shorts"),
    ("Kith", "Plush Fleece Williams III Hoodie Black"), ("Alo", "Used Accolade Straight Leg"),
])
def test_no_substitution(shop, brand, name):
    """Never a price for something else. A question is fine."""
    found = lookup(name, brand)
    assert found is None or found.status == "ask"


@pytest.mark.parametrize("word", "1:1 rep reps replica UA batch AAA".split())
def test_replica(shop, word):
    assert lookup("P*NK V2 (New Batch)" if word == "batch" else word + " hoodie", "SP5DER").hint == (
        "We can only estimate authentic items.")
    assert not shop[1]


def test_sizes_and_sale(shop):
    rows, _ = shop
    rows[:] = [dict(title="Uniform Hoodie", handle="uniform", options=[{"name":"Size"}],
                    variants=[dict(id=1, option1="S", price="80", compare_at_price="120", available=False),
                              dict(id=2, option1="L", price="100")])]
    result = lookup("Uniform Hoodie", "Hellstar", size="S")
    assert result.value == 80 and result.ref.endswith(":1")
    assert asyncio.run(stores.price(result.ref)) == result
    assert asyncio.run(stores.price("brand:hellstar:uniform:3")) is None
    result = lookup("Uniform Hoodie", "Hellstar")
    assert (result.low, result.high) == (80, 100)


@pytest.fixture
def sweatpants(shop):
    variants = [dict(id=i * 2 + j, option1=color, option2=size, price=price)
                for i, color in enumerate("Black Blue Red White Pink".split())
                for j, (size, price) in enumerate((("S", "80"), ("L", "160")), 1)]
    shop[0][:] = [dict(title="Moon Sweatpants", handle="moon", options=[{"name": "Color"}, {"name": "Size"}],
                      variants=variants)]
    return variants


def test_line_choice_keeps_size(sweatpants):
    asked = lookup("Sweatpants", "Alo", size="S")
    choice, = asked.options
    assert choice.price == 80
    saved = asyncio.run(stores.price(choice.ref))
    assert saved.matched_title == choice.title == "Moon Sweatpants"
    assert saved.low == saved.value == saved.high == choice.price
    assert saved.ref == choice.ref

    sweatpants.reverse()
    for row in sweatpants:
        if row["option2"] == "S":
            row["price"] = "90"
    stores._stores.clear()
    assert asyncio.run(stores.price(saved.ref)).value == 90
    sweatpants[:] = [row for row in sweatpants if row["option2"] == "L"]
    stores._stores.clear()
    assert asyncio.run(stores.price(saved.ref)) is None


def test_old_line_choice_uses_item_size(sweatpants):
    ref = "brand:alo:moon:line"
    saved = asyncio.run(stores.price(ref, size="S"))
    assert saved.matched_title == "Moon Sweatpants" and saved.value == 80
    assert asyncio.run(stores.price(saved.ref)) == saved
    assert asyncio.run(stores.price(saved.ref, size="L")) is None
    assert asyncio.run(stores.price(ref, size="XL")) is None


@pytest.mark.parametrize("name,details", [
    ("Sweatpants", {"size": "XL"}), ("Moon Sweatpants", {"size": "XL"}),
    ("Moon Sweatpants", {"size": "S", "condition": "used"}),
])
def test_sweatpants_must_match(sweatpants, name, details):
    found = lookup(name, "Alo", **details)
    assert found is None


def test_colors(shop):
    rows, _ = shop
    rows[:] = [dict(title="Uniform Hoodie", handle="uniform", options=[{"name":"Color"}],
                    variants=[dict(id=i, option1=color, price=str(100*i))
                              for i, color in enumerate("Black Blue Red White Pink".split(), 1)])]
    result = lookup("Uniform Hoodie", "Hellstar")
    assert result.status == "ask" and len(result.options) == 4
    assert lookup("Uniform Hoodie", "Hellstar", color="Red").value == 300


def test_block(monkeypatch, shop):
    calls = []
    def block(request):
        calls.append(request)
        return httpx.Response(429)
    monkeypatch.setattr(stores, "client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(block)))
    for _ in range(2):
        with pytest.raises(LookupFailed):
            lookup("Uniform Hoodie", "Hellstar")
    assert len(calls) == 1



@pytest.mark.parametrize("name,title", [
    ("Uniform Hoodie", "CPFM Uniform Hoodie"),
    ("Uniform Hoodie", "Offset Uniform Hoodie"),
    ("Uniform Hoodie", "Levi's Uniform Hoodie"),
    ("Uniform Hoodie", "Marvel Uniform Hoodie"),
    ("Uniform Hoodie", "Uniform Hoodie FW20"),
    ("Uniform Hoodie SS23", "Uniform Hoodie FW20"),
    ("Uniform Hoodie FW20", "Uniform Hoodie"),
    ("Uniform Hoodie", "Kids Uniform Hoodie"),
    ("Uniform Hoodie", "Uniform Hoodie Gift Card"),
])
def test_missing_edition(shop, name, title):
    rows, _ = shop
    rows[:] = [dict(title=title, handle="uniform", variants=[dict(id=1, price="120")])]
    found = lookup(name, "Hellstar")
    assert found is None or found.status == "ask"


def test_robots_denial(monkeypatch, shop):
    calls = []
    def deny(request):
        calls.append(request)
        return httpx.Response(200, text="User-agent: *\nDisallow: /products.json")
    monkeypatch.setattr(stores, "client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(deny)))
    assert lookup("Uniform Hoodie", "Hellstar") is None
    assert len(calls) == 1


def test_refresh_and_limit(monkeypatch, shop):
    calls = []
    now = 0
    monkeypatch.setattr(stores.time, "monotonic", lambda: now)
    monkeypatch.setattr(stores, "PAGES_AT_ONCE", 50)

    def page(request):
        calls.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        return httpx.Response(200, json={"products": [dict(title="Uniform Hoodie", handle="uniform",
                                                          variants=[dict(id=1, price=str(100 + now))])]})

    monkeypatch.setattr(stores, "client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(page)))
    result = lookup("Uniform Hoodie", "Hellstar")
    assert len(calls) == 21
    now = 86399
    assert asyncio.run(stores.price(result.ref)).value == 100
    assert len(calls) == 21
    now = 86400
    assert asyncio.run(stores.price(result.ref)).value == 86500
    assert len(calls) == 42


async def test_refresh_across_event_loops(monkeypatch, sweatpants):
    item = ItemFacts("Moon Sweatpants", "Alo", size="S", color="Black")
    assert (await stores.look_up(item)).value == 80
    stores._stores["alo"].loaded = float("-inf")
    sweatpants[0]["price"] = "90"
    loop = asyncio.get_running_loop()
    release = asyncio.Event()
    load = stores._load
    loads = []

    async def paused(key, store):
        loads.append(key)
        await asyncio.wait_for(release.wait(), timeout=3)
        return await load(key, store)

    async def sweep():
        request = asyncio.create_task(stores.look_up(item))
        await asyncio.sleep(0)  # let the sweep join the waiting requests
        loop.call_soon_threadsafe(release.set)
        return await asyncio.wait_for(request, timeout=3)

    monkeypatch.setattr(stores, "_load", paused)
    requests = [asyncio.create_task(stores.look_up(item)) for _ in range(2)]
    await asyncio.sleep(0)  # one request is loading and the other is waiting
    requests.pop().cancel()  # a disconnected client must not cancel the sweep's wait
    requests.append(asyncio.to_thread(asyncio.run, sweep()))
    results = await asyncio.wait_for(asyncio.gather(*requests), timeout=5)
    assert [r.value for r in results] == [90, 90]
    assert loads == ["alo"]


def test_big_catalogs_load_over_several_sweeps(monkeypatch):
    """Asking for everything at once gets us turned away."""
    asked = []

    def reply(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        page = int(request.url.params["page"])
        asked.append(page)
        rows = [{"title": f"Accolade Hoodie {page}", "handle": f"h{page}", "vendor": "Alo",
                 "options": [], "variants": [{"id": page, "price": "120"}]}] if page <= 5 else []
        return httpx.Response(200, json={"products": rows})

    real = httpx.AsyncClient
    monkeypatch.setattr(stores, "client", lambda **kw: real(transport=httpx.MockTransport(reply), **kw))
    monkeypatch.setattr(stores, "INTERVAL", 0)
    monkeypatch.setattr(stores, "_stores", {})
    for _ in range(5):
        with pytest.raises(stores.StillLoading):
            asyncio.run(stores._catalog("alo"))
    assert len(asyncio.run(stores._catalog("alo")).styles) == 5
    assert asked == [1, 2, 3, 4, 5, 6]


def test_ua_can_be_under_armour():
    assert asyncio.run(stores.look_up(ItemFacts(name="UA fleece hoodie black"))) is None


def test_old_prices_keep_their_date_when_the_store_turns_us_away(monkeypatch, shop):
    found = lookup("Black Uniform Sweatpants", "Hellstar")
    store = stores._stores["hellstar"]
    store.loaded, store.day = float("-inf"), "2026-01-01"
    monkeypatch.setattr(stores, "client", lambda **kw: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(429))))
    again = asyncio.run(stores.price(found.ref))
    assert again.value == found.value and again.sources[0].date == "2026-01-01"


def test_mens_and_womens_are_told_apart_only_when_the_price_differs(shop):
    def hoodie(handle, kind, price):
        return dict(title="Accolade Hoodie - Black", handle=handle, product_type=kind, variants=[dict(id=handle, price=price)])

    shop[0][:] = [hoodie("m", "Mens Hoodie", "148"), hoodie("w", "Womens Hoodie", "148")]
    assert lookup("Hoodie Accolade Black $125", "ALO").value == 148
    stores._stores.clear()
    shop[0][1]["variants"][0]["price"] = "248"
    asked = lookup("Hoodie Accolade Black", "ALO")
    assert [(o.title, o.price) for o in asked.options] == [
        ("Accolade Hoodie - Black (men)", 148), ("Accolade Hoodie - Black (women)", 248)]


def test_an_unmentioned_collab_or_finish_is_a_question(shop):
    asked = lookup("OG Web Seagull Hoodie Black", "SP5DER")
    assert asked.status == "ask" and all("SEAGULL" in o.title for o in asked.options)


def test_nobody_types_the_season(shop):
    shop[0][:] = [dict(title="Web Hoodie Black", handle="w", tags=["FW24"], variants=[dict(id=1, price="200")])]
    assert lookup("web hoodie black sz M", "SP5DER").value == 200
    assert lookup("web hoodie black FW24", "SP5DER").value == 200
    assert lookup("web hoodie black FW21", "SP5DER") is None


def test_a_number_can_be_part_of_the_product(shop):
    shop[0][:] = [dict(title=f"Shark Sunglasses #{n}", handle=f"s{n}", variants=[dict(id=n, price=str(100 * n))]) for n in (1, 2)]
    assert lookup("shark sunglasses #2", "BAPE").value == 200
    shop[0][:] = [dict(title="Shark Hoodie", handle="s", variants=[dict(id=1, price="300")])]
    stores._stores.clear()
    assert lookup("shark hoodie #2", "BAPE").value == 300


def test_vintage_black_is_only_suggested_for_black(shop):
    shop[0][:] = [dict(title="Uniform Hoodie Vintage Black", handle="u", variants=[dict(id=1, price="120")])]
    assert [o.title for o in lookup("Uniform Hoodie Black", "Hellstar").options] == ["Uniform Hoodie Vintage Black"]


def test_a_word_left_out_is_a_question(shop):
    shop[0][:] = [dict(title="VENICE COURT SHORTS - GOLD", handle="v", variants=[dict(id=1, price="365")])]
    assert [o.title for o in lookup("Gold Venice Shorts", "GALLERY").options] == ["VENICE COURT SHORTS - GOLD"]


def test_hoodie_or_shorts_is_not_guessed(shop):
    shop[0][:] = [dict(title=f"OG LOGO {kind} - Black", handle=kind, variants=[dict(id=kind, price="200")])
                  for kind in ("HOODIE", "SWEATSHORT")]
    assert len(lookup("Black OG Logo", "SP5DER").options) == 2


# How a real warehouse sheet names a real catalog: numbering, plain color words, typos, missing words.
@pytest.mark.parametrize("typed,title,price", [
    ("Hoodie Accolade Black $125", "Accolade Hoodie - Black", 148),
    ("Cuffed Accolade Sweatpants Black #3", "Accolade Sweatpant - Black", 138),
    ("1/4 Zip Accolade Navy", "Accolade 1/4 Zip Pullover - Navy", 148),
    ("Full Zip Accolade Hoodie Grey", "Accolade Full Zip Hoodie - Athletic Heather Grey", 148),
    ("Hoodie Accolade Brown", "Accolade Hoodie - Espresso", 148),
    ("Cuffed Accolade Sweatpants Brown", "Accolade Sweatpant - Espresso", 138),
    ("Accolade Staight Leg", "Accolade Straight Leg Sweatpant", 138),
    ("Accolade Sweatpants Staight Leg Black #4", "Accolade Straight Leg Sweatpant - Black", 138),
])
def test_warehouse_names(shop, typed, title, price):
    rows, colors = [], {"Black": "Black", "Navy": "Blue", "Espresso": "Brown", "Athletic Heather Grey": "Grey"}
    for line, cost, about in (
        ("Accolade Hoodie", 148, "ribbing at the cuffs"), ("Accolade Full Zip Hoodie", 148, ""),
        ("Accolade 1/4 Zip Pullover", 148, ""), ("Accolade Sweatpant", 138, "elastic waistband and cuffs"),
        ("Accolade Straight Leg Sweatpant", 138, "straight-leg version"), ("Accolade Short", 78, ""),
        ("Washed Accolade Straight Leg Sweatpant", 168, ""),
    ):
        for color, group in colors.items():
            rows.append(dict(title=f"{line} - {color}", handle=f"{line}-{color}".replace(" ", "-").lower(), body_html=about,
                             tags=[f"ColorGroup:{group}"], options=[{"name": "Color"}, {"name": "Size"}],
                             variants=[dict(id=len(rows) + 1, option1=color, option2="M", price=str(cost))]))
    shop[0][:] = rows
    first = lookup(typed, "ALO")
    assert (first.status, first.matched_title, first.value) == ("ok", title, price)
    shop[0].reverse()  # the store may list them in any order
    stores._stores.clear()
    assert lookup(typed, "ALO") == first
    assert asyncio.run(stores.price(first.ref)).matched_title == title


def test_saved_catalog(db, shop, monkeypatch):
    from datetime import timedelta

    rows, requests = shop
    rows[:] = [dict(title="Moon Hoodie", handle="moon", variants=[dict(id=1, price="120")], unused="extra")]
    first = lookup("Moon Hoodie", "Alo")
    stores.save(db)
    saved = db.get(stores.BrandCatalog, "alo")
    assert "unused" not in json.loads(stores.gzip.decompress(saved.data))[0]
    stores._stores.clear()
    requests.clear()
    stores.restore(db)
    assert lookup("Moon Hoodie", "Alo") == first
    assert not requests

    saved = db.get(stores.BrandCatalog, "alo")
    saved.loaded_at -= timedelta(days=3)
    day = saved.loaded_at.date().isoformat()
    db.commit()
    stores._stores.clear()
    stores.restore(db)
    monkeypatch.setattr(stores, "PAGES_AT_ONCE", 1)
    rows[0]["variants"][0]["price"] = "150"
    old = lookup("Moon Hoodie", "Alo")
    assert old.value == 120 and old.sources[0].date == day
    assert lookup("Moon Hoodie", "Alo").value == 150


def test_damaged_catalog(db, shop):
    db.add(stores.BrandCatalog(key="alo", loaded_at=stores.datetime.now(stores.timezone.utc), data=b"broken"))
    db.commit()
    stores.restore(db)
    assert not stores._stores["alo"].styles
    assert lookup("Accolade Crewneck Pullover", "Alo").value > 0


def test_resume(db, shop, monkeypatch):
    asked = []

    def reply(request):
        assert not db.in_transaction()
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *")
        page = int(request.url.params["page"])
        asked.append(page)
        if asked == [1, 2, 3]:
            return httpx.Response(429, headers={"Retry-After": "123"})
        rows = [dict(title=f"Moon Hoodie {page}", handle=str(page), variants=[dict(id=page, price="120")])]
        return httpx.Response(200, json={"products": rows if page <= 3 else []})

    monkeypatch.setattr(stores, "client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(reply)))
    stores.restore(db)
    before = stores.time.monotonic()
    with pytest.raises(stores.LookupFailed) as limited:
        lookup("Moon Hoodie", "Alo")
    assert limited.value.status == 429 and not isinstance(limited.value, stores.StillLoading)  # StockX gets a try
    store = stores._stores["alo"]
    assert before + 123 <= store.next_request <= stores.time.monotonic() + 123
    assert not store.styles
    stores.save(db)
    assert db.get(stores.BrandCatalog, "alo") is None
    db.rollback()
    with pytest.raises(stores.LookupFailed):
        lookup("Moon Hoodie", "Alo")
    store.next_request = 0
    assert len(asyncio.run(stores._catalog("alo")).styles) == 3
    assert asked == [1, 2, 3, 3, 4]
    stores.save(db)
    assert len(json.loads(stores.gzip.decompress(db.get(stores.BrandCatalog, "alo").data))) == 3
