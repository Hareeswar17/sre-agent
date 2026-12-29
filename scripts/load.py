"""Generate bounded concurrent order traffic through the local gateway."""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import httpx

SKU = "day8-load-widget"
DEFAULT_GATEWAY_URL = "http://localhost:8080"
DEFAULT_INVENTORY_URL = "http://localhost:8004"


@dataclass(frozen=True)
class LoadResult:
    """Observed HTTP status counts and load-run outcome totals."""

    status_counts: dict[int, int]
    orders_requested: int
    transport_errors: int
    invalid_order_responses: int


def validate_load_parameters(rps: float, duration: float, concurrency: int) -> None:
    """Reject non-positive or non-finite load settings before network activity."""
    if not math.isfinite(rps) or rps <= 0:
        raise ValueError("rps must be a finite number greater than zero")
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be a finite number greater than zero")
    if concurrency <= 0:
        raise ValueError("concurrency must be greater than zero")


async def run_load(
    *,
    rps: float,
    duration: float,
    concurrency: int,
    gateway_url: str = DEFAULT_GATEWAY_URL,
    inventory_url: str = DEFAULT_INVENTORY_URL,
    transport: httpx.AsyncBaseTransport | None = None,
) -> LoadResult:
    """Seed sufficient stock, then create and read a bounded number of orders.

    RPS counts order-creation attempts. Reads are performed after successful
    creates and are included in the printed HTTP status totals.
    """
    validate_load_parameters(rps, duration, concurrency)
    orders_requested = math.ceil(rps * duration)
    status_counts: Counter[int] = Counter()
    transport_errors = 0
    invalid_order_responses = 0
    limits = httpx.Limits(
        max_connections=concurrency,
        max_keepalive_connections=concurrency,
    )
    timeout = httpx.Timeout(10.0)
    gateway_base = gateway_url.rstrip("/")
    inventory_base = inventory_url.rstrip("/")

    async with httpx.AsyncClient(
        timeout=timeout,
        limits=limits,
        transport=transport,
    ) as client:
        stock_response = await client.post(
            f"{inventory_base}/stock/{SKU}",
            json={"quantity": orders_requested + concurrency},
        )
        status_counts[stock_response.status_code] += 1
        if stock_response.status_code != 200:
            raise RuntimeError(
                "stock seeding expected HTTP 200, received "
                f"HTTP {stock_response.status_code}: {stock_response.text}"
            )

        queue: asyncio.Queue[int | None] = asyncio.Queue(maxsize=concurrency)
        loop = asyncio.get_running_loop()

        async def counted_request(
            method: str,
            url: str,
            json_body: dict[str, object] | None = None,
        ) -> httpx.Response | None:
            nonlocal transport_errors
            try:
                if json_body is None:
                    response = await client.request(method, url)
                else:
                    response = await client.request(method, url, json=json_body)
            except httpx.RequestError:
                status_counts[0] += 1
                transport_errors += 1
                return None
            status_counts[response.status_code] += 1
            return response

        async def worker() -> None:
            nonlocal invalid_order_responses
            while True:
                index = await queue.get()
                try:
                    if index is None:
                        return
                    order_response = await counted_request(
                        "POST",
                        f"{gateway_base}/orders",
                        json_body={"items": [{"sku": SKU, "quantity": 1}]},
                    )
                    if order_response is None or order_response.status_code != 201:
                        continue
                    try:
                        order_id = str(order_response.json()["id"])
                    except (KeyError, TypeError, ValueError):
                        invalid_order_responses += 1
                        continue
                    if not order_id:
                        invalid_order_responses += 1
                        continue
                    await counted_request("GET", f"{gateway_base}/orders/{order_id}")
                finally:
                    queue.task_done()

        async def produce() -> None:
            started = loop.time()
            for index in range(orders_requested):
                target_time = started + index / rps
                delay = target_time - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                await queue.put(index)
            for _ in range(concurrency):
                await queue.put(None)

        workers = [asyncio.create_task(worker()) for _ in range(concurrency)]
        try:
            await produce()
            await asyncio.gather(*workers)
        except BaseException:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise

    return LoadResult(
        status_counts=dict(sorted(status_counts.items())),
        orders_requested=orders_requested,
        transport_errors=transport_errors,
        invalid_order_responses=invalid_order_responses,
    )


def _positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number greater than zero") from exc
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a finite number greater than zero")
    return number


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "must be an integer greater than zero"
        ) from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be an integer greater than zero")
    return number


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI settings, run load, and print HTTP outcome counts."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rps", type=_positive_float, default=1.0)
    parser.add_argument("--duration", type=_positive_float, default=300.0)
    parser.add_argument("--concurrency", type=_positive_int, default=5)
    parser.add_argument("--gateway-url", default=DEFAULT_GATEWAY_URL)
    parser.add_argument("--inventory-url", default=DEFAULT_INVENTORY_URL)
    args = parser.parse_args(argv)

    try:
        result = asyncio.run(
            run_load(
                rps=args.rps,
                duration=args.duration,
                concurrency=args.concurrency,
                gateway_url=args.gateway_url,
                inventory_url=args.inventory_url,
            )
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Load failed: {exc}", file=sys.stderr)
        return 1

    print(f"Orders requested: {result.orders_requested}")
    for status_code, count in result.status_counts.items():
        label = "transport error" if status_code == 0 else f"HTTP {status_code}"
        print(f"{label}: {count}")
    print(f"Invalid order responses: {result.invalid_order_responses}")
    unexpected_status = any(
        status_code not in {200, 201}
        for status_code in result.status_counts
        if status_code != 0
    )
    return (
        1
        if result.transport_errors
        or result.invalid_order_responses
        or unexpected_status
        else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
