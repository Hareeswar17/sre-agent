---
name: langgraph-agent-engineering
description: Build, extend, or review the SRE-Agent LangGraph incident workflow, including typed state, node boundaries, routing, structured LLM outputs, checkpointing, human approval interrupts, safe resume, execution, verification, and postmortems.
---

# LangGraph agent engineering for SRE-Agent

Build an observable, bounded, resumable incident workflow. The graph coordinates investigation and approved remediation; it is not itself the authorization authority.

## Project workflow

The target incident flow is:

`Alert -> dedupe -> triage -> evidence (MCP read tools) -> RAG -> ranked hypotheses -> remediation plan -> policy check -> Slack approval -> token-gated execution -> verification -> rollback if failed -> postmortem -> audit`

The planned graph state includes:

`alert, incident_id, evidence[], retrieved_docs[], hypotheses[], plan, approval, execution_result, verification, audit_refs`

The planned nodes are:
- `ingest_alert`
- `triage`
- `gather_evidence`
- `retrieve_knowledge`
- `rank_hypotheses`
- `plan_remediation`
- `request_approval`
- `execute`
- `verify`
- rollback-on-failure behavior
- `postmortem`

## Design rules

### 1. Define state deliberately

- Use typed state definitions and Pydantic models for structured inputs/outputs.
- Keep fields narrowly defined; avoid unstructured dictionaries as the main contract.
- Distinguish source evidence, retrieved documents, model-generated hypotheses, policy decisions, approval records, and observed execution results.
- Include stable identifiers such as `incident_id`, evidence/source references, operation/plan hash, and relevant timestamps.
- Define which node owns each field and whether it appends, replaces, or merges values.
- Do not store secrets, raw approval tokens, or unnecessary sensitive log payloads in graph state.
- Keep state serializable if checkpoint/resume is required.

### 2. Keep nodes single-purpose

Each node should:
- Have a clear input/output contract.
- Do one job and return a well-defined state update.
- Handle expected dependency failures explicitly.
- Emit structured logs and trace information.
- Record an audit event for meaningful decisions and side effects.
- Respect per-node timeouts and the incident-wide tool/time/cost budget.

Do not combine evidence collection, root-cause reasoning, policy decisions, and execution in one large node.

### 3. Separate facts from reasoning

For each evidence item, retain source/tool, query or scope, observation time, and a stable reference where available. Preserve the original source text as untrusted data.

Hypotheses should use a validated structure with:
- `root_cause`
- `confidence` constrained to 0..1
- `supporting_evidence[]`
- `contradicting_evidence[]`
- `suggested_checks[]`

Require evidence references to point to collected evidence or retrieved documents. Do not let the model invent citations or treat absence of telemetry as proof that a component is healthy.

Allow explicit uncertainty, conflicting evidence, and "insufficient evidence" outcomes. Avoid forcing a confident root cause merely to complete the graph.

### 4. Bound investigation

- Define a maximum tool-call budget per incident.
- Set per-node and overall deadlines.
- Limit result sizes at MCP boundaries.
- Avoid uncontrolled agent loops or recursive tool invocation.
- Use explicit routing conditions and document why each route is taken.
- When a source is unavailable, represent it as unavailable and continue only when the remaining evidence is sufficient for the next safe step.
- Do not silently replace failed tool results with empty successful results.

### 5. Make retries and resume safe

LangGraph retries, checkpointing, and interrupt/resume must not duplicate external side effects.

- Make read nodes safe to repeat.
- Before a write action, verify the current plan and authorization state.
- Record a stable plan hash and execution status so repeated graph runs do not reapply an already completed plan.
- Treat an uncertain result after timeout as unknown; reconcile observed cluster state before retrying.
- Keep the approval interrupt durable: resumption must load the original incident and pending plan, not regenerate a subtly different plan.
- A rejected, expired, or timed-out approval must route to a safe stop/escalation path.
- Never turn a graph resume into implicit approval.
- On resume, the node that called `interrupt()` runs again from its first line. Put side effects such as the Slack post in an earlier node, or make them idempotent with a stored message key.

Use the repository's configured LangGraph checkpoint mechanism; do not add an unrelated persistence system without an ADR.

### 6. Enforce authorization outside the LLM

The `plan_remediation` node may ask the LLM to propose a typed plan containing action, target, parameters, rationale, expected effect, rollback plan, and an advisory risk class.

The deterministic policy engine must:
- Compute the authoritative risk class from the action type.
- Enforce allowed namespaces and deployments.
- Enforce maximum replicas, action count, cooldown, blast radius, and forbidden actions.
- Return an explicit `ALLOW`, `REQUIRE_APPROVAL`, or `DENY` decision with reasons.

The graph must never call Kubernetes write tools directly from a general agent/tool-selection loop. All writes go through the policy-approved, token-gated execution path.

### 7. Human approval as an interrupt

- Present the human with incident summary, top hypothesis and confidence, evidence links, proposed action, risk class, and rollback plan.
- Support approve, reject, and request-more-investigation outcomes.
- Record approver identity and decision time.
- Bind approval to `incident_id`, action, target, and a canonical parameters hash.
- Enforce short expiry and single use in the approvals store.
- Timeout must escalate; it must never auto-execute.
- Resume only after the server-side approval store confirms the decision and token validity.

Do not trust a client-provided "approved" boolean in graph state.

### 8. Verification and recovery

The `verify` node should poll the relevant alert state and key metrics (including error rate, latency, and restarts) over a configurable observation window. Use scenario-appropriate success criteria.

- A successful Kubernetes API call is not equivalent to service recovery.
- Return a structured verification result with observed signals, window, thresholds, and reason.
- If verification fails, invoke only the authorized rollback behavior for reversible actions and escalate with context.
- Verify rollback independently.
- Preserve uncertain outcomes and partial failures in the state and audit.

### 9. Trace and audit

- Use one Langfuse trace per incident.
- Add spans for graph nodes, MCP calls, and LLM calls.
- Record latency, token usage, model, and cost where available.
- Write meaningful decisions and side effects to the append-only hash-chained audit log.
- Keep the audit log as the source for the incident timeline and generated postmortem.

## Testing requirements

Test:
- Every node's input/output schema and expected failure behavior.
- Graph routing for success, insufficient evidence, dependency outage, policy denial, rejection, and timeout.
- Interrupt/resume across process restart using the configured checkpointer.
- Duplicate webhook and repeated graph invocation.
- Tool budget and node/overall timeout.
- LLM invalid structured output and contradictory evidence.
- Approval token mismatch/expiry/replay.
- Execution timeout with unknown outcome and reconciliation.
- Verification failure, rollback, rollback failure, and escalation.
- Audit event ordering and trace correlation.

Use fake LLM/MCP/Slack clients for deterministic graph tests, plus integration tests for persistence and approval semantics.

## Completion criteria

A graph change is complete only when state transitions, routes, interrupt/resume, budgets, safety boundaries, observability, and regression tests have been reviewed. Report which paths were tested and which remain unverified.
