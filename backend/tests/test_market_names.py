import json
from pathlib import Path

import pytest

from app.services.product_match import Product, judge, understand


CASES = json.loads(Path(__file__).with_name("data").joinpath("market_names.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_market_name(case):
    # SKU belongs to the specialist lookup. This checks name-only identification.
    verdict = judge(understand(case["name"]), [Product(t) for t in case["products"]])
    titles = [p.title for p in verdict.products]
    allowed = case["expect"]
    if isinstance(allowed, str):
        allowed = [allowed]
    if verdict.kind == "sure":
        assert titles and set(titles) == {case["right"]}, titles
    assert verdict.kind in allowed, (verdict.kind, titles)
    assert not set(titles).intersection(case["never"]), titles
    if case["right"] and verdict.kind != "none":
        assert case["right"] in titles
