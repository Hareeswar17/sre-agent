# SRE-Agent

AI-assisted incident response for a Kubernetes microservices shop application.

For detailed setup, test, startup, and troubleshooting instructions, see
[Development Notes](DEVELOPMENT_NOTES.md).

## Day 1

The shop platform includes:

- `gateway`: request-ID aware reverse proxy for the orders API.
- `orders`: order creation and lookup backed by PostgreSQL, with inventory reservations
  and RabbitMQ payment-event handling.
- `payments`: simulated order charging with Redis idempotency and RabbitMQ events.
- `inventory`: PostgreSQL stock and reservation management with a Redis read-through cache.
- Shared operational endpoints: `/healthz`, `/readyz`, and `/metrics`.

Install the service and test dependencies into a project virtual environment
from the repository root (Python 3.11 or newer):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e "services/gateway[test]" -e "services/orders[test]" -e "services/payments[test]" -e "services/inventory[test]"
```

Run each service's tests separately. Keeping these as separate pytest
invocations avoids import-name collisions between the services' `tests`
packages:

```powershell
.\.venv\Scripts\python.exe -m pytest services/gateway/tests
.\.venv\Scripts\python.exe -m pytest services/orders/tests
.\.venv\Scripts\python.exe -m pytest services/payments/tests
.\.venv\Scripts\python.exe -m pytest services/inventory/tests
```

Configuration is supplied through environment variables. No credentials are stored
in the repository. The services use `DATABASE_URL`, `RABBITMQ_URL`, and `REDIS_URL`
where applicable; payments also supports `PAYMENT_LATENCY_MS` and
`PAYMENT_FAILURE_RATE`.

## Day 2

The platform now includes the remaining two shop services:

- `inventory`: PostgreSQL stock is the source of truth. Redis provides an optional
  read-through cache for stock reads and cache entries are invalidated after
  reservations and releases. It exposes stock lookup plus reserve/release APIs.
- `payments`: consumes `order.created`, simulates configurable latency and failure
  rates, stores payment records in PostgreSQL, and uses Redis idempotency keys.
  It publishes `payment.completed` or `payment.failed` events.
- `orders`: reserves inventory synchronously before creating an order, consumes
  payment events, marks orders as `paid` or `payment_failed`, and releases
  inventory when payment fails.

The Day 2 persistence and event decisions are documented in
[the architecture](docs/architecture.md) and
[the Day Two ADR](docs/adr/0002-day-two-state-and-events.md).

Run the Day 1 and Day 2 service tests with the same four separate commands above,
or use the Makefile target if `make` is installed:

```powershell
make test
```
