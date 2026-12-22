# Release acceptance matrix

This matrix is a **verification plan**, not a passing-test report. A release reviewer should associate each applicable row with actual test names, execution output, and any gaps. Use these statuses in release evidence: **verified** (executed and observed), **implemented / not fully verified**, **experimental**, **blocked**, **not implemented**. Do not infer verification from a document, generated code or test case count.

| ID | Requirement / invariant | Minimum acceptance evidence |
|---|---|---|
| AK-01 | Supported local startup | Clean local environment starts API and workers using documented commands against one shared SQLite DB; API responds; process errors captured. |
| AK-02 | Persistence | Register definitions and submit a run, stop and restart API/workers without deleting DB, inspect unchanged definitions/history and resume eligible work. |
| AK-03 | Session authentication | Anonymous, invalid and expired/revoked sessions where supported are denied, and valid tenant identity is used. |
| AK-04 | Tenant isolation | For tenants A/B, try A's version/run/task/approval/history identifiers as B through all supported corresponding read and write operations; no alteration/leak. |
| AK-05 | Role separation | Owner cannot approve an action using owner principal; separate authorized approver can decide for a same-tenant action; foreign tenant's approver denied. |
| AK-06 | Immutable records and pinning | Register/publish new definition version; attempts to overwrite previous version rejected or create distinct version; existing run retains pinned definitions. |
| AK-07 | Graph validation | Duplicate node IDs, unknown dependencies, self-loop and indirect cycle rejected before execution. |
| AK-08 | Dependency order / parallelism | Fork-join graph: two eligible siblings can execute independently; join cannot execute until both required predecessors succeed. |
| AK-09 | Failure propagation | Terminal predecessor error/denial does not permit blocked descendants; run reaches explicit terminal/blocked outcome per documented contract. |
| AK-10 | Exclusive ownership epoch | Concurrent worker processes contend for same runnable task; only one authoritative claim per epoch. |
| AK-11 | Crash recovery | Terminate a worker while owning work, wait for lease expiry under documented timing, observe reclaim and outcome by another worker. |
| AK-12 | Stale completion fence | Hold old token across reclaim then attempt old completion; only current ownership commits. Verify status and effects. |
| AK-13 | Run credit ceiling | Submit parallel tasks with combined reserves exceeding run limit; admitted reservations and charges never exceed configured budget. |
| AK-14 | Tenant credit ceiling | Concurrent runs in same tenant contend for remaining credits; tenant combined usage plus applicable outstanding reservations stays within limit. |
| AK-15 | Accounting under retries | Crash/reclaim a reserved task; no double reservation/settlement for the same logical charge. |
| AK-16 | Accounting under failure | Terminal error, approval rejection, denial and cancellation satisfy explicit settlement/release rules; no unexplained reserves. |
| AK-17 | Deterministic provider mock | Execute a scenario with controlled mock success/failure; recorded values consistent with declared mock behavior. |
| AK-18 | Eligible fallback | Trigger deterministic primary failure, verify authorized configured fallback attempt; disallowed or exhausted fallback reaches explicit failure. |
| AK-19 | Deny-by-default gateway | Unknown, missing-policy and denied registered actions rejected before effects; malformed action rejected. |
| AK-20 | Approval suspension | Sensitive operation cannot effect while waiting; pending approval visible only to authorized tenant identities. |
| AK-21 | Exact action binding | Approval for action A cannot authorize action B with changed effect-relevant arguments, digest, tenant, run or task. |
| AK-22 | Approval success/rejection | Approval resumes eligible action; rejection cannot execute; duplicates cannot cause multiple effects. |
| AK-23 | Simulated ledger atomicity | Force failure between logical effect and task completion; commit is all-or-nothing. Use configurable test hooks/transactions instead of relying on probabilistic interruption. |
| AK-24 | Cancellation fence | Cancel active run and attempt late commit with an old/running epoch; no new post-cancel effects. Already committed effects remain historical facts. |
| AK-25 | Recorded history | Successful, failed, denied, awaiting-approval and recovered tasks have enough timestamp/ID/event evidence to explain transitions. |
| AK-26 | Read-only replay | Compare ledger, credits and task state before and after replay; no provider or tool invocation and no new effects. |
| AK-27 | Hash verification | Verify stored chain; modify an interior hashed record in disposable copy, detect inconsistency. Acknowledge unanchored-chain limitations. |
| AK-28 | No external/hostile execution | Inspect tool allowlist and dependency graph; submit shell, arbitrary-code, URL-fetch and unrestricted path requests; deny and observe no effects. |
| AK-29 | Concurrent database access | Stress multiple processes under a defined load/duration; all committed records satisfy invariants and lock/timeout failures are observable, not hidden. |
| AK-30 | Recovery-safe backups | Demonstrate a consistent backup/restore in a disposable local directory and inspect restored version/run/ledger/history; explicitly record any unverified recovery step. |
| AK-31 | Documented limits | State local/mock/single-host scope, trust model and known unverified/deferred capabilities in README and release report. |
| AK-32 | CI and regression evidence | Independently execute documented test/lint commands; retain real exit status and output. If hosted CI unvalidated, label it accordingly. |
| AK-33 | Performance evidence | Run a repeatable benchmark with specified machine, configuration, concurrency, workload, sample size and exact units; report actual results and errors only. |
| AK-34 | Interactive/API scenario | Run demo with parallel work, denied tool, credit denial, valid approval, eligible provider fallback and read-only history from actual state. Report unsupported or unverified portions explicitly. |

## Reporting template

For every attempted test or benchmark record:

```text
Acceptance ID(s):
Source revision / working-tree status:
Environment (OS, Python, dependency versions, process count, DB location):
Exact command or reproducible procedure:
Expected outcome:
Actual outcome, elapsed time and exit status (if applicable):
Evidence location:
Status:
Open issue / limitation:
```

## Deferred master-prompt scope (do not mark complete)

| Requested expansion | Why it requires separate verification |
|---|---|
| PostgreSQL, Redis, Temporal and replicated multi-host workers | Changes durability, ownership, timing and failure domains. Concurrency/recovery tests must be rerun against the new execution store/coordinator. |
| Kubernetes/Helm, cloud infrastructure, production deployment | Requires actual infrastructure, deployment validation, secrets/network/availability controls, operational budgets and rollback procedures. |
| Next.js enterprise frontend | A local UI does not validate a full product's auth, accessibility, state synchronization or frontend architecture. |
| Real model providers | Costs are real; requests have network failure, timeout, nondeterminism, privacy and provider-specific semantics. |
| External tools/general sandbox | Requires least privilege, isolation, egress controls, credentials and idempotency/reconciliation. |
| Enterprise identity/governance/compliance | Requires independently reviewed SSO/MFA, audit custody, privacy/retention, abuse controls, role lifecycle and compliance evidence. |
| Production performance targets | Must be measured on the intended hardware and deployment after migration; do not extrapolate local mock timings. |
