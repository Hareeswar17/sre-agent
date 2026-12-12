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
- Creating an order publishes an `order.created` event to RabbitMQ.

## Events

`order.created` contains `event_id`, `order_id`, `items`, and `created_at`.

## Day 1 persistence

The orders service owns an `orders` table and an `order_items` table. The schema
is managed by SQLAlchemy metadata for the initial service and is ready for the
Alembic migration workflow.

## Day 2 contracts

### Inventory

- `GET /stock/{sku}` returns cached stock from Redis or PostgreSQL.
- `POST /reserve` atomically reserves all requested items or returns `409`.
- `POST /release` restores released items to the PostgreSQL stock table.

### Payments

- The payments consumer handles `order.created`.
- Redis keys provide idempotency for repeated events.
- `payment.completed` and `payment.failed` are published for each charge.
- Payment records are stored in PostgreSQL.
