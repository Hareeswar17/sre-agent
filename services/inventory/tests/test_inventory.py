import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import AsyncMock

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import Settings, create_app


def test_alembic_scripts_resolve_from_other_working_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))

    scripts = ScriptDirectory.from_config(config)

    assert scripts.get_current_head() == "0002_reservations"


def test_inventory_reserve_and_release() -> None:
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        assert client.post("/stock/widget", json={"quantity": 5}).status_code == 200
        assert client.get("/stock/widget").json() == {"sku": "widget", "quantity": 5}
        reserved = client.post(
            "/reserve",
            json={"order_id": "order-1", "items": [{"sku": "widget", "quantity": 2}]},
        )
        assert reserved.status_code == 200
        assert client.get("/stock/widget").json()["quantity"] == 3
        released = client.post(
            "/release",
            json={"order_id": "order-1", "items": [{"sku": "widget", "quantity": 2}]},
        )
        assert released.status_code == 200
        assert client.get("/stock/widget").json()["quantity"] == 5


def test_inventory_rejects_insufficient_stock() -> None:
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        client.post("/stock/widget", json={"quantity": 1})
        response = client.post(
            "/reserve",
            json={"order_id": "order-2", "items": [{"sku": "widget", "quantity": 2}]},
        )
    assert response.status_code == 409


def test_duplicate_skus_reserve_once_and_release_uses_recorded_quantity() -> None:
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        client.post("/stock/widget", json={"quantity": 10})
        reserve_payload = {
            "order_id": "order-duplicate-sku",
            "items": [
                {"sku": "widget", "quantity": 2},
                {"sku": "widget", "quantity": 3},
            ],
        }
        assert client.post("/reserve", json=reserve_payload).status_code == 200
        assert client.post("/reserve", json=reserve_payload).status_code == 200
        assert client.get("/stock/widget").json()["quantity"] == 5

        release_payload = {
            "order_id": "order-duplicate-sku",
            "items": [{"sku": "widget", "quantity": 999}],
        }
        assert client.post("/release", json=release_payload).status_code == 200
        assert client.post("/release", json=release_payload).status_code == 200
        assert client.get("/stock/widget").json()["quantity"] == 10


def test_reservation_is_atomic_for_multiple_items() -> None:
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        client.post("/stock/widget", json={"quantity": 5})
        client.post("/stock/gadget", json={"quantity": 1})
        response = client.post(
            "/reserve",
            json={
                "order_id": "order-atomic",
                "items": [
                    {"sku": "widget", "quantity": 3},
                    {"sku": "gadget", "quantity": 2},
                ],
            },
        )
        assert response.status_code == 409
        assert client.get("/stock/widget").json()["quantity"] == 5


def test_release_unknown_order_cancels_late_reservation() -> None:
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        client.post("/stock/widget", json={"quantity": 5})
        release = client.post(
            "/release",
            json={
                "order_id": "order-cancelled-before-reserve",
                "items": [{"sku": "widget", "quantity": 5}],
            },
        )
        assert release.status_code == 200

        reserve = client.post(
            "/reserve",
            json={
                "order_id": "order-cancelled-before-reserve",
                "items": [{"sku": "widget", "quantity": 1}],
            },
        )
        assert reserve.status_code == 409
        assert client.get("/stock/widget").json()["quantity"] == 5


def test_parallel_reservations_cannot_oversell(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr("app.main.Redis.from_url", lambda *args, **kwargs: redis)
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'inventory.db'}")

    with TestClient(create_app(settings)) as client:
        assert client.post("/stock/widget", json={"quantity": 10}).status_code == 200

        def reserve(index: int) -> int:
            response = client.post(
                "/reserve",
                json={
                    "order_id": f"parallel-order-{index}",
                    "items": [{"sku": "widget", "quantity": 1}],
                },
            )
            return response.status_code

        with ThreadPoolExecutor(max_workers=20) as executor:
            statuses = list(executor.map(reserve, range(30)))

        assert statuses.count(200) == 10
        assert statuses.count(409) == 20
        assert client.get("/stock/widget").json()["quantity"] == 0


def test_parallel_releases_of_different_orders_preserve_all_stock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr("app.main.Redis.from_url", lambda *_args, **_kwargs: redis)
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'parallel-release.db'}")

    with TestClient(create_app(settings)) as client:
        assert client.post("/stock/widget", json={"quantity": 10}).status_code == 200
        for index in range(10):
            response = client.post(
                "/reserve",
                json={
                    "order_id": f"release-order-{index}",
                    "items": [{"sku": "widget", "quantity": 1}],
                },
            )
            assert response.status_code == 200

        def release(index: int) -> int:
            response = client.post(
                "/release",
                json={
                    "order_id": f"release-order-{index}",
                    "items": [{"sku": "widget", "quantity": 1}],
                },
            )
            return response.status_code

        with ThreadPoolExecutor(max_workers=10) as executor:
            statuses = list(executor.map(release, range(10)))

        assert statuses == [200] * 10
        assert client.get("/stock/widget").json()["quantity"] == 10


def test_parallel_releases_of_same_order_restore_stock_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr("app.main.Redis.from_url", lambda *_args, **_kwargs: redis)
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'duplicate-release.db'}")

    with TestClient(create_app(settings)) as client:
        assert client.post("/stock/widget", json={"quantity": 10}).status_code == 200
        assert (
            client.post(
                "/reserve",
                json={
                    "order_id": "concurrent-same-release",
                    "items": [{"sku": "widget", "quantity": 1}],
                },
            ).status_code
            == 200
        )

        def release(_: int) -> int:
            response = client.post(
                "/release",
                json={
                    "order_id": "concurrent-same-release",
                    "items": [{"sku": "widget", "quantity": 1}],
                },
            )
            return response.status_code

        with ThreadPoolExecutor(max_workers=10) as executor:
            statuses = list(executor.map(release, range(10)))

        assert statuses == [200] * 10
        assert client.get("/stock/widget").json()["quantity"] == 10


def test_concurrent_release_and_reserve_for_unknown_order_never_returns_500(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr("app.main.Redis.from_url", lambda *_args, **_kwargs: redis)
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'unknown-order-race.db'}")

    with TestClient(create_app(settings)) as client:
        assert client.post("/stock/widget", json={"quantity": 20}).status_code == 200
        statuses: list[int] = []
        with ThreadPoolExecutor(max_workers=2) as executor:
            for index in range(10):
                barrier = Barrier(2)

                def release(index: int = index, barrier: Barrier = barrier) -> int:
                    barrier.wait()
                    return client.post(
                        "/release",
                        json={
                            "order_id": f"unknown-order-race-{index}",
                            "items": [{"sku": "widget", "quantity": 1}],
                        },
                    ).status_code

                def reserve(index: int = index, barrier: Barrier = barrier) -> int:
                    barrier.wait()
                    return client.post(
                        "/reserve",
                        json={
                            "order_id": f"unknown-order-race-{index}",
                            "items": [{"sku": "widget", "quantity": 1}],
                        },
                    ).status_code

                futures = [executor.submit(release), executor.submit(reserve)]
                statuses.extend(future.result() for future in futures)

    assert 500 not in statuses
    assert all(status in {200, 409} for status in statuses)


def test_cache_invalidation_observes_committed_stock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "cache-commit.db"
    database_url = str(
        URL.create(
            "sqlite+aiosqlite",
            database=str(database_path),
        )
    )
    redis = AsyncMock()
    redis.get.return_value = None
    observed_stock: list[int] = []

    async def observe_delete(key: str) -> int:
        sku = key.removeprefix("stock:")
        with sqlite3.connect(database_path) as connection:
            row = connection.execute(
                "SELECT quantity FROM stock WHERE sku = ?",
                (sku,),
            ).fetchone()
        assert row is not None
        observed_stock.append(row[0])
        return 1

    redis.delete.side_effect = observe_delete
    monkeypatch.setattr("app.main.Redis.from_url", lambda *args, **kwargs: redis)

    with TestClient(create_app(Settings(database_url=database_url))) as client:
        client.post("/stock/widget", json={"quantity": 7})
        reserved = client.post(
            "/reserve",
            json={"order_id": "cache-order", "items": [{"sku": "widget", "quantity": 2}]},
        )
        released = client.post(
            "/release",
            json={"order_id": "cache-order", "items": [{"sku": "widget", "quantity": 200}]},
        )

    assert reserved.status_code == 200
    assert released.status_code == 200
    assert observed_stock == [5, 7]


def test_inventory_metrics_and_json_logs_use_route_and_request_id(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    redis = AsyncMock()
    redis.get.return_value = None
    monkeypatch.setattr("app.main.Redis.from_url", lambda *_args, **_kwargs: redis)
    with TestClient(create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))) as client:
        response = client.get(
            "/stock/sku-private",
            headers={"X-Request-ID": "inventory-request"},
        )
        metrics = client.get("/metrics").text

    assert response.status_code == 404
    assert response.headers["X-Request-ID"] == "inventory-request"
    assert 'route="/stock/{sku}"' in metrics
    assert "sku-private" not in metrics
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    request_log = next(
        record
        for record in records
        if record.get("event") == "request.completed"
        and record.get("request_id") == "inventory-request"
    )
    assert request_log["service"] == "inventory"
    assert request_log["route"] == "/stock/{sku}"
    assert request_log["level"] == "info"
    assert request_log["event"] == "request.completed"
    assert request_log["timestamp"]


def test_inventory_readiness_only_requires_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = AsyncMock()
    monkeypatch.setattr("app.main.Redis.from_url", lambda *_args, **_kwargs: redis)
    with TestClient(create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))) as client:
        response = client.get("/readyz")

    assert response.status_code == 200
    redis.ping.assert_not_awaited()


def test_inventory_readiness_returns_503_when_postgres_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = AsyncMock()
    monkeypatch.setattr("app.main.Redis.from_url", lambda *_args, **_kwargs: redis)
    monkeypatch.setattr(
        AsyncSession,
        "execute",
        AsyncMock(side_effect=SQLAlchemyError("database unavailable")),
    )
    with TestClient(create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))) as client:
        response = client.get("/readyz")

    assert response.status_code == 503


def test_unhandled_request_records_500_metrics_and_json_log(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    redis = AsyncMock()
    monkeypatch.setattr("app.main.Redis.from_url", lambda *_args, **_kwargs: redis)
    app = create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))

    @app.get("/test-unhandled")
    async def unhandled_route() -> None:
        raise RuntimeError("expected failure")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/test-unhandled",
            headers={"X-Request-ID": "inventory-failure"},
        )
        metrics = client.get("/metrics").text

    assert response.status_code == 500
    assert 'method="GET",route="/test-unhandled",status="500"' in metrics
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    failure_log = next(record for record in records if record["event"] == "request.failed")
    assert failure_log["request_id"] == "inventory-failure"
