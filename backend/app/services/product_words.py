"""Word lists for product_match: what sellers and stores write around a product name."""
 
from .smart_search import NICKNAMES

NOISE = set("""
a an the and of my this that is it me dm pm message please great deal details local downtown cash nice good excellent condition mint
sale selling sell price firm obo shipped shipping pickup only brand authentic genuine original
new used preowned worn bnwt nwt nwot nib bnib ds sealed unopened like never gently
size sz xs xxs small medium large xl xxl xxxl mens men womens women unisex
item items misc miscellaneous stuff assorted other one thing things unknown untitled test testing asdf qwerty na none ucs w
""".split())

GENERIC = set("""
black white red blue green yellow orange purple pink brown grey tan beige navy gold silver cream multi color colour
tee tshirt shirt hoodie sweater sweatshirt jacket coat pants jeans shorts dress skirt socks hat cap
shoe sneaker boot bag belt watch ring necklace bracelet earrings candle mug cup lamp chair table desk book toy
card game phone bottle can box pack set cotton leather wood wooden metal plastic glass vintage handmade thrift
kids baby youth pro max mini plus ultra lite new
""".split())

# A title about another object can contain the entire search verbatim.
EXCLUDE = set("""
lot lots bundle bulk wholesale parts part broken repair replacement compatible fits case cover protector
charger cable sticker decal poster manual empty laces insole keychain replica custom read damaged modded modified
shirt tshirt tee hoodie socks matching skin sleeve stand holder mount strap band adapter dock remote shell
screen battery accessory accessories insert packaging motor blade lid filter refill figure figurine miniature toy plush modelkit print art
refurb refurbished renewed preowned used worn fake knockoff imitation dupe repro reproduction
inspired aftermarket generic refurbished remanufactured display dummy ornament charm pin patch pouch wallet
controller headset grip game cartridge silicone tempered housing bezel keyboard stylus box
""".split())

# Always disqualifying, even when mentioned in passing ("with broken screen").
DAMAGED = set("""
broken damaged parts repair refurb refurbished renewed remanufactured restored replica fake knockoff imitation dupe
repro reproduction modded modified custom dummy empty
""".split())

# A different product with nearly the same name.
MODEL_VARIANTS = set("pro max mini plus ultra lite slim se fe oled elite mark2 mark3".split())

# Things sold in several versions at different prices. One word from a family rules out the others.
FAMILIES = {w: family for family, words in {
    "age": "kids gs youth toddler infant baby junior grade adult",
    "edition": "digital disc standard deluxe collectors limited anniversary",
    "format": "book dvd bluray cd vinyl vhs card game toy",
    "binding": "hardcover paperback audiobook",
    "grade": " ".join(f"{g}{n}" for g in ("psa", "bgs", "cgc", "sgc") for n in (*range(1, 11), "8.5", "9.5")),
    "console": "seriesx seriess models modelx modelxs modelxr",
}.items() for w in words.split()}

# Descriptions that don't change what the product is.
FILLER = set("""
running basketball training walking retro low high mid top sneaker athletic casual fashion classic professional premium
wireless bluetooth noise canceling cancelling headphone earbud smartphone smart cellphone mobile cell unlocked
kitchen electric cordless compact portable boost series edition gen generation style official us usa version type model
road full inch unlocked
apple microsoft samsung google sony nintendo nike adidas jordan logitech in by from at to or w home office outdoor pair count
""".split())

# Details that can change the price but that sellers often leave out. Two results that
# differ in one of these are different products, so we ask.
TRAITS = {
    "color": {"black": "black noir", "white": "white blanc", "red": "red", "blue": "blue navy", "green": "green olive",
              "grey": "grey gray silver", "pink": "pink", "brown": "brown", "purple": "purple", "orange": "orange",
              "yellow": "yellow", "gold": "gold", "cream": "cream beige tan natural sail"},
    "cut": {"low": "low", "mid": "mid", "high": "high hi"},
    "bracelet": {"jubilee": "jubilee", "president": "president", "oysterband": "oysterband"},
}
TRAITS = {trait: {w: value for value, words in values.items() for w in words.split()} for trait, values in TRAITS.items()}
CLOTHES = set("tee tshirt shirt hoodie sweater sweatshirt jacket coat pants jogger sweatpants jeans shorts dress skirt sock hat cap crewneck vest".split())

# Same thing, written differently. Applied in order to lowercase text, before splitting into words.
REWRITES = (
    (r"be@rbrick", "bearbrick"), (r"\ba bathing ape\b", "bape"), (r"\bfog\b(?= essentials)", "fear of god"),
    (r"\blv\b", "louis vuitton"), (r"\bbogo\b", "box logo"), (r"\bhooded sweatshirt\b", "hoodie"),
    (r"\bt[- ]?shirts?\b", "tee"), (r"\bgray\b", "grey"), (r"\b(?:eight|8)[ -]ball\b", "eightball"),
    (r"\b([sf])[/ ]?([sw]) ?(?:20)?(\d\d)\b", r"\1\2\3"),  # S/S 24, FW2023
    (r"\bair jordan\b", "jordan"), (r"\baj ?(\d{1,2})s?\b", r"jordan \1"), (r"\bpandas\b", "panda"),
    (r"\bspider[- ]man\b", "spiderman"), (r"\bat-at\b", "atat"), (r"\bg[- ]shock\b", "gshock"),
    (r"\brolex sub\b", "rolex submariner"), (r"\bdj ?(36|41)\b", r"datejust \1"),
    (r"\boyster(?! perpetual)\b", "oysterband"), (r"\bstainless steel\b", "steel"), (r"\bjogger pants\b", "jogger"),
    (r"\b(?:mk|mark)[ .-]*(?:iii|3)\b", "mark3"), (r"\b(?:mk|mark)[ .-]*(?:ii|2)\b", "mark2"),
    (r"(?<=[a-z] )iii\b", "3"), (r"(?<=[a-z] )ii\b", "2"),
    (r"\bvinyl figures?\b", " "),
    (r"\b(\d{3,4})v(\d)\b", r"\1 v\2"),  # 990v3
    (r"\b([a-z]{1,2}\d{4})[- ]?(\d{3})\b", r"\1\2"), (r"\b(\d{6})-(\d{3})\b", r"\1\2"),  # Nike style codes
    (r"\b([a-z]{1,4})-(\d{3,5})\b", r"\1\2"),  # GA-2100
    (r"\bgalaxy(?=[a-z]\d)", "galaxy "),
)

ALIASES = dict(zip(
    "yzy blendr controler addidas adiddas iphnoe iphne ipone samsng nintndo playstaion pokemom".split(),
    "yeezy blender controller adidas adidas iphone iphone iphone samsung nintendo playstation pokemon".split(),
))
ALIASES.update({word + "s": word for word in """
case cover protector charger cable sticker decal poster insole keychain shirt tee jogger hoodie shoe sneaker
boot bag toy card game book pack set bottle candle mug figure controller skin sleeve stand holder strap band
""".split()})
ALIASES.update({key: values[0].replace("air jordan", "jordan") for key, values in NICKNAMES.items()})
ALIASES.update({"ps": "playstation", "jordans": "jordan", "airpod": "airpods"})
