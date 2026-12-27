---
name: advanced-testing
description: Design and implement meaningful pytest coverage for SRE-Agent, including unit, integration, contract, end-to-end, failure-injection, concurrency, security, and regression tests. Use whenever adding or changing behavior, especially queues, agents, MCP tools, approvals, recovery, and distributed workflows.
---

# Advanced testing for SRE-Agent

Tests must demonstrate behavior, not merely execute lines. For every important requirement, identify the observable outcome and at least one failure case.

## Test design process

1. Read the implementation and its public contracts.
2. Derive test cases from acceptance criteria and state transitions.
3. Identify boundaries: HTTP, database, Redis, RabbitMQ, Kubernetes, MCP, LLM, Slack, and external APIs.
4. Separate deterministic unit tests from integration and end-to-end tests.
5. Add regression coverage for every defect found during implementation or review.
6. Ensure tests fail for the bug they are intended to prevent.

## Test layers

### Unit tests
Use for pure logic and isolated components:
- Validation, normalization, risk classification, policy decisions.
- Alert fingerprinting and deduplication-window calculations.
- Retry/backoff decisions and state transitions.
- Hypothesis/result schema validation.
- RAG ranking/fusion calculations and evaluation metrics.
- Approval token binding and expiry checks.
- Audit hash-chain verification.

Mock at external boundaries, not internal logic whose behavior the test is meant to verify.

### Integration tests
Use real or containerized dependencies where semantics matter:
- PostgreSQL transactions, constraints, and migrations.
- Redis TTL, atomic operations, locks, and idempotency.
- RabbitMQ routing, acknowledgements, redelivery, dead-lettering, and reconnect behavior.
- FastAPI routes using `httpx`.
- MCP server/client schemas and tool behavior.
- Qdrant persistence and retrieval metadata filters.

Mocks are not sufficient evidence for database isolation, broker delivery semantics, Redis atomicity, or Kubernetes API behavior.

### Contract tests
Verify:
- API request/response schemas and error status codes.
- Event names, payload schemas, versioning, and required headers.
- MCP tool names, descriptions, input schemas, output schemas, and error shapes.
- Service-to-service expectations and correlation IDs.

### End-to-end tests
Exercise meaningful flows such as:
- Alert webhook -> deduplication -> evidence collection -> diagnosis.
- Diagnosis -> remediation plan -> policy decision -> approval -> execution.
- Execution -> recovery verification -> rollback/escalation if verification fails.
- Incident completion -> audit record and postmortem.

Keep a small deterministic E2E suite for CI; run broader chaos/evaluation suites separately.

## Failure and edge-case checklist

Choose cases relevant to the changed component:

### HTTP and webhook
- Malformed payload, missing fields, unknown alert, duplicate delivery.
- Client disconnect, upstream timeout, retry, partial response.
- Reused request ID versus generated request ID.
- Authentication/signature failure if configured.

### PostgreSQL and persistence
- Transaction rollback after an intermediate failure.
- Constraint violation and concurrent updates.
- Migration from the previous schema.
- Connection loss and transaction retry boundaries.
- No partial durable state after failed operations.

### Redis
- Key expiry, missing key, stale value, concurrent updates.
- Redis unavailable or timeout.
- Atomicity of deduplication/idempotency operations.
- Recovery after reconnect.

### RabbitMQ
- Consumer crash before processing, during processing, and after durable commit but before ack.
- Redelivery and duplicate message.
- Poison message and dead-letter behavior.
- Broker unavailable, reconnect, backpressure, and shutdown.
- Ensure acknowledgement timing matches the durable processing guarantee.

### Kubernetes and remediation
- Resource missing, API timeout, forbidden response, conflict, stale resource version.
- Target outside allowed namespace or allowlist.
- Replica limit and blast-radius violation.
- Repeated action, cooldown violation, concurrent remediation.
- Partial execution and uncertain outcome.

### Agent and LLM
- Invalid structured output, timeout, rate limit, malformed tool result.
- Empty, contradictory, stale, or low-quality evidence.
- Low confidence and insufficient evidence.
- Tool-call budget exhausted and node timeout.
- Repeated graph execution, checkpoint/resume, duplicate alert.
- LLM proposes a forbidden action; policy engine must still block it.

### Approval and audit
- Expired, replayed, consumed, mismatched, or tampered approval.
- Approval for action A cannot authorize action B or changed parameters.
- Slack timeout, duplicate interaction, user not authorized.
- Audit append failure, tampered previous hash, concurrent append.
- No write action occurs when approval or audit prerequisites fail.

### RAG
- Empty corpus, duplicate documents, malformed front matter, long sections.
- Missing metadata, wrong service filter, distractor documents.
- Embedding/model configuration mismatch.
- Retrieval stage disabled for ablation.
- Correct source remains traceable in returned chunks.

## Concurrency and reliability

When state is shared or work can overlap, test:
- Two identical webhook requests arriving simultaneously.
- Two consumers receiving duplicate events.
- Two approval callbacks racing.
- Two remediation requests targeting the same resource.
- Retry overlapping with original request.
- Lock expiry while work is still running.

Assert final durable state and side effects, not just return values.

## Chaos scenario tests

The project defines 15 repeatable failure scenarios with ground truth. A scenario test should:
1. Verify the baseline is healthy.
2. Inject exactly one defined failure.
3. Wait using bounded polling, not arbitrary long sleeps.
4. Confirm the expected alert/evidence/diagnosis/remediation behavior.
5. Record observed results.
6. Restore the environment in `finally`/fixture teardown.
7. Verify the system returned to baseline.

Do not let one scenario contaminate another. Record scenario IDs and run IDs.

## Quality requirements

- Use pytest and pytest-asyncio conventions already in the repo.
- Prefer fixtures with clear ownership and cleanup.
- Avoid time-dependent flakiness; freeze or inject clocks where useful.
- Avoid sleeps where events, polling with deadlines, or synchronization primitives work.
- Assert meaningful fields and side effects, not only status code or non-null output.
- Test both expected exceptions and the resulting safe state.
- Keep test names descriptive and failure messages actionable.
- Do not weaken assertions to accommodate incorrect behavior.

## Regression rule

Whenever a reviewer, test, or production-like run finds a bug:
1. Reproduce it with the smallest failing test.
2. Fix the implementation.
3. Keep the regression test.
4. Add the underlying failure pattern to this checklist if it is broadly reusable.

## Reporting

Report test layers run, exact commands, pass/fail counts, skipped tests, and known untested cases. Clearly distinguish mocked tests from tests using real dependencies.
