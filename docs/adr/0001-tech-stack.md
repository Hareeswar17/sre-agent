# ADR 0001: Initial technology choices

## Status

Accepted

## Decision

Use Python 3.11, FastAPI, SQLAlchemy 2, PostgreSQL, RabbitMQ via `aio-pika`,
`prometheus-client`, and `structlog`. Configuration is loaded from environment
variables with `pydantic-settings`.

## Rationale

These choices match the project plan and provide async HTTP, persistence,
messaging, and operational visibility without coupling business logic to a
specific deployment environment.
