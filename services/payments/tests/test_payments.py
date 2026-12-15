import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, call

import aio_pika
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.main import (
    EVENT_EXCHANGE,
    ORDER_EVENTS_DEAD_LETTER_QUEUE,
    ORDER_EVENTS_QUEUE,
    PAYMENT_COMPLETED_ROUTING_KEY,
    PAYMENT_EVENTS_DEAD_LETTER_QUEUE,
    PAYMENT_EVENTS_QUEUE,
    Base,
    OutboxEvent,
    Payment,
    Settings,
    charge_order_payment,
    create_app,
    process_delivery_with_retries,
    publish_pending_outbox,
    publish_persistent_event,
    run_consumer_with_backoff,
)


def test_alembic_scripts_resolve_from_other_working_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))

    scripts = ScriptDirectory.from_config(config)

    assert scripts.get_current_head() == "0002_payments_outbox"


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


def test_healthz_logs_json_context(
    monkeypatch: pytest.MonkeyPatch,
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
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        response = client.get("/healthz", headers={"X-Request-ID": "payments-health"})
        metrics = client.get("/metrics").text
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Request-ID"] == "payments-health"
    assert "http_requests_total" in metrics
    log_records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    request_log = next(
        record
        for record in log_records
        if record.get("event") == "request.completed"
        and record.get("request_id") == "payments-health"
    )
    assert request_log["service"] == "payments"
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
    order_events.bind.assert_awaited_once_with(exchange, routing_key="order.created")
    payment_events.bind.assert_has_awaits(
        [
            call(exchange, routing_key="payment.completed"),
            call(exchange, routing_key="payment.failed"),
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


@pytest.mark.parametrize("dependency", ["postgres", "redis", "rabbitmq"])
def test_payments_readiness_requires_all_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    dependency: str,
) -> None:
    mock_broker(monkeypatch)
    redis = AsyncMock()
    monkeypatch.setattr("app.main.Redis.from_url", lambda *_args, **_kwargs: redis)
    if dependency == "postgres":
        monkeypatch.setattr(
            AsyncSession,
            "execute",
            AsyncMock(side_effect=SQLAlchemyError("database unavailable")),
        )
    elif dependency == "redis":
        redis.ping.side_effect = RedisError("redis unavailable")
    else:
        monkeypatch.setattr(
            "app.main.aio_pika.connect",
            AsyncMock(side_effect=OSError("broker unavailable")),
        )

    with TestClient(
        create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))
    ) as client:
        response = client.get("/readyz")
    assert response.status_code == 503


def test_payment_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_broker(monkeypatch)
    settings = Settings(database_url="sqlite+aiosqlite:///:memory:")
    with TestClient(create_app(settings)) as client:
        response = client.get("/payments/missing-order")
    assert response.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("routing_key", "status"),
    [
        ("payment.completed", "completed"),
        ("payment.failed", "failed"),
    ],
)
async def test_publishes_persistent_payment_event(routing_key: str, status: str) -> None:
    exchange = AsyncMock()

    await publish_persistent_event(
        exchange,
        routing_key,
        {"order_id": "order-1", "status": status},
    )

    exchange.publish.assert_awaited_once()
    message = exchange.publish.await_args.args[0]
    assert message.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
    assert exchange.publish.await_args.kwargs["routing_key"] == routing_key


async def create_test_database() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_payment_and_event_commit_once_for_duplicate_order_delivery() -> None:
    engine, sessions = await create_test_database()
    redis = AsyncMock()
    redis.set.return_value = True
    try:
        async with sessions() as db:
            assert await charge_order_payment(
                {"order_id": "order-unique", "request_id": "payment-event-request"},
                db,
                redis,
                Settings(database_url="sqlite+aiosqlite:///:memory:"),
            ) == "completed"
        async with sessions() as db:
            assert await charge_order_payment(
                {"order_id": "order-unique"},
                db,
                redis,
                Settings(database_url="sqlite+aiosqlite:///:memory:"),
            ) == "duplicate"
            payment_count = await db.scalar(select(func.count()).select_from(Payment))
            outbox_count = await db.scalar(select(func.count()).select_from(OutboxEvent))
            event = await db.scalar(select(OutboxEvent))
        assert payment_count == 1
        assert outbox_count == 1
        assert event is not None
        assert json.loads(event.payload)["request_id"] == "payment-event-request"
        redis.set.assert_has_awaits(
            [
                call("payment:order-unique", "processing", nx=True, ex=3600),
                call("payment:order-unique", "completed", ex=3600),
            ]
        )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_payment_processing_failure_releases_redis_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, sessions = await create_test_database()
    redis = AsyncMock()
    redis.set.return_value = True
    monkeypatch.setattr(
        "app.main.asyncio.sleep",
        AsyncMock(side_effect=RuntimeError("charge failed")),
    )
    try:
        async with sessions() as db:
            with pytest.raises(RuntimeError, match="charge failed"):
                await charge_order_payment(
                    {"order_id": "order-retry"},
                    db,
                    redis,
                    Settings(database_url="sqlite+aiosqlite:///:memory:"),
                )
        redis.delete.assert_awaited_once_with("payment:order-retry")
        async with sessions() as db:
            payment_count = await db.scalar(select(func.count()).select_from(Payment))
            outbox_count = await db.scalar(select(func.count()).select_from(OutboxEvent))
        assert payment_count == 0
        assert outbox_count == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_outbox_retries_unconfirmed_payment_event() -> None:
    engine, sessions = await create_test_database()
    try:
        async with sessions() as db:
            db.add(
                OutboxEvent(
                    event_id="payment-event-1",
                    routing_key=PAYMENT_COMPLETED_ROUTING_KEY,
                    payload=json.dumps({"order_id": "order-1", "status": "completed"}),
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
            event = await db.get(OutboxEvent, "payment-event-1")
            assert event is not None and event.attempts == 1 and event.sent_at is None

        await publish_pending_outbox(sessions, exchange)
        async with sessions() as db:
            event = await db.get(OutboxEvent, "payment-event-1")
            assert event is not None and event.sent_at is not None
        assert exchange.publish.await_count == 2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_poison_order_event_is_dead_lettered_after_retry_limit() -> None:
    message = AsyncMock()
    message.body = b"invalid"
    message.routing_key = "order.created"
    handler = AsyncMock(side_effect=ValueError("bad event"))
    dead_letter_exchange = AsyncMock()

    await process_delivery_with_retries(
        message,
        handler,
        dead_letter_exchange,
        "dead-letter.order-events",
        max_attempts=3,
        retry_delay_seconds=0,
    )

    assert handler.await_count == 3
    dead_letter_exchange.publish.assert_awaited_once()
    message.ack.assert_awaited_once()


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
