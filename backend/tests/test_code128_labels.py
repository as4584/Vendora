from types import SimpleNamespace

import pypdfium2 as pdfium
import pytest
import zxingcpp
from PIL import Image

from app.services import code128, labels


def scan(image):
    return [r.text for r in zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.Code128)]


@pytest.mark.parametrize("value", ["A", "12", "12345", "a1234567b", "ABC12345", " !~", "00000000"])
def test_encode(value):
    widths = code128.encode(value)
    image = Image.new("L", ((sum(widths) + 20) * 2, 70), 255)
    x = 20
    for i, width in enumerate(widths):
        if i % 2 == 0:
            image.paste(0, (x, 0, x + width * 2, 70))
        x += width * 2
    assert scan(image) == [value]


@pytest.mark.parametrize("value", ["", "\n", "\x7f", "é"])
def test_invalid(value):
    with pytest.raises(ValueError):
        code128.encode(value)


def product(code):
    return labels.inventory_label_for(SimpleNamespace(
        id="01234567-89ab-cdef-0123-456789abcdef", name="Long product name " * 12,
        sku="TSH-BLK-M-0001", size="M", color="Black", location="A01-B2", rsq_code=code,
    ))


@pytest.mark.parametrize("layout", ["thermal", "large", "sheet"])
@pytest.mark.parametrize("location", [False, True])
def test_print(layout, location):
    codes = ["RSQ-000001", "RSQ-000128", "RSQ-999999", "RSQ-12345"]
    if layout == "sheet":
        codes = [f"RSQ-{i:06}" for i in range(1, 30)] + ["RSQ-999999"]
    if location:
        codes = [f"RSL-A{i:05}" for i in range(len(codes))]
        codes[0] = "RSL-XXXXXX"
        data = labels.build_location_labels_pdf(
            [labels.LocationLabel("A01-B2", "Shelf " * 30, c) for c in codes], layout)
    else:
        data = labels.build_inventory_labels_pdf([product(c) for c in codes], layout)
    with pdfium.PdfDocument(data) as doc:
        assert len(doc) == (1 if layout == "sheet" else len(codes))
        for i, code in enumerate(codes):
            page = doc[0 if layout == "sheet" else i]
            crop = (0, 0, 0, 0)
            if layout == "sheet":
                x = 0.1875 + i % 3 * 2.75
                y = 0.5 + i // 3
                crop = tuple(v * 72 for v in (x, 10 - y, 8.5 - x - 2.625, y))
            image = page.render(scale=203 / 72, crop=crop).to_pil()
            assert scan(image) == [code]
