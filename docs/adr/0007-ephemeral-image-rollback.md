# ADR 0007: Ephemeral image rollback demonstration

## Status

Accepted

## Context

Day 7 requires a manually triggered rollback workflow and a local one-command
kind deployment. The existing shop chart uses one Helm release (`shop`) in the
`shop` namespace, and CI publishes each service image to GHCR with the full Git
SHA as its tag. Services run Alembic migrations at startup; changing only an
application image must not cause the rollback workflow to downgrade a database.

## Decision

The rollback workflow runs only on an ephemeral kind cluster. Before creating
the cluster, it validates that the requested full SHA is a commit on `main`,
that the requested service image and all current-main baseline images exist in
GHCR, and that the target service's `alembic/versions` tree contains every
migration file present at the baseline SHA. A failed check stops the workflow
before cluster creation.

The workflow installs the current-main image set and smoke tests it, then
upgrades only the selected service image using Helm `--reuse-values`. It verifies
the selected Deployment and its ready Pods use the target SHA and that the other
three services still use the baseline SHA, then smoke tests again. An optional
input invokes `helm rollback` to the previous Helm revision and repeats the
smoke test. The workflow never invokes `alembic downgrade`.

The local `make deploy` command reuses the existing Make targets in sequence and
runs readiness polling, HTTPRoute verification, port-forwards, smoke testing,
and failure diagnostics through Python so the same command works from Windows
PowerShell with GNU Make 3.81.

## Consequences and limits

- The workflow demonstrates image rollback behavior only; it is not a
  production rollback mechanism and does not preserve the ephemeral cluster.
- Comparing migration filenames catches removed migration files, not changed
  migration contents, incompatible schema changes, or data transformations.
  Older application code may still be incompatible with the baseline schema.
- The guard intentionally refuses a rollback if a target is missing a baseline
  migration. It does not reverse database changes. Persistent environments
  require an explicit expand/contract compatibility plan and a separately
  approved data recovery strategy.
- `helm rollback` affects the whole `shop` release revision. It is included only
  as a demonstration in this isolated cluster; the ordinary service rollback
  updates one service image and leaves the other service values unchanged.
- Local kind state and stateful data are separate from the GitHub Actions
  ephemeral cluster. `make cluster-down` destroys the local cluster and its
  workloads; it is not part of `make deploy`.
