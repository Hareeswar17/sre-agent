# ADR 0003: Reliability and Idempotency

## Status

Accepted

## Context

The services process duplicate events and coordinate database changes with Redis,
RabbitMQ, and inventory HTTP calls. Durable state must remain the authority for
idempotency, and events or compensating work must remain retryable after a
process failure.

## Decision

- The database unique constraint is the authority for payment idempotency.
  Redis caches only the final payment status; it is not an idempotency guard.
- Orders and Payments persist outgoing events in transactional outboxes.
  Inventory compensation is also persisted in the Orders outbox.
- Failed-payment inventory compensation is dispatched from the outbox, not by
  inline HTTP from the payment-event handler.
- Orders retries a failing outbox row, including an `inventory.release` call
  that returns an error, using exponential backoff capped at 60 seconds through
  `deferred_until`; that row does not block other rows.
- Payments skips a malformed outbox payload, counts an attempt, and continues
  to other rows. A broker publish failure is connection-wide: the publisher
  pass stops and retries on the next poll (about one second) after the
  connection recovers. Payments has no per-row backoff because every row uses
  the same broker.
- Inventory release changes reservation state and stock using atomic
  conditional database updates.
- Unhandled request exceptions are counted as HTTP 500 errors in request
  metrics.

## Consequences

Outbox state and database uniqueness allow work to be retried without relying on
Redis for correctness. Orders can defer individual failed rows while continuing
to publish unrelated work; Payments retries broker failures at the polling-loop
level.

Known limitation: Payments retries broker failures without per-row backoff; revisit if poison messages that the broker rejects permanently appear.
