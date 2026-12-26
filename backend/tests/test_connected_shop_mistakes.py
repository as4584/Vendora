"""Things that go wrong between Resqlo and a connected shop: Square, Clover, Lightspeed, eBay, StockX.

Every test here failed before its fix (found by the December 2026 audit).
"""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.models.clover import CloverCredential
from app.models.integration import EbayToken, LightspeedToken
from app.models.inventory import InventoryExternalLink, InventoryItem, InventoryStockLedger
from app.models.provider import ProviderSyncRun, ReconciliationIssue
from app.models.provider_outbox import ProviderOutbox
from app.models.square import SquareCredential
from app.models.stockx import StockxListing
from app.models.transaction import Transaction
from app.security.token_encryption import encrypt_token
from app.services import ebay as ebay_module
from app.services import ebay_insights
from app.services import lightspeed as lightspeed_module
from app.services.clover import clover_service
from app.services.ebay import ebay_service
from app.services.inventory import deduct_stock
from app.services.lightspeed import lightspeed_service
from app.services.profit import get_net_profit, get_refund_total, get_revenue
from app.services.square import square_service
from app.services.stockx import stockx_service

SOLD_AT = "2026-03-15T12:00:00.000Z"
SOLD = datetime(2026, 3, 15, 12, tzinfo=timezone.utc)
SERVICES = {"square": square_service, "clover": clover_service, "lightspeed": lightspeed_service, "ebay": ebay_service}


def soon(minutes=1):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


class Web:
    """The shops' websites. A reply is a dict, xml, an error code or an exception; the last one repeats."""

    def __init__(self):
        self.routes = {}

    def on(self, path, *replies):
        self.routes[path] = list(replies)

    def __call__(self, request):
        replies = next((r for path, r in self.routes.items() if request.url.path.endswith(path)), [404])
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx.Response(reply, text="down")
        return httpx.Response(200, text=reply) if isinstance(reply, str) else httpx.Response(200, json=reply)


@pytest.fixture()
def web(monkeypatch):
    web, real = Web(), httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(**{**kw, "transport": httpx.MockTransport(web)}))
    monkeypatch.setattr(ebay_module, "_RATE_LIMIT_SLEEP", 0)
    monkeypatch.setattr(lightspeed_module, "_RATE_LIMIT_SLEEP", 0)
    return web


def hub(*listings, pages=1):
    rows = "".join(f"<Item><ItemID>{i}</ItemID><Title>Lamp</Title><SKU>{sku}</SKU><QuantityAvailable>{n}</QuantityAvailable></Item>"
                   for i, sku, n in listings)
    return ('<GetMyeBaySellingResponse xmlns="urn:ebay:apis:eBLBaseComponents"><Ack>Success</Ack><ActiveList>'
            f"<ItemArray>{rows}</ItemArray><PaginationResult><TotalNumberOfPages>{pages}</TotalNumberOfPages>"
            "</PaginationResult></ActiveList></GetMyeBaySellingResponse>")


@pytest.fixture()
def shop(db, test_user, web):
    """One connected shop with one product, 'v1'."""
    login = {"access_token": encrypt_token("a"), "refresh_token": encrypt_token("r"),
             "expires_at": datetime.now(timezone.utc) + timedelta(hours=2)}
    db.add_all([
        SquareCredential(user_id=test_user.id, merchant_id="m", access_token=encrypt_token("a")),
        CloverCredential(user_id=test_user.id, merchant_id="m", access_token=encrypt_token("a")),
        LightspeedToken(user_id=test_user.id, account_id="1", **login),
        EbayToken(user_id=test_user.id, account_id="s", **login),
    ])
    db.commit()

    class Shop:
        def has(self, name, count, sales=()):
            """What the shop answers from now on. None: it doesn't count this product."""
            if name == "square":
                variation = {"id": "v1", "item_variation_data": {"name": "Regular", "price_money": {"amount": 5000}}}
                web.on("/catalog/list", {"objects": [{"type": "ITEM", "item_data": {"name": "Cap", "variations": [variation]}}]})
                web.on("/batch-retrieve", {"counts": [] if count is None else [
                    {"catalog_object_id": "v1", "state": "IN_STOCK", "quantity": str(count)}]})
                web.on("/payments", {"payments": list(sales)})
            elif name == "clover":
                web.on("/items", {"elements": [{"id": "v1", "name": "Cap", "price": 5000,
                                                **({} if count is None else {"itemStock": {"quantity": count}})}]})
            elif name == "lightspeed":
                web.on("/Item.json", {"Item": [{"itemID": "v1", "description": "Cap",
                                                **({} if count is None else {"qoh": str(count)})}], "@attributes": {"count": 1}})
                web.on("/Sale.json", {"Sale": list(sales), "@attributes": {"count": len(sales)}})
            else:
                web.on("/order", {"orders": list(sales), "total": len(sales)})
                web.on("/inventory_item", {"inventoryItems": [{"sku": "v1", "product": {"title": "Cap"}, "availability": (
                    {} if count is None else {"shipToLocationAvailability": {"quantity": count}})}], "total": 1})
                web.on("/ws/api.dll", hub())

        async def sync(self, name):
            result = await SERVICES[name].sync(db, test_user.id)
            db.expire_all()
            return result

        async def fails(self, name):
            with pytest.raises(Exception):
                await self.sync(name)
            db.expire_all()
            run = db.query(ProviderSyncRun).filter_by(provider=name).order_by(ProviderSyncRun.started_at.desc()).first()
            assert run.status == "failed"
            return run

        @property
        def item(self):
            return db.query(InventoryItem).filter_by(user_id=test_user.id, name="Cap").one()

        def link(self, name):
            return db.query(InventoryExternalLink).filter_by(user_id=test_user.id, provider=name, external_id="v1").one()

        def sell(self, count):
            deduct_stock(db, self.item, count, "sale", "transaction", uuid.uuid4().hex)
            db.commit()

        def add_up(self):
            rows = db.query(InventoryStockLedger).filter_by(inventory_item_id=self.item.id).order_by(
                InventoryStockLedger.created_at).all()
            assert sum(r.delta_quantity for r in rows) == self.item.quantity == rows[-1].quantity_after

        def income(self):
            return get_revenue(db, test_user.id) - get_refund_total(db, test_user.id), get_net_profit(db, test_user.id)

        def sale(self, **kw):
            return db.query(Transaction).filter_by(user_id=test_user.id, is_refund=False, **kw).one()

    return Shop()


# ─── 1. A shop that doesn't answer never changes stock ───────────────────────

FIRST_PAGES = {
    "/catalog/list": {"objects": [], "cursor": "more"},
    "/batch-retrieve": {"counts": [{"catalog_object_id": "v1", "state": "IN_STOCK", "quantity": "1"}], "cursor": "more"},
    "/payments": {"payments": [], "cursor": "more"},
    "/items": {"elements": [{"id": f"n{i}", "name": "New", "itemStock": {"quantity": 1}} for i in range(100)]},
    "/Item.json": {"Item": [{"itemID": "n1", "qoh": 1}], "@attributes": {"count": 2}},
    "/Sale.json": {"Sale": [{"saleID": "s1", "total": "5"}], "@attributes": {"count": 2}},
    "/order": {"orders": [{"orderId": "o1"}], "total": 2},
    "/inventory_item": {"inventoryItems": [{"sku": "n1"}], "total": 2},
    "/ws/api.dll": hub(("7", "n7", 1), pages=2),
}
READS = [("square", "/catalog/list"), ("square", "/batch-retrieve"), ("square", "/payments"), ("clover", "/items"),
         ("lightspeed", "/Item.json"), ("lightspeed", "/Sale.json"), ("ebay", "/order"), ("ebay", "/inventory_item"),
         ("ebay", "/ws/api.dll")]


@pytest.mark.parametrize("problem", [500, httpx.ConnectError("no network"), "half way"], ids=["error", "network", "half way"])
@pytest.mark.parametrize("name,path", READS)
async def test_a_failed_read_fails_the_sync_and_changes_nothing(shop, web, db, name, path, problem):
    shop.has(name, 5)
    await shop.sync(name)
    shop.has(name, 2)
    web.on(path, *([FIRST_PAGES[path], 500] if problem == "half way" else [problem]))
    run = await shop.fails(name)
    assert "Couldn't read everything from" in run.error_message
    assert shop.item.quantity == 5 and db.query(InventoryItem).count() == 1 and db.query(Transaction).count() == 0
    shop.has(name, 2)
    await shop.sync(name)
    assert shop.item.quantity == 2


@pytest.mark.parametrize("name,path", READS)
async def test_an_expired_login_asks_to_reconnect(shop, web, name, path):
    shop.has(name, 5)
    web.on(path, 401)
    assert "please reconnect" in (await shop.fails(name)).error_message


async def test_the_seller_reads_why_and_is_not_signed_out(shop, web, client, auth_headers):
    shop.has("square", 5)
    web.on("/batch-retrieve", 401)
    res = client.post("/api/v1/integrations/square/sync", headers=auth_headers)
    assert res.status_code == 409 and "please reconnect" in res.json()["detail"]["message"]


@pytest.mark.parametrize("name", SERVICES)
async def test_a_product_the_shop_does_not_count_keeps_its_stock(shop, name):
    shop.has(name, 5)
    await shop.sync(name)
    shop.has(name, None)
    await shop.sync(name)
    assert shop.item.quantity == 5
    shop.has(name, 4)
    await shop.sync(name)
    assert shop.item.quantity == 4


@pytest.mark.parametrize("name,path,rows", [
    ("lightspeed", "/Item.json", {"Item": [{"itemID": "bad", "qoh": "many"}, {"itemID": "v1", "description": "Cap", "qoh": 3}]}),
    ("ebay", "/inventory_item", {"total": 2, "inventoryItems": [
        {"sku": "bad", "availability": {"shipToLocationAvailability": {"quantity": "many"}}},
        {"sku": "v1", "product": {"title": "Cap"}, "availability": {"shipToLocationAvailability": {"quantity": 3}}}]}),
])
async def test_one_bad_row_does_not_stop_the_others(shop, web, db, name, path, rows):
    shop.has(name, 1)
    web.on(path, {**rows, "@attributes": {"count": 2}})
    result = await shop.sync(name)
    assert result.errors_count == 1 and shop.item.quantity == 3
    assert db.query(ReconciliationIssue).filter_by(issue_type="import_error").one().external_id == "bad"


# ─── 2. Sales made in Resqlo stay sold ───────────────────────────────────────

@pytest.mark.parametrize("name", SERVICES)
async def test_only_what_changed_in_the_shop_is_applied(shop, name):
    shop.has(name, 5)
    await shop.sync(name)
    assert shop.item.quantity == 5 and shop.link(name).last_quantity == 5
    shop.sell(2)
    await shop.sync(name)
    assert shop.item.quantity == 3
    shop.has(name, 4)  # one sold over there
    await shop.sync(name)
    await shop.sync(name)
    assert shop.item.quantity == 2 and shop.link(name).last_quantity == 4
    shop.add_up()


@pytest.mark.parametrize("name", SERVICES)
async def test_a_link_from_before_only_remembers_the_count(shop, db, name):
    shop.has(name, 5)
    await shop.sync(name)
    shop.link(name).last_quantity = None
    db.commit()
    shop.has(name, 9)
    await shop.sync(name)
    assert shop.item.quantity == 5 and shop.link(name).last_quantity == 9
    shop.has(name, 8)
    await shop.sync(name)
    assert shop.item.quantity == 4


@pytest.mark.parametrize("name", SERVICES)
async def test_sold_out_and_restocked_over_there(shop, db, name):
    shop.has(name, 2)
    await shop.sync(name)
    shop.sell(1)
    shop.has(name, 0)  # both sold there: one more than we had
    await shop.sync(name)
    assert (shop.item.quantity, shop.item.status) == (0, "sold")
    shop.item.actual_sell_price = Decimal("40")
    db.commit()
    shop.has(name, 3)
    await shop.sync(name)
    assert (shop.item.quantity, shop.item.status, shop.item.actual_sell_price) == (3, "in_stock", None)
    shop.add_up()


async def test_another_square_location_is_not_a_sale(shop, db, test_user):
    shop.has("square", 5)
    await shop.sync("square")
    square_service.store_credential(db, user_id=test_user.id, access_token="a", location_id="other")
    shop.has("square", 1)
    await shop.sync("square")
    assert shop.item.quantity == 5 and shop.link("square").last_quantity == 1


def ebay_order(number="o1", when=None, qty=1, total="50.00", **kw):
    return {"orderId": number, "creationDate": when or soon(), "pricingSummary": {"total": {"value": total}},
            "lineItems": [{"lineItemId": f"l-{number}", "sku": "v1", "quantity": qty}], **kw}


CANCELLED = {"cancelStatus": {"cancelState": "CANCELED"}}


async def test_an_ebay_sale_comes_off_once(shop):
    shop.has("ebay", 5)
    await shop.sync("ebay")
    shop.has("ebay", 4, [ebay_order()])
    await shop.sync("ebay")
    await shop.sync("ebay")
    assert shop.item.quantity == 4
    shop.add_up()


@pytest.mark.parametrize("had", [1, 5])
async def test_an_ebay_count_that_drops_before_its_order_shows_up(shop, db, had):
    shop.has("ebay", had)
    await shop.sync("ebay")
    shop.has("ebay", had - 1)
    await shop.sync("ebay")
    shop.has("ebay", had - 1, [ebay_order()])
    await shop.sync("ebay")
    await shop.sync("ebay")
    assert shop.item.quantity == had - 1
    assert db.query(ReconciliationIssue).count() == 0
    shop.add_up()


async def test_two_ebay_listings_with_one_sku_do_not_make_stock(shop, web, db):
    shop.has("ebay", 1)
    web.on("/inventory_item", {"total": 0})
    web.on("/ws/api.dll", hub(("1", "LAMP", 3), ("2", "LAMP", 1)))
    for _ in range(3):
        await shop.sync("ebay")
    assert db.query(InventoryItem).one().quantity == 3
    assert db.query(InventoryStockLedger).count() == 1


async def test_a_listing_made_in_resqlo_sells_once_and_comes_back_when_cancelled(shop, db):
    shop.has("ebay", 5)
    await shop.sync("ebay")
    link = shop.link("ebay")
    link.offer_id, link.listing_status, link.listed_quantity = "OF", "active", 2
    db.commit()
    shop.has("ebay", 1, [ebay_order()])
    await shop.sync("ebay")
    await shop.sync("ebay")
    assert shop.item.quantity == 4
    shop.has("ebay", 1, [ebay_order(**CANCELLED)])
    await shop.sync("ebay")
    await shop.sync("ebay")
    assert shop.item.quantity == 5
    shop.add_up()


# ─── 3 and 4. Imported sales: the right day, the right money ─────────────────

def square_sale(refund=0, status="COMPLETED"):
    return {"id": "s1", "status": status, "created_at": SOLD_AT, "total_money": {"amount": 5000},
            "refunded_money": {"amount": refund}}


def lightspeed_sale(**kw):
    return {"saleID": "s1", "total": "50.00", "completeTime": "2026-03-15T08:00:00-04:00", "completed": "true", **kw}


def ebay_refund(amount, status="REFUNDED"):
    return {"paymentSummary": {"refunds": [{"refundStatus": status, "amount": {"value": amount}}]}}


OLD_ORDER = ebay_order("s1", SOLD_AT)
CASES = [
    ("square", square_sale(), square_sale(5000)), ("square", square_sale(), square_sale(status="CANCELED")),
    ("square", square_sale(), square_sale(status="FAILED")),
    ("lightspeed", lightspeed_sale(), lightspeed_sale(voided="true")),
    ("ebay", OLD_ORDER, {**OLD_ORDER, **CANCELLED}), ("ebay", OLD_ORDER, {**OLD_ORDER, **ebay_refund("50.00")}),
    ("ebay", OLD_ORDER, {**OLD_ORDER, "orderPaymentStatus": "FULLY_REFUNDED"}),
]


@pytest.mark.parametrize("name,sale", [("square", square_sale()), ("lightspeed", lightspeed_sale()), ("ebay", OLD_ORDER)])
async def test_a_sale_keeps_its_own_day(shop, name, sale):
    shop.has(name, 5, [sale])
    await shop.sync(name)
    assert shop.sale().created_at == SOLD


@pytest.mark.parametrize("name,sale,undone", CASES)
async def test_a_cancelled_or_refunded_sale_is_no_income(shop, name, sale, undone):
    shop.has(name, 5, [undone])
    await shop.sync(name)
    assert shop.income() == (0, 0)


@pytest.mark.parametrize("name,sale,undone", CASES)
async def test_a_sale_refunded_later_comes_off_once(shop, name, sale, undone):
    shop.has(name, 5, [sale])
    await shop.sync(name)
    assert shop.income() == (50, 50)
    shop.has(name, 5, [undone])
    await shop.sync(name)
    await shop.sync(name)
    assert shop.income() == (0, 0)


@pytest.mark.parametrize("name,sale", [("square", square_sale(2000)), ("ebay", {**OLD_ORDER, **ebay_refund("20.00")})])
async def test_a_partial_refund_comes_off(shop, name, sale):
    shop.has(name, 5, [sale])
    await shop.sync(name)
    await shop.sync(name)
    assert shop.income() == (30, 30) and shop.sale().status == "completed"


async def test_a_refund_ebay_could_not_make_is_not_taken_off(shop):
    shop.has("ebay", 5, [{**OLD_ORDER, **ebay_refund("50.00", "FAILED")}])
    await shop.sync("ebay")
    assert shop.income() == (50, 50)


async def test_a_sale_also_refunded_in_resqlo_comes_off_once(shop, client, auth_headers):
    shop.has("square", 5, [square_sale()])
    await shop.sync("square")
    assert client.post(f"/api/v1/transactions/{shop.sale().id}/refund", headers=auth_headers, json={}).status_code == 201
    shop.has("square", 5, [square_sale(5000)])
    await shop.sync("square")
    assert shop.income() == (0, 0) and shop.sale().status == "refunded"


@pytest.fixture()
def pair(db, test_user):
    item = InventoryItem(user_id=test_user.id, name="Cap", size="10", quantity=2, buy_price=Decimal("30"), custom_attributes={
        "variants": [{"size": "10", "quantity": 1}, {"size": "11", "quantity": 1}]})
    db.add(item)
    db.flush()
    db.add(InventoryExternalLink(inventory_item_id=item.id, user_id=test_user.id, provider="stockx", external_id="v:1",
                                 external_sku="var10", variant_label="10"))
    db.commit()
    return item


def stockx_order(when, **kw):
    return {"orderNumber": "x1", "amount": "50", "status": "COMPLETED", "createdAt": when, "variant": {"variantId": "var10"}, **kw}


def sizes(item):
    return item.quantity, [v["quantity"] for v in item.custom_attributes["variants"]]


@pytest.mark.parametrize("listed", [False, True])
def test_a_stockx_sale_from_before_the_link_is_only_a_sale(shop, db, test_user, pair, listed):
    order = stockx_order(SOLD_AT)
    if listed:
        db.add(StockxListing(user_id=test_user.id, inventory_item_id=pair.id, product_id="p", variant_id="var10", size="10",
                             listing_id="L", amount=Decimal("50"), currency_code="USD", status="active"))
        order["listingId"] = "L"
    assert stockx_service.import_order(db, test_user.id, order) == "imported"
    db.commit()
    assert sizes(pair) == (2, [1, 1]) and pair.actual_sell_price is None
    assert shop.sale().created_at == SOLD and shop.income() == (50, 20)
    assert db.query(InventoryStockLedger).count() == 0


@pytest.mark.parametrize("status,left", [("CANCELED", (2, [1, 1])), ("RETURNED", (1, [0, 1]))])
def test_a_stockx_sale_that_falls_through(shop, db, test_user, pair, status, left):
    order = stockx_order(soon())
    stockx_service.import_order(db, test_user.id, order)
    db.commit()
    assert sizes(pair) == (1, [0, 1]) and shop.income() == (50, 20)
    for _ in range(2):
        stockx_service.import_order(db, test_user.id, {**order, "status": status})
        db.commit()
    assert shop.income() == (0, 0) and sizes(pair) == left


# ─── 5. One shop's news reaches the others ───────────────────────────────────

async def test_a_counter_sale_lowers_the_ebay_listing(shop, db, test_user):
    shop.has("square", 2)
    await shop.sync("square")
    db.add(InventoryExternalLink(inventory_item_id=shop.item.id, user_id=test_user.id, provider="ebay",
                                 external_id="e1", offer_id="o1", listing_status="active"))
    db.commit()
    await shop.sync("square")
    assert db.query(ProviderOutbox).count() == 0  # nothing changed
    shop.has("square", 0)
    await shop.sync("square")
    job = db.query(ProviderOutbox).one()
    assert (job.provider, job.inventory_item_id) == ("ebay", shop.item.id)


@pytest.mark.parametrize("cancelled", [True, False])
async def test_an_order_already_cancelled_is_not_announced(db, test_user, monkeypatch, cancelled):
    order = ebay_order(**({"cancelStatus": {"cancelState": "CANCELED"}} if cancelled else {}))
    told = AsyncMock()
    monkeypatch.setattr(ebay_insights, "notify_ebay_sales", told)
    monkeypatch.setattr(ebay_insights.SellerSession, "open", AsyncMock(return_value=SimpleNamespace(call=AsyncMock(return_value=order))))
    assert await ebay_insights.import_order_now(db, test_user.id, "o1")
    assert told.await_count == (0 if cancelled else 1)
