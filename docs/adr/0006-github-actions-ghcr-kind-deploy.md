# ADR 0006: GitHub Actions CI and GHCR deployment

## Status

Accepted

## Context

Day 6 requires CI checks for application code, service integration behavior,
Helm, Terraform, and container builds, followed by deployment verification on
pushes to `main`. The existing Terraform configuration pins Envoy Gateway
v1.10.1, and the shop chart uses configurable image repositories and tags.
GHCR packages may be private, so workloads in the ephemeral kind cluster need
registry credentials without adding credentials to the chart or repository.

## Decision

Run CI on pull requests and pushes to `main` with read-only repository
permissions, and pin every directly used GitHub Action to a full commit SHA.
On pushes to `main`, build and push each service image to GHCR tagged only with
the commit SHA. Use job-scoped `GITHUB_TOKEN` permissions: package write for
publishing and package read for deployment.

Deploy to an ephemeral kind cluster using the pinned kind/Kubernetes versions.
Install Envoy Gateway v1.10.1 from the same OCI chart version used by Terraform
before installing the shop chart. Create a namespace-scoped `ghcr-pull` secret
from the runner's Docker login config and configure the chart's optional
`imagePullSecrets` value. Port-forward the Envoy data-plane Service and
Inventory Service, then run `scripts/smoke.py`. On failure, upload pod logs and
Kubernetes events as a short-lived workflow artifact.

## Consequences

Private GHCR packages must grant the repository's GitHub Actions workflow
access in package settings. Registry credentials exist only in the workflow
runner and the temporary cluster secret. GitHub-hosted CI results must be
observed before marking the Day 6 acceptance gate complete; local validation
does not establish that a workflow passed on GitHub.
