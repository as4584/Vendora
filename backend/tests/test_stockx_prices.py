from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException

from app.config import settings
from app.models.stockx import StockxToken
from app.security.token_encryption import decrypt_token, encrypt_token
from app.services import stockx
from app.services import stockx_prices as sx
from app.services.price_types import ItemFacts, LookupFailed
from app.services.stockx import StockxAPIError

pytestmark = pytest.mark.asyncio
TITLE = "Air Jordan 1 Chicago"
REF = "stockx:p:v"


@pytest.fixture
def api(monkeypatch):
    service = Mock()
    service.is_connected.return_value = True
    service.search = AsyncMock(return_value=[
        {"productId": "p", "title": TITLE, "styleId": "DZ5485-612"},
    ])
    service.get_variants = AsyncMock(return_value=[
        {"variantId": "other", "variantValue": "11"},
        {"variantId": "v", "variantValue": "10"},
    ])
    service.market_data = AsyncMock(return_value={
        "highest_bid": Decimal("100"), "lowest_ask": Decimal("121"),
    })
    monkeypatch.setattr(sx, "stockx_service", service)
    return service


@pytest.mark.parametrize("code", ["DZ5485-612", "dz5485 612", "DZ5485612"])
@pytest.mark.parametrize("field", ["name", "sku"])
async def test_style(api, code, field):
    item = ItemFacts(**{"name": "Sneakers", field: code}, size="10")
    result = await sx.look_up(None, 1, item)
    assert result.ref == REF
    assert (result.low, result.value, result.high) == (100, Decimal("110.50"), 121)
    assert result.sources[0].url == "https://stockx.com/search?s=DZ5485-612"


async def test_same_title_keeps_the_sellers_style(api):
    api.search.return_value = [
        {"productId": "a", "title": "Acme Runner", "styleId": "AB123"},
        {"productId": "b", "title": "Acme Runner", "styleId": "CD456"},
    ]
    api.market_data.side_effect = lambda db, user, pid, vid: _size(90, 110) if pid == "a" else _size(290, 310)
    found = await sx.look_up(None, 1, ItemFacts("Acme Runner AB123", size="10"))
    assert (found.ref, found.value) == ("stockx:a:v", 100)
    api.market_data.assert_awaited_once_with(None, 1, "a", "v")


@pytest.mark.parametrize("name", ["Acme Sprint", "Acme Sprint AB123", "Acme Sprint Blue AB123"])
@pytest.mark.parametrize("title,attrs", [
    ("Acme Sprint Blue", {}), ("Acme Sprint", {"colorway": "Blue"}), ("Acme Sprint", {"color": "Blue"}),
])
async def test_never_prices_a_different_color(api, name, title, attrs):
    api.search.return_value = [{"productId": "p", "title": title, "productAttributes": attrs, "styleId": "AB123"}]
    api.market_data.return_value = _size(140, 160)
    found = await sx.look_up(None, 1, ItemFacts(name, color="Red", size="10"))
    assert found is None or found.value is None
    api.market_data.assert_not_awaited()


async def test_color_picks_the_right_listing_with_the_same_title(api):
    api.search.return_value = [
        {"productId": "red", "title": "Acme Sprint", "productAttributes": {"colorway": "Varsity Red/Black"}},
        {"productId": "blue", "title": "Acme Sprint", "productAttributes": {"colorway": "Blue"}},
    ]
    found = await sx.look_up(None, 1, ItemFacts("Acme Sprint", color="red", size="10"))
    assert found.ref == "stockx:red:v"


async def test_exact_style_does_not_override_condition(api):
    api.search.return_value = [{"productId": "p", "title": "Acme Sprint", "styleId": "AB123", "condition": "Used"}]
    assert await sx.look_up(None, 1, ItemFacts("Acme Sprint AB123", condition="new", size="10")) is None
    api.market_data.assert_not_awaited()


@pytest.mark.parametrize("size", ["S", "M", "L", "XL", "XXL", "10W", "10Y", "10C", "US M 10.0"])
async def test_size(api, size):
    api.get_variants.return_value = [
        {"variantId": str(i), "variantValue": s}
        for i, s in enumerate(["10", "10W", "10Y", "10C", "S", "M", "L", "XL", "XXL"])
    ]
    result = await sx.look_up(None, 1, ItemFacts(TITLE, size=size))
    assert result.ref == "stockx:p:" + str(["10", "10W", "10Y", "10C", "S", "M", "L", "XL", "XXL"].index(
        "10" if size.startswith("US") else size))


async def test_missing_size(api):
    result = await sx.look_up(None, 1, ItemFacts(TITLE))
    assert result.hint == "Add the size to see what it sells for"
    api.market_data.assert_not_awaited()
    api.get_variants.return_value = [{"variantId": "v", "variantValue": "One Size"}]
    assert (await sx.look_up(None, 1, ItemFacts(TITLE))).ref == REF


async def test_skip(api):
    assert await sx.look_up(None, 1, ItemFacts(TITLE, condition="used")) is None
    api.is_connected.return_value = False
    assert await sx.look_up(None, 1, ItemFacts(TITLE)) is None
    assert (await sx.price(None, 1, REF)).hint == sx.CONNECT_HINT
    api.search.assert_not_awaited()
    api.market_data.assert_not_awaited()


@pytest.mark.parametrize("bid,ask", [(None, 120), (100, None), (130, 120)])
async def test_invalid_range(api, bid, ask):
    api.market_data.return_value = dict(highest_bid=bid, lowest_ask=ask)
    assert (await sx.price(None, 1, REF)).status == "no_match"


async def test_sale(api):
    api.search.return_value[0]["urlKey"] = "jordan-chicago"
    api.market_data.return_value["last_sale"] = Decimal(115)
    result = await sx.look_up(None, 1, ItemFacts(TITLE, size="10"))
    assert result.value == 115
    assert result.sources[0].url == "https://stockx.com/jordan-chicago"
    api.market_data.return_value["stale"] = True
    with pytest.raises(LookupFailed):
        await sx.price(None, 1, REF)


@pytest.mark.parametrize("error,answer", [
    (HTTPException(401), None), (HTTPException(409), None),  # this seller has to connect again
    (StockxAPIError(400, ""), None), (StockxAPIError(404, ""), None),  # StockX can't say anything about it, ever
    (StockxAPIError(401, ""), 401), (StockxAPIError(403, ""), 403), (StockxAPIError(429, ""), 429),
    (HTTPException(502), 502), (httpx.ReadTimeout(""), 502),
])
async def test_errors(api, error, answer):
    api.search.side_effect = error
    if answer is None:
        assert await sx.look_up(None, 1, ItemFacts(TITLE)) is None
    else:
        with pytest.raises(LookupFailed) as caught:
            await sx.look_up(None, 1, ItemFacts(TITLE))
        assert caught.value.status == answer


async def test_a_sku_that_is_only_the_sellers_own_number_does_not_hide_the_item(api):
    async def search(_db, _user, text):  # StockX answers something for any text
        return [{"productId": "x", "title": "Fear of God Tee", "styleId": "FOG1"}] if "BIN" in text else [
            {"productId": "p", "title": TITLE, "styleId": "DZ5485-612"}]

    api.search.side_effect = search
    assert (await sx.look_up(None, 1, ItemFacts(TITLE, sku="BIN-20417", size="10"))).ref == REF


@pytest.mark.parametrize("name,sku,style", [("Black Tee", "10305", "10305"), ("Hoodie 2024", None, "2024"), ("Black Tee", "BLACK", "BLACK")])
async def test_a_number_that_happens_to_be_a_style_code_is_not_proof(api, name, sku, style):
    api.search.return_value = [{"productId": "p", "title": "LEGO Lion Knights Castle", "styleId": style}]
    found = await sx.look_up(None, 1, ItemFacts(name, sku=sku, size="10"))
    assert found is None or found.status != "ok"


@pytest.mark.parametrize("size,word", [("9 / 10", "several sizes"), ("19", "19")])
async def test_size_hint_fits_what_the_seller_typed(api, size, word):
    assert word in (await sx.look_up(None, 1, ItemFacts(TITLE, size=size))).hint


async def test_one_freak_sale_is_not_the_price(api):
    api.market_data.return_value["last_sale"] = Decimal(1000)  # anyone can buy it for 121
    assert (await sx.price(None, 1, REF)).value == Decimal("110.50")


def _size(bid=None, ask=None):
    return {"highest_bid": bid and Decimal(bid), "lowest_ask": ask and Decimal(ask), "last_sale": None}


@pytest.mark.parametrize("retail,sizes,kind,value", [
    ("110", [_size(1500), _size(None, 100)], "retail", 110),  # one wild bid: it sells for 100 elsewhere
    ("109", [_size(50), _size(None, 5)], "retail", 109),
    ("109", [_size(50), _size(1500)], "retail", 109),
    ("109", [_size(1500)], None, None),  # a single bid 14 times the retail price
    ("109", [_size(50)] * 5, "retail", 109),
    (None, [_size(50)] * 5, None, None),  # lowball offers alone don't say what it is worth
    (None, [_size(None, 1500)], None, None),
    ("150", [_size(None, 90)], "market", 90),  # 90 is not the retail price
    ("NaN", [_size(100, 120)], "market", 110),
    ("1e30", [], None, None), ("-5", [], None, None), (None, [], None, None),
])
async def test_clothes_price_rule(api, retail, sizes, kind, value):
    api.get_product = AsyncMock(return_value={"title": "Tee", "productAttributes": {"retailPrice": retail}})
    api.product_market = AsyncMock(return_value=sizes)
    found = await sx.price(None, 1, "stockx:p:all")
    assert (found.status, found.kind, found.value) == ("ok" if value else "no_match", kind, value)
    if value:
        assert found.low <= found.value <= found.high
        real = {a for s in sizes for a in s.values()} | {Decimal(retail) if retail != "NaN" else None}
        assert {s.price for s in found.sources} <= real  # never an amount nobody offered
    else:
        assert found.hint.startswith("This is Tee")


@pytest.mark.parametrize("junk", ["NaN", "sNaN", "Infinity", "-Infinity", [], {}, True, "abc", ""])
async def test_junk_amounts_are_no_amount(junk):
    assert stockx.money(junk) is None


# The real service against a fake StockX.

@pytest.fixture
def live(monkeypatch, db, test_user):
    service = stockx.StockxService()
    replies, calls, service.sleeps = {}, [], []

    def handle(request):
        path = request.url.path.removeprefix("/v2")
        calls.append(path)
        queue = replies[path]
        code, body, *headers = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx.Response(code, headers=headers[0] if headers else None,
                              **({"text": body} if isinstance(body, str) else {"json": body}))

    async def sleep(seconds):
        service.sleeps.append(seconds)

    for key in ("API_KEY", "CLIENT_ID", "CLIENT_SECRET", "REDIRECT_URI"):
        monkeypatch.setattr(settings, "STOCKX_" + key, "x")
    service.transport, service.sleep = httpx.MockTransport(handle), sleep
    service.replies, service.calls = replies, calls
    monkeypatch.setattr(sx, "stockx_service", service)
    db.add(StockxToken(user_id=test_user.id, access_token=encrypt_token("a1"), refresh_token=encrypt_token("r1"),
                       expires_at=datetime.now(timezone.utc) + timedelta(hours=6)))
    db.commit()
    return service


SEARCH, TOKEN = "/catalog/search", "/oauth/token"


async def test_requests_are_a_second_apart_for_everyone(live, db, test_user):
    live.replies[SEARCH] = [(200, {"products": []})]
    for text in "abc":
        await live.search(db, test_user.id, text)
    assert [round(s) for s in live.sleeps] == [1, 2]  # reserved one after the other


async def test_background_work_stops_before_the_daily_limit(live, db, test_user, monkeypatch):
    live.replies[SEARCH] = [(200, {"products": []})]
    monkeypatch.setattr(stockx, "BACKGROUND_REQUESTS_A_DAY", 2)
    await sx.look_up(db, test_user.id, ItemFacts("Jordan 1"))
    await sx.look_up(db, test_user.id, ItemFacts("Jordan 2"))
    with pytest.raises(LookupFailed):
        await sx.look_up(db, test_user.id, ItemFacts("Jordan 3"))
    assert len(live.calls) == 2


async def test_being_limited_pauses_every_lookup(live, db, test_user):
    live.replies[SEARCH] = [(429, {}, {"Retry-After": "3600"})]
    for name in ("Jordan 1", "Jordan 2"):
        with pytest.raises(LookupFailed) as caught:
            await sx.look_up(db, test_user.id, ItemFacts(name))
        assert caught.value.status == 429
    assert len(live.calls) == 1 and not live.sleeps  # nobody waits an hour, and nobody asks again


async def test_same_question_twice_a_day_is_one_request(live, db, test_user, second_user):
    live.replies.update({SEARCH: [(200, {"products": []})], "/catalog/products/p/market-data": [(200, [])]})
    for _ in range(2):
        await live.search(db, test_user.id, "tee")
        await live.product_market(db, test_user.id, "p")
    assert len(live.calls) == 2
    with pytest.raises(HTTPException):  # not connected: never another seller's answer
        await live.search(db, second_user.id, "tee")
    live.disconnect(db, test_user.id)
    with pytest.raises(HTTPException):
        await live.search(db, test_user.id, "tee")


async def test_a_new_token_survives_the_sweeps_rollback(live, db, test_user):
    live.get_token(db, test_user.id).expires_at = datetime.now(timezone.utc)
    db.commit()
    live.replies.update({SEARCH: [(200, {"products": []})],
                         TOKEN: [(200, {"access_token": "a2", "refresh_token": "r2", "expires_in": 43200})]})
    await sx.look_up(db, test_user.id, ItemFacts("Jordan 1"))
    db.rollback()
    assert decrypt_token(live.get_token(db, test_user.id).refresh_token) == "r2"


async def test_token_site_down_is_not_a_lost_connection(live, db, test_user):
    live.get_token(db, test_user.id).expires_at = datetime.now(timezone.utc)
    db.commit()
    for reply in ((503, {}), (429, {"error": "slow_down"}), (403, "<html>blocked</html>"), (401, {"error": "invalid_client"})):
        live.replies[TOKEN] = [reply]
        with pytest.raises(LookupFailed):
            await sx.look_up(db, test_user.id, ItemFacts("Jordan 1"))
    live.replies[TOKEN] = [(403, {"error": "invalid_grant"})]
    assert await sx.look_up(db, test_user.id, ItemFacts("Jordan 1")) is None
    assert (await sx.price(db, test_user.id, "stockx:p:all")).hint == sx.CONNECT_HINT


@pytest.mark.parametrize("body", ["<html>busy</html>", "", {}, [], {"products": None}, {"products": "x"}])
async def test_a_broken_reply_is_not_an_answer(live, db, test_user, body):
    live.replies[SEARCH] = [(200, body)]
    with pytest.raises(LookupFailed):
        await sx.look_up(db, test_user.id, ItemFacts("Jordan 1"))


@pytest.mark.parametrize("body", ["", {}, {"message": "busy"}])
async def test_a_broken_price_reply_is_not_no_price(live, db, test_user, body):
    live.replies["/catalog/products/p/market-data"] = [(200, body)]
    live.replies["/catalog/products/p"] = [(200, {"title": "Tee"})]
    with pytest.raises(LookupFailed):
        await sx.price(db, test_user.id, "stockx:p:all")


async def test_one_broken_product_does_not_spoil_the_search(live, db, test_user):
    live.replies[SEARCH] = [(200, {"products": [None, {"title": "x"}, {"productId": 5, "title": "x"}, {"productId": "q"},
                                               {"productId": "p", "title": TITLE}]})]
    assert [r["productId"] for r in await live.search(db, test_user.id, TITLE)] == ["p"]


async def test_a_size_stockx_dropped_is_gone_not_down(live, db, test_user):
    live.replies["/catalog/products/p/variants/v/market-data"] = [(404, {})]
    assert await sx.price(db, test_user.id, REF) is None


async def test_two_refreshes_at_once_do_not_disconnect_the_seller(live, db, test_user, monkeypatch):
    live.get_token(db, test_user.id).expires_at = datetime.now(timezone.utc)
    db.commit()

    async def beaten(_data):
        db.query(StockxToken).update({"refresh_token": encrypt_token("r2"), "access_token": encrypt_token("a2")},
                                     synchronize_session=False)
        raise HTTPException(401)

    monkeypatch.setattr(live, "_token_request", beaten)
    live.replies[SEARCH] = [(200, {"products": []})]
    assert await live.search(db, test_user.id, "tee") == []


async def test_many_sizes_of_one_product_cost_two_requests(live, db, test_user):
    tee = {"productId": "p", "title": "Denim Tears Cotton Wreath Hoodie Grey", "brand": "Denim Tears",
           "productType": "streetwear", "productAttributes": {"color": "Grey", "retailPrice": "150"}}
    live.replies.update({SEARCH: [(200, {"products": [tee]})],
                         "/catalog/products/p/market-data": [(200, [{"highestBidAmount": "100", "lowestAskAmount": "140"}])]})
    for size in ("S", "M", "L", "M / L"):
        found = await sx.look_up(db, test_user.id, ItemFacts("Cotton Wreath Hoodie Grey", brand="Denim Tears", size=size))
        assert found.value == 120
    assert len(live.calls) == 2
