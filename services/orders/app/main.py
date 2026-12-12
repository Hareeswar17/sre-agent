"""Order creation and retrieval service."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import aio_pika
import httpx
import structlog
from aio_pika.exceptions import AMQPError
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import DateTime, ForeignKey, String, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

logger = structlog.get_logger(__name__)
REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "HTTP request latency", ["method", "path"])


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
    items: Mapped[list[OrderItem]] = relationship(cascade="all, delete-orphan")


class OrderItem(Base):
    """Item belonging to an order."""

    __tablename__ = "order_items"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"))
    sku: Mapped[str] = mapped_column(String(128))
    quantity: Mapped[int]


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


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the orders application."""
    config = settings or Settings()
    engine = create_async_engine(config.database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    inventory_client = httpx.AsyncClient(timeout=2.0)
    event_task: asyncio.Task[None] | None = None

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

        async def consume_payment_events() -> None:
            try:
                connection = await aio_pika.connect_robust(config.rabbitmq_url)
                async with connection:
                    channel = await connection.channel()
                    queue = await channel.declare_queue("order.payment-events", durable=True)
                    await queue.bind(channel.default_exchange, routing_key="payment.completed")
                    await queue.bind(channel.default_exchange, routing_key="payment.failed")
                    async with queue.iterator() as messages:
                        async for message in messages:
                            async with message.process():
                                event = json.loads(message.body)
                                order_id = str(event["order_id"])
                                status = "paid" if event["status"] == "completed" else "payment_failed"
                                async with sessions() as db:
                                    order = await db.get(Order, order_id)
                                    if order is not None:
                                        order.status = status
                                        await db.commit()
                                if status == "payment_failed":
                                    async with sessions() as db:
                                        order = await db.get(Order, order_id)
                                        if order is not None:
                                            await db.refresh(order, ["items"])
                                            await inventory_client.post(
                                                f"{config.inventory_url.rstrip('/')}/release",
                                                json={
                                                    "order_id": order_id,
                                                    "items": [
                                                        {"sku": item.sku, "quantity": item.quantity}
                                                        for item in order.items
                                                    ],
                                                },
                                            )
            except asyncio.CancelledError:
                return

        nonlocal event_task
        if not config.database_url.startswith("sqlite"):
            event_task = asyncio.create_task(consume_payment_events())
        yield
        if event_task is not None:
            event_task.cancel()
            await asyncio.gather(event_task, return_exceptions=True)
        await inventory_client.aclose()
        await engine.dispose()

    app = FastAPI(title="SRE-Agent Orders", lifespan=lifespan)

    async def session() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    @app.middleware("http")
    async def observe_request(request: Request, call_next: object) -> object:
        request_id = request.headers.get("X-Request-ID") or str(uuid4())
        start = time.perf_counter()
        response = await call_next(request)  # type: ignore[operator]
        response.headers["X-Request-ID"] = request_id
        REQUESTS.labels(request.method, request.url.path, str(response.status_code)).inc()
        LATENCY.labels(request.method, request.url.path).observe(time.perf_counter() - start)
        logger.info(
            "request.completed",
            request_id=request_id,
            path=request.url.path,
            status=response.status_code,
        )
        return response

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(db: AsyncSession = Depends(session)) -> dict[str, str]:  # noqa: B008
        await db.execute(select(1))
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/orders", response_model=OrderOutput, status_code=201)
    async def create_order(payload: OrderInput, db: AsyncSession = Depends(session)) -> Order:  # noqa: B008
        now = datetime.now(UTC)
        order = Order(id=str(uuid4()), status="pending", created_at=now)
        order.items = [OrderItem(sku=item.sku, quantity=item.quantity) for item in payload.items]
        try:
            reservation = await inventory_client.post(
                f"{config.inventory_url.rstrip('/')}/reserve",
                json={
                    "order_id": order.id,
                    "items": [item.model_dump() for item in payload.items],
                },
            )
        except httpx.RequestError as exc:
            raise HTTPException(status_code=503, detail="inventory service unavailable") from exc
        if reservation.status_code == 409:
            raise HTTPException(status_code=409, detail="insufficient inventory")
        if reservation.status_code >= 500:
            raise HTTPException(status_code=503, detail="inventory service unavailable")
        db.add(order)
        await db.commit()
        await db.refresh(order)
        message = {
            "event_id": str(uuid4()),
            "order_id": order.id,
            "items": [item.model_dump() for item in payload.items],
            "created_at": now.isoformat(),
        }
        try:
            connection = await aio_pika.connect_robust(config.rabbitmq_url)
            async with connection:
                channel = await connection.channel()
                await channel.default_exchange.publish(
                    aio_pika.Message(json.dumps(message).encode()),
                    routing_key="order.created",
                )
        except AMQPError as exc:
            logger.error("order.publish_failed", order_id=order.id, error=str(exc))
            raise HTTPException(status_code=503, detail="event broker unavailable") from exc
        return order

    @app.get("/orders/{order_id}", response_model=OrderOutput)
    async def get_order(order_id: UUID, db: AsyncSession = Depends(session)) -> Order:  # noqa: B008
        order = await db.get(Order, str(order_id))
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        return order

    return app


app = create_app()
