# SRE-Agent Development Notes

Personal setup and troubleshooting notes for returning to this project after a
break or setting it up on another Windows machine.

## Add notes at the end of a work session

When ready to save a session's project progress, tell Copilot:

```text
write notes
```

The repository instruction in `.github/copilot-instructions.md` directs
Copilot to update this file with a dated summary of work, decisions, commands
and test results, problems and resolutions, and next steps. It should avoid
repeating existing setup guidance and should not include secrets.

## Project status and key files

- [README.md](./README.md) summarizes the services and the basic test setup.
- [PROJECT_PLAN.md](./PROJECT_PLAN.md) describes the intended project milestones.
- [docs/architecture.md](./docs/architecture.md) describes service APIs and events.
- [docs/adr/0002-day-two-state-and-events.md](./docs/adr/0002-day-two-state-and-events.md)
  records the Day 2 persistence and event decisions.
- [Makefile](./Makefile) currently has `test`, `lint`, and `format` targets.
- There is currently no Docker Compose file or single command to start a complete
  local stack. Starting the API processes alone does not provide PostgreSQL,
  RabbitMQ, or Redis.

The four service test suites currently contain 37 tests total. Their latest
separate runs passed in the project virtual environment with Python 3.12.7.
The test run prints a Starlette deprecation warning from its test client; it is
a warning, not a test failure.

## What the four services do

- **Gateway**: accepts order requests and forwards them to Orders while
  propagating the request ID.
- **Orders**: creates and retrieves orders, reserves inventory synchronously,
  publishes `order.created`, consumes payment events, and releases inventory
  when payment fails.
- **Inventory**: owns stock quantities, handles stock lookup/reserve/release,
  and uses Redis as a cache with PostgreSQL as the source of truth.
- **Payments**: consumes `order.created`, simulates a charge, uses the database
  unique constraint on `payments.order_id` as the idempotency authority, caches
  final payment status in Redis, stores payment records, and publishes payment
  results.

Intended event flow:

1. Client sends an order request to Gateway.
2. Gateway forwards it to Orders.
3. Orders reserves stock through Inventory.
4. Orders stores the order and publishes `order.created` to RabbitMQ.
5. Payments consumes the event, processes the simulated charge, and publishes
   `payment.completed` or `payment.failed`.
6. Orders consumes the payment event and updates the order; on payment failure
   it releases the reserved stock.

## Start in the repository root

Open PowerShell and change to the repository root (the folder containing
`README.md` and `Makefile`):

```powershell
cd C:\path\to\sre-agent
```

Replace `C:\path\to\sre-agent` with the actual location on this machine. Commands
in this file assume the repository root unless stated otherwise.

## Set up the Python virtual environment

Use Python 3.11 or newer. Python 3.12.7 was used for the current passing test
run. Create the environment once, then install all four services and their test
dependencies into it:

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e "services/gateway[test]" -e "services/orders[test]" -e "services/payments[test]" -e "services/inventory[test]"
```

If `.venv` already exists and works, do not recreate it. To verify which Python
it uses:

```powershell
.\.venv\Scripts\python.exe -c "import sys; print(sys.executable); print(sys.version)"
.\.venv\Scripts\python.exe -m pip check
```

`pip check` should report `No broken requirements found`.

### Activate or leave the environment

From the repository root:

```powershell
.\.venv\Scripts\Activate.ps1
```

The prompt should include `(.venv)`. If `(base)` is also shown, that is the
Conda base environment; `(.venv)` should be the active Python environment.
Verify the Python executable:

```powershell
python -c "import sys; print(sys.executable)"
```

It should point inside this repository's `.venv\Scripts` folder. While the venv
is active, use `python` normally without typing `.venv` each time. Activation
lasts only for that terminal window. Leave it with:

```powershell
deactivate
```

Alternatively, skip activation and always invoke
`.\.venv\Scripts\python.exe` explicitly. This is often clearer if multiple
Python installations are present.

## Run tests

### Preferred: `make test`

Run this from the repository root with `.venv` activated:

```powershell
make test
```

The Makefile deliberately invokes pytest separately for each service. Avoid
combining all four test folders in one pytest command: each folder is a Python
package named `tests`, which can cause import-name collisions such as
`No module named 'tests.test_orders'`.

### Without Make

These are equivalent test commands and also work without activating `.venv`:

```powershell
.\.venv\Scripts\python.exe -m pytest services\gateway\tests
.\.venv\Scripts\python.exe -m pytest services\orders\tests
.\.venv\Scripts\python.exe -m pytest services\payments\tests
.\.venv\Scripts\python.exe -m pytest services\inventory\tests
```

Run them separately. A failure in a service's test command should be diagnosed
before treating the following service's results as meaningful.

The current tests use FastAPI's test client and SQLite in-memory databases.
They test individual service behavior; they do not start all services or prove
the complete RabbitMQ/PostgreSQL end-to-end flow.

## Install and find GNU Make on Windows

`make` is a Windows executable, not a Python package and not something installed
inside `.venv`. Install GNU Make with winget:

```powershell
winget install --id GnuWin32.Make --exact
```

After installation, open a **new** PowerShell window and check:

```powershell
make --version
```

The installed executable was found at:

```text
C:\Program Files (x86)\GnuWin32\bin\make.exe
```

If `make` is still not found, add the folder
`C:\Program Files (x86)\GnuWin32\bin` to the Windows **User Path** variable
(not to a new variable named `make`), then open a new terminal. To use it only
in the current PowerShell window:

```powershell
$env:Path += ';C:\Program Files (x86)\GnuWin32\bin'
make --version
```

You can also run Make by its full path, regardless of `PATH`:

```powershell
& 'C:\Program Files (x86)\GnuWin32\bin\make.exe' test
```

Chocolatey was also attempted, but its installation failed because of a lock
file/permissions issue. Do not manually delete a Chocolatey lock while an
installation may be running; winget worked instead.

## Run an individual service during development

Each service's container listens on port `8000`. When running several services
directly on one computer, give each process a different port and use a separate
PowerShell terminal for each one. From the repository root, for example:

```powershell
.\.venv\Scripts\python.exe -m uvicorn --app-dir services\gateway app.main:app --reload --host 127.0.0.1 --port 8001
.\.venv\Scripts\python.exe -m uvicorn --app-dir services\orders app.main:app --reload --host 127.0.0.1 --port 8002
.\.venv\Scripts\python.exe -m uvicorn --app-dir services\payments app.main:app --reload --host 127.0.0.1 --port 8003
.\.venv\Scripts\python.exe -m uvicorn --app-dir services\inventory app.main:app --reload --host 127.0.0.1 --port 8004
```

Run only the service being developed unless its dependencies are available.
Stop a running server with `Ctrl+C`. The health and observability endpoints
include `/healthz`, `/readyz`, and `/metrics`.

For local service-to-service HTTP calls, configure the addresses in the
appropriate terminal before starting that service:

```powershell
# Gateway terminal: send requests to local Orders.
$env:ORDERS_URL = 'http://127.0.0.1:8002'

# Orders terminal: send reservations/releases to local Inventory.
$env:INVENTORY_URL = 'http://127.0.0.1:8004'
```

These variables are per-terminal. Starting all four Uvicorn processes still
does not provide their external dependencies. A complete order/payment flow
needs RabbitMQ and PostgreSQL configured; the event consumers are not started
when Orders or Payments use SQLite. Redis is used by Payments for idempotency
and by Inventory for caching. Since the repository does not yet include a local
Compose stack or `make dev` target, the full end-to-end development startup
still needs to be configured separately.

## Troubleshooting history

### `make` is not recognized

Make was initially not installed. Installing through Chocolatey failed because
of a lock/permissions issue. Winget installed GnuWin32 Make successfully, but
existing PowerShell windows did not have its folder in `PATH`. Adding its
directory to User Path and opening a new terminal, or invoking the executable
by its full path, resolves this. The current directory does not control whether
PowerShell can find `make`; the repository root controls whether Make can find
the project's `Makefile`.

### Pytest reports `tests.test_orders` or another `tests` import error

Do not pass all four service test folders in one pytest command. Run the four
service test commands separately, or run `make test`.

### `structlog`, `aio_pika`, or another dependency is missing

The test command is using the wrong Python environment or the dependencies have
not been installed. Install dependencies through
`.\.venv\Scripts\python.exe -m pip ...`, and run tests through that same Python.
Check `sys.executable`; do not rely on whichever global or Conda `python`
happens to be first on `PATH`.

### Pydantic Core error mentioning `ArgsKwargs`

This occurred when the virtual environment metadata identified Python 3.12 but
the installed native Pydantic Core extension was built for Python 3.13. Reinstall
the dependencies using the venv's own interpreter so pip selects wheels for the
correct Python version:

```powershell
.\.venv\Scripts\python.exe -m pip install --no-cache-dir --force-reinstall -e "services/gateway[test]" -e "services/orders[test]" -e "services/payments[test]" -e "services/inventory[test]"
.\.venv\Scripts\python.exe -m pip check
```

Do not install project packages into global Python and then expect `.venv` to
use them. Keep project dependencies isolated in `.venv`.

### Starlette deprecation warning during tests

The warning from `fastapi.testclient` about `httpx`/`httpx2` did not fail the
tests. The current service test suites still completed successfully.

## What has been verified

- Latest separate service test results: Gateway 3 passed, Orders 12 passed,
  Payments 12 passed, and Inventory 10 passed (37 total).
- `python -m ruff check services`, mypy for all four service apps, and
  `git diff --check` passed.
- In the selected `.venv`, `from alembic import command` and
  `from alembic.config import Config` resolve successfully. Orders tests passed
  in that environment (12 passed).
- `.venv` dependency validation returned `No broken requirements found`.
- A separate Conda `pip check` reported a `pyasn1` version conflict unrelated to
  this project. Project tests should be run with `.venv`, not Conda base.

## Work update — 2026-12-14

### Completed

- **Stage 1 — ORM and migrations:** Orders loads `Order.items` with
  `selectin`; Orders, Payments, and Inventory use Alembic migrations rather
  than startup `create_all`, and their Dockerfiles include migration assets.
- **Stage 2 — RabbitMQ:** Services declare the durable `shop.events` topic
  exchange and queues/bindings, publish persistent messages, and use publisher
  confirms.
- **Stage 3 — Reliability:** Orders and Payments persist transactional outbox
  events. Consumers retry and dead-letter failing messages, reconnect with
  backoff, and retain their idempotency protections.
- **Stage 4 — Inventory correctness:** Inventory reservations combine repeated
  SKUs, use conditional stock updates and unique order/SKU records, and make
  reserve/release idempotent. Orders persist inventory-release compensation.
- **Stage 5 — Observability:** All services emit JSON logs with `service` and
  `request_id`, use consistent request metrics with route-template labels,
  propagate request IDs, and check required dependencies in `/readyz`.
- Expanded the service tests to cover the staged behaviors, including
  reservation concurrency, duplicate events, poison messages, readiness, and
  request-ID/metric behavior.

### Validation and issue resolution

- Ran `python -m pytest -q` separately from each service directory:
  Gateway 3 passed, Orders 12 passed, Payments 12 passed, Inventory 10 passed.
- Ran `python -m ruff check services`,
  `python -m mypy --explicit-package-bases services\gateway\app services\orders\app services\payments\app services\inventory\app`,
  and `git diff --check`; all passed.
- The selected Python 3.12.7 `.venv` initially lacked Alembic even though
  `services/orders/pyproject.toml` already declares `alembic>=1.14,<2`. Installed
  that declared dependency into `.venv`; both Alembic imports and the Orders
  suite then passed. No source-code change was needed for this import issue.
- Docker Desktop was unavailable, so live Testcontainers coverage with
  PostgreSQL, Redis, and RabbitMQ remains unverified. Local tests use SQLite
  and mocks for external services.

### Next steps

- When Docker is available, run the container-backed tests for database,
  broker, Redis, and concurrency behavior.
- Each future schema change must include a new Alembic migration.

## Work update — 2026-12-18

### Completed

- Reviewed the project instructions, architecture, ADRs 0001–0003, existing
  development notes, and all four service entrypoints. No numbered
  implementation task was included, so no service code was changed.
- Corrected the Payments summary above: the database unique constraint on
  `payments.order_id` is the idempotency authority; Redis caches final payment
  status only.

### Validation and issue resolution

- `make test` initially failed during Gateway collection because the default
  Conda Python lacked `structlog`. Running the same four separate pytest suites
  through `.venv` with `make test PYTHON=.venv/Scripts/python.exe` passed:
  Gateway 12, Orders 17, Payments 20, and Inventory 17 (66 total). Starlette
  and Alembic deprecation warnings were reported.
- `ruff check services` failed on B008/RUF100 in the pre-existing modified
  `services/inventory/app/main.py` handlers `set_stock`, `reserve`, and
  `release`; those service edits were left untouched.
- The requested `mypy` command under the default Python lacked project
  dependencies. The equivalent `.venv/Scripts/mypy.exe` command passed for all
  8 app source files.
- No commit was created because the required Ruff check did not pass.

### Next steps

- Review the existing Inventory `noqa` placement and rerun all required checks
  before committing this notes update.

## Work update — 2026-12-27

### Completed

- Added approval safety rules to `.github/copilot-instructions.md`.
- Reviewed the complete tracked repository and confirmed the core platform is
  implemented across Gateway, Orders, Payments, and Inventory.
- Loaded and reviewed the repository's development, requirements, distributed
  systems, testing, engineering review, security, DevOps, RAG, MCP, and LangGraph
  skill guides.
- Corrected the stale development notes that claimed Docker Compose was absent:
  `docker-compose.yml` is present and provides PostgreSQL, Redis, RabbitMQ, and
  the four services.

### Validation

- Re-ran the four separate service suites with
  `.venv/Scripts/python.exe -m pytest services/<service>/tests -q`:
  Gateway 12 passed, Orders 15 passed with 2 skipped, Payments 18 passed with
  2 skipped, and Inventory 15 passed with 2 skipped (60 passed, 6 skipped).
- `python -m ruff check services` passed.
- `python -m mypy --explicit-package-bases services/gateway/app
  services/orders/app services/payments/app services/inventory/app` passed for
  all eight application source files.
- `git diff --check` passed.
- Docker Engine and Compose were initially unavailable during the review, then
  became available and were verified with `docker version` and
  `docker compose version`.
- `make up PYTHON=.venv/Scripts/python.exe` built and started the Compose stack;
  PostgreSQL, Redis, RabbitMQ, Gateway, Orders, Payments, and Inventory all
  became healthy.
- `make smoke PYTHON=.venv/Scripts/python.exe` passed: the order reached paid
  status and widget stock reached quantity 99.
- `make integration PYTHON=.venv/Scripts/python.exe` passed all container
  suites: Gateway 1, Orders 2, Payments 2, and Inventory 2 tests (7 total).
  This exercised real PostgreSQL migrations, RabbitMQ duplicate delivery and
  compensation paths, and parallel inventory reservations.
- Stopped the Compose stack and removed its containers, network, and volume
  with `make down`.

### Repository status

- The worktree contains uncommitted source and documentation changes; no files
  were committed during this review.
- The later project-plan areas for Kubernetes, Terraform, CI/CD, monitoring,
  chaos, MCP servers, RAG, LangGraph, Slack approvals, and evaluations remain
  unapplied.

### Next steps

- Before starting a new implementation phase, decide which project-plan gate or
  phase should be addressed first.
- Docker Compose startup, smoke, and integration checks are verified; Gate 1
  still requires the planned Kubernetes deployment, CI, and rollback workflow
  checks before moving to Phase 2.
- Each future schema change must include a new Alembic migration.
