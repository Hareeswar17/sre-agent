from fastapi.testclient import TestClient

from app.main import Settings, create_app


def test_healthz() -> None:
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_payment_not_found() -> None:
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        response = client.get("/payments/missing-order")
    assert response.status_code == 404
