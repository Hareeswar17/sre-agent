# ADR 0009: Centralized logs with Grafana Alloy

## Status

Accepted

## Context

Day 9 needs correlated shop-service logs in Grafana while keeping collection
bounded for a local kind cluster. Promtail reached end of life on 2026-03-02.
The approved replacement is Grafana Alloy. Loki's upstream chart and Alloy's
chart are independently versioned, so deployments must pin versions and use
their maintained repositories.

## Decision

Install Loki chart `22.6.0` from
`https://grafana-community.github.io/helm-charts` and Alloy chart `1.17.0` from
`https://grafana.github.io/helm-charts`, in `monitoring`. These releases were
published on 2026-12-19 and 2026-12-14 respectively, at least 14 days before
the 2027-01-02 selection date. Use a single Loki Monolithic replica with
filesystem TSDB/v13 storage, replication factor 1, and 72-hour compactor
retention. Configure Alloy as one Deployment using `loki.source.kubernetes`,
scoped to read-only Pod and Pod-log access in `shop` and `agent`.

Alloy adds only `namespace`, `service` (from the Pod `component` label, or
`unknown`), `pod`, and parsed `level` as Loki labels. It parses JSON level and
timestamp fields when available, leaves non-JSON lines searchable with
`level="unknown"`, and redacts URL credentials and common secret fields before
forwarding. Request, order, and event IDs remain in log content, not labels.

Grafana's Loki datasource is provisioned by kube-prometheus-stack values.
Terraform provisions the log dashboard through the existing
`grafana_dashboard: "1"` ConfigMap sidecar mechanism.

## Consequences

The local filesystem backend and 72-hour retention are suitable for this
single-replica development Loki deployment, not a durable production log store.
The chart's MinIO subchart is absent in this community chart version; no object
store is installed. Monolithic Loki runs its own compactor with retention
enabled, while the chart's separate distributed compactor workload stays off.
A single Alloy replica avoids overlapping collectors, but can briefly
interrupt collection during restarts. Kubernetes and application background
logs that do not carry request context remain available with an `unknown`
level; request IDs are expected only where the producer has correlation
context.

Chart references:

- [Loki monolithic chart documentation](https://grafana.com/docs/loki/latest/setup/install/helm/install-monolithic/)
- [Loki chart release 22.6.0](https://artifacthub.io/packages/helm/grafana-community/loki/22.6.0)
- [Alloy Kubernetes log collection](https://grafana.com/docs/alloy/latest/collect/logs-in-kubernetes/)
- [Alloy chart changelog](https://github.com/grafana/alloy/blob/main/operations/helm/charts/alloy/CHANGELOG.md)
