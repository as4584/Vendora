"""Which trading card is it? Answers come from recorded replies of the real sites (tests/data/card_sites.json)."""
import asyncio
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from app.services import card_catalogs as cards
from app.services.price_types import ItemFacts, LookupFailed

SITES = json.loads(Path(__file__).with_name("data").joinpath("card_sites.json").read_text(encoding="utf-8"))
BY_ID = {f"{cards.MTG}/cards/{c['id']}": c for key, reply in SITES.items() if key.startswith("!") for c in reply["data"]}
REAL_CLIENT = httpx.AsyncClient


@pytest.fixture(autouse=True)
def sites(monkeypatch):
    """Fake card sites; put a status code in *broken* to make a site fail."""
    state = type("Sites", (), {"broken": {}, "calls": []})()

    def reply(request):
        url = f"https://{request.url.host}{request.url.path}"
        state.calls.append(url)
        if request.url.host in state.broken:
            return httpx.Response(state.broken[request.url.host], json={})
        found = SITES.get(request.url.params.get("q") or url) or BY_ID.get(url)
        return httpx.Response(200 if found else 404, json=found or {})

    monkeypatch.setattr(cards, "client", lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(reply), **kw))
    monkeypatch.setattr(cards, "_catalogs", {})
    monkeypatch.setattr(cards, "_broken_until", {})

    async def no_wait(_seconds):
        pass

    monkeypatch.setattr(cards.asyncio, "sleep", no_wait)
    return state


def look(name, **facts):
    return asyncio.run(cards.look_up(ItemFacts(name=name, **facts)))


@pytest.mark.parametrize("name, ref", [
    ("charizard ex 199/165", "pokemon:sv03.5-199:holofoil"),
    ("POKEMON CARD!! charzard EX #199/165 near mint", "pokemon:sv03.5-199:holofoil"),
    ("Charizard base set", "pokemon:base1-4:holofoil"),
    ("charizrd 4/102", "pokemon:base1-4:holofoil"),
    ("umbreon vmax 215/203", "pokemon:swsh7-215:holofoil"),
    ("moonbreon", "pokemon:swsh7-215:holofoil"),
    ("lightning bolt alpha", "mtg:"),
    ("black lotus unlimited", "mtg:"),
    ("dark magicain sdy-006", "ygo:SDY-006:Ultra Rare"),
])
def test_exact_cards(name, ref):
    found = look(name)
    assert found.status == "ok" and found.ref.startswith(ref)
    assert found.low == found.value == found.high > 0
    source = found.sources[0]
    assert source.name == "TCGplayer market price" and source.url.startswith("https://www.tcgplayer.com/")
    assert bool(source.date) != ref.startswith("ygo")  # that site doesn't say how old its prices are
    # The same card can be priced again later from its reference alone.
    assert asyncio.run(cards.price(found.ref)).value == found.value


@pytest.mark.parametrize("name", [
    "umbreon vmax evolving skies",  # $26, $78 or $2,051
    "pikachu 151",  # the number or the set
    "mtg black lotus",  # only one printing has a price; it may be another
    "umbreon 161/131",  # that number is Umbreon ex
    "charizard vmax 20/189 rainbow",  # number 20 is not the rainbow one
    "blue eyes white dragon SDK-001 blastoise",
    "pokemon scyther jungle 1st edition holo cheap plastic",
])
def test_asks_when_the_printing_is_unclear(name):
    found = look(name)
    assert found.status == "ask", found
    assert 1 <= len(found.options) <= 4 and all(o.price and o.title and o.ref for o in found.options)


@pytest.mark.parametrize("name, hint", [
    ("yugioh ash blossom", cards.YGO_CODE), ("pokemon pikachu", cards.NUMBER), ("pokemon", cards.UNKNOWN), ("charizard 999/999", cards.UNKNOWN),
    ("PSA 10 charizard 4/102", cards.RAW), ("japanese charizard 4/102", cards.RAW), ("charizard 4/102 damaged", cards.RAW),
    ("Giratina VSTAR GG69/GG70", cards.NO_PRICE), ("one piece luffy OP01-003", cards.OTHER_GAMES),
    ("2018 panini prizm luka doncic rc", cards.OTHER_GAMES), ("mtg lightning bolt", cards.MAGIC_SET),
    ("blue eyes 1st edition LOB-001", None), ("dark magician LOB-001", None), ("charizard 5/102", cards.UNKNOWN),
])
def test_says_how_to_help(name, hint):
    found = look(name)
    assert found.status == "no_match" and found.hint and len(found.hint) <= 200
    assert hint is None or found.hint == hint


@pytest.mark.parametrize("name", [
    "", "   ", "🔥🔥🔥", "a" * 5000, "black lotus", "Magic mouse", "magic eraser 6 count", "Potion 30", "Dyson V 8 vacuum",
    "pokemon booster box evolving skies", "pikachu plush", "charizard shirt", "Pokemon Scarlet nintendo switch", "gift card",
    "iPhone 13 128GB", "Lightning cable 3-pack", "nike dunk panda reverse", "Polo ex large", "reynolds foil", "Makita XDT13",
    "Supreme box logo tee", "'; DROP TABLE users;--", "()[]*+?\\", "Topps tiles",
])
def test_not_a_single_card(name):
    assert look(name) is None


def test_condition_cost_and_finish():
    assert look("charizard 4/102", condition="used").hint == cards.RAW
    assert look("charizard 4/102", cost=Decimal("3")).status == "ask"
    assert look("charizard 4/102", cost=Decimal("600")).status == "ok"
    assert look("scyther 10/64", category="Pokemon cards").status == "ask"  # first edition or not?
    first = look("scyther 10/64 1st edition")
    plain = look("scyther 10/64 unlimited holo")
    assert first.status == plain.status == "ok" and first.value > plain.value * 2


def test_site_trouble(sites):
    sites.broken = {"api.tcgdex.net": 500, "api.scryfall.com": 429}
    with pytest.raises(LookupFailed):
        look("pokemon charizard 4/102")
    calls = len(sites.calls)
    with pytest.raises(LookupFailed):
        look("pokemon charizard 4/102")
    assert len(sites.calls) == calls  # doesn't hammer a site that is down
    assert look("Ninja blender BL610") is None  # and other items carry on
    with pytest.raises(LookupFailed):
        asyncio.run(cards.price("pokemon:base1-4:holofoil"))


def test_an_old_list_is_better_than_none(sites, monkeypatch):
    assert look("charizard 4/102").status == "ok"
    for catalog in cards._catalogs.values():
        catalog.loaded -= cards.CATALOG_MAX_AGE * 2
    monkeypatch.setitem(SITES, cards.POKE + "/cards", {"surprise": 1})
    assert look("charizard 4/102").status == "ok"


@pytest.mark.parametrize("ref", ["", "pokemon", "pokemon:../../etc:holo", "pokemon:nope-1:holofoil", "pokemon:base1-4:gold", "ygo:XX-1:Rare", "x:y:z"])
def test_price_of_something_that_is_gone(ref):
    assert asyncio.run(cards.price(ref)) is None
