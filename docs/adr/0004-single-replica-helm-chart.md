# ADR 0004: Single-replica application workloads in the Helm chart

## Status

Accepted

## Context

Orders, payments, and inventory run Alembic migrations during each app
instance's startup. Orders and payments also start outbox publishers inside
the app process. Publishers select unsent rows and mark them sent after
publishing, without a cross-replica claim or lock. A rolling Deployment
upgrade could therefore overlap old and new pods while each instance migrates
and, for Orders and Payments, publishes outbox events.

## Decision

Keep every application workload at one replica by default. Use the Kubernetes
`Recreate` Deployment strategy for Orders, Payments, and Inventory so an old
pod is terminated before its replacement starts. Do not add an HPA or a
PodDisruptionBudget. The chart does not promise safe horizontal scaling or
block voluntary node drains.

## Consequences

`Recreate` prevents old and new pods of these Deployments from overlapping
during an upgrade, but causes downtime between termination of the old pod and
readiness of the replacement, including time spent applying startup
migrations. With multiple replicas, concurrent startup migrations can still
contend, and multiple Orders or Payments publishers can select and publish
the same outbox row before either marks it sent, causing duplicate events or
compensation calls. Database idempotency checks reduce some duplicate effects
but do not prevent duplicate publication. Before increasing replicas,
migrations and outbox claiming need to be coordinated across instances.
