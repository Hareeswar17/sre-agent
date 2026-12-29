# SRE-Agent Development Notes

Personal setup and troubleshooting notes for returning to this project after a
break or setting it up on another Windows machine.

## Session memory

At session start, read [Project Status](docs/STATUS.md) and the
[ADR index](docs/adr/README.md), then read only the files listed for the task.
This file is the setup and troubleshooting guide plus historical notes; it is
not the current status source.

## Project status and key files

- [docs/STATUS.md](./docs/STATUS.md) is the current phase, verification, known
  problems, open decisions, and next-task source.
- [docs/adr/README.md](./docs/adr/README.md) indexes accepted design decisions.
- [README.md](./README.md) summarizes the services and local setup.
- [PROJECT_PLAN.md](./PROJECT_PLAN.md) describes intended milestones; read only
  the section relevant to the task, never the whole plan at session start.
- [docs/architecture.md](./docs/architecture.md) describes the implemented
  platform and links to decision records.
- [Makefile](./Makefile) includes test, lint/format, Compose, Helm, local kind,
  smoke, and one-command deployment targets.
- `docker-compose.yml` provides the four services plus PostgreSQL, Redis, and
  RabbitMQ for local end-to-end checks.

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
and by Inventory for caching. For a complete local flow, use the existing
Compose targets (`make up`, then `make smoke`) or the kind deployment
(`make deploy PYTHON=.venv/Scripts/python.exe`).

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

Current Gate 1 state and run links are in [docs/STATUS.md](./docs/STATUS.md).
The dated entries below preserve the status and command history as it was
recorded at each point in time.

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

## 2026-12-27 - Day 4 Helm chart

### Changes

- Added `deploy/helm/shop` to deploy Gateway, Orders, Payments, and Inventory
  with configurable per-service image repositories/tags, plus PostgreSQL,
  Redis, and RabbitMQ StatefulSets with persistent volume claims.
- Matched the Compose service ports, environment variables, PostgreSQL
  databases, and PostgreSQL initialization SQL. Added app probes, resource
  requests/limits, labels, and Prometheus scrape annotations.
- Added development-only Compose credentials in `values-dev.yaml`; default
  chart credential values are blank. No application code was changed.
- Added `helm-lint` and `helm-template` Make targets and chart usage guidance.
- Added ADR 0004 documenting the single-replica default: app startup migrations
  can contend and concurrent outbox publishers can publish duplicate events.
  No HPA or PodDisruptionBudget was added.

### Validation

- Helm v4.3.3 was installed through WinGet. The Helm executable was not
  initially discoverable via the process PATH; adding its install folder to
  PATH for the command session allowed chart validation.
- `make helm-lint` passed: 1 chart linted, 0 failed. Helm emitted only the
  informational recommendation to add a chart icon.
- `make helm-template` passed with `values-dev.yaml` and rendered the 20
  expected Kubernetes resources.
- Chart metadata and values YAML parsed successfully; `git diff --check`
  passed.
- No cluster deployment or Kubernetes runtime checks were run.

### Next steps

- Ensure Helm's WinGet install directory is saved in the Windows user `Path`
  and restart terminals so the `helm` command is available without a temporary
  PATH adjustment.
- Proceed to Day 5 Terraform/kind setup; deploy the chart to an isolated local
  cluster and verify workload readiness when that setup is available.

## 2026-12-28 - Day 5 Terraform and Day 6 CI/CD preparation

### Changes

- Added `infra/terraform/main.tf` for a local three-node kind cluster:
  one control-plane node, two workers, host port mappings for 80/443, and
  `shop`, `monitoring`, `agent`, and `envoy-gateway-system` namespaces.
- Terraform installs pinned `kind`, `helm`, and `kubernetes` providers plus
  Envoy Gateway v1.10.1 and Gateway API CRDs. Provider selections are recorded
  in `infra/terraform/.terraform.lock.hcl`.
- Added staged Make targets for local Kubernetes work: `cluster-up`,
  `cluster-down`, `images-build`, `images-load`, and `shop-install`.
  `cluster-up` applies the kind cluster before the remaining Terraform
  resources so the Kubernetes provider can use the generated kubeconfig.
- Added ADR 0005 to document the Terraform bootstrap, local state, Gateway
  API, Envoy Gateway, kind port mapping, and separate Helm chart installation
  decisions.
- Added `.github/workflows/ci.yml` for pull requests and pushes to `main`.
  It runs Ruff, mypy, separate per-service unit and integration test matrices,
  Helm lint/template, Terraform format/validate, and Docker builds.
- Added `.github/workflows/deploy.yml` to build four SHA-tagged service images
  in GHCR, deploy them to an ephemeral kind cluster with Envoy Gateway and the
  shop Helm chart, run the smoke script, and upload Kubernetes diagnostics on
  failure.
- Added ADR 0006 for SHA-tagged GHCR deployment and job-scoped package
  permissions. Private GHCR packages require repository package access for
  GitHub Actions.
- Added `pyrightconfig.json` and tightened service typing/SQLAlchemy mappings
  to improve editor and cross-platform diagnostics.

### Validation

- Helm v4.3.3 chart lint and template validation completed successfully before
  the Terraform and CI/CD work.
- The repository's pending Makefile and development-notes changes passed
  `git diff --check`.
- Terraform providers are pinned and lock-file checksums are committed.
- GitHub Actions action references are pinned to full commit SHAs.
- The deploy workflow includes HTTPRoute `Accepted`/`ResolvedRefs` polling and
  verifies that the generated Envoy data-plane Service exists before smoke
  testing.

### Known gaps

- Live local kind deployment has not been recorded as passing for this session.
  Docker, Terraform, kind, Helm, kubectl, and cluster capabilities must be
  available together before `make cluster-up` is meaningful.
- GitHub-hosted CI and deployment workflow runs have not been observed locally;
  their success remains pending until a pull request or push to `main` is run
  and checked in GitHub Actions.
- Kind is local and has no LoadBalancer implementation, so Envoy access uses
  port-forwarding rather than direct host-port binding.
- The chart's development credentials and private-GHCR package access are
  environment/runner concerns, not application secrets and not suitable for
  a production deployment.

### Next steps

- Run `make cluster-up`, build/load local images, install the chart, run the
  smoke test, inspect route and pod readiness, then run `make cluster-down`.
- Open or update a pull request and inspect every CI matrix job before merging.
- Push to `main` only after verifying GHCR package visibility and workflow
  package permissions, then inspect the ephemeral kind deployment and uploaded
  diagnostics if it fails.
- Keep new infrastructure decisions in `docs/adr/` and update this file with
  exact command results when those gates are exercised.

## 2026-12-28 - Day 7 deploy and rollback

### Changes

- Added `make deploy`, backed by `scripts/deploy_local.py`. It invokes the
  existing `cluster-up`, `images-build`, `images-load`, and `shop-install`
  targets sequentially, then waits for all app Deployments and dependency
  StatefulSets, checks GatewayClass and HTTPRoute readiness, waits for the
  Envoy data-plane Service, forwards Envoy and Inventory, and runs the existing
  smoke script. Python owns polling and process cleanup for Windows/GNU Make
  compatibility.
- Local failures now report pod status, events, Gateway API resources, and
  available logs; the diagnostic printer redacts credentials and token-like
  fields. Port-forward processes are stopped in `finally` paths.
- Added `.github/workflows/rollback.yml` and `scripts/rollback.py`. Preflight
  checks the full SHA, service, main-branch ancestry, target and baseline GHCR
  images, and Alembic migration-file compatibility before cluster creation.
  The workflow installs current-main images, smoke tests, changes only the
  requested service with `--reuse-values`, verifies all app pod image tags,
  and smoke tests again. Optional previous-revision `helm rollback` is followed
  by another smoke test; no database downgrades are run.
- Added rollback validation tests, added `scripts/tests` to `make test`, and
  included scripts in `make lint` and `make format`.
- Added a dedicated `.github/workflows/ci.yml` scripts job running Ruff, mypy,
  and `scripts/tests` separately from the service test matrices.
- Increased RabbitMQ startup, liveness, and readiness probe timeouts to 5
  seconds. The first local deployment attempt showed the default 1-second exec
  probe timing out during cold startup and restarting RabbitMQ.
- Added ADR 0007 for the ephemeral image rollback demonstration and its
  migration-compatibility limits; updated the README with the local command and
  its observed result.

### Validation

- `.venv/Scripts/python.exe -m pytest services/gateway/tests -q`: 12 passed.
- `.venv/Scripts/python.exe -m pytest services/orders/tests -q`: 17 passed.
- `.venv/Scripts/python.exe -m pytest services/payments/tests -q`: 20 passed.
- `.venv/Scripts/python.exe -m pytest services/inventory/tests -q`: 17 passed.
- A hosted scripts CI run found `httpx` missing while mypy checked the
  `scripts/smoke.py` import; added `httpx>=0.27,<1` to the job's install step.
  The matching local dependency install completed with `httpx 0.29.0` already
  satisfied. The job's same Ruff check passed, mypy reported no issues in 7
  source files, and pytest passed all 14 script tests. Docker-backed service
  integration tests also ran; their output included non-failing
  Starlette/Alembic deprecation warnings.
- `.venv/Scripts/python.exe -m ruff check services scripts`: passed.
- `.venv/Scripts/mypy.exe --explicit-package-bases services/gateway/app
services/orders/app services/payments/app services/inventory/app scripts`:
  passed with no issues in 15 source files.
- `helm lint deploy/helm/shop -f deploy/helm/shop/values-dev.yaml`: passed;
  Helm emitted only the informational chart-icon recommendation.
- `helm template shop deploy/helm/shop --namespace shop
-f deploy/helm/shop/values-dev.yaml`: passed.
- `terraform -chdir=infra/terraform init -backend=false -lockfile=readonly`
  followed by `terraform -chdir=infra/terraform validate`: passed.
- GNU Make 3.81 `make -n deploy PYTHON=.venv/Scripts/python.exe`: passed.
- `.venv/Scripts/python.exe -m scripts.rollback check-helm`: passed with local
  Helm v4.3.3; upgrade `--reuse-values`/`--wait`/`--timeout` and rollback
  `--wait`/`--timeout` are available.
- `make deploy PYTHON=.venv/Scripts/python.exe`: passed on the rerun. The three
  kind nodes were Ready; all four Deployments and all three StatefulSets were
  ready; HTTPRoute `Accepted` and `ResolvedRefs` were `True`; the smoke check
  reported a paid order and widget stock 99.
- Repeated `make deploy PYTHON=.venv/Scripts/python.exe` on the existing cluster:
  passed again, and the final run upgraded release `shop` to revision 4, waited
  for all four app Deployments and three dependency StatefulSets, verified
  HTTPRoute conditions, and passed the smoke check, verifying repeat-run
  safety on an existing cluster.
- `make cluster-down`: Terraform output exceeded the terminal capture limit.
  Post-checks showed no resources from
  `terraform -chdir=infra/terraform state list`; `kind get clusters` reported
  `No kind clusters found`.
- Fresh-cluster `make deploy PYTHON=.venv/Scripts/python.exe` with a 600-second
  timeout passed: Helm installed `shop` at revision 1; all four Deployments and
  three StatefulSets rolled out; HTTPRoute `Accepted`/`ResolvedRefs` were true;
  smoke reported a paid order and widget stock 99.
- Verified `docs/architecture.md` and ADRs 0001-0003 exist with a Python
  `Path.is_file` check.

### Gate 1 status and remaining verification

- Local deployment now passes from a freshly created cluster after teardown;
  the new cluster remains running with fresh local stateful data.
- GitHub-hosted CI is now green on PR #2 for commit `5391b97`. A CI run on
  `main`, the deploy workflow, and the manual rollback workflow remain
  unverified, so Gate 1 is not fully verified yet.
- The first `make deploy` attempt was cut off by the terminal's 240-second
  limit while Helm was waiting. After inspecting the running chart, the
  RabbitMQ probe timeout was corrected and the deployment was rerun with a
  600-second command limit; that rerun passed.
- GitHub Actions runs with GHCR package access are still required to verify
  `deploy.yml` and the rollback demonstration end to end.

## 2026-12-28 - Scripts CI follow-up

### Changes and resolution

- GitHub Actions CI run `52246512928` on commit `89a7a63` failed in the scripts
  job because mypy could not find `httpx`, imported by `scripts/smoke.py`.
- Added `httpx>=0.27,<1` to the scripts job installation in commit `5391b97`
  (`Fix scripts CI HTTPX dependency`).

### Validation

- Ran the scripts-job dependency install locally:
  ```text
  .venv/Scripts/python.exe -m pip install "pytest>=8.3,<9" "httpx>=0.27,<1" "ruff==0.17.7" "mypy==2.5.0"
  ```
  It passed; dependencies were already satisfied, including `httpx 0.29.0`.
- `.venv/Scripts/python.exe -m ruff check scripts`: passed.
- `.venv/Scripts/python.exe -m mypy --explicit-package-bases scripts`: passed
  with no issues in 7 source files.
- `.venv/Scripts/python.exe -m pytest scripts/tests -q`: 14 passed.
- GitHub Actions CI run `52247848753` for PR #2 on `phase1-ci`, commit
  `5391b97`, completed successfully. All CI jobs passed, including the scripts
  Ruff, mypy, and pytest job. [Run details](https://github.com/Hareeswar17/sre-agent/actions/runs/52247848753).

### Remaining verification

- A CI run on `main`, the hosted deployment workflow, and the manual rollback
  workflow have not been observed. Gate 1 remains incomplete until deploy and
  rollback are exercised in GitHub Actions with GHCR access.

- CI and the first Deploy run passed on main.

## 2026-12-28 — Gate 1 status correction

Gate 1 is now verified: hosted CI, Deploy, and rollback passed on GitHub. This
supersedes the earlier pending/unverified statements in the historical entries
above. Current evidence links and the Phase 2, Day 8 next task are maintained
in [docs/STATUS.md](./docs/STATUS.md). The documentation pass verified
referenced paths and Make targets and ran `git diff --check`; it did not rerun
application or infrastructure acceptance commands.

## 2026-12-29 — Phase 2 Day 8 monitoring

### Changes

- Added Terraform-managed kube-prometheus-stack 94.6.0, Grafana dashboard
  ConfigMaps, opt-in ServiceMonitors, RabbitMQ detailed metrics scraping, and
  Payments consumer counters.
- Added the service RED and resources/queues dashboards, bounded load and
  Prometheus verification scripts, corresponding tests, Make targets, ADR 0008,
  and deployment documentation.
- Fixed Windows environment-key casing: the Grafana password guard reads from
  `os.environ.get()`, and subprocess environments replace case variants of the
  copied variable with the exact `TF_VAR_grafana_admin_password` name. No
  password value was written to notes or logged.
- The implementation was pushed on `phase-2-day-8-monitoring` as `4988e1d`
  (`Add Day 8 monitoring and metrics`). The end-session STATUS entry was pushed
  separately as `1934a88` (`Record Day 8 session handoff`).

### Validation

- `terraform fmt -check -recursive infra/terraform` and
  `terraform -chdir=infra/terraform validate` passed.
- Helm lint passed with monitoring enabled and disabled; chart rendering passed
  for both modes. The kube-prometheus-stack 94.6.0 chart rendered with the
  checked-in values.
- Separate service unit tests passed: Gateway 11, Orders 15, Payments 24, and
  Inventory 15. After the Windows environment fix,
  `.venv/Scripts/python.exe -m pytest scripts/tests -q` passed: 30 tests.
- Ruff passed for `services scripts`; mypy passed for the four service packages
  and scripts. `git diff --check` passed.
- `make verify-monitoring PYTHON=.venv/Scripts/python.exe` passed with the
  observed output: all active targets UP and required shop metrics present.
- The owner reported completing the five-minute `make load` run and reviewing
  both Grafana dashboards. The load status-code counts and individual panel
  readings were not provided in this session.

### Remaining verification

- The full `make test PYTHON=.venv/Scripts/python.exe` suite did not complete:
  an Orders integration attempt observed a pending order after an event-applied
  log, its isolated retry passed, and a later full run stopped because RabbitMQ
  did not become ready. Full integration coverage remains unverified.
- Hosted CI and rollback workflows were not rerun for Day 8. The user confirmed
  the local load and dashboard review; no raw load summary or visual findings
  were captured here.

## 2026-12-29 — Orders integration CI race

### Failure and fix

- The user supplied a GitHub Actions failure for
  `test_payment_failed_delivery_creates_release_outbox_row`: the test read
  `pending` after the handler logged `payment_failed` and the outbox update.
- The poll read order status and the release outbox in separate PostgreSQL
  `READ COMMITTED` statements, then stopped when any release payload appeared.
  The consumer commit could land between those statements, producing a mixed
  observation of the old order status and the newly committed release event.
- The test now matches the release payload to its seeded `order_id` and continues
  polling until both `payment_failed` and that matching event are visible. The
  Orders application transaction behavior was not changed.

### Validation

- `.venv/Scripts/python.exe -m pytest services/orders/tests/integration -m integration -rs`:
  2 passed, 6 warnings (20.24 seconds).
- The specific failed test was run twice more: each run passed (1 passed, 1
  deselected; 14.36 and 13.63 seconds).
- `.venv/Scripts/python.exe -m pytest services/orders/tests -m "not integration" -q`:
  15 passed, 2 deselected, 11 warnings.
- Ruff passed for `services/orders`; mypy passed for
  `services/orders/app` (2 source files); `git diff --check` passed.

### Remaining verification

- The supplied GitHub Actions run used Python 3.11 on Linux. These reruns used
  Windows with Python 3.12.7, so the hosted CI rerun after this test fix remains
  unverified.
