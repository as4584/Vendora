import json
import random
import re
from decimal import Decimal
from pathlib import Path

import pytest

from app.services.product_match import Product, judge, understand


DATA = Path(__file__).with_name("data")
MESSY = json.loads((DATA / "messy_items.json").read_text(encoding="utf8"))
STORES = json.loads((DATA / "store_search.json").read_text(encoding="utf8"))


def checked(item, products, cost=None):
    verdict = judge(item, products, cost=cost)
    assert verdict.kind in {"sure", "ask", "none"}
    assert all(p in products for p in verdict.products)
    if verdict.kind == "ask":
        assert 1 <= len(verdict.products) <= 4
        assert len({p.title.casefold().strip() for p in verdict.products}) == len(verdict.products)
    elif verdict.kind == "sure":
        assert verdict.products
    else:
        assert not verdict.products
    return verdict


@pytest.mark.parametrize("case", MESSY["cases"], ids=lambda c: c["id"])
def test_match(case):
    item = understand(**case["item"])
    products = [
        Product(**{**p, "prices": tuple((s, Decimal(v)) for s, v in p["prices"])})
        for p in case["products"]
    ]
    cost = Decimal(case["cost"]) if case["cost"] is not None else None
    expected = case["expect"]
    for order in (products, products[::-1]):
        verdict = checked(item, order, cost)
        assert verdict.kind in ([expected] if isinstance(expected, str) else expected), case["why"]
        titles = {p.title for p in verdict.products}
        assert titles.isdisjoint(case["must_not_use"]), case["why"]
        assert titles.issuperset(case["must_offer"]), case["why"]


@pytest.mark.parametrize("case", MESSY["understand"], ids=lambda c: c["name"])
def test_query(case):
    query = understand(case["name"]).query
    if case.get("query_none"):
        assert query is None
        return
    assert query
    folded = query.casefold()
    tokens = set(re.findall(r"\w+", folded))
    compact = "".join(re.findall(r"\w+", folded))
    for word in case["must_contain"]:
        assert word in tokens or (len(word) > 3 and word in compact)
    for word in case["must_not_contain"]:
        assert word not in tokens


@pytest.mark.parametrize("name", STORES)
def test_store_search(name):
    products = [
        Product(
            row["title"],
            tuple((o["merchant"], Decimal(str(o["price"]))) for o in row["offers"] if o.get("price")),
            row.get("brand"), row.get("model"), row.get("ean"),
            next(iter(row.get("images") or []), None),
        )
        for row in STORES[name]
    ]
    verdict = checked(understand(name), products)
    if name in {"air pods pro 2", "xbox", "ps5 controler"}:
        assert verdict.kind == "none"
    elif name in {"lego star wars", "jordan 4s", "nike dunks panda", "airpods"}:
        assert verdict.kind == "ask"
        assert len(verdict.products) >= 2
        if name == "airpods":
            assert all("apple airpods" in p.title.lower() and "clip" not in p.title.lower()
                       for p in verdict.products)
    else:
        assert verdict.kind in {"ask", "none"}
        assert all("Verizon" in p.title for p in verdict.products)


@pytest.mark.parametrize("code", ["000000000000", "036000291453", "200000000004",
                                  "0200000000004", "0400000000008"])
def test_invalid_or_local_code(code):
    assert understand("Ninja Blender", barcode=code).barcode is None


def test_best_choice_first():
    exact = Product("Apple iPhone 13")
    options = [Product("Apple iPhone 13 Pro"), Product("Apple iPhone 13 Mini"), exact]
    result = checked(understand("Apple iPhone 13"), options)
    assert result.kind == "ask"
    assert result.products[0] == exact


def test_random_inputs():
    rng = random.Random(91723)
    for _ in range(150):
        def junk():
            return "".join(rng.choices("aB0 9💥日本語ñ<>/'\x00\n?!", k=rng.randrange(80)))

        fields = {key: rng.choice([None, junk()]) for key in
                  ("brand", "size", "color", "condition", "barcode")}
        name = rng.choice([None, junk(), "iPhone 13", "Jordan 4"])
        item = understand(name, **fields)
        assert item == understand(name, **fields)
        products = [Product(rng.choice([junk(), "iPhone 13", "Jordan 4", "iPhone 13 Pro"]))
                    for _ in range(rng.randrange(10))]
        first = checked(item, products)
        assert first == checked(item, products)
        rng.shuffle(products)
        second = checked(item, products)
        if first.kind == second.kind == "sure":
            assert {p.title for p in first.products} == {p.title for p in second.products}
