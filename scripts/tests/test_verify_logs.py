from __future__ import annotations

from uuid import UUID

import httpx
import pytest

from scripts import verify_logs


def _loki_response(services: set[str]) -> dict[str, object]:
    return {
        "status": "success",
        "data": {
            "result": [{"stream": {"service": service}, "values": []} for service in services]
        },
    }


def test_verification_seeds_and_places_order_then_polls_all_services() -> None:
    requests: list[httpx.Request] = []
    query_count = 0
    order_request_id: str | None = None
    effective_request_id = "90b732b8-cfeb-42fb-9f65-51dca64702a7"
    service_set = {"gateway", "orders"}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal order_request_id, query_count
        requests.append(request)
        if request.url.path.startswith("/stock/"):
            return httpx.Response(200)
        if request.url.path == "/orders":
            order_request_id = request.headers["X-Request-ID"]
            return httpx.Response(
                201,
                json={"id": "verified-order"},
                headers={"X-Request-ID": effective_request_id},
            )
        if request.url.path.endswith("/query_range"):
            query_count += 1
            if query_count == 2:
                service_set.update({"inventory", "payments"})
            assert order_request_id is not None
            assert (
                f'| json | request_id="{effective_request_id}"'
                in request.url.params["query"]
            )
            return httpx.Response(200, json=_loki_response(service_set))
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        request_id = verify_logs.verify_order_logs(
            client,
            timeout_seconds=0.5,
            poll_interval_seconds=0.001,
        )

    assert query_count == 2
    assert requests[0].url.path == f"/stock/{verify_logs.SKU}"
    assert requests[1].url.path == "/orders"
    assert requests[1].headers["X-Request-ID"] == order_request_id
    assert request_id == effective_request_id
    assert str(UUID(request_id)) == request_id
    assert requests[0].headers["X-Request-ID"] != order_request_id
    assert set(verify_logs.REQUIRED_SERVICES) == service_set


def test_verification_failure_lists_missing_services() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/stock/"):
            return httpx.Response(200)
        if request.url.path == "/orders":
            return httpx.Response(
                201,
                json={"id": "verified-order"},
                headers={"X-Request-ID": "90b732b8-cfeb-42fb-9f65-51dca64702a7"},
            )
        return httpx.Response(200, json=_loki_response({"gateway"}))

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(
            verify_logs.LogVerificationError,
            match="missing logs from services: inventory, orders, payments",
        ),
    ):
        verify_logs.verify_order_logs(
            client,
            timeout_seconds=0.001,
            poll_interval_seconds=0,
        )


def test_verification_stops_when_stock_setup_fails() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(500)

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(
            verify_logs.LogVerificationError,
            match="stock setup expected HTTP 200",
        ),
    ):
        verify_logs.verify_order_logs(client)

    assert paths == [f"/stock/{verify_logs.SKU}"]


def test_order_creation_failure_does_not_query_loki() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.startswith("/stock/"):
            return httpx.Response(200)
        if request.url.path == "/orders":
            return httpx.Response(503)
        pytest.fail("Loki must not be queried if order creation failed")

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(
            verify_logs.LogVerificationError,
            match="order creation expected HTTP 201",
        ),
    ):
        verify_logs.verify_order_logs(client)

    assert paths == [f"/stock/{verify_logs.SKU}", "/orders"]
