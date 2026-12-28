# Architecture Decision Records

| Number | Status | Decision | Read this when touching ... |
|---|---|---|---|
| [0001](0001-tech-stack.md) | Accepted | Use the Python/FastAPI, SQLAlchemy, PostgreSQL, RabbitMQ, Prometheus client, and structured-logging stack. | Service dependencies, configuration, or runtime stack |
| [0002](0002-day-two-state-and-events.md) | Accepted | Keep inventory state in PostgreSQL, use Redis as a read-through cache, and carry service events through RabbitMQ. | Inventory persistence or service event integration |
| [0003](0003-reliability-and-idempotency.md) | Accepted | Use database uniqueness and transactional outboxes for idempotency and retryable work; Redis is not the correctness authority. | Outboxes, duplicate events, compensation, retries, or error metrics |
| [0004](0004-single-replica-helm-chart.md) | Accepted | Keep application workloads single-replica by default; Orders, Payments, and Inventory use `Recreate`. | Helm replicas, rollout strategy, migrations, or outbox publishers |
| [0005](0005-kind-terraform-workflow.md) | Accepted | Manage the local kind cluster and Envoy Gateway with Terraform; install the shop chart separately after loading images. | Local Kubernetes, Terraform, Gateway API, or cluster lifecycle |
| [0006](0006-github-actions-ghcr-kind-deploy.md) | Accepted | Run pinned GitHub Actions checks and deploy SHA-tagged GHCR images to ephemeral kind. | CI, image publishing, registry access, or hosted deployment |
| [0007](0007-ephemeral-image-rollback.md) | Accepted | Demonstrate guarded image rollback on an ephemeral cluster without database downgrades. | Rollback workflow, migration compatibility, or recovery limits |
