from fastapi.testclient import TestClient

from app.main import Settings, create_app


def test_inventory_reserve_and_release() -> None:
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        assert client.post("/stock/widget", json={"quantity": 5}).status_code == 200
        assert client.get("/stock/widget").json() == {"sku": "widget", "quantity": 5}
        reserved = client.post(
            "/reserve",
            json={"order_id": "order-1", "items": [{"sku": "widget", "quantity": 2}]},
        )
        assert reserved.status_code == 200
        assert client.get("/stock/widget").json()["quantity"] == 3
        released = client.post(
            "/release",
            json={"order_id": "order-1", "items": [{"sku": "widget", "quantity": 2}]},
        )
        assert released.status_code == 200
        assert client.get("/stock/widget").json()["quantity"] == 5


def test_inventory_rejects_insufficient_stock() -> None:
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        client.post("/stock/widget", json={"quantity": 1})
        response = client.post(
            "/reserve",
            json={"order_id": "order-2", "items": [{"sku": "widget", "quantity": 2}]},
        )
    assert response.status_code == 409
