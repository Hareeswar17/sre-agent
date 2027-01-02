"""Generate bounded concurrent order traffic through the local gateway."""

from __future__ import annotations

import argparse
import asyncio
import math
import random
import sys
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx

DEFAULT_GATEWAY_URL = "http://localhost:8080"
DEFAULT_INVENTORY_URL = "http://localhost:8004"
DEFAULT_SKU = "day9-load-widget"
REQUEST_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class LoadResult:
    """Observed HTTP outcomes and latency measurements for a load run."""

    total_requests: int
    method_counts: dict[str, int]
    status_counts: dict[int, int]
    error_count: int
    transport_errors: int
    invalid_order_responses: int
    elapsed_seconds: float
    latencies_ms: tuple[float, ...]

    @property
    def achieved_rps(self) -> float:
        """Return completed load requests per second."""
        return self.total_requests / self.elapsed_seconds if self.elapsed_seconds else 0.0


class LoadSetupError(RuntimeError):
    """Raised when stock cannot be seeded before load traffic begins."""


def validate_load_parameters(
    rps: float,
    duration: float,
    concurrency: int,
    read_ratio: float,
    sku: str,
) -> None:
    """Reject invalid load settings before making network requests."""
    if not math.isfinite(rps) or rps <= 0:
        raise ValueError("rps must be a finite number greater than zero")
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be a finite number greater than zero")
    if not math.isfinite(rps * duration):
        raise ValueError("rps multiplied by duration must be finite")
    if concurrency <= 0:
        raise ValueError("concurrency must be greater than zero")
    if not math.isfinite(read_ratio) or not 0 <= read_ratio <= 1:
        raise ValueError("read-ratio must be between zero and one")
    if not sku.strip():
        raise ValueError("sku must not be empty")


async def run_load(
    *,
    gateway_url: str,
    inventory_url: str,
    rps: float,
    duration: float,
    concurrency: int,
    sku: str = DEFAULT_SKU,
    read_ratio: float = 0.5,
    seed: int = 1,
    transport: httpx.AsyncBaseTransport | None = None,
) -> LoadResult:
    """Seed stock, then issue scheduled POST and GET requests with bounded workers.

    RPS is the total offered rate of order API operations. The first operation
    creates an order so subsequent reads have an order ID to query.
    """
    validate_load_parameters(rps, duration, concurrency, read_ratio, sku)
    request_count = math.ceil(rps * duration)
    stock_quantity = request_count + concurrency
    gateway_base = gateway_url.rstrip("/")
    inventory_base = inventory_url.rstrip("/")
    sku_path = quote(sku, safe="")
    limits = httpx.Limits(
        max_connections=concurrency,
        max_keepalive_connections=concurrency,
    )
    timeout = httpx.Timeout(REQUEST_TIMEOUT_SECONDS)
    operation_rng = random.Random(seed)
    order_rng = random.Random(seed + 1)

    async with httpx.AsyncClient(
        timeout=timeout,
        limits=limits,
        transport=transport,
    ) as client:
        try:
            stock_response = await client.post(
                f"{inventory_base}/stock/{sku_path}",
                json={"quantity": stock_quantity},
                headers={"X-Request-ID": str(uuid4())},
            )
        except httpx.RequestError as exc:
            raise LoadSetupError(f"stock seeding request failed: {exc}") from exc
        if stock_response.status_code != 200:
            raise LoadSetupError(
                "stock seeding expected HTTP 200, received "
                f"HTTP {stock_response.status_code}: {stock_response.text}"
            )

        status_counts: Counter[int] = Counter()
        method_counts: Counter[str] = Counter()
        latencies_ms: list[float] = []
        error_count = 0
        transport_errors = 0
        invalid_order_responses = 0
        order_ids: list[str] = []
        queue: asyncio.Queue[tuple[bool, bool] | None] = asyncio.Queue(
            maxsize=concurrency
        )
        first_order_completed = asyncio.Event()

        async def counted_request(
            method: str,
            url: str,
            *,
            expected_status: int,
            json_body: dict[str, object] | None = None,
        ) -> httpx.Response | None:
            nonlocal error_count, transport_errors
            method_counts[method] += 1
            started = time.perf_counter()
            try:
                response = await client.request(
                    method,
                    url,
                    headers={"X-Request-ID": str(uuid4())},
                    json=json_body,
                )
            except httpx.RequestError:
                status_counts[0] += 1
                transport_errors += 1
                error_count += 1
                latencies_ms.append((time.perf_counter() - started) * 1000)
                return None
            latencies_ms.append((time.perf_counter() - started) * 1000)
            status_counts[response.status_code] += 1
            if response.status_code != expected_status:
                error_count += 1
            return response

        async def create_order() -> None:
            nonlocal error_count, invalid_order_responses
            response = await counted_request(
                "POST",
                f"{gateway_base}/orders",
                expected_status=201,
                json_body={"items": [{"sku": sku, "quantity": 1}]},
            )
            if response is None or response.status_code != 201:
                return
            try:
                body: Any = response.json()
            except ValueError:
                body = None
            order_id = body.get("id") if isinstance(body, dict) else None
            if not isinstance(order_id, str) or not order_id:
                invalid_order_responses += 1
                error_count += 1
                return
            order_ids.append(order_id)

        async def worker() -> None:
            while True:
                operation = await queue.get()
                try:
                    if operation is None:
                        return
                    should_read, is_first_operation = operation
                    if should_read and not order_ids:
                        await first_order_completed.wait()
                    if should_read and order_ids:
                        order_id = order_rng.choice(order_ids)
                        await counted_request(
                            "GET",
                            f"{gateway_base}/orders/{quote(order_id, safe='')}",
                            expected_status=200,
                        )
                    else:
                        try:
                            await create_order()
                        finally:
                            if is_first_operation:
                                first_order_completed.set()
                finally:
                    queue.task_done()

        async def produce() -> None:
            loop = asyncio.get_running_loop()
            started = loop.time()
            for index in range(request_count):
                target_time = started + index / rps
                delay = target_time - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                should_read = index > 0 and operation_rng.random() < read_ratio
                await queue.put((should_read, index == 0))
            for _ in range(concurrency):
                await queue.put(None)

        load_started = time.perf_counter()
        workers = [asyncio.create_task(worker()) for _ in range(concurrency)]
        try:
            await produce()
            await asyncio.gather(*workers)
        except BaseException:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise
        elapsed_seconds = time.perf_counter() - load_started

    return LoadResult(
        total_requests=sum(method_counts.values()),
        method_counts=dict(sorted(method_counts.items())),
        status_counts=dict(sorted(status_counts.items())),
        error_count=error_count,
        transport_errors=transport_errors,
        invalid_order_responses=invalid_order_responses,
        elapsed_seconds=elapsed_seconds,
        latencies_ms=tuple(latencies_ms),
    )


def percentile(values: Sequence[float], percent: float) -> float:
    """Calculate a linearly interpolated percentile from measured values."""
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * percent / 100
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def load_exit_code(result: LoadResult) -> int:
    """Return failure only when no load operation succeeds."""
    return int(result.total_requests > 0 and result.error_count == result.total_requests)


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


def _read_ratio(value: str) -> float:
    try:
        ratio = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number between zero and one") from exc
    if not math.isfinite(ratio) or not 0 <= ratio <= 1:
        raise argparse.ArgumentTypeError("must be a finite number between zero and one")
    return ratio


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI settings, run load, and print status and latency summaries."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway-url", default=DEFAULT_GATEWAY_URL)
    parser.add_argument("--inventory-url", default=DEFAULT_INVENTORY_URL)
    parser.add_argument("--rps", type=_positive_float, default=1.0)
    parser.add_argument("--duration", type=_positive_float, default=300.0)
    parser.add_argument("--concurrency", type=_positive_int, default=5)
    parser.add_argument("--sku", default=DEFAULT_SKU)
    parser.add_argument("--read-ratio", type=_read_ratio, default=0.5)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)

    try:
        result = asyncio.run(
            run_load(
                gateway_url=args.gateway_url,
                inventory_url=args.inventory_url,
                rps=args.rps,
                duration=args.duration,
                concurrency=args.concurrency,
                sku=args.sku,
                read_ratio=args.read_ratio,
                seed=args.seed,
            )
        )
    except KeyboardInterrupt:
        print("Load interrupted.", file=sys.stderr)
        return 130
    except (httpx.HTTPError, LoadSetupError, RuntimeError, ValueError) as exc:
        print(f"Load failed: {exc}", file=sys.stderr)
        return 1

    print(f"Requests: {result.total_requests}")
    print(
        "Methods: "
        + ", ".join(f"{method}={count}" for method, count in result.method_counts.items())
    )
    for status_code, count in result.status_counts.items():
        label = "transport error" if status_code == 0 else f"HTTP {status_code}"
        print(f"{label}: {count}")
    print(f"Errors: {result.error_count}")
    print(f"Achieved RPS: {result.achieved_rps:.2f}")
    print(
        "Latency (ms): "
        f"p50={percentile(result.latencies_ms, 50):.2f}, "
        f"p95={percentile(result.latencies_ms, 95):.2f}, "
        f"p99={percentile(result.latencies_ms, 99):.2f}"
    )
    return load_exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())
