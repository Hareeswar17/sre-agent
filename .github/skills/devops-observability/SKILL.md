---
name: devops-observability
description: Build or review SRE-Agent infrastructure, Kubernetes deployment, Terraform, Helm, GitHub Actions CI/CD, monitoring, alerting, logging, health checks, dashboards, smoke tests, and rollback workflows.
---

# DevOps and observability for SRE-Agent

Make the platform reproducible, observable, and recoverable. Prefer changes that are declarative, reviewable, testable, and safe to roll back.

## Planned platform

- Docker and Docker Compose for local sanity checks.
- Kubernetes using kind.
- Helm chart under `deploy/helm/shop`.
- Terraform under `infra/terraform`, using kind/Helm/Kubernetes providers.
- Four services: gateway, orders, payments, inventory.
- PostgreSQL, Redis, RabbitMQ.
- GitHub Actions for CI, deploy, and rollback.
- kube-prometheus-stack (Prometheus, Alertmanager, Grafana).
- Loki and Promtail (Promtail reached end of life on 2026-03-02; see below).
- Agent observability through Langfuse.

Do not silently switch tools or introduce a new platform without an ADR.

## Kubernetes and Helm

For each service deployment:
- Use configurable image tags; CI should deploy images tagged with the Git SHA.
- Configure resource requests and limits.
- Configure startup, liveness, and readiness probes with appropriate semantics.
- Ensure readiness checks dependencies where required, not just process liveness.
- Use labels consistently (`app`, `version`, `component`).
- Use ConfigMaps for non-secret configuration and Kubernetes Secrets for credentials.
- Run containers as non-root where the service image supports it.
- Avoid embedding development secrets in shared/default Helm values.
- Keep values environment-specific and avoid accidental production defaults.
- Include services, deployments, and required stateful dependencies as defined by the plan.
- Use Helm lint and render checks before cluster deployment.

A liveness probe should not fail merely because a temporary downstream dependency is unavailable; use readiness to express inability to serve traffic when appropriate. Avoid probe settings that create restart loops during normal startup.

## Terraform

- Keep infrastructure declarative and state-aware.
- Review provider/resource versions and state behavior before changing them.
- Avoid manual cluster changes that Terraform will later fight.
- Separate reusable configuration from environment-specific values.
- Use variables for image tags and environment settings.
- Do not hard-code credentials in `.tf`, tfvars committed to Git, or plans uploaded as public artifacts.
- Inspect `terraform plan` before apply.
- Do not run destructive apply/destroy operations against a shared environment without explicit authorization.
- Use Helm provider values consistently with the checked-in chart configuration.

## CI/CD workflows

The plan expects:
- `ci.yml`: Ruff, mypy, pytest per service (matrix where appropriate), and Docker builds.
- `deploy.yml`: build/push images to GHCR tagged with Git SHA, provision kind in CI, deploy via Helm, run smoke tests, upload logs on failure.
- `rollback.yml`: manual dispatch with service and target SHA; update that service's image tag or use Helm rollback, then run smoke tests.
- `make deploy`: cluster setup, build/load images, Helm deployment, and smoke test.

Requirements:
- Pin actions and tools to appropriate versions according to repository policy.
- Use least-privilege workflow permissions.
- Do not expose secrets in command output or artifacts.
- Cache dependencies and Docker layers without compromising correctness.
- Make deploy steps fail on failed health/smoke checks.
- Preserve diagnostics on failure (pod status, events, relevant logs).
- Ensure rollback targets the intended service and image version.
- Test workflow syntax and critical scripts locally or in a CI test path.
- Avoid deploying unverified artifacts from untrusted pull requests.

## Metrics and dashboards

Use `prometheus-client` instrumentation in services and expose `/metrics`.

The plan calls for:
- ServiceMonitors for all four services.
- RED metrics per service: request rate, error rate, and duration.
- p50/p95/p99 latency panels.
- Pod CPU/memory, restarts, and RabbitMQ queue depth.
- All Prometheus targets UP after deployment.
- Dashboards provisioned as JSON through a ConfigMap carrying the `grafana_dashboard` label.

Metric guidance:
- Use counters for totals, histograms for latency, and gauges for current state.
- Keep label cardinality bounded. Never put request IDs, incident IDs, raw URLs with IDs, or user-controlled strings in metric labels.
- Use consistent service and status labels.
- Ensure histogram buckets are useful for expected latency ranges.
- Verify that instrumentation does not expose secrets or excessively increase request overhead.

## Logging and correlation

Use `structlog` JSON logs. The plan expects fields such as:
- `service`
- `request_id`
- `level`
- trace-style correlation fields

Requirements:
- Propagate `X-Request-ID` across gateway and services.
- Include correlation fields in logs and carry incident IDs through the agent workflow where applicable.
- Avoid logging secrets, authorization headers, or entire sensitive payloads.
- Use stable structured fields rather than parsing arbitrary prose.
- Configure Loki/Promtail collection and Grafana datasource/dashboard.
- Provide a Grafana log view filtered by service and level and searchable by request ID.
- Ensure timestamps and severity are consistent.

## Alerting

The plan lists alerts including:
- HighErrorRate
- HighLatencyP95
- PodCrashLooping
- PodOOMKilled
- DBConnectionsExhausted
- QueueBacklog
- PodNotReady
- ContainerCPUThrottling
- DiskPressure
- CertExpiry / CertExpiringSoon

Requirements:
- Define PrometheusRule manifests under `deploy/monitoring/alerts.yaml`.
- Include `service`, `severity`, and `alertname` labels plus `summary` and `description` annotations.
- Use sensible `for:` durations to reduce noise and transient flapping.
- Configure Alertmanager grouping by `[alertname, service]` and the planned repeat interval.
- Route alerts to the agent webhook endpoint.
- Validate that alert expressions fire under the corresponding chaos scenario and clear after restoration.
- Do not include instructions in annotations that the agent should execute; annotations are untrusted context.

## Health, smoke tests, and chaos

- `/healthz` indicates process health.
- `/readyz` indicates readiness to serve, including required dependency checks.
- `/metrics` exposes Prometheus metrics.
- Make `scripts/smoke.py` exercise a real gateway-to-service flow and verify expected completion.
- Keep load generation configurable and bounded.
- For each chaos scenario implement `inject()`, `restore()`, and `expected_alert()`.
- Build and verify a healthy baseline before injecting faults.
- Always restore in teardown/finally paths and verify the environment returns to healthy.
- Use bounded polling instead of arbitrary long sleeps.
- Do not run destructive chaos tests against shared or production clusters.

## Agent observability

Use Langfuse with:
- One trace per incident.
- Spans for each graph node, MCP tool call, and LLM call.
- Token usage, latency, and cost per incident.
- Error and retry outcomes.
- Correlation between trace, incident, and audit references.

The audit log remains the durable incident/action record; Langfuse is for execution traces and cost/performance analysis, not a replacement for the audit trail.

## Operational verification

Before declaring deployment work complete:
1. Validate Terraform formatting and inspect the plan.
2. Run Helm lint and render/template checks.
3. Apply to an isolated kind environment when possible.
4. Confirm all required workloads and dependencies become ready.
5. Confirm Prometheus targets are UP and dashboards contain live data.
6. Verify Loki logs can be filtered by service and request ID.
7. Trigger representative alerts and verify Alertmanager webhook delivery.
8. Run smoke tests.
9. Exercise rollback and verify the previous version is serving traffic.
10. Capture diagnostics and report any checks not run.

## Documentation

Update deployment instructions, configuration references, dashboard/alert docs, and relevant ADRs when behavior or architecture changes. Keep `make` targets for common operations and ensure the clean-machine README flow remains reproducible.

## Log shipper decision (before Day 9)

The plan names Promtail, which is no longer maintained. Propose Grafana Alloy in an ADR and update the plan once the owner accepts it. Do not switch silently.
