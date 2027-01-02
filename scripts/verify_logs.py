"""Place one correlated order and verify its logs in all four shop services."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from scripts import k8s_ops

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_SERVICES = frozenset({"gateway", "orders", "inventory", "payments"})
GATEWAY_URL = "http://127.0.0.1:8080"
INVENTORY_URL = "http://127.0.0.1:8004"
LOKI_URL = "http://127.0.0.1:3100"
SKU = "day9-log-verification"
DEFAULT_TIMEOUT_SECONDS = 90.0
POLL_INTERVAL_SECONDS = 1.0


class LogVerificationError(RuntimeError):
    """Raised when an expected request-correlated service log is unavailable."""


def _response_json(response: httpx.Response, *, description: str) -> dict[str, Any]:
    response.raise_for_status()
    try:
        payload: Any = response.json()
    except ValueError as exc:
        raise LogVerificationError(f"{description} returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise LogVerificationError(f"{description} returned an unexpected JSON shape")
    return payload


def _matching_services(payload: Mapping[str, Any]) -> set[str]:
    data = payload.get("data")
    results = data.get("result") if isinstance(data, dict) else None
    if payload.get("status") != "success" or not isinstance(results, list):
        raise LogVerificationError("Loki returned an unsuccessful or malformed query response")
    services: set[str] = set()
    for result in results:
        stream = result.get("stream") if isinstance(result, dict) else None
        service = stream.get("service") if isinstance(stream, dict) else None
        if isinstance(service, str) and service in REQUIRED_SERVICES:
            services.add(service)
    return services


def verify_order_logs(
    client: httpx.Client,
    *,
    gateway_url: str = GATEWAY_URL,
    inventory_url: str = INVENTORY_URL,
    loki_url: str = LOKI_URL,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    poll_interval_seconds: float = POLL_INTERVAL_SECONDS,
) -> str:
    """Seed stock, place one uniquely identified order, then poll Loki to a deadline."""
    if timeout_seconds <= 0 or poll_interval_seconds < 0:
        raise ValueError("timeout must be positive and poll interval must not be negative")

    stock_request_id = f"verify-logs-stock-{uuid4()}"
    try:
        stock_response = client.post(
            f"{inventory_url}/stock/{SKU}",
            json={"quantity": 1},
            headers={"X-Request-ID": stock_request_id},
        )
    except httpx.HTTPError as exc:
        raise LogVerificationError(f"inventory stock setup request failed: {exc}") from exc
    if stock_response.status_code != 200:
        raise LogVerificationError(
            "inventory stock setup expected HTTP 200, received "
            f"HTTP {stock_response.status_code}: {stock_response.text}"
        )

    sent_request_id = str(uuid4())
    query_start_ns = time.time_ns()
    try:
        order_response = client.post(
            f"{gateway_url}/orders",
            json={"items": [{"sku": SKU, "quantity": 1}]},
            headers={"X-Request-ID": sent_request_id},
        )
    except httpx.HTTPError as exc:
        raise LogVerificationError(f"gateway order request failed: {exc}") from exc
    if order_response.status_code != 201:
        raise LogVerificationError(
            "order creation expected HTTP 201, received "
            f"HTTP {order_response.status_code}: {order_response.text}"
        )
    request_id = order_response.headers.get("X-Request-ID")
    if not request_id:
        raise LogVerificationError("gateway order response did not contain X-Request-ID")
    order_payload = _response_json(order_response, description="order creation")
    order_id = order_payload.get("id")
    if not isinstance(order_id, str) or not order_id:
        raise LogVerificationError("order response did not contain an id")
    print(f"Created order {order_id} with request_id {request_id}")

    query = f'{{namespace="shop"}} | json | request_id="{request_id}"'
    deadline = time.monotonic() + timeout_seconds
    last_query_error = "no Loki query response received"
    missing_services = set(REQUIRED_SERVICES)
    while True:
        params = {
            "query": query,
            "start": str(query_start_ns),
            "end": str(time.time_ns()),
            "limit": "5000",
            "direction": "backward",
        }
        try:
            response = client.get(f"{loki_url}/loki/api/v1/query_range", params=params)
            payload = _response_json(response, description="Loki query")
        except httpx.HTTPError as exc:
            last_query_error = str(exc)
        else:
            missing_services = set(REQUIRED_SERVICES - _matching_services(payload))
            if not missing_services:
                print(
                    "Correlated logs found from: "
                    + ", ".join(sorted(REQUIRED_SERVICES))
                )
                return request_id
            last_query_error = "query succeeded; matching service logs are still pending"

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            missing = ", ".join(sorted(missing_services))
            raise LogVerificationError(
                f"request_id {request_id} missing logs from services: {missing}; "
                f"last Loki result: {last_query_error}"
            )
        time.sleep(min(poll_interval_seconds, remaining))


def _forwarding_specs(env: Mapping[str, str]) -> tuple[tuple[str, str, str, str], ...]:
    envoy_service = k8s_ops.find_envoy_service(env=env)
    return (
        (
            "envoy-gateway-system",
            f"service/{envoy_service}",
            "8080:80",
            f"{GATEWAY_URL}/readyz",
        ),
        (
            "shop",
            "service/shop-inventory",
            "8004:8000",
            f"{INVENTORY_URL}/readyz",
        ),
        (
            "monitoring",
            "service/loki",
            "3100:3100",
            f"{LOKI_URL}/ready",
        ),
    )


def main() -> int:
    """Run the live port-forwarded request/log correlation check."""
    env = dict(os.environ)
    env["KUBECONFIG"] = str(ROOT / "infra" / "terraform" / ".terraform" / "kubeconfig")

    def verify() -> None:
        with httpx.Client(timeout=5.0) as client:
            verify_order_logs(client)

    try:
        k8s_ops.run_with_port_forwards(
            _forwarding_specs(env),
            env=env,
            action=verify,
        )
    except (httpx.HTTPError, LogVerificationError, RuntimeError, TimeoutError, OSError) as exc:
        print(f"Log verification failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
