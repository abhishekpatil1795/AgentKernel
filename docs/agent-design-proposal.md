# Phase 4 design

The initial implementation uses the built-in versioned registry, the existing policy and lease scheduler, and an in-process read-only MCP inspector. It supports a typed response-style preference with expiry and per-run opt-in. External agent effects and remote MCP require separate reviewed integration.

## Request and trust boundary

An authenticated caller starts a run against an immutable agent version with a goal, a tenant, a credit cap and a deadline. The caller chooses an approved tool set. The server derives the tenant and caller from the authenticated session. The model receives only the goal, selected results and descriptions of permitted tools. It can propose one typed call or a final answer per iteration. It cannot set the actor, approval, policy version, destination, cost, lease or provider key.

## Execution

1. Register a versioned manifest with a tool name, input and output schemas, capability, maximum cost, timeout, data classification and reviewed EffectPlane contract. Pin versions to runs. Reject unknown names and fields before queuing.
2. Allow typed references to named outputs of completed predecessor steps within the same tenant and run. Resolve explicit field paths only. Validate size, type and sensitivity. Persist the resolved arguments and digest before approval. Treat retrieved content and tool results as untrusted data.
3. Default to eight iterations, one tool per turn, a two-minute deadline and a mandatory credit ceiling. Reserve the worst-case cost transactionally. Stop on a repeated identical proposal, invalid proposal, denial, exhaustion or timeout. A waiting approval suspends execution. An uncertain effect suspends the loop until reconciliation.
4. Persist each proposed action with a unique run and turn number. Enforce current capability and policy checks after resolving arguments and again at dispatch. A changed approved payload requires a fresh decision. Consume approvals once. Execute under a renewable fenced lease through the existing dispatcher. Recovery resumes from persisted steps and receipts. A stable logical action keeps its provider key.
5. Introduce MCP only after the local registry passes the same tests. Administrators pin allowed servers, transports, schemas and tools. Reject schema drift and unapproved endpoints. Use scoped credentials outside model context. Start with read-only tools.
6. Start memory as explicit, tenant- and user-scoped records with source, expiry and deletion controls. Default to run-only context. Require authorization for writes and reads. Never store credentials or approval decisions as reusable memory. Retrieved text cannot grant privileges.

## Acceptance tests

Use fake models and test providers. Exercise malformed proposals, indirect instructions in data, cross-tenant references, stale approvals, concurrent budget reservations, cancellation, worker death on both sides of dispatch, repeated proposals, MCP schema drift and memory expiry. Require an audit event for each decision and verify that replay performs zero provider calls.

## Future integration

Remote MCP or write-capable agent tools require reviewed transport, data-access, lookup and recovery contracts before deployment.
