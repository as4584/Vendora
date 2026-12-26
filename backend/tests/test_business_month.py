"""A busy month in a real shop, checked against books kept separately.

Random sales, discounts, tax, fees, split payments, refunds, trades, invoices paid in
parts and deliveries go in through the same API the app uses. Afterwards every screen
that shows money or stock must agree with the books, to the cent and to the unit.
"""
import random
import uuid
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

import pytest

from app.models.inventory import InventoryItem

API = "/api/v1"
D = Decimal
ZERO = D("0.00")


def cents(value) -> Decimal:
    return D(value).quantize(D("0.01"), ROUND_HALF_UP)


@pytest.mark.parametrize("seed", range(8))
def test_every_screen_agrees_with_the_books(client, auth_headers, db, test_user, seed):
    rng = random.Random(seed)
    test_user.subscription_tier = "pro"
    db.commit()

    def call(method, path, ok=(200, 201), **kw):
        res = client.request(method, API + path, headers=auth_headers, **kw)
        assert res.status_code in ok, f"{method} {path}: {res.status_code} {res.text}"
        return res.json() if res.status_code != 204 else None

    # Stock the way sellers have it: sizes, one size, no size, no cost, numbered units.
    cost, sizes = {}, {}
    for i, (kind, buy) in enumerate([("sized", "61.37"), ("one", "80.00"), ("plain", "12.99"), ("sized", "140.00"), ("plain", None)]):
        body = {"name": f"Thing {i}", "category": "shoes", "expected_sell_price": "100.00", **({"buy_price": buy} if buy else {})}
        if kind == "sized":
            body |= {"quantity": 12, "custom_attributes": {"variants": [{"size": s, "quantity": 4} for s in ("9", "10", "11")]}}
        else:
            body |= {"quantity": 12, **({"size": "9"} if kind == "one" else {})}
        item = call("POST", "/inventory", json=body)["id"]
        cost[item] = D(buy) if buy else None
        sizes[item] = {"9": 4, "10": 4, "11": 4} if kind == "sized" else {None: 12}
        if i in (0, 1):
            call("PUT", f"/inventory/{item}/units", json={"on": True})

    books = dict.fromkeys(("sales", "refunds", "fees", "cost", "tax", "tax_back"), ZERO)
    refundable, open_invoices = [], []

    def pick():
        options = [(i, s) for i, by in sizes.items() for s, n in by.items() if n]
        item, size = rng.choice(options)
        return item, size, rng.randint(1, min(2, sizes[item][size]))

    def out(item, size, n):
        sizes[item][size] -= n
        books["cost"] += (cost[item] or ZERO) * n

    for step in range(45):
        act = rng.choice(["sale"] * 4 + ["refund", "refund", "trade", "invoice", "pay", "pay", "deliver", "undo"])
        if sum(map(sum, (by.values() for by in sizes.values()))) < 6:
            act = "deliver"
        if act == "sale":
            picks = {}
            for _ in range(rng.randint(1, 3)):
                item, size, n = pick()
                picks[(item, size)] = n
            lines, subtotal = [], ZERO
            for (item, size), n in picks.items():
                price = cents(rng.uniform(0.5, 250))
                subtotal += price * n
                lines.append({"item_id": item, "quantity": n, "unit_price": str(price), **({"size": size} if size else {})})
            discount = cents(subtotal * D(rng.choice(["0", "0", "0.07", "0.1"])))
            rate = D(rng.choice(["0", "6.625", "8.875"]))
            net = subtotal - discount
            tax = cents(net * rate / 100)
            fee = cents(net * D(rng.choice(["0", "0.029"])))
            total = net + tax
            cash = cents(total * D("0.4"))
            pay = {"method": rng.choice(["cash", "card", "zelle"])} if rng.random() < .6 or not cash or total == cash else {
                "payments": [{"method": "cash", "amount": str(cash)}, {"method": "card", "amount": str(total - cash)}]}
            request = {"lines": lines, "discount_amount": str(discount), "tax_rate": str(rate), "fee_amount": str(fee),
                       "client_request_id": uuid.uuid4().hex, **pay}
            order = call("POST", "/transactions/order", json=request)
            assert call("POST", "/transactions/order", json=request)["order_id"] == order["order_id"]  # a double tap
            txns = order["transactions"]
            assert (sum(D(t["gross_amount"]) for t in txns), sum(D(t["tax_amount"]) for t in txns)) == (net, tax)
            books["sales"] += net
            books["fees"] += fee
            books["tax"] += tax
            for (item, size), n in picks.items():
                out(item, size, n)
            refundable += [(t, key, n) for t, (key, n) in zip(txns, picks.items())]
        elif act == "refund" and refundable:
            txn, (item, size), n = refundable.pop(rng.randrange(len(refundable)))
            undo = rng.random() < 0.5  # rung up by mistake, or brought back later
            call("POST", f"/transactions/{txn['id']}/refund", json={"undo": undo})
            books["fees"] -= D(txn["fee_amount"]) if undo else ZERO
            call("POST", f"/transactions/{txn['id']}/refund", ok=(400, 409), json={})  # never twice
            books["refunds"] += D(txn["gross_amount"])
            books["tax_back"] += D(txn["tax_amount"])
            sizes[item][size] += n
            books["cost"] -= (cost[item] or ZERO) * n
        elif act == "trade":
            item, size, n = pick()
            value = cents(rng.uniform(50, 200))
            cash = cents(value * n * D("0.25"))
            trade = call("POST", "/trades", json={"client_request_id": uuid.uuid4().hex, "cash_amount": str(cash), "give": [
                {"item_id": item, "quantity": n, "value": str(value), **({"size": size} if size else {})}],
                "get": [{"name": f"Traded {step}", "size": "8", "value": str(value * n - cash)}]})
            books["sales"] += value * n
            out(item, size, n)
            [new] = trade["received_item_ids"]
            cost[new], sizes[new] = value * n - cash, {"8": 1}
        elif act == "invoice":
            item, size, n = pick()
            price = cents(rng.uniform(20, 200))
            tax, ship = cents(rng.uniform(0, 9)), cents(rng.choice([0, 12.5]))
            invoice = call("POST", "/invoices", json={"customer_name": "Sam", "tax": str(tax), "shipping": str(ship), "items": [{
                "description": "Thing", "quantity": n, "unit_price": str(price), "inventory_item_id": item, **({"size_label": size} if size else {})}]})
            assert D(invoice["total"]) == price * n + tax + ship
            open_invoices.append({"id": invoice["id"], "left": D(invoice["total"]), "total": D(invoice["total"]), "tax": tax,
                                  "item": item, "size": size, "n": n, "started": False, "booked": (ZERO, ZERO, ZERO)})
        elif act == "pay" and open_invoices:
            bill = rng.choice(open_invoices)
            if not bill["started"] and sizes[bill["item"]][bill["size"]] < bill["n"]:
                continue
            part = bill["left"] if rng.random() < .6 else cents(bill["left"] / 3)
            call("POST", f"/invoices/{bill['id']}/payments", ok=(400, 409, 422), json={"amount": str(bill["left"] + 1), "method": "zelle"})
            body = {"amount": str(part), "method": "zelle", "client_request_id": uuid.uuid4().hex}
            call("POST", f"/invoices/{bill['id']}/payments", json=body)
            call("POST", f"/invoices/{bill['id']}/payments", json=body)
            if not bill["started"]:  # goods leave with the first payment
                bill["started"] = True
                sizes[bill["item"]][bill["size"]] -= bill["n"]
            bill["left"] -= part
            # Booked as the money comes in: each part carries its share of the tax and the cost.
            share = (bill["total"] - bill["left"]) / bill["total"]
            tax, goods = cents(bill["tax"] * share), cents((cost[bill["item"]] or ZERO) * bill["n"] * share)
            now = (bill["total"] - bill["left"] - tax, tax, goods)
            for key, new, old in zip(("sales", "tax", "cost"), now, bill["booked"]):
                books[key] += new - old
            bill["booked"] = now
            if not bill["left"]:
                open_invoices.remove(bill)
        elif act in ("deliver", "undo"):
            item = rng.choice([i for i, by in sizes.items() if len(by) == 3])
            lines = [{"size": s, "quantity": rng.randint(1, 2)} for s in rng.sample(["9", "10", "11"], 2)]
            done = call("POST", f"/inventory/{item}/restock", json={"client_request_id": uuid.uuid4().hex, "lines": lines})
            if act == "undo":
                call("PUT", f"/inventory/{item}/restocks/{done['restock_id']}", json={"undone": True})
            else:
                for line in lines:
                    sizes[item][line["size"]] += line["quantity"]

    # ── Stock: every way of asking gives the same answer ────────────────────
    index = {i["id"]: i for i in call("GET", "/inventory/scan-index")["items"]}
    db.expire_all()
    for item, by in sizes.items():
        units = sum(by.values())
        row = db.get(InventoryItem, uuid.UUID(item))
        assert row.quantity == units, row.name
        shown = call("GET", f"/inventory/{item}/variants")
        assert shown["quantity"] == units
        if len(by) == 3:
            assert {v["size"]: v["quantity"] for v in shown["variants"]} == by
        if row.track_units:
            assert sum(u["status"] == "in_stock" for u in call("GET", f"/inventory/{item}/units")["units"]) == units
        if units:
            assert index[item]["quantity"] == units

    # ── Money ───────────────────────────────────────────────────────────────
    profit = books["sales"] - books["refunds"] - books["fees"] - books["cost"]
    year = call("GET", "/export/tax-summary", params={"year": datetime.now(timezone.utc).year})
    assert {k: D(str(year[k])) for k in ("gross_sales", "refunds", "fees", "cost_of_goods", "net_profit")} == {
        "gross_sales": books["sales"], "refunds": books["refunds"], "fees": books["fees"], "cost_of_goods": books["cost"], "net_profit": profit}
    home = call("GET", "/dashboard")
    assert D(str(home["net_profit_all_time"])) == profit
    assert D(str(home["revenue_today"])) == books["sales"] - books["refunds"]
    show = call("GET", "/dashboard/show-summary", params={"since": "2020-01-01T00:00:00Z"})
    assert (D(str(show["net_sales"])), D(str(show["profit"])), D(str(show["tax_collected"])), D(str(show["refunded_tax"]))) == (
        books["sales"], profit, books["tax"], books["tax_back"])
    worth = sum(((cost[i] or ZERO) * sum(by.values()) for i, by in sizes.items()), ZERO)
    assert D(str(home["total_inventory_value"])) == worth
    advanced = call("GET", "/dashboard/advanced", params={"days": 30})
    assert sum(D(str(day["net"])) for day in advanced["daily"]) == profit == D(str(advanced["net"]))
    assert D(str(advanced["revenue"])) == books["sales"] - books["refunds"]
