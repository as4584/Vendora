"""Random card-grid workbooks (made-up products) where the true stock is known.

Every product must come back once with its name, sizes and counts, and every
card that can't be imported as it stands must be reported, never dropped.
CI runs 120 workbooks; set CARD_FUZZ_SEEDS=5000 locally to dig deeper.
"""
import io
import os
import random

import pytest
from openpyxl import Workbook

from app.services.spreadsheet_import import rows_from_bytes

SIZE_SETS = [
    ["XS", "S", "M", "L", "XL", "2XL"], ["S", "M", "L", "XL", "XXL"], ["Small", "Medium", "Large", "X-Large"],
    [28, 30, 32, 34, 36, 38], [7.5, 8, 8.5, 9, 9.5, 10, 11], ["O/S"], ["OS"],
    ["12M\n80cm", "2T\n90cm", "3T\n100cm"], ["12M\n(80/55cm)", "2T\n(90/60cm)"], ["S/M", "L/XL"],
    ["XXS", "XS", "S", "M"], ["W30", "W32", "W34"], ["US 8", "US 9.5", "US 10"], ["7 1/8", "7 1/4", "7 1/2"],
    ["Tall", "Petite", "Regular"], ["34B", "36C"],
]
ADJECTIVES = ["Quiet", "Harbor", "Lumen", "Pine", "Velvet", "Orbit", "Cobalt", "Maple"]
KINDS = ["Hoodie", "Tee", "Sweatpants", "Cap", "Shorts", "Runner 550", "Crewneck\nHeather", "Hoodie $80"]
COLORS = ["Navy", "Black", "Cream"]
HEADINGS = [("Size", "QTY"), ("Sizes ", "Qty"), ("SIZE", "Quantity"), ("Size/OS", "QTY")]


def _written(rng: random.Random, n: int):
    """The same count, the ways people type it."""
    ways = [n, n, n, float(n), str(n), f" {n} ", f"{n} left", f"x{n}", f"{n} pcs", f"{n}+"]
    if n > 1:
        ways.append(f"{n - 1}+1")
    if n == 0:
        ways += [None, "-", "sold out"]
    return rng.choice(ways)


UNREADABLE = [-3, "-2", 1.5, "3 sold", "ask Mo", "2-3", 4_006_381_333_931]


def _workbook(seed: int):
    """(xlsx bytes, true products, true problem cards)."""
    rng = random.Random(seed)
    book = Workbook()
    book.remove(book.active)
    products, problems = [], []
    for tab_no in range(rng.randint(1, 3)):
        sheet = book.create_sheet(f"BRAND {tab_no}")
        if tab_no and rng.random() < 0.15:
            sheet.sheet_state = "hidden"
        wide = rng.random() < 0.5  # name | photo | size | qty, or name | size | qty
        step, size_at = (4, 2) if wide else (4, 1)
        across, shelf_top = rng.randint(1, 4), rng.randint(1, 3)
        heading = rng.choice(HEADINGS)
        for shelf in range(rng.randint(1, 5)):
            if shelf and rng.random() < 0.2:
                sheet.cell(shelf_top, 1, rng.choice(["NEW DROP", "WINTER"]))
                shelf_top += 1
            lowest, titled = 0, sheet.cell(max(shelf_top - 1, 1), 1).value in ("NEW DROP", "WINTER")
            for card in range(across):
                left = 1 + card * step
                row = shelf_top + (rng.choice([0, 0, 0, 1, 2]) if not titled else 0)  # cards don't always line up
                size_col, qty_col = left + size_at, left + size_at + 1
                sizes = rng.choice(SIZE_SETS)
                if (shelf, card) == (0, 0) and sizes[0] in ("Tall", "34B"):
                    sizes = SIZE_SETS[0]
                # A section title right above a nameless card reads like its name.
                named = rng.random() < 0.9 or (titled and card == 0)
                name = f"{rng.choice(ADJECTIVES)} {rng.choice(KINDS)}"
                true_name = " ".join(name.replace("$80", "").split())
                counts = [rng.choice([0, 0, 1, 2, 3, 12]) for _ in sizes]
                cells = [_written(rng, n) for n in counts]
                if len(sizes) == 1 and named and rng.random() < 0.3 and counts[0]:
                    sizes, cells = ["O/S"], [counts[0]]
                    blank_size = True
                else:
                    blank_size = False
                unreadable = named and rng.random() < 0.08
                if unreadable:
                    cells[rng.randrange(len(cells))] = rng.choice(UNREADABLE)
                total_row = row + rng.choice([0, 0, 3])
                if named:
                    sheet.cell(row, left, name)
                    if wide and rng.random() < 0.15:
                        color = rng.choice(COLORS)
                        sheet.cell(row, left + 1, color)
                        true_name += f" {color}"
                    elif rng.random() < 0.1:
                        color = rng.choice(COLORS)
                        sheet.cell(row + 1, left, color)
                        true_name += f" {color}"
                    elif total_row == row and rng.random() < 0.1:
                        sheet.cell(row + 2, left, "restock friday")
                        sheet.cell(total_row, size_col, "Total")
                if rng.random() < 0.8:
                    sheet.cell(total_row, size_col, "Total")
                    sheet.cell(total_row, qty_col, sum(counts) if rng.random() < 0.5 else None)
                if named and rng.random() < 0.2:
                    sheet.cell(row + 1, left + (1 if wide else 0), 80) if sheet.cell(row + 1, left).value is None else None
                if shelf == 0 or rng.random() < 0.85 or not isinstance(sizes[0], str) or len(sizes) == 1 or sizes[0] in ("Tall", "34B"):
                    sheet.cell(row + 4, size_col, heading[0])
                    sheet.cell(row + 4, qty_col, heading[1])
                if named and rng.random() < 0.1:
                    sheet.cell(row + 3, left, "#VALUE!").data_type = "e"  # a picture placed in the cell
                # A stray empty row, or the heading typed again, halfway down the sizes.
                slip = rng.randrange(1, len(sizes)) if len(sizes) > 3 and rng.random() < 0.15 else None
                if slip and rng.random() < 0.5:
                    sheet.cell(row + 5 + slip, size_col, heading[0])
                    sheet.cell(row + 5 + slip, qty_col, heading[1])
                for i, (size, cell) in enumerate(zip(sizes, cells)):
                    at = row + 5 + i + (1 if slip and i >= slip else 0)
                    sheet.cell(at, size_col, None if blank_size else size)
                    sheet.cell(at, qty_col, cell)
                    lowest = max(lowest, at)
                labels = [" ".join(str(s).split()) for s in sizes]
                truth = (sheet.title, true_name if named else None, tuple(zip(labels, counts)))
                if unreadable:
                    problems.append((sheet.title, true_name, None))
                elif named:
                    products.append(truth)
                elif sum(counts):
                    problems.append(truth)
            shelf_top = lowest + rng.randint(3, 5)
        for n in range(1, shelf_top):
            if rng.random() < 0.05:
                sheet.row_dimensions[n].hidden = True
    out = io.BytesIO()
    book.save(out)
    return out.getvalue(), products, problems


@pytest.mark.parametrize("seed", range(int(os.environ.get("CARD_FUZZ_SEEDS", "120"))))
def test_every_card_comes_back_once(seed):
    content, products, problems = _workbook(seed)
    if not products and not problems:
        return
    good, flagged = [], []
    for row in rows_from_bytes(content, "xlsx", with_images=False):
        sizes = tuple((v["size"], v["quantity"]) for v in row["__variants"])
        name = row.get("Product Name")
        if not row.get("__issue"):
            assert int(row["Qty"]) == sum(q for _, q in sizes)
            good.append((row["__tab"], name, sizes))
        else:
            assert row["__issue"].endswith(f' in the "{row["__tab"]}" tab.') and "Look at cells " in row["__issue"]
            flagged.append((row["__tab"], name, sizes if name is None else None))
    key = repr
    assert sorted(good, key=key) == sorted(products, key=key)
    assert sorted(flagged, key=key) == sorted(problems, key=key)
