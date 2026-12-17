"""Exercise the local order flow through the Compose stack."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable

import httpx

GATEWAY_URL = "http://localhost:8080"
INVENTORY_URL = "http://localhost:8004"
REQUEST_ID = "checkpoint-d-smoke-order"
READY_TIMEOUT_SECONDS = 60.0
ORDER_TIMEOUT_SECONDS = 30.0
POLL_INTERVAL_SECONDS = 0.25


def _wait_for_gateway(client: httpx.Client, timeout_seconds: float) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_result = "no response received"
    while True:
        try:
            response = client.get(f"{GATEWAY_URL}/readyz")
            if response.status_code == 200:
                return
            last_result = f"HTTP {response.status_code}: {response.text}"
        except httpx.RequestError as exc:
            last_result = f"request error: {exc}"
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"gateway did not become ready within {timeout_seconds:g}s; "
                f"last result: {last_result}"
            )
        time.sleep(POLL_INTERVAL_SECONDS)


def _wait_for_paid_order(
    client: httpx.Client,
    order_id: str,
    timeout_seconds: float,
    poll_interval_seconds: float,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_result = "no response received"
    url = f"{GATEWAY_URL}/orders/{order_id}"
    while True:
        try:
            response = client.get(url)
            last_result = f"HTTP {response.status_code}: {response.text}"
            if response.status_code == 200:
                order = response.json()
                status = order.get("status")
                if status == "paid":
                    return
                if status == "payment_failed":
                    raise RuntimeError(
                        f"order {order_id} reached payment_failed; last response: {last_result}"
                    )
        except httpx.RequestError as exc:
            last_result = f"request error: {exc}"
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"order {order_id} did not become paid within {timeout_seconds:g}s; "
                f"last response: {last_result}"
            )
        time.sleep(min(poll_interval_seconds, max(0.0, deadline - time.monotonic())))


def run_smoke(
    client: httpx.Client,
    *,
    ready_timeout_seconds: float = READY_TIMEOUT_SECONDS,
    order_timeout_seconds: float = ORDER_TIMEOUT_SECONDS,
    poll_interval_seconds: float = POLL_INTERVAL_SECONDS,
) -> None:
    """Verify stock reservation and payment completion through the public APIs."""
    _wait_for_gateway(client, ready_timeout_seconds)

    stock_response = client.post(
        f"{INVENTORY_URL}/stock/widget",
        json={"quantity": 100},
    )
    if stock_response.status_code != 200:
        raise RuntimeError(
            f"stock seeding expected HTTP 200, received HTTP {stock_response.status_code}: "
            f"{stock_response.text}"
        )

    order_response = client.post(
        f"{GATEWAY_URL}/orders",
        json={"items": [{"sku": "widget", "quantity": 1}]},
        headers={"X-Request-ID": REQUEST_ID},
    )
    if order_response.status_code != 201:
        raise RuntimeError(
            f"order creation expected HTTP 201, received HTTP {order_response.status_code}: "
            f"{order_response.text}"
        )
    try:
        order_id = str(order_response.json()["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(
            f"order response did not contain an id: {order_response.text}"
        ) from exc

    _wait_for_paid_order(
        client,
        order_id,
        order_timeout_seconds,
        poll_interval_seconds,
    )

    inventory_response = client.get(f"{INVENTORY_URL}/stock/widget")
    if inventory_response.status_code != 200:
        raise RuntimeError(
            f"stock verification expected HTTP 200, received HTTP "
            f"{inventory_response.status_code}: {inventory_response.text}"
        )
    quantity = inventory_response.json().get("quantity")
    if quantity != 99:
        raise RuntimeError(
            f"stock verification expected quantity 99, received {quantity!r}: "
            f"{inventory_response.text}"
        )


def main(client_factory: Callable[[], httpx.Client] = httpx.Client) -> int:
    """Run the smoke check and return a process exit code."""
    try:
        with client_factory() as client:
            run_smoke(client)
    except Exception as exc:  # noqa: BLE001
        print(f"Smoke failed: {exc}", file=sys.stderr)
        return 1
    print("Smoke passed: order paid and widget stock is 99")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
