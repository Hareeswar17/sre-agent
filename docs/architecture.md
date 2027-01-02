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
RabbitMQ. The shop Helm chart deploys the four services and three stateful
dependencies, and includes the Gateway API resources for routing to Gateway.
ServiceMonitor templates for the four services and RabbitMQ are gated by
`monitoring.enabled`,
which defaults to false; the local `make shop-install` target enables them only
after Terraform has installed the Prometheus Operator CRDs. RabbitMQ exposes
its enabled `rabbitmq_prometheus` plugin on port 15692. The single-replica and
rollout behavior is recorded in [ADR 0004](adr/0004-single-replica-helm-chart.md).

Terraform provisions a three-node local kind cluster, namespaces, Envoy
Gateway, and kube-prometheus-stack 94.6.0 in `monitoring`. It also creates the
Grafana admin Secret from `TF_VAR_grafana_admin_password` and provisions each
JSON dashboard as a `grafana_dashboard: "1"` ConfigMap. The password is
sensitive in Terraform input but remains in local Terraform state. Local app
images are built and loaded before the shop chart is installed with Helm. See
[ADR 0005](adr/0005-kind-terraform-workflow.md) for cluster lifecycle details
and [ADR 0008](adr/0008-monitoring-stack.md) for monitoring decisions.

Terraform also installs Loki chart 22.6.0 from Grafana Community and Alloy
chart 1.17.0 from Grafana's Helm repository. Loki runs one Monolithic replica
with filesystem TSDB/v13 storage and 72-hour compactor retention. A single Alloy
Deployment tails Kubernetes logs through the API, with read-only Pod/Pod-log
access limited to `shop` and `agent`. It parses JSON `level` and `timestamp`,
keeps other lines with `level="unknown"`, and redacts common credentials before
writing to Loki. Loki labels are limited to namespace, component-derived
service, pod, and level; request, order, and event IDs remain in log content.
Grafana provisions Loki as an additional datasource and loads the log dashboard
through the same labeled ConfigMap sidecar as the Day 8 dashboards. These local
filesystem and single-replica settings are development-scale, not a durable
production logging design. See [ADR 0009](adr/0009-centralized-logs-and-load.md).

`scripts/deploy_local.py` orchestrates the local Make targets, waits for
workload and route readiness, runs the smoke test, and gathers diagnostics on
failure. GitHub Actions CI runs tests, lint/type checks, Helm/Terraform checks,
and image builds. The deploy workflow publishes commit-SHA images and smoke
tests an ephemeral kind deployment. The manually dispatched rollback workflow
validates its target before cluster creation and operates on an ephemeral
cluster; it does not downgrade databases. See [ADR 0006](adr/0006-github-actions-ghcr-kind-deploy.md)
and [ADR 0007](adr/0007-ephemeral-image-rollback.md).

## Observability and scope

The services expose Prometheus-format HTTP request counters and latency
histograms. ServiceMonitors relabel the bounded Service `component` label to
metric label `service`; Payments also exports consumer outcome and processing
failure counters because its work runs outside HTTP requests:
`payments_processed_total{status=...}` and
`payment_event_failures_total{stage=...}`. Prometheus scrapes at 15 seconds and
retains 24 hours. Request middleware logs include service, request ID, level,
event, and timestamp in JSON. Background application events use their event
request ID when available, or the `system` context; Uvicorn access, Alembic,
PostgreSQL, and RabbitMQ logs do not carry request IDs. Alloy preserves those
non-JSON lines with unknown level. Control-plane components unavailable as
kind targets are disabled. Three Terraform-provisioned dashboards cover service
RED/payment rates and shop pod resources, restarts, OOM termination, and
RabbitMQ ready/unacked/consumer queue metrics. No custom alert rules or
Alertmanager routes are configured in this phase. Agent, MCP, approval, and
chaos components are not part of the implemented platform code; consult
[Project Status](STATUS.md) for current verification and next steps.
