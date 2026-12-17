# Architecture

## Day 1 contracts

### Gateway

- `POST /orders` proxies to the orders service and preserves `X-Request-ID`.
- `GET /orders/{order_id}` proxies to the orders service and preserves
  `X-Request-ID`.
- Upstream calls have a two-second timeout. Connection failures return `502`;
  upstream timeouts return `504`.

### Orders

- `POST /orders` accepts `{ "items": [{ "sku": "...", "quantity": 1 }] }` and
  returns an order with an opaque UUID, status, and timestamps.
- `GET /orders/{order_id}` returns the order or `404`.
- `order.created` is written to a transactional outbox and published to RabbitMQ.
- Payment events are deduplicated using database records. A failed payment
  enqueues inventory-release compensation in the outbox; the handler does not
  call Inventory inline.
- A failing Orders outbox row, such as an `inventory.release` call that returns
  an error, is retried with exponential backoff capped at 60 seconds using
  `deferred_until` and never blocks other rows.

## Events

`order.created` contains `event_id`, `order_id`, `items`, `created_at`, and
`request_id`.

## Day 1 persistence

The Orders service owns `orders` and `order_items` tables, with schemas managed
by Alembic. Its transactional outbox stores outgoing events and inventory
compensation, while `processed_events` records payment events already applied.

## Day 2 contracts

### Inventory

- `GET /stock/{sku}` returns cached stock from Redis or PostgreSQL.
- `POST /reserve` atomically reserves all requested items or returns `409`.
- `POST /release` restores released items to the PostgreSQL stock table using
  atomic conditional updates to reservation and stock state.

### Payments

- The Payments consumer handles `order.created`; payment records and outgoing
  `payment.completed` or `payment.failed` events are committed together.
- A database unique constraint on `payments.order_id` is the idempotency
  authority. Redis caches final payment status only.
- Payments malformed outbox payloads are skipped, counted as attempts, and do
  not block other rows. A broker publish failure is connection-wide, so it stops
  the publisher pass. After connection recovery, it retries on the next poll
  (about one second); there is no per-row backoff because all rows use the same
  broker.
