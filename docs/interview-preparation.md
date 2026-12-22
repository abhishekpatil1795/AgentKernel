# AgentKernel technical interview preparation

## How to use this document

The answers describe the local kernel/system-design contract, not fabricated employment, production scale, security certification or successful tests. During an interview, pull up the actual implementation, acceptance coverage, executed test results and environment-specific benchmark evidence. If a detail has evolved from this design, explain the implementation as it actually exists. Do not claim unsupported features or external provider/cluster behavior.

### Suggested 10-minute walkthrough

1. **Motivation (1 min):** AI output is an untrusted proposal. The kernel mediates what may execute, how much may be spent, and what happens after failure.
2. **Architecture (2 min):** An API submits pinned DAG runs. Multiple worker processes share local SQLite for authoritative scheduling and state. Registered tool actions are governed at the effect boundary.
3. **Correctness (2 min):** Show lease ownership, fencing, dependency checks, immutable versions, atomic scoped budgets and transactional simulated ledger effects.
4. **Security (2 min):** Show tenant-scoped authorization, default-deny policy and approval bound to exact action context. Demonstrate a negative case, not just login.
5. **Failure evidence (2 min):** Recover a crashed worker, demonstrate a stale-epoch rejection, and read execution history without side effects.
6. **Trade-offs (1 min):** SQLite and mock providers are intentional local constraints. Explain what migration to production infrastructure would change and what remains unverified.

## Architecture, scope and product judgment

**1. What problem does AgentKernel solve?**  
It mediates autonomous workflow execution rather than trusting the model to enforce rules. It provides a contract for durable scheduling, tenant boundaries, tool authorization, action approval, synthetic-budget enforcement and historical evidence in a testable local environment.

**2. Why build an execution kernel rather than an agent chatbot?**  
The core engineering problems are lifecycle, coordination and safety, independent of conversation UI or model intelligence. A chatbot can succeed while hiding retries, overspend, policy violations or unsafe actions. The kernel exposes those invariants directly.

**3. Why use a modular monolith?**  
The important local invariants cross task state, ownership, approval, budget, and event storage. Keeping these in a common transactional boundary simplifies correctness. Separate worker processes still control execution independently. Networked microservices would introduce integration failure modes without sufficient evidence that service extraction is necessary.

**4. Is AgentKernel a production distributed system?**  
Not in its current local profile. Independent processes coordinate through one database, demonstrating distributed coordination concepts on one host. The host and database are shared failure domains. A replicated multi-host platform needs new implementation, deployment and verification.

**5. Why SQLite rather than PostgreSQL plus Redis?**  
SQLite supports transactions and local multi-process coordination without requiring infrastructure that is unavailable in the constrained development environment. PostgreSQL is a credible future system for independent concurrent transactions and multi-host clients. Redis would add a second source of truth or queue/state reconciliation unless a measured need justifies it.

**6. Why not use Temporal directly?**  
Temporal is a strong future option for a hosted orchestration layer, but it is not validated in the local environment. This project demonstrates a deliberately bounded scheduler. It does not claim feature parity, durable-versioning semantics equivalent to Temporal, or mature workflow orchestration guarantees.

**7. Why implement a provider abstraction with only mock providers?**  
The interface isolates orchestration from provider-specific behavior and makes failure/fallback reproducible without money, secrets or network access. It verifies control-plane behavior, not model intelligence, real provider performance or real billing.

**8. How would you explain the system to another engineer in one diagram?**  
Client → authenticated API → authoritative SQLite state; independent workers claim runnable DAG tasks from the same store. Workers call deterministic provider mocks and gated registered tools. State transitions, credit accounting and local effects are committed transactionally, and inspection/replay reads stored history.

**9. Is process separation a security sandbox?**  
No. Workers and the API belong to the trusted application boundary and share a database. The constrained tool registry avoids arbitrary code execution. Real untrusted-code execution needs a hardened isolation design, egress controls and credential boundaries, not simply a different PID.

**10. What is the most important engineering trade-off here?**  
A smaller set of verifiable guarantees is better than broad, unverified enterprise architecture. The cost is narrower functionality and one-host limitations; the benefit is concrete concurrency, authorization and recovery behavior that can be inspected and tested.

## DAG, state and scheduling

**11. What data structure represents workflow dependencies?**  
A directed graph: nodes are tasks/operations and edges are prerequisites. An adjacency list and indegree counts enable topological validation and dependency processing. Persistent dependency records or pinned definitions are necessary for recovery.

**12. Why reject cycles before submission?**  
A cyclic prerequisite set may leave every task waiting indefinitely. Topological sorting or a depth-first cycle check detects invalid graphs; rejection avoids admitting a run that can never execute under DAG semantics.

**13. What is the complexity of Kahn's topological algorithm?**  
O(V + E) time and O(V + E) space with adjacency lists and indegree counts. Remove ready nodes, decrement successors' indegrees and enqueue newly ready nodes. If fewer than V nodes can be removed, there is a cycle. The local validator instead repeatedly removes all currently ready nodes from a small, bounded graph. In the worst case, repeated graph scans/set operations can take O(V × (V + E)) time; a queue-based Kahn implementation is a natural improvement for larger DAGs.

**14. How are parallel tasks possible?**  
Two independent tasks with satisfied dependencies may be runnable simultaneously and claimed by different processes. A shared database permits independent computations even though serialized write transactions govern their claims/completions.

**15. How does a join node avoid executing too soon?**  
The authoritative claim condition must check all required predecessor states, not merely one completion notification. A DAG join becomes eligible only when its required predecessors satisfy the dependency rule.

**16. What if a required predecessor fails?**  
The descendant cannot simply run with absent prerequisites. Under the documented failure policy it remains blocked or transitions to a terminal skipped/failed outcome. The run should explain the failure explicitly rather than remain silently pending forever.

**17. What does immutable versioning buy us?**  
Reproducibility and reduced race ambiguity. A run pinned to published versions does not pick up later workflow/agent edits. This is logical application immutability, not a guarantee against direct privileged DB mutation.

**18. What should be validated when publishing a DAG?**  
Unique task identifiers, known dependency targets, acyclicity, well-formed operation configuration and bounded inputs as supported. Runtime policy still authorizes actions; syntactically valid workflows are not automatically allowed to execute tools.

**19. Why distinguish pending work from claimed work?**  
A runnable task is a candidate; a claim establishes authority for a particular execution epoch. Merely reading a runnable row is not ownership and cannot justify committing a result.

**20. How can scheduler starvation occur?**  
An ordering that repeatedly favors new or high-priority runnable tasks can delay older tasks. Database contention and long-running operations also reduce progress. Mitigations include age-based priority, bounded work and deliberate fairness policies; demonstrate actual scheduling order before asserting fairness.

## Transactions, ownership and crash recovery

**21. What is a task lease?**  
A persisted ownership record with an expiration time. When a worker disappears, another can reclaim expired work under an atomic claim protocol rather than leaving tasks permanently stranded.

**22. Why isn't a lease sufficient by itself?**  
A paused worker may wake after another claims its expired task. If completion ignores the ownership epoch, both can commit effects or conflicting state. Use a unique or monotonic fencing token and reject stale completion.

**23. What exactly is the fencing invariant?**  
Only the currently authoritative owner/epoch may commit an execution result or protected effect for the task, and the run must still allow it. Validate those conditions in the same write transaction as the effect and state transition.

**24. How do two workers avoid double-claiming a task?**  
Use a serialized write transaction or conditional state update with a current eligibility predicate. The second contender must re-evaluate state after the first wins. A separate unlocked read followed by a blind update is incorrect.

**25. What is the effect of SQLite WAL mode?**  
WAL commonly permits readers to continue while a writer commits, reducing reader/writer blocking. It does not make SQLite multi-writer. Write transactions still serialize, so critical sections and contention management matter.

**26. Why keep write transactions short?**  
Expensive provider computation, sleeping and polling inside a writer transaction unnecessarily block other claims and completions. Perform computation outside the transaction where safe, then revalidate ownership, cancellation, policy and exact authorization when committing.

**27. Why not hold a lock for the entire model call?**  
Long calls block unrelated scheduling/accounting and a process crash complicates progress. Short claims plus fencing handle stale completions without holding the single writer lock throughout nondeterministic computation.

**28. What happens when a worker crashes before its claim transaction commits?**  
With normal transactional behavior the uncommitted state is not authoritative. Another worker should be able to claim the still-eligible task. Verify in a failure-oriented test rather than assuming every storage/power-loss scenario is covered.

**29. What if the worker crashes after claim but before completion?**  
Persisted ownership eventually expires (subject to lease/poll timing and healthy local storage). Recovery creates a fresh epoch. The logical task may be computed again; reservation/effect deduplication must prevent duplicate protected charges/effects.

**30. Does the system provide exactly-once execution?**  
No general exactly-once execution is claimed. Multiple attempts can occur. For a local simulated ledger the database can atomically commit a unique logical effect with task completion. A remote service may commit then lose its response; that requires remote idempotency or reconciliation.

**31. How would you handle a crash after a remote payment succeeds but before the database records success?**  
This is a future integration scenario, not part of the local simulated ledger. Use a stable idempotency key accepted by the remote service, durable intent/outbox records, and reconciliation for ambiguous results. A SQL transaction cannot atomically roll back an independent payment provider.

**32. What is the difference between recovery and retry?**  
Recovery regains ownership after interrupted execution. Retry intentionally repeats a logical step after an identified eligible failure. They both need durable attempt identity and budget semantics, but a timed-out worker is not proof that the original operation failed.

**33. What happens if a run is canceled while a worker is computing?**  
Cancellation must participate in admission and completion checks. A worker may still hold stale local computation but should not commit a new protected effect once cancellation is authoritative. An effect committed before the cancellation transaction is not undone automatically.

**34. Why use deterministic race tests instead of sleeping?**  
Timing-only tests are flaky and may never exercise the supposed race. Use controlled barriers or a stale token captured before reclaim, then attempt completion at a known point. Observe actual state and ledger invariants after the contention.

**35. What if the system clock moves backward or forward?**  
Time-based lease expiration may be delayed or triggered prematurely. Fencing still guards stale commits when ownership changes, but timing affects liveness. Multi-host scheduling would require explicit clock and lease assumptions, ideally server-authoritative timing and validated renewal behavior.

## Security, tenants and approvals

**36. What makes an AI tool-action proposal untrusted?**  
Model outputs can be influenced by inputs and are not authentication or authorization evidence. When a model proposes an action, the kernel needs an independent authorization boundary. In the local version the mock output is not converted into tool calls; the owner defines typed workflow action nodes, which undergo capability, tenant-policy and approval validation.

**37. How does default-deny differ from a blacklist?**  
Default-deny allows only known, registered operations with explicit applicable permission. A blacklist attempts to enumerate forbidden actions; novel operations can bypass it. The local gateway intentionally limits available capabilities.

**38. How do you prevent IDOR (insecure direct object reference)?**  
Bind the caller to a tenant via session authentication and scope every object lookup and mutation to that tenant, including relationships. Knowing a run or approval identifier does not turn it into a capability. Negative tests should use valid foreign-tenant IDs.

**39. Are tenant memberships just an HTTP request parameter?**  
No. An API caller cannot choose a tenant as proof of membership. A trusted server-side session resolves tenant and role; supplied IDs must be checked against that relationship.

**40. Why separate owner and approver?**  
Separation of duties reduces the risk that the submitting principal approves its own action. Authorization must be checked server-side; hiding a button is not an access-control boundary. An owner can create approver accounts and change policy, so the local design demonstrates principal/role separation rather than guarantees about distinct humans or a malicious administrator.

**41. Why bind an approval to the exact action digest?**  
Approving "finance action" or even just a tool name is too broad. The approved effect may depend on recipient, amount and other arguments. Canonically hash the complete effect-relevant action and associate it with the exact tenant, run and task. Changed semantics require new approval.

**42. Is comparing an action digest sufficient for authorization?**  
No. A digest identifies the canonical action; it is not an identity credential or signature from an approver. Verify authenticated approver capability, context, decision, current state/policy and ownership before effect.

**43. What is canonicalization and why is it important?**  
Different encodings can represent the same logical action. A stable schema and deterministic representation make the hash reproducible while preventing omitted/ambiguous fields from broadening its authority. Tests should vary field order, values and malformed input according to the supported schema.

**44. What protects the system from a prompt that invokes a shell or arbitrary URL?**  
The local profile has no such registered tool capability and must deny unrecognized or forbidden actions. It avoids arbitrary execution by design rather than claiming to secure an unrestricted sandbox. A compromised trusted process is outside this protection.

**45. Does this prevent all prompt injection?**  
No. It reduces the potential impact through constrained actions, validation and authorization. Model text can still be influenced. An attacker may also propose a semantically malicious action through otherwise permitted capabilities. Sensitive decisions and user-intent validation remain important.

**46. What if someone reuses a previously approved action?**  
A different tenant, run, task or digest does not satisfy the approval context. Even retrying the same logical task cannot multiply a protected local effect because correction depends on current task state and transactional effect identity.

**47. Can a database administrator bypass the tenant boundary?**  
Potentially yes. Direct write/read access is not mediated by application-level authorization. The local host/DB administrator is trusted. Multi-tenant production infrastructure needs stronger separation and independently controlled database permissions and auditing.

**48. What are the limitations of the local authentication profile?**  
Session token handling and role checks demonstrate local authorization mechanics. They are not validated enterprise SSO, MFA, device binding, hardened internet-facing identity or a zero-trust network. Token disclosure can let an attacker impersonate the session, so protect tokens and loopback transport.

## Accounting, model fallback, audit and replay

**49. Why use integer credits instead of floating-point money?**  
Integer arithmetic avoids fractional floating-point comparison ambiguity and keeps a deterministic synthetic-budget model. Credits do not represent actual currency, provider prices, token counts, or real financial transfers.

**50. How do concurrent runs avoid exceeding the tenant limit?**  
Both tenant-level and run-level checks and reservation updates must occur in one write transaction. A competing reservation sees committed usage from the first transaction. Checking only each run independently would allow aggregate tenant oversubscription.

**51. What happens to credit reservations on retry or recovery?**  
For the local pure/mock tools, expiry/failure releases a prior reservation and a fresh attempt reserves again. Successful completion settles the fixed synthetic charge transactionally. The invariant is no accumulated duplicate live reservation or multiple settlements. Treat ambiguous external costs conservatively in a future live-provider design.

**52. Why enforce budgets before operation execution rather than after?**  
Post-execution accounting discovers a breach when it is too late to stop spending. Pre-execution atomic reservation is admission control. The project's synthetic charge model can demonstrate the invariant without claiming actual vendor spending control.

**53. What should model fallback do when a primary provider fails?**  
Use permitted configured alternatives under eligible failure rules, preserve the logical request and record attempts. Exhaustion or disallowed fallback should fail explicitly, not silently switch to any available provider. Mock outcomes demonstrate control logic, not real-world network reliability.

**54. How is fallback different from replay?**  
Fallback is part of active execution; it may attempt another eligible provider. Recorded replay is retrospective reconstruction only. Replay must not call a provider, incur credits or execute a tool.

**55. What is the hash-chain audit model?**  
Each linked record incorporates prior chain context and its own canonical content. Verification detects many inconsistencies if records are altered without maintaining the chain. The local chain is per tenant and covers event data, not every row in the database; stable sequence/order is important to the meaning of linkage.

**56. Is the audit chain immutable?**  
No. A privileged writer may edit records and recompute hashes, or truncate an unanchored history. Stronger integrity requires independently trusted checkpoints or anchor storage, controlled signing keys and restricted evidence custody.

**57. What does execution replay guarantee?**  
A read-only view of the current run/step state and persisted, ordered events, with no new effects. It does not recreate nondeterministic provider decisions, replay state against live services, reconstruct missing facts or restore the database to an earlier time.

**58. How would you show that replay is safe?**  
Record protected ledger, credit and task state before replay, then compare afterward. An observable difference should be investigated. A test should also assert that no provider/tool dispatch occurs on the replay path.

## Performance, operations, quality and evolution

**59. What bottleneck is most likely as local worker count rises?**  
SQLite's single-writer transaction serialization can dominate claim, budget, effect and event writes for short tasks. More processes may increase lock contention rather than improve throughput. Profile before deciding.

**60. Which metrics matter more than raw throughput?**  
Task/run latency percentiles, runnable backlog and age, claim contention/errors, execution attempts/reclaims, stalled approvals, reservation consistency and recovery latency. Include resource consumption and workload conditions. A benchmark is invalid if it violates correctness silently.

**61. How would you scale this to several hosts?**  
Move authoritative state to a supported networked transactional database or durable scheduler, replace local file coordination with validated ownership protocols, and deploy separate API/worker pools. Add server-authoritative timing, authentication between components, secret/transport controls and monitoring. Run new failure and concurrency tests; do not assume SQLite results carry over.

**62. Why not simply place the SQLite file on shared network storage?**  
WAL and locking assumptions depend on supported local storage semantics. Network filesystems can introduce unreliable locking, latency and unsupported operation. A replicated network database solves a different class of problems; file sharing is not a substitute.

**63. What is the backup/recovery strategy?**  
Create a consistent SQLite backup using its backup mechanism, secure it, restore to a disposable environment and verify state and recovery behavior. A copied live database without corresponding consistency may miss WAL commits. Recovery objectives are not guaranteed until drills and measurements support them.

**64. How do you test multi-tenant access comprehensively?**  
Create two tenant identities and object graphs. With tenant B's valid credentials, attempt tenant A's direct and nested list/read/mutate operations, especially approval, cancellation, history and replay. Verify neither state alteration nor sensitive output occurs.

**65. What are the strongest examples of engineering evidence available from this project?**  
If verified by running code: a concurrent budget invariant test, stale-worker fence test, role-separated exact approval test, simulated-ledger crash atomicity test and a replay no-effects test. Demonstrate actual source and test outputs instead of promising that planned tests pass.

**66. What is the next major subsystem you would build?**  
Choose based on measured constraints and user needs. A production-directed next slice would validate a networked database migration and hardened authentication/authorization before scaling hosts. External tool/provider integration needs its own threat and idempotency design.

**67. What would you change about reliability with additional time?**  
Define explicit SLOs based on usage, measure recovery and queueing, improve contention/backoff and recovery drills, introduce independent monitoring and validated backups, then add high availability. The local profile establishes fault behavior without pretending to guarantee production availability.

**68. How would you make the system's audit more defensible?**  
Use independently controlled, signed/anchored records, tamper-evident append-only storage, access and retention rules, and independent verification. A hash chain inside the same mutable DB is useful but insufficient for hostile-admin protection.

**69. How do you ensure this remains maintainable?**  
Keep each module's responsibility clear, centralize effect authorization and tenant scoping, document transaction invariants, add fault regression tests, and write ADRs that state conditions for replacing local choices. Prefer small validated vertical slices over unmaintained infrastructure scaffolding.

**70. What should you say if an interviewer asks for production numbers or customer adoption?**  
State that the profile is a local engineering project unless verified evidence proves otherwise. Quote only actual benchmark setup/results and implemented capability; do not invent production traffic, users, revenue, uptime, model cost savings or professional experience.

## Evidence checklist before writing résumé bullets

- Identify the exact revision and source responsible for each capability.
- Run relevant acceptance and regression tests and retain commands, exit status and observed outputs.
- For recovery, show both reclaim and stale-completion rejection, not just successful restart.
- For security, show cross-tenant, role, tool-policy and approval-context denial; state residual threat assumptions.
- For accounting, show a parallel contention scenario and authoritative persistent usage/ledger.
- Report performance only with the recorded host, workload, worker count, units, sample size and verification output.
- Mark anything not exercised as unverified; avoid phrases like "production grade," "exactly once execution," "enterprise compliant," "distributed cluster" or "immutable audit" without the corresponding evidence.

### Lessons to articulate

Design constraints can sharpen engineering judgment. Application-layer authorization differs from isolation against a privileged database writer. Retrying work differs from repeating a side effect. A valid policy decision differs from a model's instruction. Local throughput is not production scale. The strongest portfolio evidence is the ability to state an invariant, identify a failure case, explain how the architecture addresses it, and show an executed test that attempts to falsify it.
