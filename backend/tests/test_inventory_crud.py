"""Inventory CRUD tests — /api/v1/inventory/*

Coverage: create, list (paginated), get, update, soft-delete, ownership enforcement.
Soft-delete 404 rule: deleted items must return 404.
"""


SAMPLE_ITEM = {
    "name": "Jordan 1 Retro High OG",
    "category": "sneakers",
    "sku": "SKU-001",
    "size": "10",
    "color": "red/black",
    "condition": "new",
    "buy_price": "120.00",
    "expected_sell_price": "250.00",
}


class TestCreateItem:
    def test_create_item_success(self, client, auth_headers):
        resp = client.post("/api/v1/inventory", json=SAMPLE_ITEM, headers=auth_headers)
        assert resp.status_code == 201
        data = resp.json()
        assert data["name"] == SAMPLE_ITEM["name"]
        assert data["status"] == "in_stock"
        assert data["category"] == "sneakers"

    def test_create_item_minimal(self, client, auth_headers):
        resp = client.post("/api/v1/inventory", json={"name": "Basic Item"}, headers=auth_headers)
        assert resp.status_code == 201
        assert resp.json()["status"] == "in_stock"

    def test_create_item_unauthenticated(self, client):
        resp = client.post("/api/v1/inventory", json=SAMPLE_ITEM)
        assert resp.status_code == 401


class TestListItems:
    def test_list_empty(self, client, auth_headers):
        resp = client.get("/api/v1/inventory", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["items"] == []
        assert data["total"] == 0

    def test_list_with_items(self, client, auth_headers):
        for i in range(3):
            client.post("/api/v1/inventory", json={"name": f"Item {i}"}, headers=auth_headers)
        resp = client.get("/api/v1/inventory", headers=auth_headers)
        data = resp.json()
        assert data["total"] == 3
        assert len(data["items"]) == 3

    def test_pagination(self, client, auth_headers):
        for i in range(5):
            client.post("/api/v1/inventory", json={"name": f"Item {i}"}, headers=auth_headers)

        resp = client.get("/api/v1/inventory?page=1&per_page=2", headers=auth_headers)
        data = resp.json()
        assert len(data["items"]) == 2
        assert data["total"] == 5
        assert data["pages"] == 3


class TestGetItem:
    def test_get_item(self, client, auth_headers):
        create_resp = client.post("/api/v1/inventory", json=SAMPLE_ITEM, headers=auth_headers)
        item_id = create_resp.json()["id"]
        resp = client.get(f"/api/v1/inventory/{item_id}", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["id"] == item_id

    def test_get_nonexistent_item(self, client, auth_headers):
        resp = client.get("/api/v1/inventory/00000000-0000-0000-0000-000000000000", headers=auth_headers)
        assert resp.status_code == 404

    def test_detail_contains_mobile_required_fields(self, client, auth_headers, db, test_user):
        """Item detail response includes source, external_id, and quantity fields used by mobile."""
        from app.models.inventory import InventoryItem as _Item
        item = _Item(
            user_id=test_user.id,
            name="Sourced Item",
            source="lightspeed",
            external_id="LS-9999",
            quantity=3,
            status="in_stock",
        )
        db.add(item)
        db.flush()

        resp = client.get(f"/api/v1/inventory/{item.id}", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["source"] == "lightspeed"
        assert data["external_id"] == "LS-9999"
        assert data["quantity"] == 3
        # Null-safe fields must be present (not absent) even when None.
        assert "photo_front_url" in data
        assert "photo_back_url" in data
        assert "vendor_name" in data
        assert "notes" in data


class TestUpdateItem:
    def test_update_item(self, client, auth_headers):
        create_resp = client.post("/api/v1/inventory", json=SAMPLE_ITEM, headers=auth_headers)
        item_id = create_resp.json()["id"]
        resp = client.put(f"/api/v1/inventory/{item_id}", json={"name": "Updated Name"}, headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["name"] == "Updated Name"
        # Other fields unchanged
        assert resp.json()["category"] == "sneakers"


class TestDeleteItem:
    def test_soft_delete(self, client, auth_headers):
        create_resp = client.post("/api/v1/inventory", json=SAMPLE_ITEM, headers=auth_headers)
        item_id = create_resp.json()["id"]

        # Delete
        resp = client.delete(f"/api/v1/inventory/{item_id}", headers=auth_headers)
        assert resp.status_code == 204

        # Verify 404 on GET (soft-delete 404 rule)
        resp = client.get(f"/api/v1/inventory/{item_id}", headers=auth_headers)
        assert resp.status_code == 404

        # Verify excluded from list
        resp = client.get("/api/v1/inventory", headers=auth_headers)
        assert resp.json()["total"] == 0


class TestOwnershipEnforcement:
    def test_user_cannot_see_other_users_items(self, client, auth_headers, second_auth_headers):
        # User A creates item
        create_resp = client.post("/api/v1/inventory", json=SAMPLE_ITEM, headers=auth_headers)
        item_id = create_resp.json()["id"]

        # User B tries to access — must get 404
        resp = client.get(f"/api/v1/inventory/{item_id}", headers=second_auth_headers)
        assert resp.status_code == 404

    def test_user_cannot_update_other_users_items(self, client, auth_headers, second_auth_headers):
        create_resp = client.post("/api/v1/inventory", json=SAMPLE_ITEM, headers=auth_headers)
        item_id = create_resp.json()["id"]
        resp = client.put(f"/api/v1/inventory/{item_id}", json={"name": "Hacked"}, headers=second_auth_headers)
        assert resp.status_code == 404

    def test_user_cannot_delete_other_users_items(self, client, auth_headers, second_auth_headers):
        create_resp = client.post("/api/v1/inventory", json=SAMPLE_ITEM, headers=auth_headers)
        item_id = create_resp.json()["id"]
        resp = client.delete(f"/api/v1/inventory/{item_id}", headers=second_auth_headers)
        assert resp.status_code == 404

    def test_lists_only_own_items(self, client, auth_headers, second_auth_headers):
        client.post("/api/v1/inventory", json={"name": "User A Item"}, headers=auth_headers)
        client.post("/api/v1/inventory", json={"name": "User B Item"}, headers=second_auth_headers)

        resp_a = client.get("/api/v1/inventory", headers=auth_headers)
        resp_b = client.get("/api/v1/inventory", headers=second_auth_headers)

        assert resp_a.json()["total"] == 1
        assert resp_a.json()["items"][0]["name"] == "User A Item"
        assert resp_b.json()["total"] == 1
        assert resp_b.json()["items"][0]["name"] == "User B Item"


def test_list_missing_cost_filter(client, db, test_user, auth_headers):
    from decimal import Decimal
    from app.models.inventory import InventoryItem

    db.add_all([
        InventoryItem(user_id=test_user.id, name="No cost"),
        InventoryItem(user_id=test_user.id, name="Has cost", buy_price=Decimal("4.00")),
    ])
    db.flush()
    r = client.get("/api/v1/inventory?missing_cost=true", headers=auth_headers)
    assert r.status_code == 200
    assert [i["name"] for i in r.json()["items"]] == ["No cost"]


def test_count_only_sellers_see_units_and_what_is_unpriced(client, db, test_user, auth_headers):
    def add(name, **kw):
        r = client.post("/api/v1/inventory", json={"name": name, **kw}, headers=auth_headers)
        assert r.status_code == 201, r.text
        return r.json()["id"]

    bare = add("No prices", quantity=7)
    add("Price only", quantity=2, expected_sell_price="10.00")
    both = add("Both", quantity=1, buy_price="0.00", expected_sell_price="5.00")
    gone = add("Sold out", quantity=1)
    client.put(f"/api/v1/inventory/{gone}", json={"quantity": 0}, headers=auth_headers)

    listed = client.get("/api/v1/inventory?missing_price=true&available_only=true", headers=auth_headers).json()
    assert [i["id"] for i in listed["items"]] == [bare]
    dash = client.get("/api/v1/dashboard", headers=auth_headers).json()
    assert (dash["units_in_stock"], dash["items_missing_price"], dash["items_missing_cost"]) == (10, 1, 2)

    client.put(f"/api/v1/inventory/{bare}", json={"expected_sell_price": "3.00"}, headers=auth_headers)
    dash = client.get("/api/v1/dashboard", headers=auth_headers).json()
    assert dash["items_missing_price"] == 0
    assert both  # a cost of $0 counts as entered, not missing


def test_ebay_test_environment_never_prices_real_stock(monkeypatch):
    """Sandbox listings are made up; production must say unavailable instead of showing them."""
    import asyncio

    import pytest

    from app.config import settings
    from app.services import ebay_listing

    async def never(*_a, **_k):
        raise AssertionError("asked eBay")

    monkeypatch.setattr(ebay_listing.ebay_http, "app_token", never)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "EBAY_ENV", "sandbox")
    with pytest.raises(ebay_listing.EbayApiError) as err:
        asyncio.run(ebay_listing.fetch_comps("iPhone 13"))
    assert err.value.ebay_status == 503
    monkeypatch.setattr(settings, "EBAY_ENV", "production")
    with pytest.raises(AssertionError):  # real keys: the lookup goes ahead
        asyncio.run(ebay_listing.fetch_comps("iPhone 13"))
