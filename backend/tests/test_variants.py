"""Each size has its own permanent code: create, label, scan, sell, restock, reprint, sell again."""
import uuid

import pypdfium2 as pdfium
import pytest
import zxingcpp

from app.models.barcode import BarcodeRule, ItemBarcode
from app.models.inventory import InventoryItem, InventoryStockLedger
from app.models.locations import StockMovement
from app.services import labels, variants
from app.services.auth import hash_password
from app.services.estimates import fingerprint

API = "/api/v1"


def sizes(**counts):
    return {"variants": [{"size": s.lstrip("s"), "quantity": q} for s, q in counts.items()]}


@pytest.fixture()
def shop(client, auth_headers, db, test_user):
    class Shop:
        def make(self, user=test_user, **kw):
            item = InventoryItem(user_id=user.id, **{"name": "Harbor Runner", "quantity": 4, "status": "in_stock", **kw})
            db.add(item)
            db.commit()
            return item.id

        def call(self, method, path, ok=200, **kw):
            res = client.request(method, API + path, headers=auth_headers, **kw)
            assert res.status_code == ok, res.text
            return res

        def variants(self, item):
            return self.call("GET", f"/inventory/{item}/variants").json()

        def codes(self, item):
            return {v["size"]: v["identifier"] for v in self.variants(item)["variants"]}

        def stock(self, item):
            out = self.variants(item)
            return out["quantity"], {v["size"]: v["quantity"] for v in out["variants"]}

        def restock(self, item, lines, ok=200, key=None, **kw):
            return self.call("POST", f"/inventory/{item}/restock", ok, json={
                "client_request_id": key or uuid.uuid4().hex, "lines": lines, **kw}).json()

        def own(self, item, size, code, ok=200):
            return self.call("PUT", f"/inventory/{item}/identifier", ok, json={"size": size, "code": code}).json()

        def scan(self, code):
            """Both scanners must agree."""
            a = self.call("GET", "/inventory/lookup", params={"code": code}).json()
            b = self.call("GET", "/scan/resolve", params={"code": code}).json()
            assert (a["item"] or {}).get("id") == (b["item"] or {}).get("id") and a["size"] == b["size"]
            return (a["item"] or {}).get("id"), a["size"]

        def sell(self, item, size=None, qty=1, ok=201):
            line = {"item_id": str(item), "quantity": qty, "unit_price": "100.00", **({"size": size} if size else {})}
            return self.call("POST", "/transactions/order", ok, json={"lines": [line], "method": "cash"}).json()

        def labels(self, item, wanted, **kw):
            """Print, then read every label back the way a phone would."""
            pdf = self.call("GET", f"/inventory/{item}/labels.pdf", params={
                "size": list(wanted), "copies": list(wanted.values()), "show": ["name", "variant", "price", "code"], **kw})
            return read(pdf.content)

    return Shop()


def read(content):
    out = []
    with pdfium.PdfDocument(content) as doc:
        for page in doc:
            image = page.render(scale=203 / 72).to_pil()
            out.append([b for b in zxingcpp.read_barcodes(image)])
    return out


def test_the_whole_life_of_an_item(shop, db):
    item = shop.make(sku="HR9060", color="Navy", expected_sell_price=179, custom_attributes=sizes(s10=2, s11=2))
    codes = shop.codes(item)
    assert codes == {"10": "HR9060-10", "11": "HR9060-11"}

    pages = shop.labels(item, {"11": 2})
    assert len(pages) == 2 and all({b.text for b in page} == {"HR9060-11"} and len(page) == 2 for page in pages)

    assert shop.scan(pages[0][0].text) == (str(item), "11")
    shop.sell(item, "11")
    assert shop.stock(item) == (3, {"10": 2, "11": 1})

    done = shop.restock(item, [{"size": "10", "quantity": 3}, {"size": "11", "quantity": 1}, {"size": "12", "quantity": 1}])
    assert (done["added"], done["quantity"], done["duplicate"]) == (5, 8, False)
    after = shop.codes(item)
    assert {k: after[k] for k in codes} == codes and after["12"] == "HR9060-12"

    before = shop.variants(item)
    ledger = db.query(InventoryStockLedger).count()
    assert [p[0].text for p in shop.labels(item, {"10": 1, "12": 1})] == ["HR9060-10", "HR9060-12"]
    assert shop.variants(item) == before and db.query(InventoryStockLedger).count() == ledger

    assert shop.scan("hr9060-11 ") == (str(item), "11")
    shop.sell(item, "11", 2)
    assert shop.stock(item) == (6, {"10": 5, "11": 0, "12": 1})
    shop.sell(item, "11", ok=409)
    # Sold out, restocked: still the same code.
    shop.restock(item, [{"size": "11", "quantity": 2}])
    assert shop.codes(item)["11"] == "HR9060-11" and shop.scan("HR9060-11") == (str(item), "11")


def test_items_without_sizes_get_one_code(shop, db):
    made_up = shop.make(category="shirts", color="Black", size="M")
    assert shop.codes(made_up) == {None: "TSH-BLK-M-0001"}
    typed = shop.make(sku="HR1", size="9")
    twin = shop.make(sku="HR1", size="9")
    bare = shop.make(sku="ABC", quantity=0)
    assert (shop.codes(typed), shop.codes(twin), shop.codes(bare)) == (
        {None: "HR1-9"}, {None: "HR1-9-2"}, {None: "ABC"})
    assert shop.scan("HR1-9-2") == (str(twin), None)
    symbols = shop.make(sku="日本")
    assert shop.codes(symbols) == {None: "ITEM"}
    # A sold-out plain SKU shared with a newer item finds the one in stock.
    newer = shop.make(sku="ABC")
    assert shop.scan("ABC") == (str(newer), None)
    assert shop.stock(bare) == (0, {None: 0})
    done = shop.restock(bare, [{"quantity": 2}])
    assert done["sized"] is False and done["quantity"] == 2
    shop.restock(typed, [{"size": "9", "quantity": 1}])
    assert shop.stock(typed) == (5, {None: 5})


def test_first_extra_size_keeps_old_labels_working(shop, db):
    item = shop.make(sku="HR2", size="9", upc="012345678905")
    old = shop.codes(item)[None]
    rsq = db.get(InventoryItem, item).rsq_code
    sale = shop.sell(item)["transactions"][0]["id"]
    done = shop.restock(item, [{"size": "10", "quantity": 2, "identifier": "my-ten"}])
    assert {v["size"]: (v["quantity"], v["identifier"]) for v in done["variants"]} == {"9": (3, old), "10": (2, "MY-TEN")}
    assert [v["codes"] for v in done["variants"] if v["size"] == "10"] == [[]]
    for code in (old, rsq, f"resqlo:item:{item}", "012345678905", "0012345678905"):
        assert shop.scan(code) == (str(item), "9"), code
    assert shop.scan("MY-TEN") == (str(item), "10")
    assert shop.scan("HR2") == (str(item), None)  # the style: the seller picks the size
    shop.call("POST", f"/transactions/{sale}/refund", 201, json={})
    assert shop.stock(item) == (6, {"9": 4, "10": 2})


def test_asks_which_size_the_existing_units_are(shop):
    item = shop.make(sku="HR3")
    out = shop.restock(item, [{"size": "M", "quantity": 1}], ok=409)
    assert out["detail"]["error"] == "current_size_needed" and shop.stock(item) == (4, {None: 4})
    shop.restock(item, [{"size": "M", "quantity": 1}], current_size=" S ")
    assert shop.stock(item) == (5, {"S": 4, "M": 1})
    empty = shop.make(sku="HR4", quantity=0, status="sold")
    shop.codes(empty)
    shop.restock(empty, [{"size": "M", "quantity": 1}, {"size": "L", "quantity": 1}])
    assert shop.stock(empty) == (2, {"M": 1, "L": 1}) and shop.scan("HR4") == (str(empty), None)


def test_restock_is_safe_to_repeat_and_all_or_nothing(shop, db):
    item = shop.make(sku="HR5", custom_attributes=sizes(s9=4))
    assert shop.restock(item, [{"size": "9", "quantity": 2}], key="once")["duplicate"] is False
    assert shop.restock(item, [{"size": "9", "quantity": 2}], key="once")["duplicate"] is True
    assert shop.stock(item) == (6, {"9": 6}) and db.query(StockMovement).filter_by(item_id=item).count() == 1
    shop.restock(item, [{"size": "9", "quantity": 3}], ok=409, key="once")
    shop.restock(item, [{"size": "9", "quantity": 1}, {"size": "9 ", "quantity": 1}], ok=422)
    shop.restock(item, [{"quantity": 1}], ok=422)
    shop.restock(item, [{"size": "9", "quantity": 1, "identifier": "NEW"}], ok=409)
    shop.make(sku="TAKEN")
    shop.restock(item, [{"size": "9", "quantity": 1}, {"size": "10", "quantity": 1, "identifier": "taken"}], ok=409)
    shop.restock(item, [{"size": f"x{i}", "quantity": 1} for i in range(200)], ok=409)
    assert shop.stock(item) == (6, {"9": 6})
    closed = shop.make(status="archived")
    shop.restock(closed, [{"quantity": 1}], ok=409)


def test_own_codes(shop, db, test_user):
    item = shop.make(sku="HR6", custom_attributes=sizes(s9=2, s10=2))
    assert shop.codes(item)["9"] == "HR6-9"
    shop.own(item, "9", "049000028911")
    assert shop.codes(item)["9"] == "049000028911"
    assert shop.scan("HR6-9") == shop.scan("0049000028911") == (str(item), "9")  # old label still works
    shop.own(item, "9", "049000028911")
    assert "code already belongs to size 9" in shop.own(item, "10", "049000028911", ok=409)["detail"].replace("That ", "")
    shop.own(item, "44", "X", ok=404)
    shop.own(item, "10", " ", ok=422)
    shop.own(item, "10", "Q" * 41, ok=422)
    shop.own(item, "10", "RSQ-000009", ok=422)
    other = shop.make(name="Other", sku="OTH")
    code = shop.codes(other)[None]
    assert "Other" in shop.own(item, "10", code, ok=409)["detail"]
    # A deleted item gives its code back.
    shop.call("DELETE", f"/inventory/{other}", 204)
    shop.own(item, "10", code)
    assert shop.scan(code) == (str(item), "10")
    # The seller's own scan rules never bend a printed code.
    db.add(BarcodeRule(user_id=test_user.id, name="strip", prefix="OT", lookup_field="auto"))
    shop.make(name="Trap", sku="H")
    db.commit()
    assert shop.scan("OTH") == (str(item), "10")


def test_linked_barcodes_can_name_a_size(shop):
    item = shop.make(sku="HR7", custom_attributes=sizes(s9=2, s10=2))
    code = shop.codes(item)["9"]
    path = f"/inventory/{item}/barcodes"
    assert shop.call("POST", path, 201, json={"code": "BOX10", "size": "10"}).json()["size_key"] == "10"
    assert shop.scan("BOX10") == (str(item), "10")
    shop.call("POST", path, 201, json={"code": "BOX10", "size": "9"})
    assert shop.scan("BOX10") == (str(item), "9")
    shop.call("POST", path, 404, json={"code": "B", "size": "77"})
    assert [x["code"] for x in shop.call("GET", path).json()] == ["BOX10"]
    shop.call("DELETE", f"{path}/{code}", 409)
    assert shop.own(item, None, "Z", ok=404)
    one = shop.make(sku="HR8")
    shop.codes(one)
    shop.own(one, None, "ONE")
    assert shop.own(one, None, "ONE")["variants"][0]["identifier"] == "ONE"


def test_removed_sizes(shop, db):
    item = shop.make(sku="HR9", custom_attributes=sizes(s9=2, s10=2))
    shop.codes(item)
    sale = shop.sell(item, "10")["transactions"][0]["id"]
    shop.call("PUT", f"/inventory/{item}", json={"custom_attributes": sizes(s9=2), "quantity": 2})
    assert shop.scan("HR9-10") == (str(item), "10")
    assert "size 10" in shop.own(item, "9", "HR9-10", ok=409)["detail"]
    shop.call("POST", f"/transactions/{sale}/refund", 201, json={})
    assert shop.stock(item) == (3, {"9": 2, "10": 1}) and shop.codes(item)["10"] == "HR9-10"
    # Down to one size, then none: the code follows the item.
    solo = shop.make(sku="HR10", custom_attributes=sizes(s9=2))
    shop.codes(solo)
    shop.call("PUT", f"/inventory/{solo}", json={"custom_attributes": {"variants": []}})
    assert shop.codes(solo) == {None: "HR10-9"}


def test_a_sale_never_guesses_the_size(shop):
    item = shop.make(sku="HR11", custom_attributes=sizes(s9=1, s10=1), quantity=2)
    assert shop.sell(item, ok=409)["detail"]["error"] == "size_needed"
    quick = {"item_id": str(item), "method": "cash", "gross_amount": "5.00"}
    shop.call("POST", "/transactions", 409, json=quick)
    shop.sell(item, "9")
    assert shop.call("POST", "/transactions", 201, json=quick).json()["variant_size"] == "10"
    assert shop.stock(item) == (0, {"9": 0, "10": 0})


@pytest.mark.parametrize("w,h,sheet", [(2.25, 1.25, False), (2, 1, False), (3, 2, False), (3.5, 1.125, False), (4, 6, False), (1, 0.75, False), (2.25, 1.25, True)])
@pytest.mark.parametrize("code", ["HR9060-11", "A-VERY-LONG-CUSTOM-IDENTIFIER-1234567890"])
def test_every_label_size_scans_and_stays_inside(shop, w, h, sheet, code):
    item = shop.make(name="Harbor Runner Reissue With A Long Name " * 3, color="Navy", size="11",
                     expected_sell_price=12345.5)
    shop.codes(item)
    shop.own(item, None, code)
    pages = shop.labels(item, {"": 1}, w=w, h=h, sheet=sheet)
    assert pages[0] and {b.text for b in pages[0]} == {code}
    out = shop.call("GET", f"/inventory/{item}/labels/preview", params={
        "w": w, "h": h, "show": ["name", "variant", "price", "code"]}).json()
    assert (out["code"], out["width"]) == (code, w)
    for op in out["ops"]:
        assert op["x"] >= 0 and op["x"] + op["w"] <= w + 1e-6 and 0 <= op["y"] <= h
    texts = [op["text"] for op in out["ops"] if "text" in op]
    assert "$12,345.50" in texts and "Size 11 / Navy" in " ".join(texts) or w == 1


def test_label_choices_and_limits(shop):
    item = shop.make(sku="HR12", custom_attributes=sizes(s9=2, s10=0))
    path = f"/inventory/{item}/labels"
    bare = shop.call("GET", f"{path}/preview", params={"size": "9"}).json()
    assert not [op for op in bare["ops"] if "text" in op]
    shop.call("GET", f"{path}/preview", 404)
    shop.call("GET", f"{path}.pdf", 404, params={"size": "55"})
    shop.call("GET", f"{path}.pdf", 422, params={"size": ["9", "10"], "copies": 1})
    shop.call("GET", f"{path}.pdf", 422, params={"size": "9", "copies": 0})
    shop.call("GET", f"{path}.pdf", 422, params={"size": "9", "copies": 601})
    # The pick-many screen prints a label per size in stock too.
    for style in ("price", "inventory"):
        bulk = shop.call("GET", "/inventory/labels.pdf", params={"ids": str(item), "style": style, "per_unit": True})
        assert [{b.text for b in page} for page in read(bulk.content)] == [{"HR12-9"}] * 2
    solo = shop.make(sku="SOLO", quantity=1)
    many = {"ids": f"{item},{solo}", "style": "label", "per_unit": True, "w": 2, "h": 1, "show": ["price"]}
    bulk = shop.call("GET", "/inventory/labels.pdf", params=many)
    assert [{b.text for b in page} for page in read(bulk.content)] == [{"HR12-9"}, {"HR12-9"}, {"SOLO"}]
    huge = shop.make(quantity=601)
    shop.call("GET", "/inventory/labels.pdf", 422, params={**many, "ids": str(huge)})
    gone = shop.make(sku="LONG-STYLE-CODE-123", custom_attributes=sizes(s9=0))
    bulk = shop.call("GET", "/inventory/labels.pdf", params={"ids": str(gone), "style": "inventory"})
    assert [{b.text for b in page} for page in read(bulk.content)] == [{"LONG-STYLE-CODE-123-9"}]


def test_other_businesses_are_invisible(shop, db, test_user):
    from app.models.user import User
    other = User(email="other-variants@example.com", password_hash=hash_password("x" * 12))
    db.add(other)
    db.commit()
    theirs = shop.make(user=other, sku="HR9060")
    for method, path in (("GET", "variants"), ("GET", "labels.pdf"), ("GET", "labels/preview")):
        shop.call(method, f"/inventory/{theirs}/{path}", 404)
    shop.restock(theirs, [{"quantity": 1}], ok=404)
    shop.own(theirs, None, "X", ok=404)
    mine = shop.make(sku="HR9060")
    variants.listing(db, variants.lock(db, other.id, theirs))
    db.commit()
    assert shop.codes(mine) == {None: "HR9060"}  # codes are per business
    assert shop.scan("HR9060") == (str(mine), None)


def test_scan_index_carries_sizes(shop):
    item = shop.make(sku="HR13", custom_attributes=sizes(s9=1, s10=3))
    shop.codes(item)
    row = shop.call("GET", "/inventory/scan-index").json()["items"][0]
    assert row["sizes"] == [{"size": "9", "quantity": 1, "codes": ["HR13-9"]}, {"size": "10", "quantity": 3, "codes": ["HR13-10"]}]
    assert "custom_attributes" not in row and row["codes"] == ["HR13-10", "HR13-9"]


def test_making_a_sku_keeps_the_price_estimate(shop, db):
    item = db.get(InventoryItem, shop.make(size="M"))
    before = fingerprint(item)
    shop.codes(item.id)
    db.refresh(item)
    assert item.sku and fingerprint(item) == before


def test_price_text_shrinks_instead_of_being_cut():
    ops = labels.variant_ops(labels.VariantLabel("A", name="N", price="$1,234,567.00"), 1, 1)
    assert "$1,234,567.00" in [op.get("text") for op in ops]


def test_one_identifier_per_size(shop, db):
    item = shop.make(custom_attributes=sizes(s9=1))
    shop.codes(item)
    shop.codes(item)
    assert db.query(ItemBarcode).filter_by(inventory_item_id=item, is_identifier=True).count() == 1
