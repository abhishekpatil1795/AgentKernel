# Threat model — local execution profile

## Scope and assumptions

The system under review is a FastAPI control plane, trusted worker processes, deterministic mock providers, registered bounded tools, and one transactional SQLite database on a single trusted host. The profiles under review are local development, demonstration and engineering tests; no claim of production readiness, hardened sandbox, real-money transfers, regulatory compliance, or infrastructure penetration-test certification is made.

Assume the host OS, application code and administrator are trusted; the API clients, identifiers, workflow inputs, provider outputs and tool arguments are not. Direct database write access bypasses API security and is outside this application's tenant-isolation boundary. Configure the environment for loopback access only unless independently hardening the transport and deployment.

### Assets

- Tenant credentials, roles, session records and tenant-scoped objects.
- Immutable agent and workflow definitions and pinned run versions.
- Task ownership, dependency ordering, approved action identities and terminal states.
- Integer credit limits, reservations, settlements and simulated ledger records.
- Execution history and audit evidence, including potentially sensitive input/output data.
- Availability and recoverability of the task store.

### Trust boundaries

| Boundary | Trusted fact | Untrusted data / check |
|---|---|---|
| Client → HTTP API | Principal only after session validation | Tenant IDs, object IDs, payloads and requested roles |
| API → persistence | Transactional state and validated principal | Do not use unscoped identifier lookup; validate state |
| Worker → persistence | Currently authoritative transaction/ownership record | Worker process can be stale, paused or terminated |
| Mock provider → worker | Registered provider interface only | Proposal text and structured action arguments |
| Worker → tool gateway | Validated tool name and exact policy decision | Action payload, sensitivity and approval context |
| Approver → approval record | Authenticated tenant and approver capability | Run/task IDs, digest, decision and idempotency |
| Replay → history | Persisted authorized record | No code execution or provider invocation during replay |
| Operator → local disk/process | Operator controls database and application | Not covered by application tenant isolation |

## Threats & controls (STRIDE-style)

| Threat | Example abuse or failure | Design control / acceptance evidence | Residual limitation |
|---|---|---|---|
| Spoofing | Unknown/expired/revoked session, guessed token, forged tenant | Validate session server-side, secure token handling, scope tenant from identity | No independently validated identity provider, MFA or SSO; local stolen bearer token can be usable; per-session logout available, but no MFA or global account revocation |
| Elevation of privilege | Owner tries to act as approver | Explicit role checks at authorization boundary, separate role identities | Owners request invitations and can change policy. A trusted administrator verifies the recipient and delivers the code. Human independence depends on that verification. Host admin also controls identities. |
| Cross-tenant access | Tenant B reads/cancels A's run using a leaked ID | Query every tenant-owned object and nested relation in principal scope; negative endpoint tests | API-level isolation only; direct DB access defeats it. Online worker counts/IDs are shared infrastructure metadata in this profile, not scoped tenant records. |
| Tampering | Re-submit an existing version ID with changed DAG | Fixed version records; runs pinned to versions; duplicate/edit rejection | Privileged DB writers can alter rows |
| Unauthorized execution | Unknown or disabled tool; prompt requests bypass | Fixed registry, validate arguments, deny unknown/unpermitted operation; mandatory effect gate | Mock prompts do not validate general prompt-injection resistance or autonomous model-originated tool dispatch; workflow nodes are typed, owner-authored actions. |
| Approval substitution | Changes amount/recipient after approval; swaps run/task/tenant | Compare canonical action digest and exact context at tool commit | Canonicalization bugs, incomplete policy schemas or compromised approver remain risks |
| Approval replay | Reuses approval for unrelated run or repeats effect | Scoped approval state, task-scoped idempotent effect, atomic terminal transition | Real remote effects require separate reconciliation |
| Race / stale worker | Worker resumes after lease was reclaimed | Ownership epoch checked transactionally at completion; cancellation fence | Lease is not a malicious-actor security mechanism |
| Overspend | Two worker processes see credits available and both start | Atomic reservation against applicable tenant/run limits; idempotent reclaim | Mock credits are not live-provider cost or actual money |
| Integrity | Crash during simulated ledger write or terminal transition | One transaction with ownership checks, effect identity, state and evidence | Disk corruption/power-loss guarantees depend on OS/SQLite config; no replication |
| Dependency bypass | Cyclic DAG, descendant executes early | Pre-admission graph validation and dependency check during claim | Large graphs can consume CPU/memory if not bounded |
| Repudiation | Partial audit edit or inconsistent transition | Linked hashes, chain verification, correlated event IDs | Optional keyed head detects mismatched history. A complete rollback to a signed snapshot requires independent checkpoint storage. |
| Information disclosure | Log exposes credentials or unrelated tenant’s events | Scope history/replay, avoid raw tokens and unnecessary secrets in logs | Full redaction, retention and data classification need independent review |
| Denial of service | Huge inputs, many runs, DB lock contention, worker crashes | Bound input where supported, synthetic credit ceilings, short transactions, lease recovery | Credits do not limit all CPU, memory, disk or traffic; single-host API/DB may be exhausted |
| SSRF / code execution | Tool arguments try to reach a remote service or shell | No arbitrary execution or network-capable tools; fixed in-process registered actions only | No generic sandbox, and no host-level enforcement claim for compromised application code |
| Replay effect | Replay accidentally executes a ledger write | Passive read-only reconstruction; compare ledger/usage before and after | Replay cannot reconstruct events that were never recorded |
| Supply chain | Malicious dependency, build artifact or worker binary | Minimal dependencies, inspect files and dependency changes before use | No formal SBOM/attestation/security audit claim |
| Availability | Host/disk loss, SQLite write lock starvation | Persistent local database, operation runbook, backup/restore drill | No automatic failover, HA or disaster recovery guarantee |

## Misuse scenarios to demonstrate

1. Create tenant A and tenant B; obtain a run identifier from A. Try every corresponding supported read/write path as B, including history and approvals.
2. Submit a workflow proposing an unregistered or denied tool, a harmless action requiring approval, and a permitted registered action. Verify the difference between denial, pending approval, and execution.
3. Approve the pending action using the separate approver principal; attempt to submit a changed digest or a context associated with another action. Verify the exact approval gate.
4. Run competing workers with nearly exhausted limits. Verify no accepted reservations exceed either applicable scope.
5. Stop one worker with an active lease, recover with another, and force an old owner to try completion. Validate terminal state and simulated ledger records.
6. Cancel an active run and cause a worker to attempt a late effect. An already committed effect is not undone; a new effect after the cancellation fence is forbidden.
7. Modify a record (in a **disposable** database copy), verify the chain and document what is detected. Do not equate a passing chain verification with protection from a privileged writer.
8. Inspect replay and compare the authoritative ledger and accounting state before and afterward.

## Non-goals and deployment guardrails

- No arbitrary tenant code execution, third-party executable plugins, external provider requests, remote financial tools, external-effect exactly-once guarantee, or multi-host security of workers.
- No claim of TLS, OIDC, encryption at rest, telemetry aggregation, hardened network policies, comprehensive/distributed rate-limit coverage, HSM/key custody, SSO, compliance controls, or independent audit beyond actual implementation/evidence. Local authentication attempt limiting and request-body limits do not provide general DDoS protection.
- Do not expose a development environment publicly, store real credentials, process confidential model inputs, or use the ledger as a substitute for real accounting.
- Before any pilot: add independently validated authentication and transport security, abuse controls, secrets management, dependency/security scans, systematic tenant-isolation review, privacy/retention policies, operational backups and incident procedures.
- Give concrete acceptance criteria and test output in the release record rather than calling risks solved because they appear in this document.
