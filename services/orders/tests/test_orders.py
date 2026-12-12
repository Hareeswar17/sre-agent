from fastapi.testclient import TestClient

from app.main import Settings, create_app


def test_healthz() -> None:
    with TestClient(create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_missing_order_is_not_found() -> None:
    with TestClient(create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))) as client:
        response = client.get("/orders/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404
