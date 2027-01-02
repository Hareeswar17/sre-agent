import asyncio
import json
from datetime import UTC, datetime, timedelta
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
    process_payment_message,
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
    assert request_log["level"] == "info"
    assert request_log["event"] == "request.completed"
    assert request_log["timestamp"]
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

    with TestClient(create_app(Settings(database_url="sqlite+aiosqlite:///:memory:"))) as client:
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


def counter_value(metric_name: str, **labels: str) -> float:
    """Read a named counter sample from the default Prometheus registry."""
    from prometheus_client import REGISTRY

    return sum(
        sample.value
        for family in REGISTRY.collect()
        for sample in family.samples
        if sample.name == metric_name and sample.labels == labels
    )


@pytest.mark.asyncio
async def test_payment_and_event_commit_once_for_duplicate_order_delivery(
    capsys: pytest.CaptureFixture[str],
) -> None:
    engine, sessions = await create_test_database()
    redis = AsyncMock()
    redis.set.return_value = True
    try:
        async with sessions() as db:
            assert (
                await charge_order_payment(
                    {"order_id": "order-unique", "request_id": "payment-event-request"},
                    db,
                    redis,
                    Settings(database_url="sqlite+aiosqlite:///:memory:"),
                )
                == "completed"
            )
        records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        payment_log = next(record for record in records if record["event"] == "payment.processed")
        assert payment_log["request_id"] == "payment-event-request"
        async with sessions() as db:
            assert (
                await charge_order_payment(
                    {"order_id": "order-unique"},
                    db,
                    redis,
                    Settings(database_url="sqlite+aiosqlite:///:memory:"),
                )
                == "duplicate"
            )
            payment_count = await db.scalar(select(func.count()).select_from(Payment))
            outbox_count = await db.scalar(select(func.count()).select_from(OutboxEvent))
            event = await db.scalar(select(OutboxEvent))
        assert payment_count == 1
        assert outbox_count == 1
        assert event is not None
        assert json.loads(event.payload)["request_id"] == "payment-event-request"
        redis.set.assert_awaited_once_with("payment:order-unique", "completed", ex=3600)
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("payment_failure_rate", "expected_status"),
    [(0.0, "completed"), (1.0, "failed")],
)
@pytest.mark.asyncio
async def test_payment_consumer_counts_completed_and_failed_outcomes(
    payment_failure_rate: float,
    expected_status: str,
) -> None:
    engine, sessions = await create_test_database()
    redis = AsyncMock()
    metric_before = counter_value("payments_processed_total", status=expected_status)
    config = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        payment_failure_rate=payment_failure_rate,
    )
    try:
        status = await process_payment_message(
            json.dumps({"order_id": f"metric-{expected_status}"}).encode(),
            sessions,
            redis,
            config,
        )
        assert status == expected_status
        assert (
            counter_value("payments_processed_total", status=expected_status) == metric_before + 1
        )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_payment_consumer_counts_duplicate_delivery() -> None:
    engine, sessions = await create_test_database()
    redis = AsyncMock()
    body = json.dumps({"order_id": "metric-duplicate"}).encode()
    completed_before = counter_value("payments_processed_total", status="completed")
    duplicate_before = counter_value("payments_processed_total", status="duplicate")
    config = Settings(database_url="sqlite+aiosqlite:///:memory:")
    try:
        assert await process_payment_message(body, sessions, redis, config) == "completed"
        assert await process_payment_message(body, sessions, redis, config) == "duplicate"
        assert counter_value("payments_processed_total", status="completed") == completed_before + 1
        assert counter_value("payments_processed_total", status="duplicate") == duplicate_before + 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_payment_consumer_counts_processing_and_dead_letter_failures() -> None:
    message = AsyncMock()
    message.body = b"invalid"
    message.routing_key = "order.created"
    handler = AsyncMock(side_effect=ValueError("bad event"))
    dead_letter_exchange = AsyncMock()
    dead_letter_exchange.publish.side_effect = RuntimeError("broker unavailable")
    processing_before = counter_value("payment_event_failures_total", stage="processing")
    dead_letter_before = counter_value("payment_event_failures_total", stage="dead_letter")

    await process_delivery_with_retries(
        message,
        handler,
        dead_letter_exchange,
        "dead-letter.order-events",
        max_attempts=2,
        retry_delay_seconds=0,
    )

    assert handler.await_count == 2
    message.nack.assert_awaited_once_with(requeue=True)
    assert (
        counter_value("payment_event_failures_total", stage="processing") == processing_before + 2
    )
    assert (
        counter_value("payment_event_failures_total", stage="dead_letter") == dead_letter_before + 1
    )


@pytest.mark.asyncio
async def test_redelivery_after_ack_failure_preserves_payment_idempotency() -> None:
    engine, sessions = await create_test_database()
    redis = AsyncMock()
    config = Settings(database_url="sqlite+aiosqlite:///:memory:")
    body = json.dumps({"order_id": "metric-ack-redelivery"}).encode()
    message = AsyncMock()
    message.body = body
    message.routing_key = "order.created"
    message.ack.side_effect = [RuntimeError("ack outcome unknown"), None]
    dead_letter_exchange = AsyncMock()
    completed_before = counter_value("payments_processed_total", status="completed")
    duplicate_before = counter_value("payments_processed_total", status="duplicate")

    async def process(delivery_body: bytes) -> None:
        await process_payment_message(delivery_body, sessions, redis, config)

    try:
        with pytest.raises(RuntimeError, match="ack outcome unknown"):
            await process_delivery_with_retries(
                message,
                process,
                dead_letter_exchange,
                "dead-letter.order-events",
                retry_delay_seconds=0,
            )

        await process_delivery_with_retries(
            message,
            process,
            dead_letter_exchange,
            "dead-letter.order-events",
            retry_delay_seconds=0,
        )
        async with sessions() as db:
            payment_count = await db.scalar(select(func.count()).select_from(Payment))
            outbox_count = await db.scalar(select(func.count()).select_from(OutboxEvent))

        assert payment_count == 1
        assert outbox_count == 1
        assert message.ack.await_count == 2
        assert counter_value("payments_processed_total", status="completed") == completed_before + 1
        assert counter_value("payments_processed_total", status="duplicate") == duplicate_before + 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_payment_consumer_counts_ack_failure() -> None:
    message = AsyncMock()
    handler = AsyncMock()
    message.ack.side_effect = RuntimeError("ack failed")
    dead_letter_exchange = AsyncMock()
    processing_before = counter_value("payment_event_failures_total", stage="processing")

    with pytest.raises(RuntimeError, match="ack failed"):
        await process_delivery_with_retries(
            message,
            handler,
            dead_letter_exchange,
            "dead-letter.order-events",
            retry_delay_seconds=0,
        )

    assert (
        counter_value("payment_event_failures_total", stage="processing") == processing_before + 1
    )


@pytest.mark.asyncio
async def test_payment_cancelled_before_commit_can_be_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, sessions = await create_test_database()
    redis = AsyncMock()
    redis.set.side_effect = [True, False]
    monkeypatch.setattr(
        "app.main.asyncio.sleep",
        AsyncMock(side_effect=[asyncio.CancelledError(), None]),
    )
    try:
        async with sessions() as db:
            with pytest.raises(asyncio.CancelledError):
                await charge_order_payment(
                    {"order_id": "order-retry"},
                    db,
                    redis,
                    Settings(database_url="sqlite+aiosqlite:///:memory:"),
                )
        async with sessions() as db:
            payment_count = await db.scalar(select(func.count()).select_from(Payment))
            outbox_count = await db.scalar(select(func.count()).select_from(OutboxEvent))
        assert payment_count == 0
        assert outbox_count == 0

        async with sessions() as db:
            result = await charge_order_payment(
                {"order_id": "order-retry"},
                db,
                redis,
                Settings(database_url="sqlite+aiosqlite:///:memory:"),
            )
            payment_count = await db.scalar(select(func.count()).select_from(Payment))
            outbox_count = await db.scalar(select(func.count()).select_from(OutboxEvent))
        assert result == "completed"
        assert payment_count == 1
        assert outbox_count == 1
        redis.set.assert_awaited_once_with("payment:order-retry", "completed", ex=3600)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_stale_processing_cache_does_not_drop_payment() -> None:
    engine, sessions = await create_test_database()
    redis = AsyncMock()
    redis.get.return_value = "processing"
    redis.set.return_value = False
    try:
        async with sessions() as db:
            result = await charge_order_payment(
                {"order_id": "stale-processing-order"},
                db,
                redis,
                Settings(database_url="sqlite+aiosqlite:///:memory:"),
            )
            payment_count = await db.scalar(select(func.count()).select_from(Payment))
            outbox_count = await db.scalar(select(func.count()).select_from(OutboxEvent))
        assert result == "completed"
        assert payment_count == 1
        assert outbox_count == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_duplicate_order_deliveries_create_one_payment_and_event(
    tmp_path: Path,
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'concurrent-payments.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = AsyncMock()
    redis.set.return_value = True
    settings = Settings(payment_latency_ms=1, payment_failure_rate=0)

    async def process_delivery() -> str:
        async with sessions() as db:
            return await charge_order_payment(
                {"order_id": "concurrent-order"},
                db,
                redis,
                settings,
            )

    try:
        results = await asyncio.gather(process_delivery(), process_delivery())
        assert sorted(results) == ["completed", "duplicate"]
        async with sessions() as db:
            payment_count = await db.scalar(select(func.count()).select_from(Payment))
            outbox_count = await db.scalar(select(func.count()).select_from(OutboxEvent))
        assert payment_count == 1
        assert outbox_count == 1
        redis.set.assert_awaited_once_with("payment:concurrent-order", "completed", ex=3600)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_payment_completes_when_redis_is_unavailable() -> None:
    engine, sessions = await create_test_database()
    redis = AsyncMock()
    redis.set.side_effect = RedisError("redis unavailable")
    try:
        async with sessions() as db:
            result = await charge_order_payment(
                {"order_id": "redis-unavailable-order"},
                db,
                redis,
                Settings(database_url="sqlite+aiosqlite:///:memory:"),
            )
            payment_count = await db.scalar(select(func.count()).select_from(Payment))
            outbox_count = await db.scalar(select(func.count()).select_from(OutboxEvent))
        assert result == "completed"
        assert payment_count == 1
        assert outbox_count == 1
        redis.set.assert_awaited_once_with(
            "payment:redis-unavailable-order",
            "completed",
            ex=3600,
        )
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
async def test_invalid_payment_outbox_payload_does_not_block_following_event() -> None:
    engine, sessions = await create_test_database()
    exchange = AsyncMock()
    now = datetime.now(UTC)
    try:
        async with sessions() as db:
            db.add(
                OutboxEvent(
                    event_id="invalid-payment-event",
                    routing_key=PAYMENT_COMPLETED_ROUTING_KEY,
                    payload="{invalid json",
                    created_at=now,
                    sent_at=None,
                    attempts=0,
                )
            )
            db.add(
                OutboxEvent(
                    event_id="valid-payment-event",
                    routing_key=PAYMENT_COMPLETED_ROUTING_KEY,
                    payload=json.dumps({"order_id": "valid-order", "status": "completed"}),
                    created_at=now + timedelta(seconds=1),
                    sent_at=None,
                    attempts=0,
                )
            )
            await db.commit()

        await publish_pending_outbox(sessions, exchange)

        async with sessions() as db:
            invalid_event = await db.get(OutboxEvent, "invalid-payment-event")
            valid_event = await db.get(OutboxEvent, "valid-payment-event")
        assert invalid_event is not None
        assert invalid_event.attempts == 1
        assert invalid_event.sent_at is None
        assert valid_event is not None and valid_event.sent_at is not None
        exchange.publish.assert_awaited_once()
        assert exchange.publish.await_args.kwargs["routing_key"] == PAYMENT_COMPLETED_ROUTING_KEY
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
            headers={"X-Request-ID": "payments-failure"},
        )
        metrics = client.get("/metrics").text

    assert response.status_code == 500
    assert 'method="GET",route="/test-unhandled",status="500"' in metrics
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    failure_log = next(record for record in records if record["event"] == "request.failed")
    assert failure_log["request_id"] == "payments-failure"
