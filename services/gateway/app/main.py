"""HTTP gateway for the shop services."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, MutableMapping
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import httpx
import structlog
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.middleware.base import RequestResponseEndpoint


def add_service_context(
    _logger: Any,
    _method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    event_dict.setdefault("service", "gateway")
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
    """Gateway configuration."""

    orders_url: str = "http://orders:8000"
    upstream_timeout_seconds: float = 2.0
    model_config = SettingsConfigDict(env_prefix="", case_sensitive=False, extra="ignore")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the gateway application."""
    config = settings or Settings()
    client = httpx.AsyncClient(timeout=config.upstream_timeout_seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await client.aclose()

    app = FastAPI(title="SRE-Agent Gateway", lifespan=lifespan)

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
    async def readyz(request: Request) -> dict[str, str]:
        try:
            response = await client.get(
                f"{config.orders_url.rstrip('/')}/readyz",
                headers={"X-Request-ID": request.state.request_id},
            )
        except httpx.RequestError as exc:
            logger.error("orders.readiness_check_failed", error=str(exc))
            raise HTTPException(status_code=503, detail="orders service unavailable") from exc
        if not response.is_success:
            logger.error(
                "orders.not_ready",
                upstream_status=response.status_code,
            )
            raise HTTPException(status_code=503, detail="orders service is not ready")
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics() -> Response:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    async def proxy(request: Request, path: str) -> Response:
        request_id = request.state.request_id
        headers = {"X-Request-ID": request_id}
        upstream_headers = {"X-Request-ID": request_id}
        if "content-type" in request.headers:
            upstream_headers["Content-Type"] = request.headers["content-type"]
        body = await request.body()
        try:
            upstream = await client.request(
                request.method,
                f"{config.orders_url.rstrip('/')}/{path}",
                content=body,
                headers=upstream_headers,
                params=request.query_params,
            )
        except httpx.TimeoutException:
            return Response("orders service timed out", status_code=504, headers=headers)
        except httpx.RequestError:
            return Response("orders service unavailable", status_code=502, headers=headers)
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            headers={
                "X-Request-ID": request_id,
                "Content-Type": upstream.headers.get("content-type", "application/json"),
            },
        )

    @app.api_route("/orders", methods=["POST"])
    async def create_order(request: Request) -> Response:
        return await proxy(request, "orders")

    @app.api_route("/orders/{order_id}", methods=["GET"])
    async def get_order(request: Request, order_id: str) -> Response:
        return await proxy(request, f"orders/{order_id}")

    return app


app = create_app()
