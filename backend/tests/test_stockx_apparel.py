"""Clothes on StockX: only a listing that agrees on every word is an answer."""
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

import pytest

from app.services import stockx_prices as sx
from app.services.price_types import ItemFacts
from app.services.stockx_apparel import pick, search_text


def row(title, color="", brand="Denim Tears", retail=None, **more):
    return {"productId": title.replace(" ", "-").replace("/", "-")[:60], "title": title, "brand": brand,
            "productType": "streetwear", "productAttributes": {"color": color, "retailPrice": retail}, **more}


WREATH = [
    row("Denim Tears Black Cotton Wreath Hoodie Purple", "Purple"),
    row("Denim Tears Cotton Wreath Hoodie Grey", "Grey"),
    row("Denim Tears Cotton Wreath Zip Hoodie Grey", "Grey"),
    row("Denim Tears The Cotton Wreath Sweatpants Grey", "Grey"),
    row("Denim Tears Kids Cotton Wreath Sweatpants Grey", "Grey"),
    row("Denim Tears x CPFM Cactus Tears Wreath Hoodie Navy", "Navy"),
]
SPIDER = [
    row("Sp5der OG Web Sweatpants Camo", "Camo", "Sp5der"),
    row("Sp5der Heavy Web Sweatpant Black", "Black", "Sp5der"),
    row("Sp5der VVS Hoodie Heather Grey", "Heather Grey", "Sp5der"),
    row("Sp5der Atlanta Hoodie Pink", "Pink", "Sp5der"),
]


@pytest.mark.parametrize("name,brand,rows,title", [
    ("Cotton Wreath The Hoodie Grey🟢", "DENIM TEAR", WREATH, "Denim Tears Cotton Wreath Hoodie Grey"),
    ("wreath sweatpant gray", "Denim Tears", WREATH, "Denim Tears The Cotton Wreath Sweatpants Grey"),
    ("CPFM Cactus Tears Wreath Hoodie Navy", "DENIM TEAR", WREATH, "Denim Tears x CPFM Cactus Tears Wreath Hoodie Navy"),
    ("VVS HOODIE GREY", "SP5DER", SPIDER, "Sp5der VVS Hoodie Heather Grey"),
    ("Pink/ATL Hoodie", "SP5DER", SPIDER, "Sp5der Atlanta Hoodie Pink"),
])
def test_same_item_in_the_sellers_words(name, brand, rows, title):
    kind, found = pick(name, rows, brand=brand)
    assert (kind, [r["title"] for r in found]) == ("sure", [title])


@pytest.mark.parametrize("name,brand,rows", [
    ("The Cotton Wreath Hoodie Black", "DENIM TEAR", WREATH),  # the purple one is not black
    ("PURPLE OG WEB SWEATPANTS", "SP5DER", SPIDER),  # nor is the camo pair purple
    ("Purple", "DENIM TEAR", WREATH),
    ("Hoodie Scarecrow", "DENIM TEAR", WREATH),
    ("Cotton Wreath Hoodie Grey", "Hellstar", WREATH),
    ("", None, WREATH),
])
def test_never_offers_something_else(name, brand, rows):
    kind, found = pick(name, rows, brand=brand)
    assert kind != "sure"
    assert "Purple" not in str(found) and "Camo" not in str(found)


def test_what_the_seller_left_out_is_a_question():
    kind, found = pick("Heavy Web Sweatpants", SPIDER, brand="SP5DER")
    assert (kind, found) == ("ask", [SPIDER[1]])
    seasons = [row("Sp5der Web Tee (FW24) Black", "Black", "Sp5der"), row("Sp5der Web Tee Black", "Black", "Sp5der")]
    assert pick("Web Tee Black", seasons, brand="Sp5der")[0] == "ask"
    assert pick("Web Tee SS25 Black", seasons, brand="Sp5der") == ("ask", [seasons[1]])


def test_blue_on_white_is_not_white_on_blue():
    tee = [row("BAPE College Tee White/Blue", "White/Blue", "BAPE")]
    assert pick("College Tee White/Blue", tee, brand="BAPE")[0] == "sure"
    assert pick("College Tee Blue/White", tee, brand="BAPE")[0] == "ask"


def test_brand_without_a_store_of_its_own():
    rows = [row("Mixed Emotion Scar Tee Black", "Black", "Mixed Emotion")]
    assert pick("SCARS ME TEE BLK", rows, brand="MIXED EMOTIONS") == ("sure", rows)
    assert pick("Scar Tee Black", rows)[0] == "none"


def listed(brand, *titles):
    """Listings from "line | color"."""
    return [row(t.replace(" | ", " "), t.partition(" | ")[2], brand) for t in titles]


DENIM = listed("Denim Tears", "Denim Tears Cotton Wreath Hoodie | Brown", "Denim Tears The Cotton Wreath Sweatpants | Light Blue",
               "Denim Tears The Cotton Wreath Sweatshirt | Royal Blue", "Denim Tears Cotton Wreath Crewneck Sweatshirt | Black",
               "Denim Tears Mono Cotton Wreath Sweatpants | White")
HOODED = listed("Supreme", "Supreme Box Logo Hooded Sweatshirt (FW24) | Black", "Supreme Playboi Carti Tee | Black",
                "Supreme S Logo Sweatpant | Red", "Supreme New Era Box Logo Beanie | Red")
LEGO = listed("Gallery Dept.", "Gallery Dept. Lego Sweat Pants | Black", "Gallery Dept. Dept Gym Sweatpants | Black")
APE = listed("BAPE", "BAPE Color Camo Big Ape Head Tee | White/Red", "BAPE Pirate Baby Milo Tee | White",
             "BAPE ABC Camo Shark Full Zip Hoodie | Blue", "BAPE x Pokemon Tee #3 | Black")
SPIDERS = SPIDER + listed("Sp5der", "Sp5der Acai Hoodie | Purple", "Sp5der Beluga V2 Hoodie | Acai", "Sp5der Cropped Hoodie | Egg Shell")
SPIDERS += listed("Travis Scott", "Travis Scott x Sp5der Hoodie | Red")
GOD = listed("Fear of God", "Fear of God Essentials Fleece Essential Sweatpant | Black", "Fear of God Essentials NBA Hoodie (SS25) | Black",
             "Fear of God Essentials Crewneck Sweatshirt | Seal") + listed("Jordan", "Jordan Essentials Slam Dunk Hoodie | Black")


@pytest.mark.parametrize("name,brand,rows,kind,title", [
    # Pieces sellers and StockX write differently, in any order.
    ("cotton wreath sweat pants light blue", "Denim Tears", DENIM, "sure", DENIM[1]),
    ("Box Logo Hoodie FW24 Black", "SUPREME", HOODED, "sure", HOODED[0]),
    ("black sweatshirt cotton wreath crew neck", "Denim Tears", DENIM, "sure", DENIM[3]),
    # Slips of the finger, also in the brand and in words the brand makes redundant.
    ("cottno wreath hoddie brown", "Denim Tears", DENIM, "sure", DENIM[0]),
    ("Galery Dept Lego Sweat Pants Black", "GALLERY", LEGO, "sure", LEGO[0]),
    ("Supree Box Logo Hoodie FW24 Black", None, HOODED, "sure", HOODED[0]),
    ("Black Play Boy Carti Tee", "SUPREME", HOODED, "ask", HOODED[1]),
    # The seller's own notes.
    ("cotton wreath hoodie brown size 32 x2 (old batch)", "Denim Tears", DENIM, "sure", DENIM[0]),
    # A looser name for the piece.
    ("The Cotton Wreath Hoodie Royal Blue", "DENIM TEAR", DENIM, "ask", DENIM[2]),
    ("Mono Wreath Pants White", "DENIM TEAR", DENIM, "ask", DENIM[4]),
    # Camo is the pattern here, not a color that contradicts the listing's.
    ("Color Camo Big Ape Head", "BAPE", APE, "ask", APE[0]),
    ("ABC Camo Shark Full Zip Hoodie Light Blue", "BAPE", APE, "ask", APE[2]),
    # Baby Milo is a character, not a baby's size.
    ("Pirate Milo Tee White", "BAPE", APE, "ask", APE[1]),
    # Acai names a hoodie here and a color there.
    ("PURPLE ACAI HOODIE LA", "SP5DER", SPIDERS, "ask", SPIDERS[4]),
    ("Eggshell Cropped Hoodie", "SP5DER", SPIDERS, "sure", SPIDERS[6]),
    # Filed under the partner's name.
    ("Sp5 x Travis Scott Hoodie Red", "SP5DER", SPIDERS, "sure", SPIDERS[7]),
    ("x Sp5der Hoodie Red", "Travis Scott", SPIDERS, "sure", SPIDERS[7]),
    ("Essentials Slam Dunk Hoodie Black", "Jordan", GOD, "sure", GOD[3]),
    ("Black NBA Fleece Hoodie (SS25)", "ESSENTIALS", GOD, "ask", GOD[1]),
])
def test_careless_names_find_their_listing(name, brand, rows, kind, title):
    assert pick(name, rows, brand=brand) == (kind, [title])


@pytest.mark.parametrize("name,brand,rows,title", [
    ("NBA Hoodie Black", "ESSENTIALS", GOD, GOD[1]),  # the season wasn't said, and there may be others
    ("Essentials Fleece Sweatpants Black", "ESSENTIALS", GOD, GOD[0]),  # the brand, or the Essential sweatpants?
    ("Logo Sweatpants Red", "SUPREME", HOODED, HOODED[2]),  # that one is the S Logo
    ("Mono Wreath Sweat White", "DENIM TEAR", DENIM, DENIM[4]),  # pants, shorts or a shirt
])
def test_a_guess_is_a_question(name, brand, rows, title):
    assert pick(name, rows, brand=brand) == ("ask", [title])


@pytest.mark.parametrize("name,brand,rows", [
    ("Pokemon #2 Tee Black", "BAPE", APE),
    ("Black Dog Tag Tee", "Vale Wholesale", listed("Vale Forever", "Vale Forever Dogs of War Tee | Black")),
    ("Dark Oatmeal Hoodie (SS20)", "ESSENTIALS",
     listed("Fear of God", "Fear of God Essentials Yankees Hoodie | Dark Sapphire/Oatmeal Heather")),
])
def test_something_else_is_not_offered(name, brand, rows):
    assert pick(name, rows, brand=brand) == ("none", [])


def test_the_title_says_more_than_the_color_field():
    rows = [row("BAPE ABC Camo Shark Tee Black/Pink", "Black/Pink/Gold", "BAPE"),
            row("BAPE ABC Camo Shark Tee (SS25) Black/Pink", "Black/Pink", "BAPE")]
    assert pick("Shark ABC Camo Tee Black/Pink SS25", rows, brand="BAPE") == ("sure", rows[1:])
    assert pick("Shark ABC Camo Tee Black/Pink", rows, brand="BAPE") == ("ask", rows)
    # Two listings can share a title and differ in color.
    short = [row("Sp5der Beluga Double Layer Short", c, "Sp5der") for c in ("Slate", "Tory Blue")]
    assert pick("Beluga Double Layer Short", short, brand="SP5DER") == ("ask", short)


def test_another_brand_in_the_results_does_not_hide_the_sellers():
    rows = listed("New Era", "New Era Yankees Cap | Red") + HOODED
    assert pick("New Era Box Logo Beanie Red", rows, brand="SUPREME") == ("sure", [HOODED[3]])


def test_accents_do_not_matter():
    rows = listed("Supreme", "Supreme Comme Des Garcons Box Logo Tee | Black")
    assert pick("Comme Des Garçons Box Logo Tee Black", rows, brand="SUPREME") == ("sure", rows)


def test_search_uses_the_brand_stockx_knows():
    assert search_text("Black Target Tee", "Vale Wholesale") == "Vale Forever Black Target Tee"
    assert search_text("Sakura Tee🔴 (Old Batch)", "BAPE TSZips") == "BAPE Sakura Tee"


def size(bid, ask):
    return {"highest_bid": bid and Decimal(bid), "lowest_ask": ask and Decimal(ask), "last_sale": None}


@pytest.fixture
def api(monkeypatch):
    service = Mock()
    service.is_connected.return_value = True
    service.search = AsyncMock(return_value=[row("Denim Tears Cotton Wreath Hoodie Grey", "Grey", retail=150)])
    service.get_product = AsyncMock(return_value=row("Denim Tears Cotton Wreath Hoodie Grey", "Grey", retail=150))
    monkeypatch.setattr(sx, "stockx_service", service)
    return service


@pytest.mark.asyncio
@pytest.mark.parametrize("sizes,kind,value", [
    ([size(100, 140), size(100, None), size(100, 150)], "market", 120),
    ([size(150, 375)], "retail", 150),  # the middle, 262, is nobody's price
    ([size(20, 400), size(20, None)], "retail", 150),  # lowball offers and a hopeful price
    ([size(200, None), size(200, None)], "market", 200),  # buyers already pay more than it cost
    ([size(None, 90)], "market", 90),  # nobody pays more than the cheapest one for sale
    ([size(None, None)], "retail", 150),
    ([], "retail", 150),
])
async def test_price_of_clothes(api, sizes, kind, value):
    api.product_market = AsyncMock(return_value=sizes)
    found = await sx.look_up(None, 1, ItemFacts("Cotton Wreath Hoodie Grey", brand="DENIM TEAR", size="M / L"))
    assert (found.status, found.kind, found.value) == ("ok", kind, value)
    assert found.low <= found.value <= found.high and found.sources
    again = await sx.price(None, 1, found.ref)
    assert (again.value, again.ref) == (found.value, found.ref)


@pytest.mark.asyncio
async def test_known_item_without_any_price_is_named(api):
    api.search.return_value = [row("Denim Tears Cotton Wreath Hoodie Grey", "Grey")]
    api.product_market = AsyncMock(return_value=[])
    found = await sx.look_up(None, 1, ItemFacts("Cotton Wreath Hoodie Grey", brand="DENIM TEAR"))
    assert found.status == "no_match" and "Denim Tears Cotton Wreath Hoodie Grey" in found.hint
