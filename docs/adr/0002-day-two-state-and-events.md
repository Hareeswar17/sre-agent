# 2. Day Two State and Events

Status: Accepted

Inventory owns stock quantities in PostgreSQL, with Redis used only as a
read-through cache. Payments owns payment records in PostgreSQL and uses Redis
for idempotency keys. RabbitMQ carries order and payment events between services.
