import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, call

import aio_pika
import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.main import (
    EVENT_EXCHANGE,
    INVENTORY_RELEASE_ROUTING_KEY,
    ORDER_CREATED_ROUTING_KEY,
    ORDER_EVENTS_DEAD_LETTER_QUEUE,
    ORDER_EVENTS_QUEUE,
    PAYMENT_COMPLETED_ROUTING_KEY,
    PAYMENT_EVENTS_DEAD_LETTER_QUEUE,
    PAYMENT_EVENTS_QUEUE,
    PAYMENT_FAILED_ROUTING_KEY,
    Base,
    Order,
    OrderItem,
    OutboxEvent,
    ProcessedEvent,
    Settings,
    apply_payment_event,
    create_app,
    expedite_release_outbox,
    process_delivery_with_retries,
    publish_pending_outbox,
    run_consumer_with_backoff,
)


def test_alembic_scripts_resolve_from_other_working_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))

    scripts = ScriptDirectory.from_config(config)

    assert scripts.get_current_head() == "0003_deferred_outbox"


def mock_broker(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[
    AsyncMock,
    AsyncMock,
    AsyncMock,
    AsyncMock,
    AsyncMock,
    AsyncMock,
    AsyncMock,
]:
    exchange = AsyncMock()
    order_events = AsyncMock()
    payment_events = AsyncMock()
    order_events_dlq = AsyncMock()
    payment_events_dlq = AsyncMock()
    channel = AsyncMock()
    channel.declare_exchange.return_value = exchange
    channel.declare_queue.side_effect = [
        order_events,
        payment_events,
        order_events_dlq,
        payment_events_dlq,
    ]
    connection = AsyncMock()
    connection.__aenter__.return_value = connection
    connection.channel.return_value = channel
    monkeypatch.setattr(
        "app.main.aio_pika.connect_robust",
        AsyncMock(return_value=connection),
    )
    return (
        channel,
        exchange,
        order_events,
        payment_events,
        order_events_dlq,
        payment_events_dlq,
        connection,
    )


def test_healthz(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_broker(monkeypatch)
    with TestClient(create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_missing_order_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_broker(monkeypatch)
    with TestClient(create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))) as client:
        response = client.get("/orders/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404


def test_orders_readiness_returns_503_when_rabbitmq_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_broker(monkeypatch)
    monkeypatch.setattr(
        "app.main.aio_pika.connect",
        AsyncMock(side_effect=OSError("broker unavailable")),
    )
    with TestClient(create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))) as client:
        response = client.get("/readyz")
    assert response.status_code == 503


def test_orders_readiness_returns_503_when_postgres_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_broker(monkeypatch)
    monkeypatch.setattr(
        AsyncSession,
        "execute",
        AsyncMock(side_effect=SQLAlchemyError("database unavailable")),
    )
    with TestClient(create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))) as client:
        response = client.get("/readyz")
    assert response.status_code == 503


def test_create_order_and_read_it_back(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (
        channel,
        exchange,
        order_events,
        payment_events,
        order_events_dlq,
        payment_events_dlq,
        connection,
    ) = mock_broker(monkeypatch)
    inventory_client = AsyncMock()
    inventory_client.post.return_value = httpx.Response(
        200,
        request=httpx.Request("POST", "http://inventory/reserve"),
    )
    monkeypatch.setattr("app.main.httpx.AsyncClient", lambda **_: inventory_client)

    database_url = str(
        URL.create(
            "sqlite+aiosqlite",
            database=str(tmp_path / "orders.db"),
        )
    )
    settings = Settings(
        database_url=database_url,
        inventory_url="http://inventory",
    )
    with TestClient(create_app(settings)) as client:
        created = client.post(
            "/orders",
            json={"items": [{"sku": "widget", "quantity": 2}]},
            headers={"X-Request-ID": "orders-test-request"},
        )
        assert created.status_code == 201
        order_id = created.json()["id"]

        read_back = client.get(
            f"/orders/{order_id}",
            headers={"X-Request-ID": "orders-read-request"},
        )
        metrics = client.get("/metrics").text

    assert read_back.status_code == 200
    assert read_back.json()["id"] == order_id
    assert read_back.json()["items"] == [{"sku": "widget", "quantity": 2}]
    assert read_back.headers["X-Request-ID"] == "orders-read-request"
    inventory_client.post.assert_awaited_once_with(
        "http://inventory/reserve",
        json={
            "order_id": order_id,
            "items": [{"sku": "widget", "quantity": 2}],
        },
        headers={"X-Request-ID": "orders-test-request"},
    )
    channel.declare_exchange.assert_awaited_once_with(
        EVENT_EXCHANGE,
        aio_pika.ExchangeType.TOPIC,
        durable=True,
    )
    connection.channel.assert_awaited_once_with(publisher_confirms=True)
    channel.declare_queue.assert_has_awaits(
        [
            call(ORDER_EVENTS_QUEUE, durable=True),
            call(PAYMENT_EVENTS_QUEUE, durable=True),
            call(ORDER_EVENTS_DEAD_LETTER_QUEUE, durable=True),
            call(PAYMENT_EVENTS_DEAD_LETTER_QUEUE, durable=True),
        ]
    )
    order_events.bind.assert_awaited_once_with(
        exchange,
        routing_key=ORDER_CREATED_ROUTING_KEY,
    )
    payment_events.bind.assert_has_awaits(
        [
            call(exchange, routing_key=PAYMENT_COMPLETED_ROUTING_KEY),
            call(exchange, routing_key=PAYMENT_FAILED_ROUTING_KEY),
        ]
    )
    order_events_dlq.bind.assert_awaited_once_with(
        exchange,
        routing_key="dead-letter.order-events",
    )
    payment_events_dlq.bind.assert_awaited_once_with(
        exchange,
        routing_key="dead-letter.payment-events",
    )
    engine = create_async_engine(database_url)

    async def read_outbox_events() -> list[OutboxEvent]:
        sessions = async_sessionmaker(engine)
        async with sessions() as db:
            result = await db.scalars(select(OutboxEvent))
            return list(result)

    outbox_events = asyncio.run(read_outbox_events())
    asyncio.run(engine.dispose())
    outbox_event = next(
        event for event in outbox_events if event.routing_key == ORDER_CREATED_ROUTING_KEY
    )
    compensation_event = next(
        event
        for event in outbox_events
        if event.routing_key == INVENTORY_RELEASE_ROUTING_KEY
    )
    assert outbox_event.routing_key == ORDER_CREATED_ROUTING_KEY
    assert json.loads(outbox_event.payload)["order_id"] == order_id
    assert json.loads(outbox_event.payload)["request_id"] == "orders-test-request"
    assert compensation_event.sent_at is not None
    assert json.loads(compensation_event.payload)["request_id"] == "orders-test-request"
    assert 'route="/orders/{order_id}"' in metrics
    assert order_id not in metrics
    log_records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    order_log = next(
        record
        for record in log_records
        if record.get("event") == "request.completed"
        and record.get("request_id") == "orders-test-request"
    )
    assert order_log["service"] == "orders"
    assert order_log["level"] == "info"
    assert order_log["event"] == "request.completed"
    assert order_log["timestamp"]


async def create_test_database() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_outbox_retries_unconfirmed_publish() -> None:
    engine, sessions = await create_test_database()
    try:
        async with sessions() as db:
            db.add(
                OutboxEvent(
                    event_id="event-1",
                    routing_key=ORDER_CREATED_ROUTING_KEY,
                    payload=json.dumps({"order_id": "order-1"}),
                    created_at=datetime.now(UTC),
                    sent_at=None,
                    attempts=0,
                )
            )
            await db.commit()
        exchange = AsyncMock()
        exchange.publish.side_effect = [RuntimeError("broker unavailable"), None]

        await publish_pending_outbox(sessions, exchange)
        async with sessions() as db:
            event = await db.get(OutboxEvent, "event-1")
            assert event is not None
            assert event.sent_at is None
            assert event.attempts == 1
            assert event.deferred_until is not None
            event.deferred_until = datetime.now(UTC) - timedelta(seconds=1)
            await db.commit()

        await publish_pending_outbox(sessions, exchange)
        async with sessions() as db:
            event = await db.get(OutboxEvent, "event-1")
            assert event is not None
            assert event.sent_at is not None
            assert event.attempts == 1
        assert exchange.publish.await_count == 2
        assert all(
            call.args[0].delivery_mode == aio_pika.DeliveryMode.PERSISTENT
            for call in exchange.publish.await_args_list
        )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_outbox_failure_defers_row_and_continues_to_later_events() -> None:
    engine, sessions = await create_test_database()
    inventory_client = AsyncMock()
    inventory_client.post.return_value = httpx.Response(
        503,
        request=httpx.Request("POST", "http://inventory/release"),
    )
    exchange = AsyncMock()
    now = datetime.now(UTC)
    try:
        async with sessions() as db:
            db.add(
                OutboxEvent(
                    event_id="release-event-first",
                    routing_key=INVENTORY_RELEASE_ROUTING_KEY,
                    payload=json.dumps(
                        {"order_id": "release-order", "items": [], "request_id": "release-request"}
                    ),
                    created_at=now,
                    deferred_until=None,
                    sent_at=None,
                    attempts=0,
                )
            )
            db.add(
                OutboxEvent(
                    event_id="order-created-second",
                    routing_key=ORDER_CREATED_ROUTING_KEY,
                    payload=json.dumps({"order_id": "created-order"}),
                    created_at=now + timedelta(seconds=1),
                    deferred_until=None,
                    sent_at=None,
                    attempts=0,
                )
            )
            await db.commit()

        await publish_pending_outbox(
            sessions,
            exchange,
            inventory_client,
            "http://inventory",
        )
        async with sessions() as db:
            release_event = await db.get(OutboxEvent, "release-event-first")
            order_event = await db.get(OutboxEvent, "order-created-second")
        assert release_event is not None
        assert release_event.attempts == 1
        assert release_event.deferred_until is not None
        deferred_until = release_event.deferred_until
        if deferred_until.tzinfo is None:
            deferred_until = deferred_until.replace(tzinfo=UTC)
        assert deferred_until > datetime.now(UTC)
        assert order_event is not None and order_event.sent_at is not None
        inventory_client.post.assert_awaited_once()
        exchange.publish.assert_awaited_once()

        await publish_pending_outbox(
            sessions,
            exchange,
            inventory_client,
            "http://inventory",
        )
        inventory_client.post.assert_awaited_once()
        exchange.publish.assert_awaited_once()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_failed_payment_event_releases_once_and_retries_release_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine, sessions = await create_test_database()
    inventory_client = AsyncMock()
    inventory_client.post.side_effect = [
        httpx.Response(503, request=httpx.Request("POST", "http://inventory/release")),
        httpx.Response(200, request=httpx.Request("POST", "http://inventory/release")),
    ]
    exchange = AsyncMock()
    failed_event = {
        "event_id": "event-failed-1",
        "order_id": "00000000-0000-0000-0000-000000000001",
        "status": "failed",
        "request_id": "failed-payment-request",
    }
    completed_event = {
        "event_id": "event-completed-1",
        "order_id": "00000000-0000-0000-0000-000000000002",
        "status": "completed",
    }
    try:
        async with sessions() as db:
            db.add_all(
                [
                    Order(
                        id=failed_event["order_id"],
                        status="pending",
                        created_at=datetime.now(UTC),
                        items=[OrderItem(sku="widget", quantity=2)],
                    ),
                    Order(
                        id=completed_event["order_id"],
                        status="pending",
                        created_at=datetime.now(UTC),
                        items=[OrderItem(sku="gadget", quantity=1)],
                    ),
                ]
            )
            await db.commit()

        failed_body = json.dumps(failed_event).encode()
        await apply_payment_event(failed_body, sessions)
        records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        applied_log = next(
            record for record in records if record["event"] == "order.payment_event_applied"
        )
        assert applied_log["request_id"] == "failed-payment-request"
        await apply_payment_event(failed_body, sessions)
        await apply_payment_event(json.dumps(completed_event).encode(), sessions)

        inventory_client.post.assert_not_awaited()
        async with sessions() as db:
            failed_order = await db.get(Order, failed_event["order_id"])
            completed_order = await db.get(Order, completed_event["order_id"])
            processed_failed = await db.get(ProcessedEvent, failed_event["event_id"])
            processed_completed = await db.get(ProcessedEvent, completed_event["event_id"])
            release_events = list(
                await db.scalars(
                    select(OutboxEvent).where(
                        OutboxEvent.routing_key == INVENTORY_RELEASE_ROUTING_KEY
                    )
                )
            )
        assert failed_order is not None and failed_order.status == "payment_failed"
        assert completed_order is not None and completed_order.status == "paid"
        assert processed_failed is not None
        assert processed_completed is not None
        assert len(release_events) == 1
        release_event = release_events[0]
        release_payload = json.loads(release_event.payload)
        assert release_payload == {
            "order_id": failed_event["order_id"],
            "items": [{"sku": "widget", "quantity": 2}],
            "request_id": "failed-payment-request",
        }

        await publish_pending_outbox(
            sessions,
            exchange,
            inventory_client,
            "http://inventory",
        )
        async with sessions() as db:
            release_event = await db.get(OutboxEvent, release_event.event_id)
            assert release_event is not None
            assert release_event.attempts == 1
            assert release_event.sent_at is None
            assert release_event.deferred_until is not None
            release_event.deferred_until = datetime.now(UTC) - timedelta(seconds=1)
            await db.commit()

        await publish_pending_outbox(
            sessions,
            exchange,
            inventory_client,
            "http://inventory",
        )
        async with sessions() as db:
            release_event = await db.get(OutboxEvent, release_event.event_id)
        assert release_event is not None and release_event.sent_at is not None
        assert release_event.attempts == 1
        assert inventory_client.post.await_count == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_poison_payment_event_is_dead_lettered_after_retry_limit() -> None:
    message = AsyncMock()
    message.body = b"invalid"
    message.routing_key = PAYMENT_FAILED_ROUTING_KEY
    handler = AsyncMock(side_effect=ValueError("bad event"))
    dead_letter_exchange = AsyncMock()

    await process_delivery_with_retries(
        message,
        handler,
        dead_letter_exchange,
        "dead-letter.payment-events",
        max_attempts=3,
        retry_delay_seconds=0,
    )

    assert handler.await_count == 3
    dead_letter_exchange.publish.assert_awaited_once()
    dead_letter = dead_letter_exchange.publish.await_args.args[0]
    assert dead_letter.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert dead_letter_exchange.publish.await_args.kwargs["routing_key"] == (
        "dead-letter.payment-events"
    )
    message.ack.assert_awaited_once()
    message.nack.assert_not_awaited()


@pytest.mark.asyncio
async def test_consumer_reconnect_uses_exponential_backoff() -> None:
    calls = 0
    delays: list[float] = []

    async def consume() -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise asyncio.CancelledError
        raise RuntimeError("broker unavailable")

    async def record_sleep(delay: float) -> None:
        delays.append(delay)

    with pytest.raises(asyncio.CancelledError):
        await run_consumer_with_backoff(consume, record_sleep)

    assert delays == [1.0, 2.0]


@pytest.mark.parametrize("failure", ["timeout", "server_error"])
def test_inventory_failure_is_retried_through_outbox(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: str,
) -> None:
    _, exchange, _, _, _, _, _ = mock_broker(monkeypatch)
    inventory_client = AsyncMock()
    if failure == "timeout":
        inventory_client.post.side_effect = [
            httpx.ReadTimeout("inventory timed out"),
            httpx.Response(200, request=httpx.Request("POST", "http://inventory/release")),
        ]
    else:
        inventory_client.post.side_effect = [
            httpx.Response(503, request=httpx.Request("POST", "http://inventory/reserve")),
            httpx.Response(200, request=httpx.Request("POST", "http://inventory/release")),
        ]
    monkeypatch.setattr("app.main.httpx.AsyncClient", lambda **_: inventory_client)
    database_url = str(
        URL.create(
            "sqlite+aiosqlite",
            database=str(tmp_path / f"orders-{failure}.db"),
        )
    )

    with TestClient(create_app(Settings(database_url=database_url))) as client:
        response = client.post(
            "/orders",
            json={"items": [{"sku": "widget", "quantity": 2}]},
        )
    assert response.status_code == 503

    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine)

    async def verify_and_publish_compensation() -> OutboxEvent:
        async with sessions() as db:
            event = await db.scalar(
                select(OutboxEvent).where(
                    OutboxEvent.routing_key == INVENTORY_RELEASE_ROUTING_KEY
                )
            )
            assert event is not None
            assert event.deferred_until is not None
            event_id = event.event_id
        await publish_pending_outbox(
            sessions,
            exchange,
            inventory_client,
            "http://inventory",
        )
        async with sessions() as db:
            published_event = await db.get(OutboxEvent, event_id)
            assert published_event is not None
            return published_event

    event = asyncio.run(verify_and_publish_compensation())
    asyncio.run(engine.dispose())
    assert event.sent_at is not None
    assert inventory_client.post.await_count == 2
    assert inventory_client.post.await_args_list[1].args[0] == (
        "http://inventory/release"
    )


def test_failed_order_save_keeps_durable_release_compensation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _, exchange, _, _, _, _, _ = mock_broker(monkeypatch)
    inventory_client = AsyncMock()
    inventory_client.post.return_value = httpx.Response(
        200,
        request=httpx.Request("POST", "http://inventory/reserve"),
    )
    monkeypatch.setattr("app.main.httpx.AsyncClient", lambda **_: inventory_client)
    database_url = str(
        URL.create(
            "sqlite+aiosqlite",
            database=str(tmp_path / "orders-save-failure.db"),
        )
    )
    original_commit = AsyncSession.commit
    order_save_attempts = 0
    session_commits: dict[AsyncSession, int] = {}

    async def fail_order_commit(db: AsyncSession) -> None:
        nonlocal order_save_attempts
        commit_number = session_commits.get(db, 0) + 1
        session_commits[db] = commit_number
        if commit_number == 2:
            order_save_attempts += 1
            raise SQLAlchemyError("simulated order save failure")
        await original_commit(db)

    monkeypatch.setattr(AsyncSession, "commit", fail_order_commit)
    with TestClient(create_app(Settings(database_url=database_url))) as client:
        response = client.post(
            "/orders",
            json={"items": [{"sku": "widget", "quantity": 2}]},
        )
    assert response.status_code == 503
    assert order_save_attempts == 1

    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine)

    async def publish_durable_compensation() -> OutboxEvent:
        async with sessions() as db:
            event = await db.scalar(
                select(OutboxEvent).where(
                    OutboxEvent.routing_key == INVENTORY_RELEASE_ROUTING_KEY
                )
            )
            assert event is not None
            event_id = event.event_id
        async with sessions() as db:
            await expedite_release_outbox(db, event_id)
        await publish_pending_outbox(
            sessions,
            exchange,
            inventory_client,
            "http://inventory",
        )
        async with sessions() as db:
            published_event = await db.get(OutboxEvent, event_id)
            assert published_event is not None
            return published_event

    event = asyncio.run(publish_durable_compensation())
    asyncio.run(engine.dispose())
    assert event.sent_at is not None
    assert inventory_client.post.await_count == 2
    assert inventory_client.post.await_args_list[1].kwargs["json"] == json.loads(event.payload)


def test_unhandled_request_records_500_metrics_and_json_log(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mock_broker(monkeypatch)
    app = create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))

    @app.get("/test-unhandled")
    async def unhandled_route() -> None:
        raise RuntimeError("expected failure")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            "/test-unhandled",
            headers={"X-Request-ID": "orders-failure"},
        )
        metrics = client.get("/metrics").text

    assert response.status_code == 500
    assert 'method="GET",route="/test-unhandled",status="500"' in metrics
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    failure_log = next(record for record in records if record["event"] == "request.failed")
    assert failure_log["request_id"] == "orders-failure"
