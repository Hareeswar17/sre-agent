"""Inventory reservation service."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import structlog
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import String, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

logger = structlog.get_logger(__name__)
REQUESTS = Counter("inventory_http_requests_total", "Inventory HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("inventory_http_request_duration_seconds", "Inventory HTTP latency", ["method", "path"])


class Settings(BaseSettings):
    """Inventory configuration."""

    database_url: str = "sqlite+aiosqlite:///./inventory.db"
    redis_url: str = "redis://redis:6379/0"
    stock_cache_ttl_seconds: int = 30
    model_config = SettingsConfigDict(env_prefix="", case_sensitive=False, extra="ignore")


class Base(DeclarativeBase):
    """SQLAlchemy declarative base."""


class Stock(Base):
    """Stock source of truth."""

    __tablename__ = "stock"
    sku: Mapped[str] = mapped_column(String(128), primary_key=True)
    quantity: Mapped[int]


class StockInput(BaseModel):
    quantity: int = Field(ge=0)


class StockOutput(BaseModel):
    sku: str
    quantity: int


class ItemInput(BaseModel):
    sku: str = Field(min_length=1, max_length=128)
    quantity: int = Field(gt=0)


class ReservationInput(BaseModel):
    order_id: str = Field(min_length=1)
    items: list[ItemInput] = Field(min_length=1)


class ReservationOutput(BaseModel):
    order_id: str
    status: str


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the inventory application."""
    config = settings or Settings()
    engine = create_async_engine(config.database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(
        config.redis_url,
        socket_connect_timeout=0.1,
        socket_timeout=0.1,
    )

    async def session() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield
        await redis.aclose()
        await engine.dispose()

    app = FastAPI(title="SRE-Agent Inventory", lifespan=lifespan)

    @app.middleware("http")
    async def observe_request(request: Request, call_next: object) -> object:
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

    @app.get("/readyz")
    async def readyz(db: AsyncSession = Depends(session)) -> dict[str, str]:  # noqa: B008
        await db.execute(select(1))
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/stock/{sku}", response_model=StockOutput)
    async def set_stock(sku: str, payload: StockInput, db: AsyncSession = Depends(session)) -> Stock:  # noqa: B008
        stock = await db.get(Stock, sku)
        if stock is None:
            stock = Stock(sku=sku, quantity=payload.quantity)
            db.add(stock)
        else:
            stock.quantity = payload.quantity
        await db.commit()
        await db.refresh(stock)
        try:
            await redis.set(f"stock:{sku}", str(payload.quantity), ex=config.stock_cache_ttl_seconds)
        except RedisError as exc:
            logger.warning("inventory.redis_cache_write_failed", sku=sku, error=str(exc))
        return stock

    @app.get("/stock/{sku}", response_model=StockOutput)
    async def get_stock(sku: str, db: AsyncSession = Depends(session)) -> StockOutput:  # noqa: B008
        try:
            cached = await redis.get(f"stock:{sku}")
            if cached is not None:
                return StockOutput(sku=sku, quantity=int(cached))
        except RedisError as exc:
            logger.warning("inventory.redis_cache_read_failed", sku=sku, error=str(exc))
        stock = await db.get(Stock, sku)
        if stock is None:
            raise HTTPException(status_code=404, detail="sku not found")
        try:
            await redis.set(
                f"stock:{sku}",
                str(stock.quantity),
                ex=config.stock_cache_ttl_seconds,
            )
        except RedisError as exc:
            logger.warning("inventory.redis_cache_write_failed", sku=sku, error=str(exc))
        return StockOutput(sku=sku, quantity=stock.quantity)

    @app.post("/reserve", response_model=ReservationOutput)
    async def reserve(payload: ReservationInput, db: AsyncSession = Depends(session)) -> ReservationOutput:  # noqa: B008
        for item in payload.items:
            stock = await db.get(Stock, item.sku)
            if stock is None or stock.quantity < item.quantity:
                await db.rollback()
                raise HTTPException(status_code=409, detail=f"insufficient stock for {item.sku}")
        for item in payload.items:
            stock = await db.get(Stock, item.sku)
            if stock is not None:
                stock.quantity -= item.quantity
                try:
                    await redis.delete(f"stock:{item.sku}")
                except RedisError as exc:
                    logger.warning(
                        "inventory.redis_cache_delete_failed",
                        sku=item.sku,
                        error=str(exc),
                    )
        await db.commit()
        logger.info("stock.reserved", order_id=payload.order_id)
        return ReservationOutput(order_id=payload.order_id, status="reserved")

    @app.post("/release", response_model=ReservationOutput)
    async def release(payload: ReservationInput, db: AsyncSession = Depends(session)) -> ReservationOutput:  # noqa: B008
        for item in payload.items:
            stock = await db.get(Stock, item.sku)
            if stock is None:
                stock = Stock(sku=item.sku, quantity=item.quantity)
                db.add(stock)
            else:
                stock.quantity += item.quantity
            try:
                await redis.delete(f"stock:{item.sku}")
            except RedisError as exc:
                logger.warning(
                    "inventory.redis_cache_delete_failed",
                    sku=item.sku,
                    error=str(exc),
                )
        await db.commit()
        logger.info("stock.released", order_id=payload.order_id)
        return ReservationOutput(order_id=payload.order_id, status="released")

    return app


app = create_app()
