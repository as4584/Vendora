"""Specialist catalogs inside the sweep, and showing the seller where a price came from."""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.models.estimate import ItemEstimate
from app.models.inventory import InventoryItem
from app.services import brand_stores, estimates
from app.services.price_types import Found, LookupFailed, Option, Source
from app.services.product_match import Product

brand_lookup = brand_stores.look_up
INV = "/api/v1/inventory"
CARD = Found("ok", "market", *[Decimal("305.08")] * 3, 1, "Charizard ex 199", "https://img/c.png", "pokemon:sv03.5-199:holofoil",
             (Source("TCGplayer market price", Decimal("305.08"), "https://www.tcgplayer.com/product/1", "2026-12-25"),))
PAIR = Found("ask", options=(Option("pokemon:a-1:normal", "Pikachu", Decimal("1")), Option("pokemon:a-1:holofoil", "Pikachu holo", Decimal("9"))))


@pytest.fixture(autouse=True)
def world(monkeypatch):
    """What each price source says about an item name."""
    say = type("World", (), {"cards": {}, "stockx": {}, "refs": {}, "stores": {}, "brands": {}, "asked": []})()

    def reply(table, key):
        found = table.get(key)
        if isinstance(found, Exception):
            raise found
        return found

    async def cards(item):
        return reply(say.cards, item.name)

    async def stockx(_db, _user, item):
        return reply(say.stockx, item.name)

    async def price(ref):
        return reply(say.refs, ref)

    async def stockx_price(_db, _user, ref, _title):
        return reply(say.refs, ref)

    async def brands(item):
        return reply(say.brands, item.name)

    monkeypatch.setattr(estimates.brand_stores, "look_up", brands)

    async def stores(_path, params):
        say.asked.append(params.get("s") or params.get("upc"))
        return reply(say.stores, say.asked[-1]) or []

    monkeypatch.setattr(estimates.card_catalogs, "look_up", cards)
    monkeypatch.setattr(estimates.card_catalogs, "price", price)
    monkeypatch.setattr(estimates.stockx_prices, "look_up", stockx)
    monkeypatch.setattr(estimates.stockx_prices, "price", stockx_price)
    monkeypatch.setattr(estimates, "_ask_store", stores)
    monkeypatch.setattr(estimates, "current_source", lambda: "store")
    monkeypatch.setattr(estimates, "_paused_until", None)
    monkeypatch.setattr(estimates, "_later", {})
    return say


def add(db, user, name, **kw):
    item = InventoryItem(user_id=user.id, name=name, quantity=1, **kw)
    db.add(item)
    db.commit()
    return item


def run(db):
    db.commit()
    return asyncio.run(estimates.run_due(db))


def product(title="Nike Pegasus 40", *prices):
    prices = prices or (100, 110)
    offers = tuple(Source(f"Store {i}", Decimal(p), f"http://shop/{i}", "2026-12-20") for i, p in enumerate(prices))
    return Product(title, tuple((s.name, s.price) for s in offers), sources=offers)


def age(db, item):
    db.get(ItemEstimate, item.id).checked_at = datetime.now(timezone.utc) - timedelta(days=15)
    db.commit()


def test_cards_never_wait_behind_store_lookups(db, test_user, world, client, auth_headers):
    for i in range(4):
        add(db, test_user, f"Nike Pegasus {i + 30}")
    card = add(db, test_user, "charizard ex 199/165")
    world.cards[card.name] = CARD
    assert run(db) == 1
    got = client.get(f"{INV}/{card.id}", headers=auth_headers).json()["estimate"]
    assert (got["value"], got["kind"], got["source_name"]) == ("305.08", "market", "TCGplayer")
    assert got["sources"] == [{"name": "TCGplayer market price", "price": "305.08",
                               "url": "https://www.tcgplayer.com/product/1", "date": "2026-12-25"}]


def test_store_prices_show_every_store_but_not_the_wild_one(db, test_user, world, client, auth_headers):
    item = add(db, test_user, "Nike Pegasus 40")
    world.stores["nike pegasus 40"] = [product("Nike Pegasus 40", 100, 110, 990)]
    run(db)
    got = client.get(f"{INV}/{item.id}", headers=auth_headers).json()["estimate"]
    assert got["source_name"] == "US stores"
    assert [(s["name"], s["price"], s["url"]) for s in got["sources"]] == [
        ("Store 0", "100.00", "https://shop/0"), ("Store 1", "110.00", "https://shop/1")]


def test_hint_stops_the_search_and_is_shown(db, test_user, world, client, auth_headers):
    shoe = add(db, test_user, "Jordan 1 Chicago")
    vague = add(db, test_user, "blue one")
    used = add(db, test_user, "Nike Pegasus 40", condition="used")
    world.stockx[shoe.name] = Found(hint="Add the size to see what it sells for")
    assert run(db) == 0
    hints = [client.get(f"{INV}/{i.id}", headers=auth_headers).json()["estimate_hint"] for i in (shoe, vague, used)]
    assert hints == ["Add the size to see what it sells for", estimates.HINT_NAME, estimates.HINT_USED]


def answer(client, headers, item, index):
    options = client.get(f"{INV}/{item.id}", headers=headers).json()["estimate_options"]
    return client.post(f"{INV}/{item.id}/estimate/answer", json={"option_id": options[index]["id"]}, headers=headers)


def test_choosing_a_card_prices_exactly_that_one_now_and_later(db, test_user, world, client, auth_headers):
    item = add(db, test_user, "pikachu 25")
    world.cards[item.name] = PAIR
    run(db)
    world.refs["pokemon:a-1:holofoil"] = CARD
    got = answer(client, auth_headers, item, 1).json()
    assert got["estimate"]["value"] == "305.08" and got["estimate_options"] is None
    age(db, item)
    world.refs["pokemon:a-1:holofoil"] = Found(**{**vars(CARD), "value": Decimal(400), "high": Decimal(400)})
    run(db)
    row = db.get(ItemEstimate, item.id, populate_existing=True)
    assert (row.value, row.chosen_title) == (400, "Pikachu holo")


def test_choice_is_kept_when_the_price_site_is_down(db, test_user, world, client, auth_headers):
    item = add(db, test_user, "pikachu 25")
    world.cards[item.name] = PAIR
    run(db)
    world.refs["pokemon:a-1:normal"] = LookupFailed(503, "tcgdex")
    got = answer(client, auth_headers, item, 0)
    assert got.status_code == 200 and got.json()["estimate"] is None and got.json()["estimate_options"] is None
    world.refs["pokemon:a-1:normal"] = CARD
    run(db)
    assert db.get(ItemEstimate, item.id, populate_existing=True).value == Decimal("305.08")


def test_one_broken_catalog_does_not_stop_the_rest(db, test_user, world):
    broken = add(db, test_user, "umbreon 1/2")
    fine = add(db, test_user, "charizard ex 199/165")
    world.cards.update({broken.name: LookupFailed(500, "tcgdex"), fine.name: CARD})
    run(db)
    assert db.get(ItemEstimate, broken.id).hint == estimates.HINT_LATER and db.get(ItemEstimate, fine.id).status == "ok"
    world.cards[broken.name] = CARD
    run(db)
    assert db.get(ItemEstimate, broken.id).status == "no_match"  # gives the site an hour
    estimates._later.clear()
    run(db)
    assert db.get(ItemEstimate, broken.id).status == "ok"


def test_old_estimate_stays_until_the_new_one_arrives(db, test_user, world, client, auth_headers):
    item = add(db, test_user, "Nike Pegasus 40")
    world.stores["nike pegasus 40"] = [product()]
    run(db)
    age(db, item)
    world.stores["nike pegasus 40"] = LookupFailed(429, "store")
    run(db)
    assert client.get(f"{INV}/{item.id}", headers=auth_headers).json()["estimate"]["value"] == "105.00"


def test_sellers_share_public_prices_but_not_choices(db, test_user, second_user, world):
    first, second = add(db, test_user, "Nike Pegasus 40"), add(db, second_user, "Nike Pegasus 40")
    world.stores["nike pegasus 40"] = [product()]
    assert run(db) + run(db) == 1
    assert db.get(ItemEstimate, second.id).value == db.get(ItemEstimate, first.id).value == 105
    assert db.get(ItemEstimate, second.id).user_id == second_user.id
    # One seller saying "not this item" says nothing about the other's.
    asyncio.run(estimates.answer(db, first, None))
    assert db.get(ItemEstimate, second.id, populate_existing=True).status == "ok"


@pytest.mark.parametrize("confirm", [True, False])
def test_answer_wins_while_copying_a_public_price(db, test_user, second_user, confirm):
    mine = add(db, test_user, "Moonbeam 13")
    other = add(db, second_user, mine.name)
    print_ = estimates.fingerprint(mine)
    option = estimates._option(product("Moonbeam 13 Pro", 600), "store")
    estimates._save(db, mine.id, print_, "store", estimates._columns(Found("ask"), [option]), None)
    estimates._save(db, mine.id, print_, "store", None, None)  # still showing the question while queued
    public = estimates._priced([product(other.name, 400, 400)], "store", 2)
    estimates._save(db, other.id, print_, "store", estimates._columns(public), None)
    assert mine.id in estimates._queued(db, 50)
    assert asyncio.run(estimates.answer(db, mine, option["id"] if confirm else None))
    estimates._copy_from_twin(db, mine, print_, "store", datetime.now(timezone.utc), any_seller=True)
    got = row_of(db, mine)
    if confirm:
        assert (got.chosen_title, got.value) == ("Moonbeam 13 Pro", 600)
    else:
        assert got.status == "dismissed" and got.value is None


def test_stockx_prices_stay_with_the_seller_who_connected_it(db, test_user, second_user, world, monkeypatch):
    first, second = add(db, test_user, "Jordan 1 Chicago"), add(db, second_user, "Jordan 1 Chicago")

    async def only_first(_db, user_id, _item):
        return Found(**{**vars(CARD), "ref": "stockx:p:v"}) if user_id == first.user_id else None

    monkeypatch.setattr(estimates.stockx_prices, "look_up", only_first)
    run(db)
    assert db.get(ItemEstimate, first.id).source_name == "StockX"
    assert db.get(ItemEstimate, second.id).value is None


def test_connecting_stockx_looks_at_everything_again(db, test_user, world):
    shoe, no = add(db, test_user, "Jordan 1 Chicago"), add(db, test_user, "Nike Pegasus 40")
    world.stores["nike pegasus 40"] = [product()]
    run(db), run(db)
    asyncio.run(estimates.answer(db, no, None))
    world.stockx[shoe.name] = Found(**{**vars(CARD), "ref": "stockx:p:v"})
    estimates.recheck(db, test_user.id)
    run(db)
    assert db.get(ItemEstimate, shoe.id, populate_existing=True).source_name == "StockX"
    assert db.get(ItemEstimate, no.id, populate_existing=True).status == "dismissed"


@pytest.mark.parametrize("bad", [
    {"value": None}, {"low": Decimal(0)}, {"low": Decimal(900)}, {"high": Decimal("1e12")}, {"status": "ask"},
])
def test_nonsense_from_a_source_is_never_shown(db, test_user, world, bad):
    item = add(db, test_user, "charizard ex 199/165")
    world.cards[item.name] = Found(**{**vars(CARD), **bad})
    run(db)
    assert db.get(ItemEstimate, item.id).status == "no_match"


@pytest.mark.parametrize("tab, brand", [
    ("SP5DER", "SP5DER"), ("ESSENTIALS Wholesale ", "ESSENTIALS"), ("BAPE ZIPS/Shorts", "BAPE"), ("CHEAP VALE", "VALE"),
    ("Baby Clothes", None), ("March stock 2026", None), ("", None), (None, None), (7, None),
])
def test_spreadsheet_tab_gives_the_brand(tab, brand):
    assert estimates._brand(InventoryItem(name="LEMON HOODIE", custom_attributes={"sheet_tab": tab})) == brand
    assert estimates._brand(InventoryItem(name="x", custom_attributes={"sheet_tab": tab, "brand": "Alo"})) == "Alo"


@pytest.mark.parametrize("name, tab", [("Mesh Jersey Pink", "Chrome Hearts 1:1"), ("Sky Blue Hoodie (Old Batch)", "x"), ("Replica watch", "")])
def test_replicas_never_get_the_price_of_the_real_thing(db, test_user, world, client, auth_headers, name, tab):
    item = add(db, test_user, name, custom_attributes={"sheet_tab": tab})
    world.cards[name] = CARD
    assert run(db) == 0
    got = client.get(f"{INV}/{item.id}", headers=auth_headers).json()
    assert got["estimate"] is None and got["estimate_hint"] == estimates.HINT_REPLICA


def test_import_remembers_the_tab():
    import io

    from openpyxl import Workbook

    from app.services.spreadsheet_import import parse_inventory_rows, rows_from_bytes

    book = Workbook()
    book.active.title = "SP5DER"
    for row in (["LEMON HOODIE", "Total", 3], [None, "Size", "QTY"], [None, "S", 1], [None, "M", 2]):
        book.active.append(row)
    other = book.create_sheet("Sheet2")
    other.append(["Product Name", "Qty", "SKU"])
    other.append(["Lamp", 1, "A1"])
    file = io.BytesIO()
    book.save(file)
    rows = parse_inventory_rows(rows_from_bytes(file.getvalue(), "xlsx"))
    tabs = {r.payload["name"]: (r.payload.get("custom_attributes") or {}).get("sheet_tab") for r in rows}
    assert tabs == {"LEMON HOODIE": "SP5DER", "Lamp": None}


def test_a_good_name_without_a_price_is_not_called_a_bad_name(db, test_user, world):
    item = add(db, test_user, "Jordan 1 Chicago")
    run(db)
    assert db.get(ItemEstimate, item.id).hint == estimates.HINT_NOT_FOUND


@pytest.mark.parametrize("tab,fake", [("Chrome Hearts 11", True), ("Chrome Hearts 1:1", True), ("Jordan 11", False),
                                      ("iPhone 11", False), ("SP5DER", False)])
def test_excel_drops_the_colon_from_replica_tabs(tab, fake):
    item = InventoryItem(name="Mesh Jersey Pink", custom_attributes={"sheet_tab": tab})
    assert estimates._is_replica(item) is fake


STOCKX = Found(**{**vars(CARD), "ref": "stockx:p:v"})
STORE = Found(**{**vars(CARD), "ref": "brand:alo:tee:1", "kind": "retail"})
QUESTION = Found("ask", options=(Option("stockx:p:all", "Alo Tee Black"), Option("stockx:q:all", "Alo Tee White")))
LOADING = estimates.brand_stores.StillLoading(503, "store")
DOWN = LookupFailed(503, "StockX")


def row_of(db, item):
    return db.get(ItemEstimate, item.id, populate_existing=True)


@pytest.mark.parametrize("stockx,brand,status,ref", [
    (STOCKX, STORE, "ok", "stockx:p:v"), (QUESTION, STORE, "ok", "brand:alo:tee:1"), (DOWN, STORE, "ok", "brand:alo:tee:1"),
    (STOCKX, LookupFailed(429, "alo"), "ok", "stockx:p:v"), (QUESTION, LookupFailed(429, "alo"), "ask", None),
    (Found(hint="This is X"), None, "no_match", None), (Found(hint="This is X"), LookupFailed(429, "alo"), "no_match", None),
])
def test_one_source_failing_never_loses_what_the_other_knows(db, test_user, world, stockx, brand, status, ref):
    item = add(db, test_user, "Alo Tee")
    world.stockx[item.name], world.brands[item.name] = stockx, brand
    run(db)
    row = row_of(db, item)
    assert (row.status, row.ref) == (status, ref)
    assert status != "no_match" or row.hint == "This is X"


def test_no_stockx_requests_are_spent_while_the_brand_store_loads(db, test_user, world, monkeypatch):
    item, asked = add(db, test_user, "Alo Tee"), []

    async def stockx(*_args):
        asked.append(1)
        return QUESTION

    monkeypatch.setattr(estimates.stockx_prices, "look_up", stockx)
    world.brands[item.name] = LOADING
    run(db), run(db)
    assert not asked and row_of(db, item).hint == estimates.HINT_LATER
    world.brands[item.name] = None
    run(db)
    assert row_of(db, item).status == "ask"


def test_failures_of_one_seller_do_not_stop_the_round(db, test_user, second_user, world):
    bad = [add(db, test_user, f"Jordan {i}") for i in range(2, 7)]
    good = add(db, second_user, "charizard ex 199/165")
    for item in bad:
        item.created_at = datetime.now(timezone.utc) - timedelta(days=1)
        world.stockx[item.name] = DOWN
    also_mine = add(db, test_user, "pikachu 25")
    world.cards.update({good.name: CARD, also_mine.name: CARD})
    run(db)
    assert row_of(db, good).status == row_of(db, also_mine).status == "ok"
    assert {row_of(db, i).hint for i in bad} == {estimates.HINT_LATER}


@pytest.mark.parametrize("bad", [
    {"value": Decimal("NaN")}, {"low": Decimal("sNaN")}, {"high": Decimal("Infinity")}, {"matched_title": "a\x00b"},
    {"sources": (Source("x", Decimal("Infinity")),)},
])
def test_a_poisonous_answer_does_not_stop_the_sweep(db, test_user, world, bad):
    item, fine = add(db, test_user, "charizard ex 199/165"), add(db, test_user, "pikachu 25")
    item.created_at = datetime.now(timezone.utc) - timedelta(days=1)
    world.cards.update({item.name: Found(**{**vars(CARD), **bad}), fine.name: CARD})
    run(db)
    assert row_of(db, fine).status == "ok"
    row = row_of(db, item)
    assert row.status == "no_match" and row.hint


def test_no_answer_always_comes_with_an_explanation(db, test_user, world, client, auth_headers, monkeypatch):
    item = add(db, test_user, "Nike Pegasus 40")
    world.stores["nike pegasus 40"] = [product("Nike Pegasus 40", 100)]  # one store is too few
    run(db)
    assert client.get(f"{INV}/{item.id}", headers=auth_headers).json()["estimate_hint"] == estimates.HINT_NOT_FOUND
    # A seller who could connect StockX is told that it helps, until they have.
    stockx = estimates.stockx_prices.stockx_service
    monkeypatch.setattr(stockx, "is_configured", lambda: True)
    assert client.get(f"{INV}/{item.id}", headers=auth_headers).json()["estimate_hint"] == estimates.HINT_CONNECT
    monkeypatch.setattr(stockx, "is_connected", lambda _db, _user: True)
    assert client.get(f"{INV}/{item.id}", headers=auth_headers).json()["estimate_hint"] == estimates.HINT_NOT_FOUND


def test_what_stockx_told_one_seller_is_not_repeated_to_another(db, test_user, second_user, world, monkeypatch):
    first, second = add(db, test_user, "Nike Pegasus 40"), add(db, second_user, "Nike Pegasus 40")

    async def only_first(_db, user_id, _item):
        return Found(hint="This is Nike Pegasus 40 Volt, but StockX has no price") if user_id == test_user.id else None

    monkeypatch.setattr(estimates.stockx_prices, "look_up", only_first)
    world.stores["nike pegasus 40"] = [product()]
    run(db)
    assert "StockX" in row_of(db, first).hint
    assert row_of(db, second).value == 105


def test_choice_comes_back_after_connecting_stockx_again(db, test_user, world, client, auth_headers):
    item = add(db, test_user, "Alo Tee")
    world.stockx[item.name] = QUESTION
    run(db)
    world.refs["stockx:q:all"] = Found(hint="Connect StockX again")
    answer(client, auth_headers, item, 1)
    assert client.get(f"{INV}/{item.id}", headers=auth_headers).json()["estimate_hint"] == "Connect StockX again"
    world.refs["stockx:q:all"] = STOCKX
    estimates.recheck(db, test_user.id)
    run(db)
    row = row_of(db, item)
    assert (row.status, row.chosen_ref) == ("ok", "stockx:q:all")


def test_a_price_fetched_for_the_answer_carries_todays_date(db, test_user, world, client, auth_headers):
    item = add(db, test_user, "pikachu 25")
    world.cards[item.name] = PAIR
    run(db)
    db.get(ItemEstimate, item.id).checked_at = datetime.now(timezone.utc) - timedelta(days=13)
    db.commit()
    world.refs["pokemon:a-1:normal"] = CARD
    answer(client, auth_headers, item, 0)
    assert datetime.now(timezone.utc) - row_of(db, item).checked_at < timedelta(minutes=1)


def test_the_seller_is_told_the_price_is_coming(db, test_user, world, client, auth_headers):
    item = add(db, test_user, "pikachu 25")
    world.cards[item.name] = PAIR
    run(db)
    world.refs["pokemon:a-1:normal"] = LookupFailed(503, "tcgdex")
    assert answer(client, auth_headers, item, 0).json()["estimate_hint"] == estimates.HINT_LATER


@pytest.mark.parametrize("condition,wanted", [("Good", "used"), ("fair", "used"), ("Very Good", "used"), ("poor", "used"),
                                              ("New", "New"), ("Near Mint", "Near Mint"), (None, None)])
def test_worn_items_are_not_priced_as_new(condition, wanted):
    assert estimates._facts(InventoryItem(name="Jordan 1 Chicago", condition=condition)).condition == wanted


def test_a_sku_we_made_up_is_not_searched():
    assert estimates._facts(InventoryItem(name="Tee", sku="TEE-00123", generated_sku="TEE-00123")).sku is None
    assert estimates._facts(InventoryItem(name="Tee", sku="DZ5485-612")).sku == "DZ5485-612"


def test_ebay_prices_carry_the_day_they_were_read(monkeypatch):
    async def comps(_query, **_kw):
        return {"kind": "active_asks", "items": [{"title": "Nike Pegasus 40", "price": "90"}]}

    monkeypatch.setattr(estimates.ebay_listing, "fetch_comps", comps)
    _kind, products = asyncio.run(estimates._ask_ebay("nike pegasus 40", None))
    assert products[0].sources[0].date == datetime.now(timezone.utc).date().isoformat()


def test_waiting_items_say_so(db, test_user, world, client, auth_headers):
    item = add(db, test_user, "Ninja BL610 Blender")
    db.merge(estimates.ItemEstimate(item_id=item.id, user_id=item.user_id, fingerprint=estimates.fingerprint(item),
                                    source="stores", queued=True, status="no_match", listing_count=0,
                                    checked_at=estimates.LONG_AGO, item_updated_at=item.updated_at))
    db.commit()
    db.refresh(item)
    assert "still looking" in item.estimate_hint


def test_sweep_saves_and_restores_brand_prices(db, test_user, monkeypatch):
    import httpx

    stores = brand_stores
    monkeypatch.setattr(stores, "look_up", brand_lookup)
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *")
        row = dict(title="Moon Hoodie", handle="moon", variants=[dict(id=1, price="120")])
        return httpx.Response(200, json={"products": [row] if request.url.params["page"] == "1" else []})

    monkeypatch.setattr(stores, "_stores", {})
    monkeypatch.setattr(stores, "client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    monkeypatch.setattr(stores, "PAGES_AT_ONCE", 2)
    monkeypatch.setattr(stores, "INTERVAL", 0)
    add(db, test_user, "Alo Moon Hoodie")
    run(db)
    assert db.get(stores.BrandCatalog, "alo") is not None
    stores._stores.clear()
    requests.clear()
    add(db, test_user, "Alo Moon Hoodie Black")
    run(db)
    assert stores._stores["alo"].styles and not requests
