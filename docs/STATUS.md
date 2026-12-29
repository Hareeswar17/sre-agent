# Project Status

Updated: 2026-12-29

## Now

- Phase 2, Day 8 — monitoring targets and required metrics are verified; owner
  reports the load run and visual dashboard review are complete. An Orders CI
  integration-test race has a local test-only fix; hosted rerun is pending.
- Phase 1 is complete; Gate 1 is verified.
- Hosted CI, Deploy, and rollback passed per owner confirmation; links below.

## Tasks — current phase only (Phase 2, Day 8)

- [done] Add kube-prometheus-stack through Terraform in `monitoring`, with a
  sensitive Grafana password variable and Terraform-managed dashboard ConfigMaps.
- [done] Add opt-in ServiceMonitors for the four services and RabbitMQ; keep
  monitoring disabled by default for CI/rollback chart installs.
- [done] Add Payments consumer metrics, bounded load and Prometheus verification
  scripts, tests, Make targets, ADR, and deployment documentation.
- [done] Apply the monitoring stack, run the five-minute load and Prometheus
  verification, and inspect both Grafana dashboards (owner-confirmed; verifier
  output observed in this session).

## Verified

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

- Exact `make load` response-code counts and detailed panel readings were not
  captured here. The owner reports the five-minute load and visual dashboard
  review completed; the Prometheus target/metric verifier passed independently.
- A prior post-change `make deploy` in the agent shell stopped at the password
  preflight before the Windows casing fix. The owner subsequently completed the
  deployment workflow; the passing deploy recorded above remains the pre-Day-8
  baseline.
- `make test PYTHON=.venv/Scripts/python.exe` did not complete successfully:
  a prior Orders integration attempt observed `pending` after an event-application
  log, and a later full run stopped when RabbitMQ did not become ready. The
  changed Orders integration file now passes locally, but the full integration
  suite remains unverified.
- The owner reports visually checking both dashboards; detailed panel readings
  were not provided in this session.
- Hosted CI has not been rerun after the Orders integration test fix; local
  validation used Windows/Python 3.12, while the reported failure was Linux/
  Python 3.11. Rollback workflows were not rerun; their chart installs continue
  using the default `monitoring.enabled: false` path.
- `PROJECT_PLAN.md` still has unchecked Gate 1/Phase 1 boxes and its Day 2
  Redis-idempotency claim conflicts with the code and ADR 0003; it was not
  changed in this task.

## Open decisions

- Promtail replacement: Grafana Alloy is proposed in project guidance, not
  accepted. Ask before choosing or recording an ADR.
- MCP Python SDK version: not selected or pinned.
- Approval defaults for non-production auto-approval and card-bound rollback
  tokens remain proposals in `.github/copilot-instructions.md`.

## Next

Day 8 monitoring checks are complete per owner report, and the Prometheus
verifier passed. Push the local Orders integration-test fix and rerun the Linux
CI integration job before declaring that failure resolved. Keep
`TF_VAR_grafana_admin_password` available for `make cluster-down`.
