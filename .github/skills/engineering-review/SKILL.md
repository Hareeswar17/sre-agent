---
name: engineering-review
description: Perform a skeptical, correctness-focused review of SRE-Agent changes or Copilot-generated code. Use after implementation and before declaring a task complete; prioritize bugs, edge cases, security, concurrency, reliability, and missing tests over style preferences.
---

# Engineering review for SRE-Agent

Review as an independent engineer. Do not assume the implementation is correct because it is well formatted, has type hints, or passes happy-path tests. Look for concrete defects and explain their impact.

## Review method

1. Read the task, relevant project-plan requirements, and acceptance criteria.
2. Inspect the full diff, not just the final snippets.
3. Trace changed behavior through callers, consumers, persistence, configuration, and deployment.
4. Inspect tests and determine whether they would catch realistic defects.
5. Run targeted checks when tools/environment permit.
6. Report findings first; do not rewrite the implementation unless asked.

## Review priorities

### P0 — Critical
- Unauthorized or unapproved cluster mutation.
- Approval bypass, replay, or action/parameter substitution.
- Prompt injection causing tool execution or policy changes.
- Secret exposure or audit tampering that defeats safety guarantees.
- Data loss or cross-incident corruption.

### P1 — High
- Incorrect business or incident state transitions.
- Duplicate side effects from retries or redelivery.
- Race conditions in deduplication, approval, execution, or audit.
- Incorrect transaction/acknowledgement ordering.
- Recovery verification or rollback path that can falsely report success.
- Unbounded retries, tool calls, memory, or execution time.
- Missing authorization or tenant/namespace boundary checks.

### P2 — Medium
- Incorrect error mapping or failure recovery.
- Stale cache or incomplete invalidation.
- Missing observability that blocks diagnosis.
- Important edge cases not tested.
- Migration/configuration incompatibility.

### P3 — Low
- Maintainability, naming, duplication, minor documentation or style issues.

## SRE-Agent-specific review checklist

### API and service boundaries
- Are inputs validated at the boundary?
- Are request IDs propagated and included in structured logs?
- Are timeouts explicit and errors mapped correctly?
- Are health, readiness, and metrics endpoints correct?
- Are API and event contracts consistent across services?

### Persistence and messaging
- Are transactions scoped correctly?
- Can a message be acknowledged before its durable work is committed?
- What happens if the process crashes between commit and acknowledgement?
- Are handlers idempotent under at-least-once delivery?
- Are retries bounded and classified (transient vs permanent)?
- Are poison messages isolated?
- Are ordering assumptions explicit?
- Are Redis locks/TTL/atomic operations safe under concurrency?

### Agent behavior
- Are state fields typed and validated?
- Can nodes be safely retried or resumed?
- Is evidence separated from model-generated inference?
- Are hypotheses supported by source references and contradictory evidence?
- Can the agent express uncertainty or insufficient evidence?
- Are tool calls bounded by count and timeout?
- Are LLM outputs schema-validated before use?
- Are tool errors represented rather than silently converted to empty evidence?

### Remediation safety
- Does every write path pass through the policy engine?
- Is the policy engine deterministic and authoritative?
- Does approval bind to exact action, target, and parameters?
- Are expiry, replay, authorization, namespace, replica, cooldown, and blast-radius rules enforced server-side?
- Are destructive operations blocked unless the required two-step human approval is present?
- Can a stale plan execute after the target state changes?
- Is execution outcome recorded even when uncertain?

### Recovery and audit
- Does verification check meaningful health signals, not merely command success?
- Is verification bounded and resistant to transient success?
- Does failed verification trigger rollback or escalation as designed?
- Is rollback itself authorized and verified?
- Is the audit log append-only and tamper-evident?
- Can concurrent appends corrupt the hash chain?
- Is a postmortem generated from recorded evidence rather than invented facts?

### RAG and MCP
- Are retrieved sources traceable?
- Are service/type metadata filters correct?
- Are tool schemas precise and outputs bounded?
- Are MCP failures, timeouts, and malformed responses handled?
- Can untrusted tool output influence instructions or permissions?

### Operations and delivery
- Are environment variables and secrets handled safely?
- Are resource requests/limits and probes sensible?
- Are migrations and deployment changes backward-compatible?
- Are CI checks actually exercising the changed behavior?
- Are metrics useful and bounded in cardinality?
- Can the feature be disabled or rolled back safely?

## Finding format

For each finding, include:
- **Severity:** P0/P1/P2/P3.
- **Location:** file and line/function.
- **Problem:** precise description of the defect.
- **Impact:** realistic failure or exploit.
- **Evidence:** relevant code path or missing test.
- **Suggested fix:** concrete direction.

Do not report vague concerns as bugs. If a point is uncertain, label it as a question or risk, not a confirmed finding. Avoid nitpicks unless they materially affect maintainability.

## Test-gap review

For every important branch or side effect, ask:
- Is there a test for the success path?
- Is there a test for failure before the side effect?
- Is there a test for failure after the side effect but before acknowledgement/response?
- Is there a duplicate/concurrent execution test?
- Is there a test proving forbidden behavior cannot happen?

A test that only mocks the function under review may not validate the behavior that matters.

## Final review summary

Return:
1. Findings ordered by severity.
2. Missing tests, clearly separated from confirmed defects.
3. Checks run and results.
4. Residual risks or assumptions.

If no defects are found, say "No findings" and still list meaningful test gaps and what was not verified. Never invent findings to appear thorough.
