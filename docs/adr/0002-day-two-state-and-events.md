# 2. Day Two State and Events

Status: Accepted

Inventory owns stock quantities in PostgreSQL, with Redis used only as a
read-through cache. Payments owns payment records in PostgreSQL; the database
uniqueness constraint is the idempotency authority, as detailed in
[ADR 0003](0003-reliability-and-idempotency.md).
Redis caches final payment status only. RabbitMQ carries order and payment events
between services.
