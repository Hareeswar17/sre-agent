import json
from unittest.mock import AsyncMock

import httpx
import pytest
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
    assert request_log["level"] == "info"
    assert request_log["timestamp"]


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
    assert request_log["level"] == "info"
    assert request_log["timestamp"]


def test_gateway_forwards_json_body_request_id_and_content_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upstream = AsyncMock()
    upstream.request.return_value = httpx.Response(
        201,
        json={"id": "test-order"},
        request=httpx.Request("POST", "http://orders/orders"),
    )
    monkeypatch.setattr("app.main.httpx.AsyncClient", lambda **_: upstream)
    body = b'{"items":[{"sku":"widget","quantity":1}]}'
    headers = {
        "X-Request-ID": "json-proxy-request",
        "Content-Type": "application/json",
    }

    with TestClient(create_app(Settings(orders_url="http://orders"))) as client:
        response = client.post("/orders", content=body, headers=headers)

    assert response.status_code == 201
    upstream_call = upstream.request.await_args
    assert upstream_call.kwargs["content"] == body
    assert upstream_call.kwargs["headers"] == headers


def test_gateway_does_not_add_content_type_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upstream = AsyncMock()
    upstream.request.return_value = httpx.Response(
        201,
        json={"id": "test-order"},
        request=httpx.Request("POST", "http://orders/orders"),
    )
    monkeypatch.setattr("app.main.httpx.AsyncClient", lambda **_: upstream)
    body = b'{"items":[]}'

    with TestClient(create_app(Settings(orders_url="http://orders"))) as client:
        response = client.post(
            "/orders",
            content=body,
            headers={"X-Request-ID": "no-content-type-request"},
        )

    assert response.status_code == 201
    upstream_call = upstream.request.await_args
    assert upstream_call.kwargs["content"] == body
    assert upstream_call.kwargs["headers"] == {"X-Request-ID": "no-content-type-request"}


@pytest.mark.parametrize(
    ("upstream_error", "status_code"),
    [
        (httpx.ReadTimeout("upstream timed out"), 504),
        (httpx.ConnectError("connection failed"), 502),
    ],
)
def test_gateway_maps_upstream_errors_and_preserves_request_id(
    monkeypatch: pytest.MonkeyPatch,
    upstream_error: httpx.RequestError,
    status_code: int,
) -> None:
    upstream = AsyncMock()
    upstream.request.side_effect = upstream_error
    monkeypatch.setattr("app.main.httpx.AsyncClient", lambda **_: upstream)

    with TestClient(create_app(Settings(orders_url="http://orders"))) as client:
        response = client.post(
            "/orders",
            content=b"{}",
            headers={"X-Request-ID": "error-proxy-request"},
        )

    assert response.status_code == status_code
    assert response.headers["X-Request-ID"] == "error-proxy-request"


def test_unhandled_request_records_500_metrics_and_json_log(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app()

    @app.get("/test-unhandled")
    async def unhandled_route() -> None:
        raise RuntimeError("expected failure")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/test-unhandled",
            headers={"X-Request-ID": "gateway-failure"},
        )
        metrics = client.get("/metrics").text

    assert response.status_code == 500
    assert 'method="GET",route="/test-unhandled",status="500"' in metrics
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    failure_log = next(record for record in records if record["event"] == "request.failed")
    assert failure_log["request_id"] == "gateway-failure"
