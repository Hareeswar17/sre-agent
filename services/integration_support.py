"""Shared helpers for Docker-backed service integration tests."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory


@dataclass(frozen=True)
class ContainerEndpoints:
    """Connection URLs for the dependencies started by a test."""

    database_url: str
    redis_url: str | None
    rabbitmq_url: str | None


def _ensure_docker_available() -> None:
    try:
        from docker.errors import DockerException
        from testcontainers.core.container import DockerContainer  # noqa: F401

        import docker
    except ImportError as exc:
        pytest.skip(f"Docker integration dependencies are not installed: {exc}")

    client: Any | None = None
    try:
        client = docker.from_env()
        client.ping()
    except (DockerException, OSError) as exc:
        pytest.skip(f"Docker unavailable: cannot connect to the Docker daemon: {exc}")
    finally:
        if client is not None:
            client.close()


def _wait_until_ready(label: str, probe: Callable[[], None]) -> None:
    deadline = time.monotonic() + 60.0
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            probe()
            return
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(0.25)
    raise RuntimeError(f"{label} did not become ready within 60 seconds: {last_error}")


async def _probe_postgres(database_url: str) -> None:
    import asyncpg

    dsn = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    connection = await asyncpg.connect(dsn=dsn, timeout=2)
    await connection.close()


def _probe_database(database_url: str) -> None:
    asyncio.run(_probe_postgres(database_url))


def _probe_redis(redis_url: str) -> None:
    from redis import Redis

    client = Redis.from_url(redis_url, socket_connect_timeout=2.0)
    try:
        client.ping()
    finally:
        client.close()


async def _probe_rabbitmq(rabbitmq_url: str) -> None:
    import aio_pika

    connection = await aio_pika.connect(rabbitmq_url, timeout=2.0)
    await connection.close()


def _probe_broker(rabbitmq_url: str) -> None:
    asyncio.run(_probe_rabbitmq(rabbitmq_url))


@contextmanager
def docker_dependencies(
    *,
    include_redis: bool = False,
    include_rabbitmq: bool = False,
) -> Iterator[ContainerEndpoints]:
    """Start real dependencies and skip clearly if the Docker daemon is unavailable."""
    _ensure_docker_available()
    from testcontainers.core.container import DockerContainer

    postgres = (
        DockerContainer("postgres:16")
        .with_env("POSTGRES_USER", "integration")
        .with_env("POSTGRES_PASSWORD", "integration-only")
        .with_env("POSTGRES_DB", "integration")
        .with_exposed_ports(5432)
    )
    containers: list[Any] = [postgres]
    redis_container: Any | None = None
    rabbitmq_container: Any | None = None

    if include_redis:
        redis_container = DockerContainer("redis:7").with_exposed_ports(6379)
        containers.append(redis_container)
    if include_rabbitmq:
        rabbitmq_container = (
            DockerContainer("rabbitmq:3-management")
            .with_env("RABBITMQ_DEFAULT_USER", "integration")
            .with_env("RABBITMQ_DEFAULT_PASS", "integration-only")
            .with_exposed_ports(5672)
        )
        containers.append(rabbitmq_container)

    started: list[Any] = []
    try:
        for container in containers:
            container.start()
            started.append(container)

        host = postgres.get_container_host_ip()
        database_url = (
            f"postgresql+asyncpg://integration:integration-only@{host}:"
            f"{postgres.get_exposed_port(5432)}/integration"
        )
        redis_url = None
        if redis_container is not None:
            redis_url = f"redis://{host}:{redis_container.get_exposed_port(6379)}/0"
        rabbitmq_url = None
        if rabbitmq_container is not None:
            rabbitmq_url = (
                f"amqp://integration:integration-only@{host}:"
                f"{rabbitmq_container.get_exposed_port(5672)}/"
            )

        _wait_until_ready("PostgreSQL", lambda: _probe_database(database_url))
        if redis_url is not None:
            _wait_until_ready("Redis", lambda: _probe_redis(redis_url))
        if rabbitmq_url is not None:
            _wait_until_ready("RabbitMQ", lambda: _probe_broker(rabbitmq_url))

        yield ContainerEndpoints(database_url, redis_url, rabbitmq_url)
    finally:
        for container in reversed(started):
            container.stop()


def upgrade_to_head(service: str, database_url: str) -> str:
    """Apply a service's Alembic migrations to a fresh database and return its head."""
    service_root = Path(__file__).resolve().parent / service
    config = Config(str(service_root / "alembic.ini"))
    previous_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = database_url
    try:
        command.upgrade(config, "head")
    finally:
        if previous_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_url
    head = ScriptDirectory.from_config(config).get_current_head()
    if head is None:
        raise RuntimeError(f"No Alembic head revision exists for {service}")
    return head


async def _read_current_revision(database_url: str) -> str | None:
    import asyncpg

    dsn = database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    connection = await asyncpg.connect(dsn=dsn)
    try:
        return await connection.fetchval("SELECT version_num FROM alembic_version")
    finally:
        await connection.close()


def current_revision(database_url: str) -> str | None:
    """Read the current Alembic revision from PostgreSQL."""
    return asyncio.run(_read_current_revision(database_url))
