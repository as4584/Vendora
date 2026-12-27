"""Realistic store and eBay titles, the way they are really written, across kinds of shops."""
from decimal import Decimal

import pytest

from app.services.product_match import Product, judge, understand

SURE = [
    ("ninja blender bl610", "Ninja Professional Blender 1000W with 72 oz. Pitcher BL610"),
    ("LEGO 75192", "LEGO Star Wars Millennium Falcon 75192 Building Kit (7541 Pieces)"),
    ("sony wh1000xm5 headphones", "Sony WH-1000XM5 Wireless Noise Canceling Headphones - Black"),
    ("levis 501 jeans", "Levi's Men's 501 Original Fit Jeans"),
    ("Dewalt DCD771 drill", "DEWALT 20V MAX Cordless Drill Driver DCD771"),
    ("nike pegasus 40", "Nike Pegasus 40 Men's Road Running Shoes"),
    ("iphone 13 pro 128gb", "Apple iPhone 13 Pro 128GB Unlocked Smartphone"),
    ("xbox series x", "Microsoft Xbox Series X"),
    ("kitchenaid ksm150", "KitchenAid Artisan Series 5 Quart Tilt-Head Stand Mixer KSM150PS"),
    ("nintendo switch oled", "Nintendo Switch OLED Model with White Joy-Con"),
]
WRONG = [  # must never be priced as the item
    ("iphone 13", "Apple iPhone 13 Pro Max 1TB"),
    ("iphone 4s", "Apple iPhone 4 16GB"),
    ("xbox series x", "Xbox Series S 512GB Console"),
    ("nintendo switch", "Mario Kart 8 Deluxe - Nintendo Switch"),
    ("ps5", "Marvel's Spider-Man 2 - PlayStation 5"),
    ("ps5", "PlayStation Portal Remote Player for PS5 Console"),
    ("ninja blender bl610", "Replacement 72oz Pitcher for Ninja Blender BL610"),
    ("ninja blender bl610", "Ninja BL610 Blender Blade Assembly"),
    ("nike dunk low", "Nike Dunk Low (TD) Toddler Shoes"),
    ("coca cola 12oz can", "Coca-Cola Soda 12 oz Cans, 24 Pack"),
    ("coca cola", "Coca-Cola Vintage Metal Tin Sign"),
    ("rolex submariner", "Rolex Submariner Style Homage Watch"),
    ("charizard 4/102", "Charizard 4/102 Base Set PSA 9 MINT"),
    ("pokemon booster box", "Pokemon Booster Pack"),
    ("harry potter", "Harry Potter and the Chamber of Secrets Hardcover"),
    ("gucci belt", "Gucci Marmont Shoulder Bag"),
    ("yeti rambler 20oz", "Yeti Rambler 30 oz Tumbler"),
    ("dyson v11", "Dyson V11 Battery Pack"),
    ("dyson v11", "Dyson V11 Outsize"),
    ("apple watch series 8", "Apple Watch Series 8 Sport Band"),
    ("macbook air", "Apple MacBook Pro 14 inch M3"),
    ("macbook air", "Apple MacBook Air 13 inch M3 16GB 512GB"),
    ("chanel no 5", "Chanel No 5 Eau de Parfum Sample 1.5ml"),
    ("jordan 1", "Air Jordan 1 Mid GS"),
    ("jordan 1", "Jordan 11 Retro"),
    ("tide pods", "Tide Pods Laundry Detergent 112 Count"),
    ("canon camera", "Canon EOS R5 Mirrorless Camera"),
    ("samsung tv 55 inch", "Samsung 65 Inch QLED TV"),
    ("ipad", "iPad Air 11-inch M2 128GB"),
    ("vintage lamp", "Tiffany Style Table Lamp"),
    ("stanley cup", "Stanley Quencher H2.0 40 oz Tumbler"),
    ("supreme hoodie", "Supreme Box Logo Hooded Sweatshirt FW21"),
    ("apple", "Apple Watch"),
    ("nike shoes", "Nike Shoes"),
    ("chanel bag", "Chanel Bag"),
    ("iphone", "iPhone 13"),
    ("sony headphones", "Sony Headphones WHCH520"),
    ("advil 200mg", "Advil 200mg 300 Tablets"),
    ("1 dollar bill", "1928 $1 Silver Certificate Star Note"),
]


def shop(title):
    return Product(title, (("Target", Decimal(50)), ("Walmart", Decimal(55))))


@pytest.mark.parametrize("name,title", SURE)
def test_recognised(name, title):
    assert judge(understand(name), [shop(title)]).kind == "sure"


@pytest.mark.parametrize("name,title", WRONG)
def test_never_priced_as_something_else(name, title):
    assert judge(understand(name), [shop(title)]).kind != "sure"


def test_wrong_ones_are_ignored_next_to_the_right_one():
    right = "Ninja Professional Blender 1000W BL610"
    noise = ["Lid for Ninja BL610", "Ninja BL660 Blender", "Ninja BL610 Refurbished", "Ninja Air Fryer AF101"]
    verdict = judge(understand("ninja blendr bl610"), [shop(t) for t in [*noise, right]])
    assert verdict.kind == "sure" and [p.title for p in verdict.products] == [right]


def test_the_same_shoe_in_two_sizes_is_one_choice():
    products = [
        Product("Nike Dunk Low Retro Panda (DD1391 100) - 9", (("Walmart", Decimal(98)),), "Nike", "5671940"),
        Product("Nike Dunk Low Retro Panda (DD1391 100) - 11", (("Journeys", Decimal(165)),), "Nike", "DD1391-100"),
        Product("Nike Dunk Low Retro Panda (2021) DD1503 101", (("Newegg", Decimal(120)),), "Nike dunk", "DD1503 101"),
    ]
    verdict = judge(understand("nike dunks panda"), products)
    assert verdict.kind == "ask" and len(verdict.products) == 2


@pytest.mark.parametrize("barcode,name,kind", [
    ("036000291452", "Black Tee", "sure"), ("036000291452", "", "sure"), ("036000291452", "Kleenex Tissue", "sure"),
    ("036000291452", "Sony Walkman", "ask"),
])
def test_barcodes(barcode, name, kind):
    product = Product("Kleenex Facial Tissue 100 Count", (("Target", Decimal(3)),), ean="0036000291452")
    assert judge(understand(name, barcode=barcode), [product]).kind == kind
