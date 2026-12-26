"""Inventory spreadsheet import tests."""
import io
import socket
import threading
from datetime import datetime, timedelta, timezone
from uuid import UUID

import httpx
import pytest
from fastapi import HTTPException

from openpyxl import Workbook
from openpyxl.drawing.image import Image as WorkbookImage
from PIL import Image
from app.models.inventory import InventoryImportJob, InventoryItem
from app.routers import inventory as inventory_router
from app.services.spreadsheet_import import google_sheet_export_urls


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    # The link tests stub HTTP, so they shouldn't need real DNS either.
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", ("8.8.8.8", 443))])


CSV_CONTENT = """Product Name,Brand,SKU,Category,Cost,List Price,Qty,Image URL,Condition
Jordan 4 Military Blue,Nike,J4-MB-10,Sneakers,$120.00,$260.00,2,https://example.com/j4.jpg,New
Vintage Denim Jacket,Levis,LV-JKT-M,Clothing,25,80,1,,Used
"""

WAREHOUSE_MATRIX_CSV = """,
"The Cotton Wreath Hoodie
Black",,,,"The Cotton Wreath Hoodie
Navy",,
,,,,,,
,,,,,,
,,,,,,
,Size,QTY,,,Size,QTY
,XS,0,,,XS,1
,S,1,,,S,0
,M,2,,,M,3
"""

HORIZONTAL_SIZE_TABLE_CSV = """,,ESSENTIALS,,,,,,,,,,,,,,,,,,
,,TSHIRTS,INVENTORY,,,,,,,TOTAL,,,,,,,,,PHOTOS,
,,ITEM NAME,XXS,XS,SM,M,LG,XL,2XL,( IN STOCK ),,,,,,,,,FRONT,BACK
,,Fear of God Essentials Sixers/Warm Heather,0,1,1,0,1,1,0,4,,,,,,,,,,
,,Fear of God Essentials NBA/Black,0,0,1,0,0,0,0,1,,,,,,,,,,
"""


class _StreamingResponse:
    def __init__(self, chunks=(), *, status_code=200, headers=None):
        self._chunks = list(chunks)
        self.status_code = status_code
        self.headers = headers or {}
        self.extensions = {}
        self.is_redirect = status_code in {301, 302, 303, 307, 308}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("download failed", request=None, response=None)


class _StreamingClient:
    def __init__(self, *responses):
        self.responses = list(responses)

    def stream(self, method, url):
        return self.responses.pop(0)


def _xlsx_bytes(rows):
    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def _warehouse_xlsx_with_image_bytes():
    workbook = Workbook()
    sheet = workbook.active
    rows = [
        [None, None, None],
        ["The Cotton Wreath Hoodie\nBlack", None, None],
        [None, None, None],
        [None, None, None],
        [None, None, None],
        [None, "Size", "QTY"],
        [None, "S", 1],
        [None, "M", 2],
    ]
    for row in rows:
        sheet.append(row)

    image_bytes = io.BytesIO()
    Image.new("RGB", (8, 8), color=(16, 80, 160)).save(image_bytes, format="PNG")
    image_bytes.seek(0)
    sheet.add_image(WorkbookImage(image_bytes), "A3")

    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def test_import_inventory_csv_file_creates_items(client, auth_headers):
    resp = client.post(
        "/api/v1/inventory/import/file",
        files={"file": ("inventory.csv", CSV_CONTENT, "text/csv")},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["rows_seen"] == 2
    assert data["created"] == 2
    assert data["updated"] == 0
    assert data["skipped"] == 0

    items_resp = client.get("/api/v1/inventory?per_page=10", headers=auth_headers)
    items = items_resp.json()["items"]
    assert {item["name"] for item in items} == {
        "Jordan 4 Military Blue",
        "Vintage Denim Jacket",
    }
    jordan = next(item for item in items if item["sku"] == "J4-MB-10")
    assert jordan["quantity"] == 2
    assert jordan["buy_price"] == "120.00"
    assert jordan["expected_sell_price"] == "260.00"
    assert jordan["photo_front_url"] == "https://example.com/j4.jpg"
    assert jordan["custom_attributes"]["brand"] == "Nike"


def test_import_inventory_warehouse_size_qty_matrix(client, auth_headers):
    resp = client.post(
        "/api/v1/inventory/import/file",
        files={"file": ("warehouse.csv", WAREHOUSE_MATRIX_CSV, "text/csv")},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["rows_seen"] == 2
    assert data["created"] == 2
    assert data["skipped"] == 0

    items_resp = client.get("/api/v1/inventory?per_page=10", headers=auth_headers)
    items = items_resp.json()["items"]
    black = next(item for item in items if item["color"] == "Black")
    navy = next(item for item in items if item["color"] == "Navy")

    assert black["name"] == "The Cotton Wreath Hoodie Black"
    assert black["category"] == "Hoodie"
    assert black["quantity"] == 3
    assert black["custom_attributes"]["variants"] == [
        {"size": "XS", "quantity": 0},
        {"size": "S", "quantity": 1},
        {"size": "M", "quantity": 2},
    ]
    assert navy["quantity"] == 4


def test_import_inventory_horizontal_size_table_warns_for_missing_price(client, auth_headers):
    resp = client.post(
        "/api/v1/inventory/import/file?dry_run=true",
        files={"file": ("horizontal.csv", HORIZONTAL_SIZE_TABLE_CSV, "text/csv")},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["rows_importable"] == 2
    assert data["sample_items"][0]["name"] == "Fear of God Essentials Sixers/Warm Heather"
    assert data["sample_items"][0]["quantity"] == 4
    assert data["sample_items"][0]["custom_attributes"]["variants"] == [
        {"size": "XXS", "quantity": 0},
        {"size": "XS", "quantity": 1},
        {"size": "S", "quantity": 1},
        {"size": "M", "quantity": 0},
        {"size": "L", "quantity": 1},
        {"size": "XL", "quantity": 1},
        {"size": "2XL", "quantity": 0},
    ]
    assert data["sample_items"][0]["custom_attributes"]["import_review"]["missing_price"] is True
    assert any("Price missing" in issue["message"] for issue in data["warnings"])


def test_import_inventory_warehouse_xlsx_embedded_image(client, auth_headers):
    resp = client.post(
        "/api/v1/inventory/import/file",
        files={
            "file": (
                "warehouse.xlsx",
                _warehouse_xlsx_with_image_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=auth_headers,
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["created"] == 1

    items_resp = client.get("/api/v1/inventory?per_page=10", headers=auth_headers)
    item = items_resp.json()["items"][0]
    assert item["name"] == "The Cotton Wreath Hoodie Black"
    assert item["quantity"] == 3
    assert item["photo_front_url"].startswith("data:image/jpeg;base64,")


def test_import_inventory_extracts_photo_url_from_image_formula(client, auth_headers):
    csv_content = '''Product Name,Qty,Image URL
Formula Photo Hoodie,1,"=IMAGE(""https://cdn.example.com/front.jpg"")"
'''

    resp = client.post(
        "/api/v1/inventory/import/file",
        files={"file": ("inventory.csv", csv_content, "text/csv")},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    items_resp = client.get("/api/v1/inventory?per_page=10", headers=auth_headers)
    item = items_resp.json()["items"][0]
    assert item["photo_front_url"] == "https://cdn.example.com/front.jpg"


def test_import_inventory_csv_file_dry_run_does_not_create_items(client, auth_headers):
    resp = client.post(
        "/api/v1/inventory/import/file?dry_run=true",
        files={"file": ("inventory.csv", CSV_CONTENT, "text/csv")},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["dry_run"] is True
    assert data["rows_importable"] == 2
    assert data["created"] == 2

    items_resp = client.get("/api/v1/inventory", headers=auth_headers)
    assert items_resp.json()["total"] == 0


def test_import_inventory_csv_file_updates_existing_sku(client, auth_headers):
    client.post(
        "/api/v1/inventory",
        json={"name": "Old Name", "sku": "J4-MB-10", "quantity": 1},
        headers=auth_headers,
    )

    resp = client.post(
        "/api/v1/inventory/import/file",
        files={"file": ("inventory.csv", CSV_CONTENT, "text/csv")},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["created"] == 1
    assert data["updated"] == 1

    items_resp = client.get("/api/v1/inventory?per_page=10", headers=auth_headers)
    assert items_resp.json()["total"] == 2
    jordan = next(item for item in items_resp.json()["items"] if item["sku"] == "J4-MB-10")
    assert jordan["name"] == "Jordan 4 Military Blue"
    assert jordan["quantity"] == 2


IMPORTS = "/api/v1/inventory/imports"
SHEET = "https://docs.google.com/spreadsheets/d/fictional/edit"


@pytest.fixture()
def link_job(client, auth_headers, monkeypatch, tmp_path, db):
    waiting = []
    monkeypatch.setattr(inventory_router, "IMPORT_UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(inventory_router, "_run_import_job", waiting.append)
    started = client.post(f"{IMPORTS}/link", headers=auth_headers, json={"url": SHEET})
    assert started.status_code == 202
    job_id = started.json()["job_id"]
    assert started.json() == {"job_id": job_id, "status": "pending"}
    db.expunge_all()

    def run(handler):
        real_client = httpx.AsyncClient
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
        waiting.pop()(db)
        assert not list(tmp_path.iterdir())
        return client.get(f"{IMPORTS}/{job_id}", headers=auth_headers).json()

    return job_id, run


def test_link_job_checks_host_before_queueing(client, auth_headers, monkeypatch):
    monkeypatch.setattr(inventory_router, "_run_import_job", lambda work: pytest.fail("queued invalid link"))
    response = client.post(f"{IMPORTS}/link", headers=auth_headers, json={"url": "http://localhost/items"})
    assert response.status_code == 400


def test_link_job_reads_tabs_and_photos_before_commit(link_job, client, db, auth_headers, monkeypatch, tmp_path):
    job_id, run = link_job
    book = Workbook()
    for tab, product in zip([book.active, book.create_sheet()], ["Moonfern Cape", "Cloudberry Cap"]):
        tab.append(["Product Name", "Qty", "Photo"])
        tab.append([product, 2, ""])
    photo = io.BytesIO()
    Image.new("RGB", (20, 20)).save(photo, format="PNG")
    photo.seek(0)
    book.active.add_image(WorkbookImage(photo), "C2")
    data = io.BytesIO()
    book.save(data)
    observed = []
    read = inventory_router.xlsx_rows_from_path

    def from_disk(path, on_progress):
        assert str(tmp_path) in path
        rows = read(path, on_progress=on_progress)
        job = db.get(InventoryImportJob, UUID(job_id))
        observed.append((job.field_mapping["_progress"], job.updated_at > job.created_at))
        return rows

    def download(request):
        assert not db.in_transaction()
        assert request.url.params["format"] == "xlsx"
        return httpx.Response(200, content=data.getvalue())

    monkeypatch.setattr(inventory_router, "xlsx_rows_from_path", from_disk)
    assert run(download)["status"] == "previewed"
    assert observed == [({"done": 1, "total": 1}, True)]
    assert db.query(InventoryItem).count() == 0
    rows = client.get(f"{IMPORTS}/{job_id}/preview", headers=auth_headers).json()["rows"]
    assert [r["mapped_data"]["name"] for r in rows] == ["Moonfern Cape", "Cloudberry Cap"]
    assert rows[0]["mapped_data"]["photo_front_url"].startswith("data:image/")
    assert client.post(f"{IMPORTS}/{job_id}/commit", headers=auth_headers).json()["rows_created"] == 2


def test_link_csv_fallback_cannot_duplicate_a_workbook_card(link_job, client, auth_headers, db):
    job_id, run = link_job
    workbook = _xlsx_bytes([["Name", "S", "M"], ["Birch Tee", 1, 2]])
    response = client.post(f"{IMPORTS}/preview", headers=auth_headers, files={"file": ("cards.xlsx", workbook)})
    first = response.json()["job_id"]
    assert client.post(f"{IMPORTS}/{first}/commit", headers=auth_headers).json()["rows_created"] == 1
    item = db.query(InventoryItem).one()
    original = item.external_id

    def download(request):
        if request.url.params["format"] == "xlsx":
            raise httpx.ReadTimeout("slow workbook")
        return httpx.Response(200, content=b"Name,S,M\nBirch Tee,1,2\n")

    assert run(download)["status"] == "previewed"
    row, = client.get(f"{IMPORTS}/{job_id}/preview", headers=auth_headers).json()["rows"]
    assert row["action"] == "error" and "tab" in row["error_message"]
    assert client.post(f"{IMPORTS}/{job_id}/commit", headers=auth_headers).json()["rows_skipped"] == 1
    assert db.query(InventoryItem).one().external_id == original
    assert item.quantity == 3


def test_link_job_discovers_csv_tab(link_job, db):
    _, run = link_job
    calls = []

    def download(request):
        assert not db.in_transaction()
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(403)
        if len(calls) == 2:
            return httpx.Response(200, content=b"foo,bar\nx,y\n")
        if len(calls) == 3:
            return httpx.Response(200, text="<html>gid=42</html>")
        return httpx.Response(200, content=b"Product Name,Qty\nTumblemoon Tote,3\n")

    assert run(download)["status"] == "previewed"
    assert calls[-1].endswith("format=csv&gid=42")


@pytest.mark.parametrize("kind, message", [
    (403, "This sheet is private. In Google Sheets tap Share, choose Anyone with the link, then try again."),
    (200, "This sheet is private."),
    (404, "not found"),
    (413, "too large"),
    ("timeout", "too long"),
    ("disk", "space"),
])
def test_link_job_reports_errors(link_job, monkeypatch, kind, message):
    _, run = link_job

    def download(request):
        if kind == "timeout":
            raise httpx.ReadTimeout("slow")
        if kind == "disk":
            monkeypatch.setattr(inventory_router, "IMPORT_DISK_HEADROOM_BYTES", 10**18)
            return httpx.Response(200, content=b"Product Name,Qty\nComet Scarf,1\n")
        return httpx.Response(kind, content=b"<html>Sign in</html>")

    job = run(download)
    assert job["status"] == "failed" and message in job["error"]


def test_link_job_expires_only_after_inactivity(link_job, client, auth_headers, db):
    job_id, _ = link_job
    job = db.get(InventoryImportJob, UUID(job_id))
    job.updated_at = datetime.now(timezone.utc) - timedelta(minutes=14)
    db.commit()
    assert client.get(f"{IMPORTS}/{job_id}", headers=auth_headers).json()["status"] == "pending"
    job.updated_at = datetime.now(timezone.utc) - timedelta(minutes=16)
    db.commit()
    result = client.get(f"{IMPORTS}/{job_id}", headers=auth_headers).json()
    assert result["status"] == "failed" and result["error"] == "That took too long. Please try again."


def test_legacy_link_parses_off_event_loop(client, auth_headers, monkeypatch):
    loop_thread = client.portal.call(threading.get_ident)
    threads = []
    real = inventory_router._import_inventory_content

    async def download(client, url, **kwargs):
        return b"Product Name,Qty\nStarry Mittens,2\n", "text/csv", url

    def parse(**kwargs):
        threads.append(threading.get_ident())
        return real(**kwargs)

    monkeypatch.setattr(inventory_router, "_download_public_content", download)
    monkeypatch.setattr(inventory_router, "_import_inventory_content", parse)
    result = client.post("/api/v1/inventory/import", headers=auth_headers, json={"url": SHEET})
    assert result.json()["created"] == 1
    assert threads and loop_thread not in threads


def test_import_inventory_from_read_only_link(client, auth_headers, monkeypatch):
    from app.routers import inventory as inventory_router

    class FakeResponse:
        headers = {"content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
        content = _xlsx_bytes([
            ["Product Name", "Brand", "SKU", "Category", "Cost", "List Price", "Qty", "Image URL", "Condition"],
            ["Jordan 4 Military Blue", "Nike", "J4-MB-10", "Sneakers", "$120.00", "$260.00", 2, "https://example.com/j4.jpg", "New"],
            ["Vintage Denim Jacket", "Levis", "LV-JKT-M", "Clothing", 25, 80, 1, None, "Used"],
        ])

        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            assert url == "https://docs.google.com/spreadsheets/d/example/export?format=xlsx"
            return FakeResponse()

    monkeypatch.setattr(inventory_router.httpx, "AsyncClient", FakeAsyncClient)

    resp = client.post(
        "/api/v1/inventory/import",
        json={"url": "https://docs.google.com/spreadsheets/d/example/edit?usp=sharing"},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["created"] == 2
    assert data["rows_importable"] == 2


def test_import_link_uses_google_sheet_gid_fragment(client, auth_headers, monkeypatch):
    from app.routers import inventory as inventory_router

    class FakeResponse:
        headers = {"content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
        content = _xlsx_bytes([
            ["Product Name", "Qty"],
            ["Jordan 4 Military Blue", 2],
            ["Vintage Denim Jacket", 1],
        ])

        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            assert url == "https://docs.google.com/spreadsheets/d/example/export?format=xlsx"
            return FakeResponse()

    monkeypatch.setattr(inventory_router.httpx, "AsyncClient", FakeAsyncClient)

    resp = client.post(
        "/api/v1/inventory/import",
        json={"url": "https://docs.google.com/spreadsheets/d/example/edit?usp=sharing#gid=987654321"},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    assert resp.json()["rows_importable"] == 2


def test_google_sheet_export_urls_accept_account_scoped_link():
    urls = google_sheet_export_urls(
        "https://docs.google.com/spreadsheets/u/0/d/example/edit?gid=123#gid=123"
    )

    assert urls == [
        "https://docs.google.com/spreadsheets/d/example/export?format=xlsx",
        "https://docs.google.com/spreadsheets/d/example/export?format=csv&gid=123",
    ]


def test_import_link_falls_back_to_csv_when_google_xlsx_returns_html(client, auth_headers, monkeypatch):
    from app.routers import inventory as inventory_router

    calls = []

    class FakeResponse:
        def __init__(self, content, content_type):
            self.content = content
            self.headers = {"content-type": content_type}

        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            calls.append(url)
            if url.endswith("format=xlsx"):
                return FakeResponse(b"<!doctype html><html><body>Export warming up</body></html>", "text/html")
            assert url == "https://docs.google.com/spreadsheets/d/example/export?format=csv&gid=987654321"
            return FakeResponse(CSV_CONTENT.encode("utf-8"), "text/csv")

    monkeypatch.setattr(inventory_router.httpx, "AsyncClient", FakeAsyncClient)

    resp = client.post(
        "/api/v1/inventory/import",
        json={"url": "https://docs.google.com/spreadsheets/d/example/edit?usp=sharing#gid=987654321"},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["created"] == 2
    assert data["rows_importable"] == 2
    assert calls == [
        "https://docs.google.com/spreadsheets/d/example/export?format=xlsx",
        "https://docs.google.com/spreadsheets/d/example/export?format=csv&gid=987654321",
    ]


def test_import_link_dry_run_prefers_google_csv_export(client, auth_headers, monkeypatch):
    from app.routers import inventory as inventory_router

    calls = []

    class FakeResponse:
        headers = {"content-type": "text/csv"}
        content = CSV_CONTENT.encode("utf-8")

        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            calls.append(url)
            return FakeResponse()

    monkeypatch.setattr(inventory_router.httpx, "AsyncClient", FakeAsyncClient)

    resp = client.post(
        "/api/v1/inventory/import",
        json={
            "url": "https://docs.google.com/spreadsheets/d/example/edit?usp=sharing#gid=987654321",
            "dry_run": True,
        },
        headers=auth_headers,
    )

    assert resp.status_code == 200
    assert resp.json()["rows_importable"] == 2
    assert calls == ["https://docs.google.com/spreadsheets/d/example/export?format=csv&gid=987654321"]


def test_import_csv_detects_header_after_title_row(client, auth_headers):
    csv_content = """Inventory Upload
Generated from seller worksheet

Product Name,Brand,SKU,Category,Cost,List Price,Qty,Image URL,Condition
Jordan 4 Military Blue,Nike,J4-MB-10,Sneakers,$120.00,$260.00,2,https://example.com/j4.jpg,New
"""

    resp = client.post(
        "/api/v1/inventory/import/file",
        files={"file": ("inventory.csv", csv_content, "text/csv")},
        headers=auth_headers,
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["created"] == 1
    assert data["sample_items"][0]["name"] == "Jordan 4 Military Blue"


def test_import_link_rejects_html_download(client, auth_headers, monkeypatch):
    from app.routers import inventory as inventory_router

    class FakeResponse:
        headers = {"content-type": "text/html"}
        content = b"<!doctype html><html><body>Sign in</body></html>"

        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            return FakeResponse()

    monkeypatch.setattr(inventory_router.httpx, "AsyncClient", FakeAsyncClient)

    resp = client.post(
        "/api/v1/inventory/import",
        json={"url": "https://docs.google.com/spreadsheets/d/example/edit?usp=sharing"},
        headers=auth_headers,
    )

    assert resp.status_code == 400
    assert "web page instead of spreadsheet data" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_import_download_rejects_redirect_to_private_address(monkeypatch):
    from app.routers import inventory as inventory_router

    async def validate_without_external_dns(url):
        inventory_router._public_url_parts(url)

    monkeypatch.setattr(inventory_router, "_assert_public_dns", validate_without_external_dns)
    client = _StreamingClient(
        _StreamingResponse(status_code=302, headers={"location": "http://127.0.0.1/secrets"})
    )

    with pytest.raises(HTTPException, match="publicly reachable"):
        await inventory_router._download_public_content(client, "https://example.com/inventory.csv")


@pytest.mark.asyncio
async def test_import_download_rejects_oversized_stream(monkeypatch):
    from app.routers import inventory as inventory_router

    async def allow_public_dns(url):
        return None

    monkeypatch.setattr(inventory_router, "_assert_public_dns", allow_public_dns)
    client = _StreamingClient(
        _StreamingResponse([b"1234", b"5678"], headers={"content-type": "text/csv"})
    )

    with pytest.raises(HTTPException, match="too large") as exc:
        await inventory_router._download_public_content(
            client, "https://example.com/inventory.csv", max_bytes=5
        )
    assert exc.value.status_code == 413


@pytest.mark.asyncio
async def test_import_dns_rejects_hostname_resolving_private(monkeypatch):
    from app.routers import inventory as inventory_router

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.4", 443))],
    )

    with pytest.raises(HTTPException, match="public addresses"):
        await inventory_router._assert_public_dns("https://files.example.com/inventory.csv")


def test_import_upload_rejects_file_above_csv_limit(client, auth_headers, monkeypatch):
    from app.routers import inventory as inventory_router
    monkeypatch.setattr(inventory_router, "MAX_CSV_IMPORT_BYTES", 1024)
    oversized = b"x" * 1025
    response = client.post(
        "/api/v1/inventory/import/file",
        files={"file": ("inventory.csv", oversized, "text/csv")},
        headers=auth_headers,
    )

    assert response.status_code == 413
    assert response.json()["detail"] == "Spreadsheet upload is too large."
