"""Simulated payment service."""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import aio_pika
import structlog
from fastapi import Depends, FastAPI, Request
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import DateTime, String, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

logger = structlog.get_logger(__name__)
REQUESTS = Counter("payments_http_requests_total", "Payments HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("payments_http_request_duration_seconds", "Payments HTTP latency", ["method", "path"])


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


class PaymentOutput(BaseModel):
    id: str
    order_id: str
    status: str
    created_at: datetime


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

    async def session() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    async def publish(routing_key: str, message: dict[str, object]) -> None:
        connection = await aio_pika.connect_robust(config.rabbitmq_url)
        async with connection:
            channel = await connection.channel()
            await channel.default_exchange.publish(
                aio_pika.Message(json.dumps(message).encode()),
                routing_key=routing_key,
            )

    async def charge(payload: dict[str, object], db: AsyncSession) -> str:
        order_id = str(payload["order_id"])
        existing = await db.execute(select(Payment).where(Payment.order_id == order_id))
        if existing.scalar_one_or_none() is not None:
            return "duplicate"

        try:
            claimed = await redis.set(f"payment:{order_id}", "processing", nx=True, ex=3600)
        except RedisError:
            claimed = True
        if not claimed:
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
        db.add(payment)
        await db.commit()
        await db.refresh(payment)
        try:
            await redis.set(f"payment:{order_id}", status, ex=3600)
        except RedisError as exc:
            logger.warning("payment.redis_update_failed", order_id=order_id, error=str(exc))

        event: dict[str, object] = {
            "event_id": str(uuid4()),
            "order_id": order_id,
            "payment_id": payment.id,
            "status": status,
        }
        await publish(f"payment.{status}", event)
        logger.info("payment.processed", order_id=order_id, status=status)
        return status

    async def consume_orders() -> None:
        try:
            connection = await aio_pika.connect_robust(config.rabbitmq_url)
            async with connection:
                channel = await connection.channel()
                await channel.set_qos(prefetch_count=10)
                queue = await channel.declare_queue("order.created", durable=True)
                await queue.bind(channel.default_exchange, routing_key="order.created")
                async with queue.iterator() as messages:
                    async for message in messages:
                        async with message.process():
                            payload = json.loads(message.body)
                            async with sessions() as db:
                                await charge(payload, db)
        except asyncio.CancelledError:
            return

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        nonlocal consumer_task
        if not config.database_url.startswith("sqlite"):
            consumer_task = asyncio.create_task(consume_orders())
        yield
        if consumer_task is not None:
            consumer_task.cancel()
            await asyncio.gather(consumer_task, return_exceptions=True)
        await redis.aclose()
        await engine.dispose()

    app = FastAPI(title="SRE-Agent Payments", lifespan=lifespan)

    @app.middleware("http")
    async def observe_request(request: Request, call_next: object) -> object:
        from uuid import uuid4

        request_id = request.headers.get("X-Request-ID") or str(uuid4())
        start = time.perf_counter()
        response = await call_next(request)  # type: ignore[operator]
        response.headers["X-Request-ID"] = request_id
        REQUESTS.labels(request.method, request.url.path, str(response.status_code)).inc()
        LATENCY.labels(request.method, request.url.path).observe(time.perf_counter() - start)
        logger.info("request.completed", request_id=request_id, path=request.url.path, status=response.status_code)
        return response

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", response_model=dict[str, str])
    async def readyz(db: AsyncSession = Depends(session)) -> dict[str, str]:  # noqa: B008
        await db.execute(select(1))
        try:
            await redis.ping()
        except RedisError as exc:
            logger.warning("payment.redis_ready_check_failed", error=str(exc))
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/payments/{order_id}", response_model=PaymentOutput)
    async def get_payment(order_id: str, db: AsyncSession = Depends(session)) -> Payment:  # noqa: B008
        from fastapi import HTTPException

        payment = await db.scalar(select(Payment).where(Payment.order_id == order_id))
        if payment is None:
            raise HTTPException(status_code=404, detail="payment not found")
        return payment

    return app


app = create_app()
