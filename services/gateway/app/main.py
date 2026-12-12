"""HTTP gateway for the shop services."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import structlog
from fastapi import FastAPI, Request, Response
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = structlog.get_logger(__name__)
REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("http_request_duration_seconds", "HTTP request latency", ["method", "path"])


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
    async def observe_request(request: Request, call_next: object) -> Response:
        request_id = request.headers.get("X-Request-ID") or str(uuid4())
        request.state.request_id = request_id
        start = time.perf_counter()
        response = await call_next(request)  # type: ignore[operator]
        response.headers["X-Request-ID"] = request_id
        path = request.url.path
        REQUESTS.labels(request.method, path, str(response.status_code)).inc()
        LATENCY.labels(request.method, path).observe(time.perf_counter() - start)
        logger.info(
            "request.completed", request_id=request_id, path=path, status=response.status_code
        )
        return response

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics() -> Response:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    async def proxy(request: Request, path: str) -> Response:
        request_id = request.state.request_id
        headers = {"X-Request-ID": request_id}
        body = await request.body()
        try:
            upstream = await client.request(
                request.method,
                f"{config.orders_url.rstrip('/')}/{path}",
                content=body,
                headers=headers,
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
