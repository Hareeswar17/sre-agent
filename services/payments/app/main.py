"""Simulated payment service."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import aio_pika
import structlog
from aio_pika.exceptions import AMQPError
from alembic.config import Config
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import DateTime, Integer, String, Text, select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from alembic import command

EVENT_EXCHANGE = "shop.events"
ORDER_CREATED_ROUTING_KEY = "order.created"
PAYMENT_COMPLETED_ROUTING_KEY = "payment.completed"
PAYMENT_FAILED_ROUTING_KEY = "payment.failed"
ORDER_EVENTS_QUEUE = "payment.order-events"
PAYMENT_EVENTS_QUEUE = "order.payment-events"
ORDER_EVENTS_DEAD_LETTER_QUEUE = "payment.order-events.dlq"
PAYMENT_EVENTS_DEAD_LETTER_QUEUE = "order.payment-events.dlq"


def add_service_context(
    _logger: Any,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    event_dict.setdefault("service", "payments")
    event_dict.setdefault("request_id", "system")
    return event_dict


structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.format_exc_info,
        add_service_context,
        structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
    logger_factory=structlog.PrintLoggerFactory(),
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger(__name__)
REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram("http_request_duration_seconds", "HTTP request latency", ["method", "route"])
PAYMENTS_PROCESSED = Counter(
    "payments_processed_total",
    "Payment consumer outcomes by bounded status.",
    ["status"],
)
PAYMENT_EVENT_FAILURES = Counter(
    "payment_event_failures_total",
    "Payment event processing and dead-letter failures.",
    ["stage"],
)


def route_template(request: Request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", "unmatched")


class Settings(BaseSettings):
    """Payments configuration."""

    database_url: str = "sqlite+aiosqlite:///./payments.db"
    rabbitmq_url: str = "amqp://guest:guest@rabbitmq:5672/"
    redis_url: str = "redis://redis:6379/0"
    payment_latency_ms: int = 0
    payment_failure_rate: float = 0.0
    model_config = SettingsConfigDict(env_prefix="", case_sensitive=False, extra="ignore")


class Base(DeclarativeBase):
    """SQLAlchemy declarative base."""


class Payment(Base):
    """Persisted payment record."""

    __tablename__ = "payments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OutboxEvent(Base):
    """Event awaiting confirmed publication."""

    __tablename__ = "outbox_events"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    routing_key: Mapped[str] = mapped_column(String(128))
    payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class PaymentOutput(BaseModel):
    id: str
    order_id: str
    status: str
    created_at: datetime


async def declare_event_topology(
    channel: aio_pika.abc.AbstractChannel,
) -> tuple[
    aio_pika.abc.AbstractExchange,
    aio_pika.abc.AbstractQueue,
    aio_pika.abc.AbstractQueue,
    aio_pika.abc.AbstractQueue,
    aio_pika.abc.AbstractQueue,
]:
    """Declare the shared exchange, durable queues, and event bindings."""
    exchange = await channel.declare_exchange(
        EVENT_EXCHANGE,
        aio_pika.ExchangeType.TOPIC,
        durable=True,
    )
    order_events = await channel.declare_queue(ORDER_EVENTS_QUEUE, durable=True)
    await order_events.bind(exchange, routing_key=ORDER_CREATED_ROUTING_KEY)
    payment_events = await channel.declare_queue(PAYMENT_EVENTS_QUEUE, durable=True)
    await payment_events.bind(exchange, routing_key=PAYMENT_COMPLETED_ROUTING_KEY)
    await payment_events.bind(exchange, routing_key=PAYMENT_FAILED_ROUTING_KEY)
    order_events_dlq = await channel.declare_queue(ORDER_EVENTS_DEAD_LETTER_QUEUE, durable=True)
    await order_events_dlq.bind(exchange, routing_key="dead-letter.order-events")
    payment_events_dlq = await channel.declare_queue(PAYMENT_EVENTS_DEAD_LETTER_QUEUE, durable=True)
    await payment_events_dlq.bind(exchange, routing_key="dead-letter.payment-events")
    return exchange, order_events, payment_events, order_events_dlq, payment_events_dlq


async def publish_persistent_event(
    exchange: aio_pika.abc.AbstractExchange,
    routing_key: str,
    payload: dict[str, object],
) -> None:
    """Publish a persistent event and await broker confirmation."""
    message = aio_pika.Message(
        json.dumps(payload).encode(),
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
    )
    await exchange.publish(message, routing_key=routing_key)


async def process_delivery_with_retries(
    message: aio_pika.abc.AbstractIncomingMessage,
    handler: Callable[[bytes], Awaitable[None]],
    dead_letter_exchange: aio_pika.abc.AbstractExchange,
    dead_letter_routing_key: str,
    max_attempts: int = 3,
    retry_delay_seconds: float = 0.1,
) -> None:
    """Retry a delivery, then dead-letter it or requeue if dead-lettering fails."""
    for attempt in range(1, max_attempts + 1):
        try:
            await handler(message.body)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            PAYMENT_EVENT_FAILURES.labels("processing").inc()
            logger.warning(
                "order_event.processing_failed",
                attempt=attempt,
                max_attempts=max_attempts,
                error=str(exc),
            )
            if attempt < max_attempts:
                await asyncio.sleep(retry_delay_seconds)
                continue
            dead_letter = aio_pika.Message(
                message.body,
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                headers={"x-original-routing-key": message.routing_key},
            )
            try:
                await dead_letter_exchange.publish(
                    dead_letter,
                    routing_key=dead_letter_routing_key,
                )
            except Exception:
                PAYMENT_EVENT_FAILURES.labels("dead_letter").inc()
                await message.nack(requeue=True)
                logger.exception("order_event.dead_letter_publish_failed")
                return
            try:
                await message.ack()
            except Exception:
                PAYMENT_EVENT_FAILURES.labels("processing").inc()
                raise
            return
        else:
            try:
                await message.ack()
            except Exception:
                PAYMENT_EVENT_FAILURES.labels("processing").inc()
                raise
            return


async def run_consumer_with_backoff(
    consume: Callable[[], Awaitable[None]],
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Restart a consumer operation with capped exponential backoff."""
    delay = 1.0
    while True:
        try:
            await consume()
            delay = 1.0
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error("payment_consumer.connection_failed", error=str(exc), retry_in=delay)
        await sleep(delay)
        delay = min(delay * 2, 30.0)


async def publish_pending_outbox(
    sessions: async_sessionmaker[AsyncSession],
    exchange: aio_pika.abc.AbstractExchange,
) -> None:
    """Publish pending outbox rows and mark only confirmed deliveries as sent."""
    async with sessions() as db:
        pending = await db.scalars(
            select(OutboxEvent)
            .where(OutboxEvent.sent_at.is_(None))
            .order_by(OutboxEvent.created_at)
            .limit(100)
        )
        for event in pending:
            try:
                payload = json.loads(event.payload)
            except json.JSONDecodeError as exc:
                event.attempts += 1
                await db.commit()
                logger.error(
                    "payment_outbox.invalid_payload",
                    event_id=event.event_id,
                    attempts=event.attempts,
                    error=str(exc),
                )
                continue
            try:
                await publish_persistent_event(
                    exchange,
                    event.routing_key,
                    payload,
                )
            except Exception as exc:  # noqa: BLE001
                event.attempts += 1
                await db.commit()
                logger.error(
                    "payment_outbox.publish_failed",
                    event_id=event.event_id,
                    attempts=event.attempts,
                    error=str(exc),
                )
                return
            event.sent_at = datetime.now(UTC)
        await db.commit()


async def process_payment_message(
    body: bytes,
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    config: Settings,
) -> str:
    """Process one broker delivery and record its durable business outcome."""
    payload = json.loads(body)
    async with sessions() as db:
        status = await charge_order_payment(payload, db, redis, config)
    PAYMENTS_PROCESSED.labels(status).inc()
    return status


async def charge_order_payment(
    payload: dict[str, object],
    db: AsyncSession,
    redis: Redis,
    config: Settings,
) -> str:
    """Bind the event request ID while processing a payment."""
    request_id = str(payload.get("request_id") or "system")
    structlog.contextvars.bind_contextvars(request_id=request_id)
    try:
        return await _charge_order_payment(payload, db, redis, config)
    finally:
        structlog.contextvars.clear_contextvars()


async def _charge_order_payment(
    payload: dict[str, object],
    db: AsyncSession,
    redis: Redis,
    config: Settings,
) -> str:
    """Save a payment and its outgoing event atomically with order idempotency."""
    order_id = str(payload["order_id"])
    existing = await db.execute(select(Payment).where(Payment.order_id == order_id))
    if existing.scalar_one_or_none() is not None:
        return "duplicate"

    await asyncio.sleep(config.payment_latency_ms / 1000)
    failed = random.random() < max(0.0, min(1.0, config.payment_failure_rate))
    status = "failed" if failed else "completed"
    payment = Payment(
        id=str(uuid4()),
        order_id=order_id,
        status=status,
        created_at=datetime.now(UTC),
    )
    event: dict[str, object] = {
        "event_id": str(uuid4()),
        "order_id": order_id,
        "payment_id": payment.id,
        "status": status,
        "request_id": str(payload.get("request_id", "system")),
    }
    db.add(payment)
    db.add(
        OutboxEvent(
            event_id=str(event["event_id"]),
            routing_key=f"payment.{status}",
            payload=json.dumps(event),
            created_at=payment.created_at,
            sent_at=None,
            attempts=0,
        )
    )
    try:
        await db.commit()
        await db.refresh(payment)
    except IntegrityError:
        await db.rollback()
        return "duplicate"
    except Exception:
        await db.rollback()
        raise

    try:
        await redis.set(f"payment:{order_id}", status, ex=3600)
    except RedisError as exc:
        logger.warning("payment.redis_update_failed", order_id=order_id, error=str(exc))

    logger.info("payment.processed", order_id=order_id, status=status)
    return status


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the payments application."""
    config = settings or Settings()
    engine = create_async_engine(config.database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(
        config.redis_url,
        socket_connect_timeout=0.1,
        socket_timeout=0.1,
    )
    consumer_task: asyncio.Task[None] | None = None
    outbox_task: asyncio.Task[None] | None = None

    def upgrade_migrations(connection: Connection, alembic_config: Config) -> None:
        alembic_config.attributes["connection"] = connection
        command.upgrade(alembic_config, "head")

    async def session() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    async def process_order_event(body: bytes) -> None:
        await process_payment_message(body, sessions, redis, config)

    async def consume_orders() -> None:
        connection = await aio_pika.connect_robust(config.rabbitmq_url)
        async with connection:
            channel = await connection.channel(publisher_confirms=True)
            await channel.set_qos(prefetch_count=10)
            exchange, queue, _, _, _ = await declare_event_topology(channel)
            async with queue.iterator() as messages:
                async for message in messages:
                    await process_delivery_with_retries(
                        message,
                        process_order_event,
                        exchange,
                        "dead-letter.order-events",
                    )

    async def publish_outbox_until_disconnected() -> None:
        connection = await aio_pika.connect_robust(config.rabbitmq_url)
        async with connection:
            channel = await connection.channel(publisher_confirms=True)
            exchange = (await declare_event_topology(channel))[0]
            while True:
                await publish_pending_outbox(sessions, exchange)
                await asyncio.sleep(1.0)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        alembic_config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        async with engine.begin() as connection:
            await connection.run_sync(upgrade_migrations, alembic_config)
        nonlocal consumer_task, outbox_task
        if not config.database_url.startswith("sqlite"):
            consumer_task = asyncio.create_task(run_consumer_with_backoff(consume_orders))
        outbox_task = asyncio.create_task(
            run_consumer_with_backoff(publish_outbox_until_disconnected)
        )
        yield
        tasks = [task for task in (consumer_task, outbox_task) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await redis.aclose()
        await engine.dispose()

    app = FastAPI(title="SRE-Agent Payments", lifespan=lifespan)

    @app.middleware("http")
    async def observe_request(request: Request, call_next: object) -> object:
        request_id = request.headers.get("X-Request-ID") or str(uuid4())
        request.state.request_id = request_id
        structlog.contextvars.bind_contextvars(request_id=request_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)  # type: ignore[operator]
            route = route_template(request)
            response.headers["X-Request-ID"] = request_id
            REQUESTS.labels(request.method, route, str(response.status_code)).inc()
            LATENCY.labels(request.method, route).observe(time.perf_counter() - start)
            logger.info(
                "request.completed", request_id=request_id, route=route, status=response.status_code
            )
            return response
        except Exception:
            route = route_template(request)
            REQUESTS.labels(request.method, route, "500").inc()
            LATENCY.labels(request.method, route).observe(time.perf_counter() - start)
            logger.exception(
                "request.failed",
                request_id=request_id,
                route=route,
                status=500,
            )
            raise
        finally:
            structlog.contextvars.clear_contextvars()

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", response_model=dict[str, str])
    async def readyz(db: AsyncSession = Depends(session)) -> dict[str, str]:  # noqa: B008
        try:
            await db.execute(select(1))
        except SQLAlchemyError as exc:
            logger.error("payments.postgres_not_ready", error=str(exc))
            raise HTTPException(status_code=503, detail="database unavailable") from exc
        try:
            await redis.ping()
        except RedisError as exc:
            logger.error("payments.redis_not_ready", error=str(exc))
            raise HTTPException(status_code=503, detail="redis unavailable") from exc
        try:
            broker_connection = await aio_pika.connect(config.rabbitmq_url, timeout=1.0)
            await broker_connection.close()
        except (TimeoutError, AMQPError, OSError) as exc:
            logger.error("payments.rabbitmq_not_ready", error=str(exc))
            raise HTTPException(status_code=503, detail="message broker unavailable") from exc
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/payments/{order_id}", response_model=PaymentOutput)
    async def get_payment(order_id: str, db: AsyncSession = Depends(session)) -> Payment:  # noqa: B008
        payment = await db.scalar(select(Payment).where(Payment.order_id == order_id))
        if payment is None:
            raise HTTPException(status_code=404, detail="payment not found")
        return payment

    return app


app = create_app()
