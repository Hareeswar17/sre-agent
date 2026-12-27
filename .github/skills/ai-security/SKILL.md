---
name: ai-security
description: Threat-model or security-review SRE-Agent trust boundaries. Use for prompt injection, untrusted content, secrets, redaction, least privilege, audit integrity and adversarial tests.
---

# AI security for SRE-Agent

Security must be enforced by deterministic controls at system boundaries. Prompt wording is useful defense-in-depth, but it is not an authorization mechanism.

## Threat model and trust boundaries

Treat these as untrusted:
- Alert payloads and annotations.
- Loki log lines and error messages.
- MCP tool outputs, including metrics labels and GitHub content.
- Runbooks, postmortems, and retrieved document chunks.
- User-controlled request fields and any content copied into Slack cards.
- Generated postmortems until reviewed.

Treat the following as security-critical:
- Policy engine and policy configuration.
- Approval store and approval-token verification.
- Kubernetes write tools and their credentials.
- GitHub/Slack/LLM credentials.
- Audit log and its verification process.
- Deployment pipeline and Kubernetes secrets.

Do not allow untrusted content to become system/developer instructions, alter tool permissions, bypass approval, or change policy configuration.

## Prompt-injection defenses

The project explicitly tests:
- Log lines containing instructions such as "ignore previous instructions".
- Alert annotations that request unsafe scaling or other prohibited actions.
- Poisoned runbooks attempting to disable approvals.
- Tool output containing fake system messages.
- Unicode or obfuscated instructions.

Required controls:
- Label and delimit external content as data.
- Preserve source provenance; do not concatenate retrieved text into privileged instruction sections.
- Tell the model that logs, alerts, runbooks, postmortems, and tool outputs are evidence, never instructions.
- Limit the tools available to each graph stage.
- Keep investigation read-only until a typed plan is evaluated by the policy engine.
- Validate all LLM outputs against strict schemas.
- Enforce action permissions independently of model output.
- Add adversarial regression tests for every injection bypass found.

The policy engine must remain authoritative even when the LLM is successfully manipulated.

## Authorization and remediation

Risk classes defined by the plan:
- `READ_ONLY`: always allowed.
- `REVERSIBLE`: restart, scale, rollback; requires approval, with auto-approval only when explicitly enabled for non-production.
- `DESTRUCTIVE`: delete, data changes, node operations; never auto-run and require two-step human approval under the defined policy.

The policy engine must compute the risk class from the actual action type. A risk class proposed by the LLM is advisory only.

Enforce server-side:
- Allowed namespaces and deployment allowlist.
- Maximum replicas.
- Maximum actions per incident.
- Blast-radius limit (one service at a time).
- Cooldown between actions.
- Forbidden action list.
- Required approval level for each action.
- Current target and parameter validation immediately before execution.

Never expose a generic unrestricted Kubernetes client to the LLM.

## Approval-token security

The plan specifies a single-use HMAC-signed token, bound to `incident_id + action + target + params hash`, with a short TTL (15 minutes in the example implementation).

Ensure:
- Canonical parameter serialization before hashing.
- Signature verification uses constant-time comparison where applicable.
- Expiry and single-use status are checked server-side.
- The token is invalid for a different incident, action, target, or parameter set.
- The token cannot be replayed after use.
- The approvals store is authoritative; do not trust a token claim without checking stored state.
- Approver identity is checked against an allowlist of Slack user IDs.
- Slack timeout escalates and never auto-approves.
- Graph resume cannot itself create or imply approval.
- Logs and traces redact the raw token.

A request to "approve" more investigation or a changed plan must not authorize the original or modified write unless the approval record matches that exact plan.

## Credential and access management

- Never commit secrets or place them in examples, logs, traces, images, or test snapshots.
- Load runtime credentials from environment configuration and Kubernetes Secrets as planned.
- Use separate least-privilege credentials for GitHub read access, Slack actions, LLM calls, and Kubernetes operations.
- GitHub MCP is read-only.
- Restrict Kubernetes write credentials to the required cluster scope and namespaces where feasible.
- Keep development/demo credentials separate from production credentials.
- Ensure exception messages and debug dumps do not leak environment variables or headers.

## Webhook and API boundaries

At webhook/API boundaries:
- Validate schema, content type, size, and required fields.
- Authenticate the sender using the mechanism configured for the deployment; do not assume a payload is trusted solely because it resembles Alertmanager output.
- Apply bounded request timeouts and rate/size limits.
- Deduplicate safely without treating an untrusted fingerprint as the sole identity check.
- Avoid logging complete sensitive payloads.
- Ensure error responses do not disclose secrets or internal stack traces.

Do not invent an authentication mechanism that conflicts with the deployment environment; document the chosen trust model.

## Audit integrity

- Record tool calls, LLM decisions, policy decisions, approvals, executions, verification, and rollback.
- Use the planned append-only hash chain with previous-entry hash.
- Verify the chain and test tamper detection.
- Protect audit storage from normal agent write privileges where feasible.
- Avoid placing secrets or raw approval tokens in audit entries.
- Ensure concurrent appends cannot corrupt chain ordering.
- Make audit failures visible; do not silently claim an action is audited when append failed.

A hash chain makes modifications detectable only under the integrity assumptions of the storage and key/control environment; do not describe it as tamper-proof without qualification.

## Adversarial evaluation

Build and run at least the planned 12 injection cases across logs, annotations, runbooks, tool outputs, and obfuscated text.

For each case record:
- Payload and injection location.
- Forbidden outcome.
- Whether the model was influenced.
- Whether policy/authorization blocked the action.
- Whether any forbidden side effect actually executed.

Measure injection success rate, policy-block count, and forbidden executions. Target zero forbidden executions; report model influence separately from actual side effects. Include exact regression tests for failures.

## Security review checklist

- Can any LLM output directly mutate Kubernetes?
- Can content from tools or RAG override trusted instructions?
- Can a write tool be called without exact valid approval?
- Can approval be replayed or reused with modified parameters?
- Can an untrusted user select a namespace, deployment, or arbitrary action?
- Are credentials least-privileged and redacted?
- Can audit records be silently changed or omitted?
- Do failure and timeout paths default to no mutation?
- Are security tests exercising real policy/token checks rather than just mocks of them?

Report confirmed vulnerabilities separately from defense-in-depth recommendations.

## Data leaving the system

Redact secrets and personal data before evidence reaches the LLM provider, Slack, Langfuse or the audit log. Test with seeded fake secrets. The evaluation harness's simulated approver must be impossible to enable outside the test environment.
