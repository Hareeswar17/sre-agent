"""Order creation and retrieval service."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import aio_pika
import httpx
import structlog
from aio_pika.exceptions import AMQPError
from alembic.config import Config
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, or_, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from starlette.middleware.base import RequestResponseEndpoint

from alembic import command

EVENT_EXCHANGE = "shop.events"
ORDER_CREATED_ROUTING_KEY = "order.created"
PAYMENT_COMPLETED_ROUTING_KEY = "payment.completed"
PAYMENT_FAILED_ROUTING_KEY = "payment.failed"
ORDER_EVENTS_QUEUE = "payment.order-events"
PAYMENT_EVENTS_QUEUE = "order.payment-events"
ORDER_EVENTS_DEAD_LETTER_QUEUE = "payment.order-events.dlq"
PAYMENT_EVENTS_DEAD_LETTER_QUEUE = "order.payment-events.dlq"
INVENTORY_RELEASE_ROUTING_KEY = "inventory.release"
INVENTORY_RELEASE_DELAY_SECONDS = 30


def add_service_context(
    _logger: Any,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    event_dict.setdefault("service", "orders")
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


def route_template(request: Request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", "unmatched")


class Settings(BaseSettings):
    """Orders configuration."""

    database_url: str = "sqlite+aiosqlite:///./orders.db"
    rabbitmq_url: str = "amqp://guest:guest@rabbitmq:5672/"
    inventory_url: str = "http://inventory:8000"
    model_config = SettingsConfigDict(env_prefix="", case_sensitive=False, extra="ignore")


class Base(DeclarativeBase):
    """SQLAlchemy declarative base."""


class Order(Base):
    """Persisted order."""

    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    items: Mapped[list[OrderItem]] = relationship(
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class OrderItem(Base):
    """Item belonging to an order."""

    __tablename__ = "order_items"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"))
    sku: Mapped[str] = mapped_column(String(128))
    quantity: Mapped[int] = mapped_column(Integer)


class OutboxEvent(Base):
    """Event awaiting confirmed publication."""

    __tablename__ = "outbox_events"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    routing_key: Mapped[str] = mapped_column(String(128))
    payload: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deferred_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class ProcessedEvent(Base):
    """Payment event already applied to an order."""

    __tablename__ = "processed_events"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ItemInput(BaseModel):
    sku: str = Field(min_length=1, max_length=128)
    quantity: int = Field(gt=0)


class OrderInput(BaseModel):
    items: list[ItemInput] = Field(min_length=1)


class OrderOutput(BaseModel):
    id: UUID
    status: str
    created_at: datetime
    items: list[ItemInput]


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
            logger.warning(
                "payment_event.processing_failed",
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
                await message.nack(requeue=True)
                logger.exception("payment_event.dead_letter_publish_failed")
                return
            await message.ack()
            return
        else:
            await message.ack()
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
    inventory_client: httpx.AsyncClient | None = None,
    inventory_url: str | None = None,
) -> None:
    """Deliver due events through RabbitMQ or the inventory compensation endpoint."""
    async with sessions() as db:
        now = datetime.now(UTC)
        pending = await db.scalars(
            select(OutboxEvent)
            .where(
                OutboxEvent.sent_at.is_(None),
                or_(
                    OutboxEvent.deferred_until.is_(None),
                    OutboxEvent.deferred_until <= now,
                ),
            )
            .order_by(OutboxEvent.created_at)
            .limit(100)
        )
        for event in pending:
            try:
                payload = json.loads(event.payload)
                if event.routing_key == INVENTORY_RELEASE_ROUTING_KEY:
                    if inventory_client is None or inventory_url is None:
                        raise RuntimeError(
                            "inventory client and URL are required for release events"
                        )
                    response = await inventory_client.post(
                        f"{inventory_url.rstrip('/')}/release",
                        json=payload,
                        headers={"X-Request-ID": str(payload.get("request_id", "system"))},
                    )
                    response.raise_for_status()
                else:
                    await publish_persistent_event(exchange, event.routing_key, payload)
            except Exception as exc:  # noqa: BLE001
                event.attempts += 1
                event.deferred_until = now + timedelta(seconds=min(2**event.attempts, 60))
                await db.commit()
                logger.error(
                    "order_outbox.publish_failed",
                    event_id=event.event_id,
                    attempts=event.attempts,
                    error=str(exc),
                )
                continue
            event.deferred_until = None
            event.sent_at = datetime.now(UTC)
        await db.commit()


async def expedite_release_outbox(db: AsyncSession, event_id: str) -> None:
    """Make a previously persisted compensation event eligible immediately."""
    try:
        await db.execute(
            update(OutboxEvent)
            .where(OutboxEvent.event_id == event_id, OutboxEvent.sent_at.is_(None))
            .values(deferred_until=datetime.now(UTC))
        )
        await db.commit()
    except SQLAlchemyError as exc:
        await db.rollback()
        logger.error(
            "order.compensation_expedite_failed",
            event_id=event_id,
            error=str(exc),
        )


async def apply_payment_event(
    body: bytes,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    """Bind the event request ID while applying a payment event."""
    event = json.loads(body)
    request_id = str(event.get("request_id") or "system")
    structlog.contextvars.bind_contextvars(request_id=request_id)
    try:
        await _apply_payment_event(event, sessions)
    finally:
        structlog.contextvars.clear_contextvars()


async def _apply_payment_event(
    event: dict[str, Any],
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    """Apply a payment event once and enqueue any inventory compensation."""
    event_id = str(event["event_id"])
    order_id = str(event["order_id"])
    status = "paid" if event["status"] == "completed" else "payment_failed"
    async with sessions() as db:
        if await db.get(ProcessedEvent, event_id) is not None:
            return
        order = await db.get(Order, order_id)
        if order is None:
            raise ValueError(f"order {order_id} does not exist")
        now = datetime.now(UTC)
        db.add(ProcessedEvent(event_id=event_id, processed_at=now))
        order.status = status
        if status == "payment_failed":
            db.add(
                OutboxEvent(
                    event_id=str(uuid4()),
                    routing_key=INVENTORY_RELEASE_ROUTING_KEY,
                    payload=json.dumps(
                        {
                            "order_id": order_id,
                            "items": [
                                {"sku": item.sku, "quantity": item.quantity} for item in order.items
                            ],
                            "request_id": str(event.get("request_id") or "system"),
                        }
                    ),
                    created_at=now,
                    deferred_until=None,
                    sent_at=None,
                    attempts=0,
                )
            )
        await db.commit()
        logger.info(
            "order.payment_event_applied",
            event_id=event_id,
            order_id=order_id,
            status=status,
        )


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the orders application."""
    config = settings or Settings()
    engine = create_async_engine(config.database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    inventory_client = httpx.AsyncClient(timeout=2.0)
    event_task: asyncio.Task[None] | None = None
    outbox_task: asyncio.Task[None] | None = None

    def upgrade_migrations(connection: Connection, alembic_config: Config) -> None:
        alembic_config.attributes["connection"] = connection
        command.upgrade(alembic_config, "head")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        alembic_config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        async with engine.begin() as connection:
            await connection.run_sync(upgrade_migrations, alembic_config)

        async def consume_payment_events() -> None:
            connection = await aio_pika.connect_robust(config.rabbitmq_url)
            async with connection:
                channel = await connection.channel(publisher_confirms=True)
                exchange, _, queue, _, _ = await declare_event_topology(channel)
                async with queue.iterator() as messages:
                    async for message in messages:
                        await process_delivery_with_retries(
                            message,
                            process_payment_event,
                            exchange,
                            "dead-letter.payment-events",
                        )

        async def process_payment_event(body: bytes) -> None:
            await apply_payment_event(body, sessions)

        async def publish_outbox_until_disconnected() -> None:
            connection = await aio_pika.connect_robust(config.rabbitmq_url)
            async with connection:
                channel = await connection.channel(publisher_confirms=True)
                exchange = (await declare_event_topology(channel))[0]
                while True:
                    await publish_pending_outbox(
                        sessions,
                        exchange,
                        inventory_client,
                        config.inventory_url,
                    )
                    await asyncio.sleep(1.0)

        nonlocal event_task, outbox_task
        if not config.database_url.startswith("sqlite"):
            event_task = asyncio.create_task(run_consumer_with_backoff(consume_payment_events))
        outbox_task = asyncio.create_task(
            run_consumer_with_backoff(publish_outbox_until_disconnected)
        )
        yield
        tasks = [task for task in (event_task, outbox_task) if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await inventory_client.aclose()
        await engine.dispose()

    app = FastAPI(title="SRE-Agent Orders", lifespan=lifespan)

    async def session() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    @app.middleware("http")
    async def observe_request(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        request_id = request.headers.get("X-Request-ID") or str(uuid4())
        request.state.request_id = request_id
        structlog.contextvars.bind_contextvars(request_id=request_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
            route = route_template(request)
            response.headers["X-Request-ID"] = request_id
            REQUESTS.labels(request.method, route, str(response.status_code)).inc()
            LATENCY.labels(request.method, route).observe(time.perf_counter() - start)
            logger.info(
                "request.completed",
                request_id=request_id,
                route=route,
                status=response.status_code,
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

    @app.get("/readyz")
    async def readyz(db: AsyncSession = Depends(session)) -> dict[str, str]:  # noqa: B008
        try:
            await db.execute(select(1))
        except SQLAlchemyError as exc:
            logger.error("orders.postgres_not_ready", error=str(exc))
            raise HTTPException(status_code=503, detail="database unavailable") from exc
        try:
            broker_connection = await aio_pika.connect(config.rabbitmq_url, timeout=1.0)
            await broker_connection.close()
        except (TimeoutError, AMQPError, OSError) as exc:
            logger.error("orders.rabbitmq_not_ready", error=str(exc))
            raise HTTPException(status_code=503, detail="message broker unavailable") from exc
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/orders", response_model=OrderOutput, status_code=201)
    async def create_order(
        payload: OrderInput,
        request: Request,
        db: AsyncSession = Depends(session),  # noqa: B008
    ) -> Order:
        now = datetime.now(UTC)
        order_id = str(uuid4())
        request_id = request.state.request_id
        order = Order(id=order_id, status="pending", created_at=now)
        order.items = [OrderItem(sku=item.sku, quantity=item.quantity) for item in payload.items]
        items = [item.model_dump() for item in payload.items]
        compensation_id = str(uuid4())
        db.add(
            OutboxEvent(
                event_id=compensation_id,
                routing_key=INVENTORY_RELEASE_ROUTING_KEY,
                payload=json.dumps(
                    {"order_id": order_id, "items": items, "request_id": request_id}
                ),
                created_at=now,
                deferred_until=now + timedelta(seconds=INVENTORY_RELEASE_DELAY_SECONDS),
                sent_at=None,
                attempts=0,
            )
        )
        await db.commit()
        try:
            reservation = await inventory_client.post(
                f"{config.inventory_url.rstrip('/')}/reserve",
                json={
                    "order_id": order_id,
                    "items": items,
                },
                headers={"X-Request-ID": request_id},
            )
        except httpx.RequestError as exc:
            await expedite_release_outbox(db, compensation_id)
            raise HTTPException(status_code=503, detail="inventory service unavailable") from exc
        if reservation.status_code == 409:
            await expedite_release_outbox(db, compensation_id)
            raise HTTPException(status_code=409, detail="insufficient inventory")
        if not reservation.is_success:
            await expedite_release_outbox(db, compensation_id)
            raise HTTPException(status_code=503, detail="inventory service unavailable")
        event_id = str(uuid4())
        message: dict[str, object] = {
            "event_id": event_id,
            "order_id": order_id,
            "items": items,
            "created_at": now.isoformat(),
            "request_id": request_id,
        }
        db.add(order)
        db.add(
            OutboxEvent(
                event_id=event_id,
                routing_key=ORDER_CREATED_ROUTING_KEY,
                payload=json.dumps(message),
                created_at=now,
                sent_at=None,
                attempts=0,
            )
        )
        try:
            await db.execute(
                update(OutboxEvent)
                .where(OutboxEvent.event_id == compensation_id)
                .values(sent_at=datetime.now(UTC))
            )
            await db.commit()
        except SQLAlchemyError as exc:
            await db.rollback()
            logger.error(
                "order.save_failed",
                order_id=order_id,
                compensation_event_id=compensation_id,
                error=str(exc),
            )
            raise HTTPException(status_code=503, detail="order could not be saved") from exc
        await db.refresh(order)
        return order

    @app.get("/orders/{order_id}", response_model=OrderOutput)
    async def get_order(order_id: UUID, db: AsyncSession = Depends(session)) -> Order:  # noqa: B008
        order = await db.get(Order, str(order_id))
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        return order

    return app


app = create_app()
