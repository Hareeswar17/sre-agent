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

Configuration is supplied through environment variables. The local Compose
and development Helm configurations contain development-only credential
defaults; production credentials are not included. The services use
`DATABASE_URL`, `RABBITMQ_URL`, and `REDIS_URL` where applicable; payments also
supports `PAYMENT_LATENCY_MS` and `PAYMENT_FAILURE_RATE`.

Persistence and event contracts are documented in
[the architecture](docs/architecture.md); design decisions are indexed in the
[ADR index](docs/adr/README.md).

## Local Kubernetes with kind

The Day 5 Terraform configuration creates a local kind cluster named
`sre-agent` with one control-plane node, two worker nodes, and host mappings
for ports 80 and 443. Terraform also creates the `shop`, `monitoring`,
`agent`, and `envoy-gateway-system` namespaces, and installs Envoy Gateway
v1.10.1 with the Gateway API CRDs. The shop chart adds a GatewayClass, an HTTP
Gateway, and a route to the gateway Service. Local Terraform state and the
generated kubeconfig stay at ignored paths inside `infra/terraform`; commit
`infra/terraform/.terraform.lock.hcl` to pin provider selections.

From Windows PowerShell at the repository root, with Docker Desktop, Terraform,
kind, Helm, kubectl, GNU Make, and the project Python dependencies available,
run the complete local deployment with one command:

```powershell
make deploy PYTHON=.venv/Scripts/python.exe
```

The monitoring stack creates the Grafana admin Secret from the required
`TF_VAR_grafana_admin_password` environment variable. It has no default. Set it
in the same PowerShell session before `make cluster-up` or `make deploy`; the
password is stored in local Terraform state, so keep that state private and do
not commit or print it:

```powershell
$grafanaPassword = Read-Host -Prompt "Grafana admin password" -AsSecureString
$env:TF_VAR_grafana_admin_password = [System.Net.NetworkCredential]::new("", $grafanaPassword).Password
```

`make deploy` invokes `cluster-up`, `images-build`, `images-load`, and
`shop-install` in order. `cluster-up` installs kube-prometheus-stack and the
Grafana Secret through Terraform. `shop-install` supplies the local-only values
that enable ServiceMonitors; the chart default remains disabled for CI and
rollback, which do not install the monitoring CRDs. The Grafana sidecar loads
the Terraform-managed dashboard ConfigMaps. Terraform also installs pinned Loki
and Alloy charts. Alloy reads logs only in the `shop` and `agent` namespaces,
redacts credential values before shipping, and leaves request IDs in the log
content rather than Loki labels. Loki uses one filesystem-backed replica with
72-hour retention, so this setup is for local development rather than durable
production logging.

The deployment orchestration waits for all app Deployments and stateful
dependency StatefulSets, waits for the `shop-gateway` HTTPRoute to report
`Accepted=True` and `ResolvedRefs=True`, waits for the Envoy data-plane Service,
port-forwards Envoy to `localhost:8080` and Inventory to `localhost:8004`, and
runs `scripts/smoke.py`. Port-forwards are stopped even when readiness or smoke
testing fails. On failure, the command prints pod status, events, and available
pod logs and exits non-zero.

Run `make grafana` and `make prometheus` in separate terminals to port-forward
Grafana to `localhost:3000` and Prometheus to `localhost:9090`. Grafana's
username is `admin`; use the password set above. The Loki datasource and Logs
dashboard are provisioned automatically with the monitoring stack. To verify
request-ID log correlation, run `make verify-logs`; it starts and cleans up
port-forwards for Envoy, Inventory, and Loki, creates one uniquely identified
order, then waits up to 90 seconds for gateway, orders, inventory, and payments
logs. If interrupted after stock seeding, the SKU remains seeded; if the order
was accepted but Loki has not observed every service, the order remains and the
verification reports missing services rather than attempting a rollback.

For load generation, keep the Gateway and Inventory port-forwards described in
the [shop chart instructions](deploy/helm/shop/README.md) running, then run
`make load`. It defaults to 1 total order API request/second for 300 seconds,
with half the requests targeting order reads, concurrency 5, and a deterministic
workload seed. `LOAD_RPS`, `LOAD_DURATION`, `LOAD_CONCURRENCY`, `LOAD_SKU`,
`LOAD_READ_RATIO`, and `LOAD_SEED` can override those settings. The script seeds
the selected SKU before load and reports status counts, errors, achieved RPS,
and p50/p95/p99 latency. An interrupted run can leave seeded stock and any
already accepted orders in place; the order workflow's normal processing and
compensation behavior continues. With the Prometheus port-forward running,
`make verify-monitoring` waits up to two minutes for every active target, all
four service-labeled HTTP metrics, and the RabbitMQ detailed queue metrics.

Keep `TF_VAR_grafana_admin_password` set in the current session for
`make cluster-down` too. Terraform needs the required variable even when
planning destruction. `make cluster-down` destroys the local cluster and its
workloads and data.

Verified locally on 2026-12-28 with
`make deploy PYTHON=.venv/Scripts/python.exe`: all three kind nodes were Ready,
all four app Deployments and three stateful dependency StatefulSets rolled out,
the HTTPRoute reported `Accepted=True` and `ResolvedRefs=True`, and the smoke
test passed with the order paid and widget stock at 99. Current Gate 1 status
and GitHub Actions run links are maintained in [Project Status](docs/STATUS.md).

The local cluster remains running after a successful deploy; rerunning the
command reuses the Terraform/Helm deployment. `make cluster-down` destroys the
cluster and its workloads and data, so use it only when you intend to remove the
local environment.

### Ingress controller decision

The ingress-nginx project is retired and is not installed. The selected
replacement is Gateway API with Envoy Gateway v1.10.1; Envoy Gateway supports
the kind Kubernetes v1.37 node version used here. The other options considered
were:

| Option                                        | Benefits                                                                                     | Trade-offs                                                                                                |
| --------------------------------------------- | -------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| **Gateway API with Envoy Gateway (selected)** | Current Kubernetes routing API; supports richer route types and is a forward-looking choice. | Adds Gateway API CRDs and a controller; kind has no LoadBalancer, so access uses port-forwarding.         |
| Traefik                                       | Straightforward Helm-based setup for a local cluster and familiar Ingress resources.         | Traefik-specific annotations/configuration may be needed; not a drop-in for all ingress-nginx behavior.   |
| HAProxy Kubernetes Ingress Controller         | Mature proxy with strong traffic-control capabilities.                                       | More configuration than this local app currently needs and requires validating its Ingress compatibility. |
| No controller; use port-forward               | Lowest setup cost and sufficient for the current smoke test.                                 | No host-based routing through ports 80/443; not representative of an ingress deployment.                  |

The host ports 80/443 are mapped into kind, but this local setup does not bind
the generated Envoy Service directly to those ports. See
[ADR 0005](docs/adr/0005-kind-terraform-workflow.md) for the staged cluster,
local-state, and controller decisions. Because kind has no LoadBalancer
implementation, the Gateway's top-level `Programmed` condition reports
`AddressNotAssigned`; the listener is programmed and its HTTPRoute is
`Accepted`/`ResolvedRefs`. Use the route conditions and port-forward above for
local verification.

## GitHub Actions CI and deployment

`.github/workflows/ci.yml` runs Ruff, mypy, per-service unit and integration
test matrices, Helm lint/template checks, Terraform format/validation, and
Docker builds on pull requests and pushes to `main`. The deploy workflow builds
the four service images on pushes to `main`, tags them with the full Git SHA,
and deploys those tags to an ephemeral kind cluster before running the existing
smoke test through Envoy Gateway.

`.github/workflows/rollback.yml` is a manually dispatched, ephemeral rollback
demonstration. It accepts a service, a full commit SHA on `main`, and an option
to demonstrate `helm rollback`. Before cluster creation it verifies the target
and current-main GHCR images and blocks a target that lacks any baseline Alembic
migration; it never runs database downgrades. The workflow installs current-main
images, smoke tests, updates only the selected service with `--reuse-values`,
checks the deployed image tags, and smoke tests again. See
[ADR 0007](docs/adr/0007-ephemeral-image-rollback.md) for its limits. The
workflow definition and local validation tests are present. The current
hosted rollback result is recorded in [Project Status](docs/STATUS.md).

The deployment uses `GITHUB_TOKEN` with job-scoped `packages: write` for image
publishing and `packages: read` for deployment. If a GHCR package is private,
grant this repository's GitHub Actions access to that package in its package
settings. The workflow creates a namespace-scoped, temporary image pull secret
from the runner's GHCR login so kind can pull private images; it does not store
registry credentials in the chart or repository. See
[ADR 0006](docs/adr/0006-github-actions-ghcr-kind-deploy.md) for the workflow
and registry-access decisions.
