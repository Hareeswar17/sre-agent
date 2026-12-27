"""Inventory reservation service."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, MutableMapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import structlog
from alembic.config import Config
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import Integer, String, UniqueConstraint, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from alembic import command


def add_service_context(
    _logger: Any,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    event_dict.setdefault("service", "inventory")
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


class Reservation(Base):
    """Records the stock held or cancelled for an order item."""

    __tablename__ = "reservations"
    __table_args__ = (UniqueConstraint("order_id", "sku", name="uq_reservations_order_sku"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(128), index=True)
    sku: Mapped[str] = mapped_column(String(128))
    quantity: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))


class StockInput(BaseModel):
    quantity: int = Field(ge=0)


class StockOutput(BaseModel):
    sku: str
    quantity: int


class ItemInput(BaseModel):
    sku: str = Field(min_length=1, max_length=128)
    quantity: int = Field(gt=0)


class ReservationInput(BaseModel):
    order_id: str = Field(min_length=1, max_length=128)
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

    def upgrade_migrations(connection: Connection, alembic_config: Config) -> None:
        alembic_config.attributes["connection"] = connection
        command.upgrade(alembic_config, "head")

    async def session() -> AsyncIterator[AsyncSession]:
        async with sessions() as db:
            yield db

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        alembic_config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        async with engine.begin() as connection:
            await connection.run_sync(upgrade_migrations, alembic_config)
        yield
        await redis.aclose()
        await engine.dispose()

    app = FastAPI(title="SRE-Agent Inventory", lifespan=lifespan)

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

    @app.get("/readyz")
    async def readyz(db: AsyncSession = Depends(session)) -> dict[str, str]:  # noqa: B008
        try:
            await db.execute(select(1))
        except SQLAlchemyError as exc:
            logger.error("inventory.postgres_not_ready", error=str(exc))
            raise HTTPException(status_code=503, detail="database unavailable") from exc
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/stock/{sku}", response_model=StockOutput)
    async def set_stock(
        sku: str,
        payload: StockInput,
        db: AsyncSession = Depends(session),  # noqa: B008
    ) -> Stock:
        stock = await db.get(Stock, sku)
        if stock is None:
            stock = Stock(sku=sku, quantity=payload.quantity)
            db.add(stock)
        else:
            stock.quantity = payload.quantity
        await db.commit()
        await db.refresh(stock)
        try:
            await redis.set(
                f"stock:{sku}", str(payload.quantity), ex=config.stock_cache_ttl_seconds
            )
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
    async def reserve(
        payload: ReservationInput,
        db: AsyncSession = Depends(session),  # noqa: B008
    ) -> ReservationOutput:
        quantities = combine_quantities(payload.items)
        existing = list(
            await db.scalars(select(Reservation).where(Reservation.order_id == payload.order_id))
        )
        if existing:
            if all(reservation.status == "reserved" for reservation in existing):
                return ReservationOutput(order_id=payload.order_id, status="reserved")
            raise HTTPException(
                status_code=409, detail="order reservation was cancelled or released"
            )

        try:
            for sku, quantity in quantities.items():
                result = await db.execute(
                    update(Stock)
                    .where(Stock.sku == sku, Stock.quantity >= quantity)
                    .values(quantity=Stock.quantity - quantity)
                    .returning(Stock.sku)
                )
                updated_skus = result.scalars().all()
                if updated_skus != [sku]:
                    await db.rollback()
                    raise HTTPException(
                        status_code=409,
                        detail=f"insufficient stock for {sku}",
                    )
                db.add(
                    Reservation(
                        order_id=payload.order_id,
                        sku=sku,
                        quantity=quantity,
                        status="reserved",
                    )
                )
            await db.commit()
        except IntegrityError:
            await db.rollback()
            existing = list(
                await db.scalars(
                    select(Reservation).where(Reservation.order_id == payload.order_id)
                )
            )
            if existing and all(reservation.status == "reserved" for reservation in existing):
                return ReservationOutput(order_id=payload.order_id, status="reserved")
            raise HTTPException(
                status_code=409,
                detail="order reservation already exists",
            ) from None
        except HTTPException:
            await db.rollback()
            raise
        await invalidate_stock_cache(quantities, redis)
        logger.info("stock.reserved", order_id=payload.order_id)
        return ReservationOutput(order_id=payload.order_id, status="reserved")

    @app.post("/release", response_model=ReservationOutput)
    async def release(
        payload: ReservationInput,
        db: AsyncSession = Depends(session),  # noqa: B008
    ) -> ReservationOutput:
        reservations = list(
            await db.scalars(select(Reservation).where(Reservation.order_id == payload.order_id))
        )
        if not reservations:
            for sku in combine_quantities(payload.items):
                db.add(
                    Reservation(
                        order_id=payload.order_id,
                        sku=sku,
                        quantity=0,
                        status="cancelled",
                    )
                )
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
            logger.info("stock.release_cancelled_unknown_order", order_id=payload.order_id)
            return ReservationOutput(order_id=payload.order_id, status="released")

        restored_skus: dict[str, int] = {}
        for reservation in reservations:
            result = await db.execute(
                update(Reservation)
                .where(
                    Reservation.id == reservation.id,
                    Reservation.status == "reserved",
                )
                .values(status="released")
                .returning(Reservation.quantity)
            )
            quantity = result.scalar_one_or_none()
            if quantity is None:
                continue

            stock_result = await db.execute(
                update(Stock)
                .where(Stock.sku == reservation.sku)
                .values(quantity=Stock.quantity + quantity)
                .returning(Stock.sku)
            )
            if stock_result.scalar_one_or_none() is None:
                try:
                    async with db.begin_nested():
                        db.add(Stock(sku=reservation.sku, quantity=quantity))
                        await db.flush()
                except IntegrityError:
                    retry_result = await db.execute(
                        update(Stock)
                        .where(Stock.sku == reservation.sku)
                        .values(quantity=Stock.quantity + quantity)
                        .returning(Stock.sku)
                    )
                    if retry_result.scalar_one_or_none() is None:
                        raise
            restored_skus[reservation.sku] = quantity
        await db.commit()
        await invalidate_stock_cache(restored_skus, redis)
        logger.info("stock.released", order_id=payload.order_id)
        return ReservationOutput(order_id=payload.order_id, status="released")

    return app


def combine_quantities(items: list[ItemInput]) -> dict[str, int]:
    """Aggregate repeated SKUs so stock is updated once per SKU."""
    quantities: dict[str, int] = {}
    for item in items:
        quantities[item.sku] = quantities.get(item.sku, 0) + item.quantity
    return quantities


async def invalidate_stock_cache(quantities: dict[str, int], redis: Redis) -> None:
    """Invalidate changed stock entries after their database transaction commits."""
    for sku in quantities:
        try:
            await redis.delete(f"stock:{sku}")
        except RedisError as exc:
            logger.warning(
                "inventory.redis_cache_delete_failed",
                sku=sku,
                error=str(exc),
            )


app = create_app()
