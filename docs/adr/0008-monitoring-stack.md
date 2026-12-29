# ADR 0008: Local Prometheus and Grafana monitoring

## Status

Accepted

## Context

Day 8 adds service RED metrics, Kubernetes resource and queue dashboards to the
local kind environment. The shop chart is also installed by CI and rollback
workflows that do not install Prometheus Operator CRDs. Grafana requires an
administrator credential, while dashboards must preserve Grafana's literal
`{{ }}` template expressions.

## Decision

Install `kube-prometheus-stack` chart version 94.6.0 through Terraform in the
`monitoring` namespace. Keep the pinned Helm provider 2.17.0. Terraform creates
the Grafana admin Secret from the required, sensitive
`TF_VAR_grafana_admin_password` variable and configures Grafana to consume it
through `admin.existingSecret`. The secret value is still stored in local
Terraform state; state must remain private and uncommitted.

Add ServiceMonitor templates to the shop chart behind
`monitoring.enabled: false`. Only `make shop-install` supplies the monitoring
override, so CI and rollback continue rendering/installing the chart without
ServiceMonitor CRDs. ServiceMonitors map the bounded service `component` label
to metric label `service`.

Disable kube-controller-manager, kube-scheduler, etcd, and kube-proxy scrapes,
which are not reliably reachable as targets in kind. Use a 15-second scrape
interval and 24-hour Prometheus retention. Do not add custom Prometheus rules
or Alertmanager routes in this phase.

Keep Grafana dashboards as JSON in the repository and load each file into a
Terraform-managed ConfigMap labeled `grafana_dashboard: "1"`. This avoids Helm
rendering Grafana's `{{ }}` expressions. Scrape RabbitMQ's detailed queue
metrics endpoint for ready, unacknowledged, and consumer counts.

## Consequences

The local cluster needs the Grafana password environment variable before
`make cluster-up`, `make deploy`, and `make cluster-down`. The password must not
be committed or printed; local Terraform state contains it. Local chart installs
create ServiceMonitors only after kube-prometheus-stack has installed the CRDs.
CI and rollback remain independent of those CRDs because the chart default is
off. Payment counters are in-memory telemetry, not the payment source of truth:
the database commit happens before the processed counter and message ack. A
crash before the counter or ack can result in a redelivered event counted as a
duplicate; a crash after the counter but before ack can count both the original
outcome and the duplicate. Database uniqueness and the transactional outbox keep
the payment effect idempotent across those crash windows. The dashboard
ConfigMaps and monitoring release are Terraform-managed and are removed with
the local cluster.
