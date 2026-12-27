---
name: distributed-systems
description: Reliability rules for SRE-Agent databases, RabbitMQ, Redis and service calls. Use for queues, outbox, retries, idempotency, concurrency, timeouts and crash recovery.
---

# Distributed systems engineering for SRE-Agent

Assume processes can crash, networks can delay or duplicate messages, dependencies can become unavailable, and operations can succeed remotely while the caller sees a timeout. Design behavior for these realities explicitly.

## Start by defining guarantees

For each workflow, document:
- What is the source of truth?
- What state transition is durable?
- What delivery guarantee exists (for example, at-most-once or at-least-once)?
- What operations may be repeated?
- What ordering is required?
- What happens after timeout when the remote outcome is unknown?
- How is the system recovered after restart?

Do not claim exactly-once processing unless the design actually provides it end to end. Prefer at-least-once delivery with idempotent effects when appropriate.

## PostgreSQL and transaction boundaries

- Keep transactions short and explicit.
- Commit durable state before acknowledging a message whose processing depends on that state.
- Roll back on failure; do not leave partially updated incident or business state.
- Use database constraints and unique keys to enforce invariants under concurrency, not only application-level checks.
- Use optimistic concurrency/version checks where stale updates are possible.
- Events that must not be lost (compensation, payments) go through the transactional outbox.
- Do not perform slow network calls while holding a database transaction open.
- Make migrations safe for the expected deployment order; consider old and new application versions coexisting.

## RabbitMQ and asynchronous processing

- Assume delivery can be repeated.
- Acknowledge only after the required durable processing succeeds.
- If the process crashes after commit but before ack, redelivery must not duplicate side effects.
- Distinguish transient failures from permanent/poison messages.
- Use bounded retries with backoff and a dead-letter strategy; avoid infinite immediate requeue loops.
- Define prefetch/concurrency limits and graceful shutdown behavior.
- Handle broker disconnects, channel closure, reconnect, and consumer cancellation.
- Preserve correlation IDs and message IDs through producer and consumer logs.
- Define ordering requirements per entity/key; do not assume global ordering.
- Test the crash windows around processing, commit, and acknowledgement.

## Redis, deduplication, and idempotency

- Use atomic Redis operations (Lua, transactions, or suitable commands) when check-and-set must be indivisible.
- Define key namespace, TTL, ownership, and expiry behavior.
- The database is the source of truth for idempotency and duplicate checks (unique constraints), never Redis alone.
- Decide what happens if Redis is unavailable. Do not silently disable deduplication if that could create unsafe duplicate actions.
- Idempotency records should bind a stable operation key to the intended operation and outcome.
- Do not treat a cached "in progress" marker as proof that the operation completed.
- Handle concurrent duplicate requests and stale locks.
- Ensure lock expiry cannot allow two workers to perform the same unsafe action without a fencing/version mechanism where needed.

## Timeouts, retries, and circuit breakers

- Set explicit connect/read/overall deadlines for network calls.
- Propagate cancellation and avoid orphaned background tasks.
- Retry only operations that are safe to repeat or protected by idempotency.
- Use bounded exponential backoff with jitter for transient failures.
- Do not retry validation, authorization, or other permanent failures.
- Avoid retry multiplication across layers; calculate the total attempt/time budget.
- Use circuit breakers or degraded modes where repeated dependency failure would otherwise amplify load.
- Distinguish "operation failed" from "operation outcome unknown" after a timeout.

## Kubernetes and remediation execution

- Re-read and validate the target immediately before a write action.
- Enforce namespace, resource, replica, cooldown, and blast-radius constraints in the policy layer.
- Make action execution idempotent where possible and record an operation ID.
- Handle API conflicts, forbidden responses, missing resources, throttling, and timeouts.
- A timeout does not prove the Kubernetes API did not apply the change. Reconcile observed state before retrying.
- Verify the resulting state independently; a successful API response is not proof of application recovery.
- Rollback must itself be policy-controlled, bounded, audited, and verified.

## Incident workflow and state coordination

- Deduplicate webhook deliveries using a stable fingerprint and a defined time window.
- Make concurrent duplicate alert handling safe at the durable storage boundary.
- Define incident state transitions and reject invalid transitions.
- Ensure retries/resume do not repeat already-completed side effects.
- Keep evidence gathering read-only and remediation separate.
- Record per-node status, attempts, timestamps, and error outcomes so interrupted graph runs can resume safely.
- Set per-incident budgets for time, tool calls, retries, and cost.
- Treat partial evidence as partial; do not turn unavailable telemetry into an assertion that no issue exists.

## Observability

For cross-process workflows, carry:
- `request_id` for request correlation.
- `incident_id` for incident correlation.
- `message_id` or operation/idempotency key for asynchronous work.
- Trace context where supported.

Measure queue depth/age, processing duration, retry counts, dead-letter counts, dependency failures, deduplication hits, action outcomes, verification duration, and rollback outcomes. Keep metric labels bounded; do not use arbitrary incident IDs or user-controlled strings as labels.

## Required tests

For any changed distributed workflow, consider:
- Duplicate delivery and simultaneous duplicate requests.
- Crash before commit, after commit, and before acknowledgement.
- Dependency timeout with unknown remote outcome.
- Retry after partial success.
- Broker/cache/database outage and recovery.
- Lock expiry and concurrent workers.
- Out-of-order messages where ordering matters.
- Graceful shutdown during in-flight work.
- Reconciliation after restart.

Use real PostgreSQL/Redis/RabbitMQ integration tests when their semantics are central. Unit tests with mocks alone are not enough to validate broker acknowledgements, atomic Redis operations, or transaction behavior.

## Repository rules

- For every multi-step operation (database, Redis, broker, HTTP), list what happens if the process crashes between each step, and add a test for each.
- Count every error-returning failure path in metrics.

## Design review questions

Before finishing, answer:
1. What is durable and authoritative?
2. What happens if the process dies at every side-effect boundary?
3. Can this operation happen twice?
4. Can two workers do it simultaneously?
5. What does a timeout mean, and how is the outcome reconciled?
6. Can retries amplify an outage?
7. How does the system recover after dependency restoration?
8. Which metrics/logs reveal the failure?

Document significant trade-offs in `docs/adr/`.
