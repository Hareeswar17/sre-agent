"""Wait for healthy Prometheus targets and required shop metrics."""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
import time
from collections.abc import Sequence
from typing import Any

import httpx

REQUIRED_SERVICES = {"gateway", "orders", "payments", "inventory"}
REQUIRED_RABBITMQ_METRICS = (
    "rabbitmq_detailed_queue_messages_ready",
    "rabbitmq_detailed_queue_messages_unacked",
    "rabbitmq_detailed_queue_consumers",
)
DEFAULT_PROMETHEUS_URL = "http://localhost:9090"


class MonitoringVerificationError(RuntimeError):
    """Raised when monitoring prerequisites remain unmet by the deadline."""


def _successful_payload(response: httpx.Response) -> dict[str, Any]:
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        raise MonitoringVerificationError(
            "Prometheus API returned invalid JSON"
        ) from exc
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise MonitoringVerificationError(
            "Prometheus API returned a non-success response"
        )
    data = payload.get("data")
    if not isinstance(data, dict):
        raise MonitoringVerificationError(
            "Prometheus API response did not contain data"
        )
    return data


async def _query(
    client: httpx.AsyncClient,
    base_url: str,
    expression: str,
) -> list[dict[str, Any]]:
    response = await client.get(
        f"{base_url}/api/v1/query",
        params={"query": expression},
    )
    data = _successful_payload(response)
    result = data.get("result")
    if not isinstance(result, list):
        raise MonitoringVerificationError(
            "Prometheus query response did not contain a result list"
        )
    return [item for item in result if isinstance(item, dict)]


async def _check_once(client: httpx.AsyncClient, base_url: str) -> list[str]:
    failures: list[str] = []
    targets_response = await client.get(
        f"{base_url}/api/v1/targets", params={"state": "active"}
    )
    targets_data = _successful_payload(targets_response)
    active_targets = targets_data.get("activeTargets")
    if not isinstance(active_targets, list) or not active_targets:
        failures.append("Prometheus has no active scrape targets")
    else:
        down_targets = [
            target
            for target in active_targets
            if not isinstance(target, dict) or target.get("health") != "up"
        ]
        if down_targets:
            descriptions = []
            for target in down_targets:
                if not isinstance(target, dict):
                    descriptions.append("malformed target")
                    continue
                labels = target.get("labels")
                if not isinstance(labels, dict):
                    descriptions.append("unknown/unknown")
                    continue
                descriptions.append(
                    "/".join(
                        str(labels.get(key, "unknown")) for key in ("job", "instance")
                    )
                )
            failures.append("targets not UP: " + ", ".join(descriptions))

    service_series = await _query(
        client, base_url, "count by (service) (http_requests_total)"
    )
    observed_services = {
        labels.get("service")
        for item in service_series
        if isinstance((labels := item.get("metric")), dict)
    }
    missing_services = REQUIRED_SERVICES - observed_services
    if missing_services:
        failures.append(
            "http_requests_total missing service labels: "
            + ", ".join(sorted(missing_services))
        )

    for metric in REQUIRED_RABBITMQ_METRICS:
        if not await _query(client, base_url, metric):
            failures.append(f"RabbitMQ metric is missing: {metric}")
    return failures


async def verify_monitoring(
    *,
    prometheus_url: str = DEFAULT_PROMETHEUS_URL,
    timeout_seconds: float = 120.0,
    poll_interval_seconds: float = 5.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Poll Prometheus until targets and required metrics are healthy or time out."""
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be a finite number greater than zero")
    if not math.isfinite(poll_interval_seconds) or poll_interval_seconds <= 0:
        raise ValueError(
            "poll_interval_seconds must be a finite number greater than zero"
        )

    base_url = prometheus_url.rstrip("/")
    deadline = time.monotonic() + timeout_seconds
    last_failures: list[str] = ["Prometheus has not been queried"]
    async with httpx.AsyncClient(timeout=5.0, transport=transport) as client:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MonitoringVerificationError(
                    "Monitoring verification timed out: " + "; ".join(last_failures)
                )
            try:
                async with asyncio.timeout(remaining):
                    last_failures = await _check_once(client, base_url)
            except TimeoutError:
                last_failures = ["Prometheus checks exceeded the verification deadline"]
            except (httpx.HTTPError, MonitoringVerificationError) as exc:
                last_failures = [str(exc)]
            if not last_failures:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MonitoringVerificationError(
                    "Monitoring verification timed out: " + "; ".join(last_failures)
                )
            await asyncio.sleep(min(poll_interval_seconds, remaining))


def _positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number greater than zero") from exc
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a finite number greater than zero")
    return number


def main(argv: Sequence[str] | None = None) -> int:
    """Run monitoring verification and return a process exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prometheus-url", default=DEFAULT_PROMETHEUS_URL)
    parser.add_argument("--timeout", type=_positive_float, default=120.0)
    parser.add_argument("--poll-interval", type=_positive_float, default=5.0)
    args = parser.parse_args(argv)

    try:
        asyncio.run(
            verify_monitoring(
                prometheus_url=args.prometheus_url,
                timeout_seconds=args.timeout,
                poll_interval_seconds=args.poll_interval,
            )
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Monitoring verification failed: {exc}", file=sys.stderr)
        return 1
    print("Monitoring verified: all targets UP and required shop metrics present")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
