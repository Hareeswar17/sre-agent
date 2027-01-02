# Project Status

Updated: 2027-01-02

## Now

- Phase 2, Day 9 — Loki/Alloy are deployed and the owner manually confirmed
  request-ID logs from all four services in Grafana. The automated
  `make verify-logs` now passes using the request ID returned by the gateway.
- Phase 1 is complete; Gate 1 is verified.
- Hosted CI, Deploy, and rollback passed per owner confirmation; links below.

## Tasks — current phase only (Phase 2, Day 9)

- [done] Pin community Loki and Grafana Alloy Helm releases in Terraform and
  configure retention, read-only collection, parsing, redaction, and bounded
  labels.
- [done] Provision the Loki datasource and log dashboard through the existing
  Grafana chart-values and labeled ConfigMap mechanisms.
- [done] Add request-log field checks, async mixed load generation,
  `verify-logs`, focused tests, Make targets, ADR, and deployment documentation.
- [done] Run unit/integration tests (115 total), lint/type checks, chart
  render/lint, Terraform validation, default load, and Prometheus verification.
- [done] Apply Loki/Alloy and manually confirm one request ID appears for
  gateway, inventory, orders, and payments in Grafana.
- [done] Pass live `make verify-logs`; query with the effective request ID
  returned by the gateway because Envoy replaces the inbound ID.

## Verified

- 2027-01-02 — With the Terraform kubeconfig, Grafana and Prometheus were
  running in `monitoring`; Grafana `/api/health` returned `database: ok`.
  `make verify-monitoring PYTHON=.venv/Scripts/python.exe` reported
  `Monitoring verified: all targets UP and required shop metrics present`.
- 2027-01-02 — Loki chart `22.6.0` (app `3.7.11`) and Alloy chart `1.17.0`
  (app `v1.23.0`) were confirmed from their configured repositories. Helm lint
  and template succeeded for both pinned charts; kube-prometheus-stack `94.6.0`
  rendered with the Loki datasource values. The Alloy `fmt --test` check passed.
- 2027-01-02 — `terraform fmt -check -recursive infra/terraform` and
  `terraform -chdir=infra/terraform validate` passed with the new resources.
- 2027-01-02 — `make images-build images-load shop-install` passed using the
  existing kind cluster and repository kubeconfig; shop release revision 4 was
  deployed. This did not apply the new Loki or Alloy Terraform releases.
- 2027-01-02 — `make test PYTHON=.venv/Scripts/python.exe` passed: gateway 12,
  Orders 17, Payments 26, Inventory 17, scripts 43 (115 total, including the
  service integration tests). `make lint` passed Ruff and mypy.
- 2027-01-02 — `make load` passed after a five-minute run: 300 order API
  requests, 143 GET and 157 POST, HTTP 200=143 and 201=157, 0 errors, achieved
  1.00 RPS, p50 28.36 ms, p95 160.00 ms, p99 250.78 ms. An earlier run exposed
  a missing order request body; the payload was added and both focused tests and
  the final live run passed.
- 2027-01-02 — A short live load smoke run passed (10 requests, 7 POST and 3 GET,
  all HTTP 200/201, 0 errors). Service request-log tests confirm service,
  request_id, level, event, and timestamp for all four services.
- 2027-01-02 — Grafana dashboard search returned HTTP 401 without
  authentication; this session could not independently verify the Day 8
  dashboard's visual data display.
- 2027-01-02 — An initial `make cluster-up` stopped at the password preflight
  because `TF_VAR_grafana_admin_password` was unset; Terraform made no changes
  on that attempt. After deployment, live checks showed all shop pods Ready,
  Loki and Alloy Ready, Loki labels for the four application services, and zero
  Alloy write retries or dropped entries.
- 2027-01-02 — The first post-deployment `make verify-logs` created an order but
  timed out because Envoy replaced the inbound request ID with its own UUID.
  The verifier now uses the `X-Request-ID` returned by the gateway; the final
  live run passed with logs from gateway, inventory, orders, and payments.
  Script tests cover the rewritten-ID case, setup/order failures, polling,
  missing-service reporting, and port-forward cleanup.
- 2027-01-02 — After the verifier fix, `make verify-logs
  PYTHON=.venv/Scripts/python.exe` passed. `make lint` passed Ruff and mypy;
  all 43 scripts tests passed.
- 2027-01-02 — The Inventory PostgreSQL concurrency test retains all 30
  reservation attempts and assertions while limiting simultaneous test callers
  to 10. The focused test passed three consecutive runs, then
  `make test PYTHON=.venv/Scripts/python.exe` passed all 115 tests. Ruff on the
  changed test and `git diff --check` passed. The original Windows `WinError 64`
  occurred while asyncpg opened a PostgreSQL connection; its underlying trigger
  was not conclusively identified.
- 2026-12-29 — Pre-Day-8 baseline `make deploy PYTHON=.venv/Scripts/python.exe`
  passed after Docker Engine was started. Terraform reported no infrastructure
  changes; images built and loaded; the shop release upgraded; app and stateful
  workloads rolled out; the route was accepted/resolved; smoke passed with the
  order paid and widget stock at 99. This was before the Day 8 monitoring code.
- 2026-12-29 — `kubectl --kubeconfig=infra/terraform/.terraform/kubeconfig exec
-n shop shop-rabbitmq-0 -- rabbitmq-plugins list` showed
  `rabbitmq_prometheus` enabled and running (`[E*]`).
- 2026-12-29 — `helm show chart` confirmed kube-prometheus-stack version
  `94.6.0` from the Prometheus Community repository.
- 2026-12-29 — `terraform fmt -check -recursive infra/terraform` and
  `terraform -chdir=infra/terraform validate` passed.
- 2026-12-29 — Shop Helm lint passed with monitoring off and on; full chart
  rendering passed with monitoring off and the opt-in render produced the four
  app ServiceMonitors plus RabbitMQ. KPS 94.6.0 rendered successfully with
  `deploy/monitoring/kps-values.yaml`.
- 2026-12-29 — Ruff passed for `services scripts`; mypy passed for all four
  service app packages and `scripts`.
- 2026-12-29 — Separate unit test runs passed: gateway 11, Orders 15, Payments
  24, Inventory 15, and scripts 25. The Payments suite includes outcome labels,
  processing/dead-letter failures, and redelivery after an uncertain ack.
- 2026-12-29 — The isolated Orders RabbitMQ integration test passed on retry
  (1 passed). `git diff --check` passed before this status update.
- 2026-12-29 — With Docker Desktop running, the first post-change deploy attempt
  hit the missing-password guard, then spent the 20-minute command limit in
  unbounded Kubernetes log diagnostics. The deploy wrapper now exits at its
  password preflight, and diagnostics have per-command plus 120-second total
  deadlines and 100-line log tails. A retry of
  `make deploy PYTHON=.venv/Scripts/python.exe` returned
  immediately with the documented error and did not print a password or start
  cluster operations.
- 2026-12-29 — The updated monitoring/deploy diagnostic tests passed (28 script
  tests); Ruff and mypy passed for the changed scripts.
- 2026-12-29 — Fixed Windows casing for the Grafana Terraform variable: the guard
  reads from `os.environ`, and subprocess environments replace the upper-case
  copied key with the exact Terraform variable name. After this fix, all 30
  `scripts/tests` passed; Ruff and mypy passed.
- 2026-12-29 — `make verify-monitoring PYTHON=.venv/Scripts/python.exe` passed:
  all active targets were UP and required shop metrics were present.
- 2026-12-29 — The user supplied a GitHub Actions failure for the Orders
  payment-failed integration test: it observed `pending` after the consumer logged
  the applied event. The test used separate `READ COMMITTED` queries and stopped
  when the outbox row appeared; it now waits for both the failed status and the
  matching order's release event.
- 2026-12-29 — After that test fix, the Orders integration file passed locally
  (2 passed); the specific test passed in two additional runs. Orders unit tests
  passed (15); Ruff and mypy passed for Orders.
- 2026-12-29 — Owner reports CI and Deploy passed after fix commit `dad3630`:
  [CI run](https://github.com/Hareeswar17/sre-agent/actions/runs/52487580395),
  [Deploy run](https://github.com/Hareeswar17/sre-agent/actions/runs/52487580386).
  The run logs were not independently inspected in this session.
- 2026-12-29 — Day 8 changes were committed as `4988e1d` on
  `phase-2-day-8-monitoring` and pushed to `origin`; the worktree was clean after
  the push. This end-session record is a separate documentation-only change.
- 2026-12-29 — Owner confirmed the five-minute load run and visual review of both
  dashboards. Load status-code counts and detailed panel observations were not
  provided in this session.
- 2026-12-28 — GitHub Actions CI, Deploy, and rollback passed per owner
  confirmation. Supplied run links:
  - https://github.com/Hareeswar17/sre-agent/actions/runs/52253186674
  - https://github.com/Hareeswar17/sre-agent/actions/runs/52270443902
  - https://github.com/Hareeswar17/sre-agent/actions/runs/52253186645

## Unverified and known problems

- The original Inventory `WinError 64` was an intermittent Windows socket reset
  during asyncpg connection establishment. The concurrency test was bounded and
  the focused test passed three consecutive runs plus the full 115-test suite;
  the original reset's underlying trigger remains unverified.
- The Day 8 Prometheus targets and required metrics are UP, but Grafana dashboard
  panels were not visually inspected in this session; unauthenticated dashboard
  search returned HTTP 401.
- A prior post-change `make deploy` in the agent shell stopped at the password
  preflight before the Windows casing fix. The owner subsequently completed the
  deployment workflow; the passing deploy recorded above remains the pre-Day-8
  baseline.
- The owner reports CI and Deploy passed after `dad3630`; links are listed above
  but the run logs were not independently inspected. Rollback workflows were not
  rerun; their chart installs continue using the default
  `monitoring.enabled: false` path.
- `PROJECT_PLAN.md` still has unchecked Phase 1/Gate 1 boxes and an unrelated
  Day 2 Redis-idempotency claim that conflicts with code and ADR 0003.

## Open decisions

- MCP Python SDK version: not selected or pinned.
- Approval defaults for non-production auto-approval and card-bound rollback
  tokens remain proposals in `.github/copilot-instructions.md`.

## Next

Day 9 is complete. Day 10 alerting was not started. Keep
`TF_VAR_grafana_admin_password` available for `make cluster-down`.
