import httpx
import pytest
from scripts.smoke import REQUEST_ID, run_smoke


def test_smoke_verifies_paid_order_and_reserved_inventory() -> None:
    statuses = iter(["pending", "paid"])
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/readyz":
            return httpx.Response(200, json={"status": "ready"}, request=request)
        if request.url.path == "/stock/widget" and request.method == "POST":
            return httpx.Response(200, json={"sku": "widget", "quantity": 100}, request=request)
        if request.url.path == "/orders" and request.method == "POST":
            return httpx.Response(201, json={"id": "order-1"}, request=request)
        if request.url.path == "/orders/order-1":
            return httpx.Response(200, json={"status": next(statuses)}, request=request)
        if request.url.path == "/stock/widget" and request.method == "GET":
            return httpx.Response(200, json={"sku": "widget", "quantity": 99}, request=request)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run_smoke(client)

    order_request = next(request for request in requests if request.url.path == "/orders")
    assert order_request.headers["X-Request-ID"] == REQUEST_ID
    assert order_request.content == b'{"items":[{"sku":"widget","quantity":1}]}'


def test_smoke_fails_immediately_for_payment_failure() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readyz":
            return httpx.Response(200, request=request)
        if request.url.path == "/stock/widget" and request.method == "POST":
            return httpx.Response(200, request=request)
        if request.url.path == "/orders" and request.method == "POST":
            return httpx.Response(201, json={"id": "order-failed"}, request=request)
        if request.url.path == "/orders/order-failed":
            return httpx.Response(
                200,
                json={"status": "payment_failed"},
                request=request,
            )
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
        pytest.raises(RuntimeError, match="payment_failed"),
    ):
        run_smoke(client)


def test_smoke_timeout_includes_last_order_response() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/readyz":
            return httpx.Response(200, request=request)
        if request.url.path == "/stock/widget" and request.method == "POST":
            return httpx.Response(200, request=request)
        if request.url.path == "/orders" and request.method == "POST":
            return httpx.Response(201, json={"id": "order-pending"}, request=request)
        if request.url.path == "/orders/order-pending":
            return httpx.Response(200, json={"status": "pending"}, request=request)
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
        pytest.raises(RuntimeError, match='HTTP 200: {"status":"pending"}'),
    ):
        run_smoke(client, order_timeout_seconds=0)
