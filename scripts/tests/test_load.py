from __future__ import annotations

import asyncio
import json
from collections import Counter

import httpx
import pytest

from scripts import load


def test_load_seeds_stock_then_sends_mixed_requests_with_unique_ids_and_bounded_workers() -> (
    None
):
    active = 0
    maximum_active = 0
    order_count = 0
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, maximum_active, order_count
        requests.append(request)
        active += 1
        maximum_active = max(maximum_active, active)
        try:
            await asyncio.sleep(0.002)
            if request.url.raw_path.startswith(b"/stock/sku%2Fone"):
                assert json.loads(request.content) == {"quantity": 6}
                return httpx.Response(200)
            if request.method == "POST" and request.url.path == "/orders":
                assert json.loads(request.content) == {
                    "items": [{"sku": "sku/one", "quantity": 1}]
                }
                order_count += 1
                return httpx.Response(201, json={"id": f"order-{order_count}"})
            if request.method == "GET" and request.url.path.startswith("/orders/"):
                return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[-1]})
            return httpx.Response(404)
        finally:
            active -= 1

    result = asyncio.run(
        load.run_load(
            rps=20,
            duration=0.2,
            concurrency=2,
            gateway_url="http://gateway.test",
            inventory_url="http://inventory.test",
            sku="sku/one",
            read_ratio=1,
            seed=12,
            transport=httpx.MockTransport(handler),
        )
    )

    assert requests[0].url.raw_path.startswith(b"/stock/sku%2Fone")
    request_ids = [request.headers["X-Request-ID"] for request in requests]
    assert len(request_ids) == 5
    assert len(set(request_ids)) == len(request_ids)
    assert result.total_requests == 4
    assert result.method_counts == {"GET": 3, "POST": 1}
    assert result.status_counts == {200: 3, 201: 1}
    assert result.error_count == 0
    assert maximum_active <= 2
    assert result.achieved_rps > 0
    assert load.percentile([10, 20, 30, 40], 50) == 25
    assert load.load_exit_code(result) == 0


def test_load_waits_for_initial_order_before_scheduling_concurrent_reads() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/stock/"):
            return httpx.Response(200)
        if request.method == "POST":
            await asyncio.sleep(0.05)
            return httpx.Response(201, json={"id": "first-order"})
        return httpx.Response(200, json={"id": "first-order"})

    result = asyncio.run(
        load.run_load(
            gateway_url="http://gateway.test",
            inventory_url="http://inventory.test",
            rps=100,
            duration=0.05,
            concurrency=5,
            read_ratio=1,
            transport=httpx.MockTransport(handler),
        )
    )

    assert result.method_counts == {"GET": 4, "POST": 1}
    assert result.error_count == 0


def test_load_setup_failure_prevents_all_order_requests() -> None:
    seen_paths: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        return httpx.Response(503)

    with pytest.raises(load.LoadSetupError, match="stock seeding expected HTTP 200"):
        asyncio.run(
            load.run_load(
                gateway_url="http://gateway.test",
                inventory_url="http://inventory.test",
                rps=1,
                duration=1,
                concurrency=1,
                transport=httpx.MockTransport(handler),
            )
        )

    assert seen_paths == [f"/stock/{load.DEFAULT_SKU}"]


def test_load_counts_invalid_order_failures() -> None:
    paths: Counter[str] = Counter()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/stock/"):
            return httpx.Response(200)
        paths[request.url.path] += 1
        if request.url.path == "/orders":
            return httpx.Response(201, json={})
        raise httpx.ConnectError("offline", request=request)

    result = asyncio.run(
        load.run_load(
            gateway_url="http://gateway.test",
            inventory_url="http://inventory.test",
            rps=4,
            duration=1,
            concurrency=1,
            read_ratio=0,
            transport=httpx.MockTransport(handler),
        )
    )

    assert paths == Counter({"/orders": 4})
    assert result.invalid_order_responses == 4
    assert result.error_count == 4
    assert result.status_counts == {201: 4}
    assert load.load_exit_code(result) == 1


def test_load_counts_transport_errors() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/stock/"):
            return httpx.Response(200)
        if request.method == "POST":
            return httpx.Response(201, json={"id": "first-order"})
        raise httpx.ConnectError("offline", request=request)

    result = asyncio.run(
        load.run_load(
            gateway_url="http://gateway.test",
            inventory_url="http://inventory.test",
            rps=2,
            duration=1,
            concurrency=1,
            read_ratio=1,
            transport=httpx.MockTransport(handler),
        )
    )

    assert result.transport_errors == 1
    assert result.status_counts == {0: 1, 201: 1}
    assert result.error_count == 1


def test_load_cancellation_cleans_up_in_flight_workers_after_stock_setup() -> None:
    async def scenario() -> None:
        order_started = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.startswith("/stock/"):
                return httpx.Response(200)
            order_started.set()
            await asyncio.Event().wait()
            return httpx.Response(201, json={"id": "unreachable"})

        task = asyncio.create_task(
            load.run_load(
                gateway_url="http://gateway.test",
                inventory_url="http://inventory.test",
                rps=100,
                duration=1,
                concurrency=1,
                transport=httpx.MockTransport(handler),
            )
        )
        await asyncio.wait_for(order_started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("read_ratio", "message"),
    [(float("nan"), "read-ratio"), (-0.1, "read-ratio"), (1.1, "read-ratio")],
)
def test_load_rejects_invalid_read_ratio(read_ratio: float, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        load.validate_load_parameters(1, 1, 1, read_ratio, "widget")


def test_load_rejects_non_finite_or_non_positive_settings() -> None:
    with pytest.raises(ValueError, match="rps"):
        load.validate_load_parameters(float("nan"), 1, 1, 0.5, "widget")
    with pytest.raises(ValueError, match="duration"):
        load.validate_load_parameters(1, 0, 1, 0.5, "widget")
    with pytest.raises(ValueError, match="concurrency"):
        load.validate_load_parameters(1, 1, 0, 0.5, "widget")
