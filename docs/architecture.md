# Architecture

This document describes the implementation in the repository. Current phase,
verification results, known gaps, and next task are maintained in
[Project Status](STATUS.md). The [ADR index](adr/README.md) records design
rationale; this document summarizes current contracts and components.

## Services and contracts

The platform contains four FastAPI services. Each exposes `/healthz`,
`/readyz`, and `/metrics`; request middleware propagates `X-Request-ID`, emits
structured JSON logs, and records HTTP request counts and latency.

- **Gateway** proxies `POST /orders` and `GET /orders/{order_id}` to Orders.
  It forwards the request ID, uses a two-second upstream timeout, and returns
  `502` for connection failures and `504` for timeouts.
- **Orders** creates and reads orders. Creating an order synchronously reserves
  Inventory stock before persisting the order and its `order.created` event.
  It consumes payment-result events and persists inventory-release compensation
  when payment fails.
- **Inventory** provides `GET /stock/{sku}`, `POST /reserve`, and
  `POST /release`. PostgreSQL is the stock and reservation store; Redis is
  used for stock reads and cache invalidation.
- **Payments** consumes `order.created`, simulates a configurable charge, and
  persists payment results. It publishes `payment.completed` or
  `payment.failed`; the database uniqueness constraint on `payments.order_id`
  is the duplicate authority, while Redis caches final status.

## Events and persistence

`order.created` contains `event_id`, `order_id`, `items`, `created_at`, and
`request_id`. Payment-result events carry an event ID, order ID, payment ID,
status, and request ID.

Orders owns `orders`, `order_items`, `outbox_events`, and `processed_events`.
Payments owns its payment records and outgoing event outbox. Inventory owns
`stock` and `reservations`. Orders, Payments, and Inventory schema changes are
managed by Alembic migrations. The transactional outbox, idempotency, and retry
behavior are described in [ADR 0002](adr/0002-day-two-state-and-events.md) and
[ADR 0003](adr/0003-reliability-and-idempotency.md).

## Local and Kubernetes deployment

`docker-compose.yml` runs the four services with PostgreSQL, Redis, and
RabbitMQ. The shop Helm chart deploys the four services and the three stateful
dependencies, and includes the Gateway API resources for routing to Gateway.
Application metric scrape annotations are present in the chart. The single
replica and rollout behavior is recorded in [ADR 0004](adr/0004-single-replica-helm-chart.md).

Terraform provisions a three-node local kind cluster, namespaces, and Envoy
Gateway. Local app images are built and loaded before the shop chart is
installed with Helm. See [ADR 0005](adr/0005-kind-terraform-workflow.md) for
cluster lifecycle details.

`scripts/deploy_local.py` orchestrates the local Make targets, waits for
workload and route readiness, runs the smoke test, and gathers diagnostics on
failure. GitHub Actions CI runs tests, lint/type checks, Helm/Terraform checks,
and image builds. The deploy workflow publishes commit-SHA images and smoke
tests an ephemeral kind deployment. The manually dispatched rollback workflow
validates its target before cluster creation and operates on an ephemeral
cluster; it does not downgrade databases. See [ADR 0006](adr/0006-github-actions-ghcr-kind-deploy.md)
and [ADR 0007](adr/0007-ephemeral-image-rollback.md).

## Observability and scope

The services expose Prometheus-format application metrics, and the Helm chart
has scrape annotations. A Prometheus/Grafana monitoring deployment,
ServiceMonitors, and dashboards are not yet implemented. Agent, MCP, approval,
and chaos components are also not part of the implemented platform code yet;
consult [Project Status](STATUS.md) for the next scoped task.
