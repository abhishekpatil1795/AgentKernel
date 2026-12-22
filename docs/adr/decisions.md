# Architecture Decision Records

These decisions define the local implementation scope. They are accepted design choices, not statements of verification results.

## ADR-001 — Modular monolith, separate worker processes

**Problem:** Demonstrate execution isolation and crash recovery without pretending to operate an enterprise cluster.

**Requirements:** Separate API latency from task processing, preserve state across process failure, run without external infrastructure binaries or paid services.

**Alternatives:** All execution in HTTP handlers; independent microservices and broker; modular API/worker processes sharing a transactional store.

**Decision:** Choose the last alternative. APIs submit and inspect; workers independently claim and complete durable tasks.

**Trade-offs:** Fewer deployments and no event-consistency gap between independent services; shared database and trusted host create a failure and privilege domain. Failure of all workers stops execution but should preserve durable state. Loss of the host or database interrupts or loses the store.

**Security/operations:** Process boundaries aid fault testing but do not sandbox mutually hostile tenants. Version compatibility and local file permissions matter.

**Revisit:** Demonstrated workload requires independent service scaling, trust boundaries, multiple hosts or availability beyond one host.

## ADR-002 — SQLite WAL as scheduler, state store, and local ledger

**Problem:** Make ownership, status, budget and simulated effects consistent across competing processes and crashes.

**Requirements:** ACID transactions, durable dependency state, no lost reservations, no claim races, testable on one host.

**Alternatives:** In-memory queues (lost on restart); SQLite plus independent broker (unnecessary reconciliation); PostgreSQL plus workflow service (appropriate future direction, not validated here).

**Decision:** Use the local SQLite store and transactions for scheduling, reservations, completions and event writes. WAL mode improves reader/writer concurrency without claiming multi-writer semantics.

**Trade-offs:** Single writer limits write scaling; write locks must be short. Store failure is system failure. Backup must include consistent data, not an arbitrary copy of an active database file.

**Security/operations:** Application authorization is mandatory; SQLite does not provide a multi-tenant server's row-level controls. Restrict database file access to trusted application/operator accounts.

**Revisit:** Lock contention misses measured requirements, host failover is necessary, or independent database authorization becomes mandatory. Validate a PostgreSQL migration with contention/crash tests before claiming distributed behavior.

## ADR-003 — Expiring claim lease plus fencing

**Problem:** A worker can die after claiming work or wake up after another worker has recovered it.

**Alternatives:** Permanent ownership (stranded tasks); lease alone (stale commit risk); lease with distinct ownership epoch checked in the commit transaction.

**Decision:** Use expiring leases and fencing tokens. Reclaim creates a new epoch; completion validates the currently authoritative epoch.

**Trade-offs:** Duplicate computation is expected after some crashes. Lease timeout and polling trade recovery latency against update load. A clock anomaly or overloaded worker may cause unnecessary reclaim.

**Security/operations:** This handles trusted, crash-prone workers, not malicious writers with direct SQL privileges. Record claim epochs and recovery evidence when debugging.

**Revisit:** Multi-host scheduling requires server-authoritative time and more sophisticated ownership, backoff and lease renewal.

## ADR-004 — Closed tool registry and exact approval binding

**Problem:** An AI's proposed action can be malicious, cross-tenant, malformed or unrelated to the user's actual intent.

**Requirements:** Fail closed, separate approvers from submitters, prevent reuse of authorization for a different action.

**Alternatives:** Verify only UI requests; trust provider output; accept arbitrary user code with unvalidated process isolation; explicit registered tools with policy and required approval at the execution boundary.

**Decision:** Use the registered-only gateway. Bind approval to the exact canonical action digest and tenant/run/task context, applicable policy version and expiry. This is role separation for the configured approval policy, not a guarantee that different account credentials are controlled by different humans. Never invoke unrestricted code, external network calls or real transfers.

**Trade-offs:** Narrower demonstrations and no arbitrary third-party tool integrations. Each new tool requires code and security review. A digest does not replace an authorization check.

**Security/operations:** Policy or approval failure is denial. Treat payloads as data, never as trusted instructions. Review behavior and errors for leaked sensitive arguments.

**Revisit:** Customer use cases require remote tools; first design credential scoping, protocol-specific validation, egress controls, authorization, idempotency and separately hardened execution isolation.

## ADR-005 — Atomic credit reservations and same-database simulated effects

**Problem:** Parallel work can overspend a shared limit or accidentally multiply effects on recovery.

**Requirements:** No run/tenant oversubscription, deterministic accounting, bounded crash behavior.

**Alternatives:** Post-execution accounting (too late for enforcement); per-worker local budget counters (divergence); atomic reservations and settlement in the durable store.

**Decision:** Use integer synthetic credits and transactional scope checks. A simulated finance tool writes test ledger data inside the completion/effect transaction. This avoids a real network/database atomicity gap in the local simulation.

**Trade-offs:** Conservative credits can remain reserved while work is waiting or uncertain; explicit terminal settlement rules are required. A local ledger does not validate real financial infrastructure.

**Security/operations:** Users must not interpret credits as charges or ledger entries as transfers. Denied operations must not acquire new effects; monitor stale reservations after crashes.

**Revisit:** A real provider's usage cannot be reliably bounded from mock values; define pricing, maximum reservation, actual settlement and vendor idempotency/reconciliation before integrating it.

## ADR-006 — Deterministic mock provider and recorded replay

**Problem:** Paid or external model calls are unavailable, nondeterministic and have irreversible cost; reproducible failure demonstration matters.

**Alternatives:** Live provider only; canned demo with no actual provider abstraction; deterministic mock provider behind a gateway with controlled fallback.

**Decision:** Use mock providers through a common provider interface with deterministic outcomes and eligible fallback. Replay reconstructs recorded execution without executing providers or tools again.

**Trade-offs:** No claim that provider latency, token accounting, model quality, network resilience or live failover is representative. Stored events require retention and privacy review.

**Security/operations:** Unknown provider selection or unavailable mock capabilities should fail rather than silently bypass declared policy. Treat replay as read-only.

**Revisit:** Add live providers only with an explicit capability matrix, timeout and retry contracts, credentials, data residency rules, cost enforcement and verified provider behavior.

## ADR-007 — Hash-linked audit without overstating integrity

**Problem:** Detect inconsistent or partially edited audit history and correlate operations.

**Alternatives:** Plain mutable log, hash chain, or externally anchored/signed append-only storage.

**Decision:** Link persisted records cryptographically and provide a verification contract. Maintain tenant scope in queries.

**Trade-offs:** Useful for local consistency checking, not cryptographic nonrepudiation or immutable evidence against an operator who controls all state. Unanchored truncation/removal is not always detectable.

**Security/operations:** Restrict database access; avoid logging session tokens, provider secrets or unnecessary sensitive arguments. Keep verified backups.

**Revisit:** Compliance requirements demand independent anchors, signed checkpoints, time attestation, storage retention/immutability guarantees, and independently reviewed evidence custody.

## ADR-008 — Prioritize demonstrable invariants over breadth

**Problem:** A large scope can hide nonfunctional placeholders and misrepresent production readiness.

**Decision:** Deliver a narrowly runnable kernel, mock providers, finite tools, documented operations, fault-oriented tests and an evidence-based report. Defer PostgreSQL, Redis, Temporal, Kubernetes/Helm, Next.js, external provider/sandbox support and production deployment certification.

**Alternatives:** Scaffold every requested component; abandon the local deliverable until infrastructure is available.

**Trade-offs:** Less surface area but deeper inspectable evidence for correctness and security. Portfolio claims must match actual test and benchmark records even when less impressive.

**Revisit:** Use acceptance evidence and observed bottlenecks to choose the next vertical slice. Never count generated deployment manifests or a green unit test as production validation.
