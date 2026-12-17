# SRE-Agent

AI-assisted incident response for a Kubernetes microservices shop application.

For detailed setup, test, startup, and troubleshooting instructions, see
[Development Notes](DEVELOPMENT_NOTES.md).

## Current status

The shop platform includes four services:

- `gateway`: request-ID-aware reverse proxy for the Orders API.
- `orders`: PostgreSQL-backed order creation and lookup, synchronous inventory
  reservations, and RabbitMQ payment-event handling. Outgoing events and
  compensation for failed payments are persisted in a transactional outbox.
- `payments`: consumes `order.created`, simulates configurable latency and
  failures, stores payments in PostgreSQL, and publishes payment results through
  its transactional outbox. Database uniqueness is the idempotency authority;
  Redis caches final payment status only.
- `inventory`: PostgreSQL stock and reservation management with atomic
  reservation/release updates and a Redis read-through cache.
- Shared operational endpoints: `/healthz`, `/readyz`, and `/metrics`.

Install the service and test dependencies into a project virtual environment
from the repository root (Python 3.11 or newer):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e "services/gateway[test]" -e "services/orders[test]" -e "services/payments[test]" -e "services/inventory[test]"
```

Run tests from the repository root with `make test`. The target runs each
service's pytest suite separately to avoid import-name collisions between the
services' `tests` packages.

Configuration is supplied through environment variables. No credentials are
stored in the repository. The services use `DATABASE_URL`, `RABBITMQ_URL`, and
`REDIS_URL` where applicable; payments also supports `PAYMENT_LATENCY_MS` and
`PAYMENT_FAILURE_RATE`.

Persistence and event decisions are documented in
[the architecture](docs/architecture.md) and [the ADRs](docs/adr/).
