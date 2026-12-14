import json
from unittest.mock import AsyncMock

import httpx
from fastapi.testclient import TestClient

from app.main import Settings, create_app


def test_gateway_healthz_logs_json_context(capsys) -> None:
    with TestClient(create_app()) as client:
        response = client.get("/healthz", headers={"X-Request-ID": "gateway-request"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "gateway-request"
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    request_log = next(record for record in records if record["event"] == "request.completed")
    assert request_log["service"] == "gateway"
    assert request_log["request_id"] == "gateway-request"


def test_gateway_readiness_fails_when_orders_is_not_ready(
    monkeypatch,
) -> None:
    upstream = AsyncMock()
    upstream.get.return_value = httpx.Response(
        503,
        request=httpx.Request("GET", "http://orders/readyz"),
    )
    monkeypatch.setattr("app.main.httpx.AsyncClient", lambda **_: upstream)
    with TestClient(create_app(Settings(orders_url="http://orders"))) as client:
        response = client.get("/readyz", headers={"X-Request-ID": "readiness-request"})

    assert response.status_code == 503
    upstream.get.assert_awaited_once_with(
        "http://orders/readyz",
        headers={"X-Request-ID": "readiness-request"},
    )


def test_gateway_metrics_use_route_templates_and_propagate_request_id(
    monkeypatch,
    capsys,
) -> None:
    upstream = AsyncMock()
    upstream.request.return_value = httpx.Response(
        200,
        json={"id": "test-order"},
        request=httpx.Request("GET", "http://orders/orders/test-order"),
    )
    monkeypatch.setattr("app.main.httpx.AsyncClient", lambda **_: upstream)
    with TestClient(create_app(Settings(orders_url="http://orders"))) as client:
        response = client.get(
            "/orders/test-order",
            headers={"X-Request-ID": "proxy-request"},
        )
        metrics = client.get("/metrics").text

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "proxy-request"
    assert upstream.request.await_args.kwargs["headers"] == {
        "X-Request-ID": "proxy-request"
    }
    assert 'route="/orders/{order_id}"' in metrics
    assert "test-order" not in metrics
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    request_log = next(
        record
        for record in records
        if record["event"] == "request.completed"
        and record.get("request_id") == "proxy-request"
    )
    assert request_log["service"] == "gateway"
    assert request_log["route"] == "/orders/{order_id}"
