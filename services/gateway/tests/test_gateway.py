from fastapi.testclient import TestClient

from app.main import create_app


def test_gateway_healthz() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
