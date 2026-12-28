# Project Status

Updated: 2026-12-28

## Now

- Phase 2, Day 8 — Metrics and dashboards.
- Phase 1 is complete; Gate 1 is verified.
- Hosted CI, Deploy, and rollback passed per owner confirmation; links below.

## Tasks — current phase only (Phase 2, Day 8)

- [todo] Add kube-prometheus-stack through Terraform in `monitoring`.
- [todo] Add ServiceMonitors for all four services.
- [todo] Add Grafana dashboards for service RED metrics, pod resources,
  restarts, and RabbitMQ queue depth.

## Verified

- 2026-12-28 — `make deploy PYTHON=.venv/Scripts/python.exe`: passed on a
  fresh kind cluster; all workloads and route were ready; smoke passed.
  Recorded in `DEVELOPMENT_NOTES.md`.
- 2026-12-28 — GitHub Actions CI, Deploy, and rollback passed per owner
  confirmation. Supplied run links:
  - https://github.com/Hareeswar17/sre-agent/actions/runs/52253186674
  - https://github.com/Hareeswar17/sre-agent/actions/runs/52270443902
  - https://github.com/Hareeswar17/sre-agent/actions/runs/52253186645
- 2026-12-28 — At audit start, `git status --short --branch` showed a clean
  `docs/project-memory` branch (before these documentation edits).
- 2026-12-28 — Referenced paths and Make targets in these updated docs
  verified; `git diff --check` passed.

## Unverified and known problems

- Day 8 is not implemented or runtime-verified. No monitoring stack,
  ServiceMonitors, dashboards, or single-command monitoring acceptance check
  is currently present.
- `PROJECT_PLAN.md` still has unchecked Gate 1/Phase 1 boxes and its Day 2
  Redis-idempotency claim conflicts with the code and ADR 0003; it was not
  changed in this documentation pass.
- The Gate 1 run links above are owner-supplied; they were not independently
  queried during this documentation pass.

## Open decisions

- Promtail replacement: Grafana Alloy is proposed in project guidance, not
  accepted. Ask before choosing or recording an ADR.
- MCP Python SDK version: not selected or pinned.
- Approval defaults for non-production auto-approval and card-bound rollback
  tokens remain proposals in `.github/copilot-instructions.md`.

## Next session

- Task: Phase 2, Day 8 — implement metrics and dashboards.
- Read `PROJECT_PLAN.md` Day 8 only, `infra/terraform/main.tf`,
  `infra/terraform/.terraform.lock.hcl`,
  `deploy/helm/shop/templates/apps.yaml`, `Makefile`, and
  `docs/architecture.md` after reading this file and `docs/adr/README.md`.
- Acceptance command: `make cluster-up`; then verify all Prometheus targets
  are UP and dashboards show live data after traffic is generated. A dedicated
  one-command check is not present yet; define it during Day 8.
