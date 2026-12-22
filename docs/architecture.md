# Architecture & correctness contract

AgentKernel is a security-governed execution kernel for **local, multi-process workflows**. This document describes the intended invariants and release acceptance contract; it is not a report of passed tests or a production-readiness certification. For supported commands and interfaces consult the repository README and the running API's OpenAPI schema.

## Scope and topology

```text
  Tenant clients / administrators / approvers
                      │
            authenticated HTTP
                      │
         ┌────────────▼───────────────┐
         │ FastAPI control plane     │
         │ identities, versions, runs│
         │ approvals, query/replay   │
         └────────────┬───────────────┘
                      │
         ┌────────────▼──────────────────────┐
         │ SQLite database (local disk, WAL) │
         │ durable states, leases, budgets,  │
         │ policy/approval records, ledger,   │
         │ audit and execution history       │
         └─────────┬─────────────┬───────────┘
                   │             │
         ┌─────────▼──────┐ ┌────▼─────────────┐
         │ Worker process │ │ Worker process   │
         │ execution loop │ │ execution loop   │
         │ provider mock  │ │ provider mock    │
         │ policy gateway │ │ policy gateway   │
         │ registered tools│ │ registered tools│
         └────────────────┘ └──────────────────┘
```

This is a modular monolith with independently started workers sharing one database on one host. The database is both the durable scheduler's source of truth and the transactional boundary. Workers do not need an in-memory task broker to recover. The control plane and workers are trusted application code, not independently isolated security domains. They must use the same database in a supported local-disk configuration.

### Logical modules

| Boundary | Responsibility | Explicitly not responsible for |
|---|---|---|
| Identity/control plane | Resolve sessions, tenants, and roles; version and run submission; approval lifecycle | Executing arbitrary user code |
| Registry | Keep published agent/workflow definitions fixed; pin definitions for each run | Mutating the meaning of existing runs |
| Scheduler | Resolve dependencies; claim available work; track leases and recovery; run/task terminal state | Treating a worker heartbeat as proof an effect occurred |
| Provider gateway | Named deterministic mock outcomes and permitted fallback | Paid or internet model API calls |
| Tool gateway | Validate registered action and arguments, authorize policy, require approval if needed | Treating provider output as authorization |
| Accounting | Authoritative integer credits, atomic reservation and settlement against run and tenant budgets | Billing money or measuring real provider fees |
| History | Record state-transition evidence and chain audit records | Immutable evidence against database administrators |
| Replay | Read recorded inputs/outcomes/history and explain execution without effects | Replaying live model/tool calls |

## Identity, tenancy and versioning

A session binds the authenticated principal to a tenant and role. Tenant identity must derive from authentication, never simply from a request body's tenant identifier. Every tenant-owned object lookup and mutation must include tenant scope, including indirect access through a run, task, approval, version or event. A submitted identifier is not evidence of authorization.

Separate the owner role (register, manage or submit work) from the approver role (authorize sensitive decisions). A sensitive action configured with an approval policy never becomes permitted merely because an owner submitted it. An owner can administer tenant policies and create approver accounts, so the local profile enforces role separation, not independent real-world identity or protection from a malicious tenant administrator. The worker is an application principal with constrained dispatch logic, not an end-user impersonator. Ordinary API callers do not receive direct database access. The local environment must protect any credentials and database files from unrelated operating-system users.

Publishing creates a new immutable logical version instead of editing an existing one. Runs reference pinned versions; newly published configuration must not silently alter previously submitted workflow definitions. Version immutability here is an application-level interface guarantee; privileged database writers remain trusted. Where policy revocation applies, the applicable execution authorization must still be checked at the effect boundary.

## DAG lifecycle and scheduling

A workflow is a finite directed acyclic graph (DAG). A node describes one bounded operation and the dependencies needed before its execution. Reject unknown dependencies, duplicate identifiers, self-dependencies and cycles before admitting a run. An adjacency-list topological sort provides an O(V + E) algorithm. The local implementation instead repeatedly removes the current eligible set of a bounded graph (at most 30 nodes), which is simpler but does not have the same linear worst-case time complexity. No semantics should depend on the client listing nodes in execution order.

Logical states (the implementation may use different names):

```text
pending ── dependencies satisfied ──► runnable ── claim ──► running
                                         ▲                    │
                                         │                    ├─ success ─► succeeded
                                         │                    ├─ terminal error ─► failed
                                         │                    └─ needs approval ─► waiting
                                         │                                           │
                                         └──── recovery / approved continuation ──────┘
```

Rejection, cancellation, failure and a denied policy are explicit states or recorded terminal outcomes. Blocked descendants must not execute without their required successful predecessors. A run is complete when its required work is terminal, not when one worker returns. Cancellation must prevent newly admitted effects; already committed effects cannot be erased by changing a run state.

### Claim and fence protocol

1. Acquire a short write transaction and select a runnable task (or recoverable task whose lease expired).
2. Confirm the run is eligible and dependencies are satisfied. Establish a fresh owner/lease and a unique or increasing fencing token.
3. Reserve required credits atomically if the task has not already reserved that logical charge. Record ownership and any corresponding event before committing.
4. Compute mock provider output or validate a registered action outside long-held database write locks, where safe.
5. Before committing an effect, acquire a new short transaction and recheck the run's eligibility, task ownership, fencing token, policy decision and exact approval if required.
6. Commit authoritative task status, local ledger effect (if any), budget settlement and corresponding event atomically as applicable. An expired or superseded worker must not be able to commit after a new owner wins.

A lease is a mechanism for **recovery**, not exclusion at commit. A fencing token distinguishes different epochs of ownership. An old process may wake after timeout; correctness depends on its inability to write a stale outcome, not on reliably killing the process. Lease timing involves the host wall clock and recovery is bounded by polling and lease duration under healthy conditions, not a hard real-time guarantee. Production lease protocols would need explicit clock/time-source semantics and multi-host coordination.

Scheduling/work computation may be attempted more than once after a crash. The project must not promise arbitrary exactly-once side effects. The simulated finance ledger is different: its effects can be protected by a database transaction with authoritative task identity and a uniqueness/idempotency constraint. A future external tool would require its own idempotency contract, transactional outbox or reconciliation because the database cannot atomically commit a network call.

## Atomic budget invariant

Use integer credits (not floats or invented currency). For any applicable scope:

```text
committed_credits + outstanding_reserved_credits <= configured_limit
```

Reservation and admission against *both* run and tenant limits must be atomic. A read-compare-write spread across independently committed requests allows two workers to oversubscribe. Reclaiming work must not accumulate a second live reservation for the same logical charge. For local pure/mock attempts, expiry or failure releases the prior reservation; a new eligible attempt reserves again. A denial results in no new operation being admitted. Settlement/release rules must be explicit and conservative across success, failure, cancellation and crash; where a charge might already have occurred, a refund cannot simply be assumed.

Costs are synthetic credits associated with registered/mock operations, not external model-provider prices, currency conversion, actual token consumption or a real financial facility.

## Security policy and approval

AI output must be considered untrusted. The local version does not parse mock free-text model output into autonomous tool calls: owners configure typed operation nodes in the DAG. A tool can run only when its name is in a fixed registry and the action has validated arguments, meets the applicable tenant policy and carries a valid approval if sensitive. No arbitrary shell, Python execution, external URL fetching, arbitrary file access, remote tool plugins or financial transfer exists in the local profile. The simulated finance action records **local test data** only.

A conceptual exact-action binding is:

```text
action_digest = hash(canonical action representation)
approval context = (tenant, run, task, action_digest, approval decision)
```

Canonicalization must be deterministic and cover all effect-relevant fields. In the local contract the digest includes tenant, run, pinned workflow/agent, submitter and full node; the approval stores the policy version and expiry, and completion checks the current policy. The execution gate checks the complete context against the authorized record rather than trusting an approval identifier supplied by a caller. A changed recipient, amount, operation or task cannot reuse a previously approved action, even when the same user submitted both. Approval and the execution transaction must handle duplicates and races; rejection or missing approval is never implicit permission.

Finite registered tools narrow the attack surface; they do not constitute a general-purpose sandbox. Adding a tool is adding a trusted code path and requires separate threat review.

## Events, audit, and replay

Record historical transition evidence sufficient to explain scheduling, claimed/reclaimed work, provider attempts, budget decisions, policy denials, approvals, task outcomes and cancellation. Local evidence captures successful fallback attempted-provider lists and failures through task-attempt events; it is not a full provider-request trace on every failed mock call. Tenant-scope every tenant-owned read. The local worker registry and aggregate online-worker count describe shared infrastructure and are intentionally not per-tenant; they must not be confused with tenant-owned execution data. API-derived records need timestamps and stable identifiers for correlation; ordering should use persisted sequence or event identity rather than client wall clocks alone. Never require event consumers to infer authority from free-form text.

An audit hash chain detects many inadvertent modifications or partial tampering when verified from a trusted boundary. It does **not** prevent a privileged database writer from rewriting an entire chain, truncating unanchored history, or changing the application. External signed checkpoints, separately administered append-only storage and independent verification would be necessary for a stronger integrity claim. Neither application append-only behavior nor hash linkage establishes legal/compliance certification. The local audit chain links event records, not every field in every table. It does not independently certify the current ledger or result rows; replay reads current run state plus recorded events.

Execution replay is a passive reconstruction from stored evidence. It does not invoke a provider, repeat a ledger entry, restore a prior database snapshot or guarantee that running a model again would reproduce its answer. Missing records must be explained as incomplete evidence, not fabricated.

## Consistency and isolation

Use short explicit transactions with consistent lock ordering, rollback on exception, enabled foreign-key checks as applicable, and a bounded response to SQLite write contention. WAL allows readers and a writer to overlap in ordinary cases, but **there is still one writer at a time**. Keep expensive computation and idle polling outside writer critical sections. Every authoritative cross-table invariant must be enforced transactionally, even if an application process is terminated mid-operation.

SQLite on a single local disk is not a replacement for a replicated database. Do not deploy this database over a network filesystem or assume that multiple independent copies of the database coordinate tasks. Backup, storage durability, host availability and restore operations remain separate operational concerns.

## Evaluation and scaling

Run tests that contend for the same row, limit or approval, not just sequential endpoint checks. Exercise worker loss with an active lease and recovery before the stale worker is allowed to return. Compare persistent accounting and ledger invariants before/after replay, denial and cancellation. Evaluate latency distributions and throughput for explicitly stated task mix, database location, concurrency and host resources; validate every observed result before quoting it.

Scale only after observing lock waits, transaction occupancy, worker utilization, queueing, task cost and recovery behavior. Short-term options: transaction/index tuning, bounded concurrency, batching read-only telemetry and retention. A future multi-host design can move persistence to PostgreSQL with row-level coordination, durable workflow orchestration, externally enforced isolation and independent audit storage. The current architecture does not implement or validate those changes; PostgreSQL, Temporal, Redis, Kubernetes, Next.js and production observability are deferred. See the [ADR collection](adr/decisions.md), [threat model](threat-model.md), [acceptance matrix](acceptance-matrix.md), and [runbooks](runbooks/local-operations.md).
