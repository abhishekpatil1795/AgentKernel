# Local implementation map

Source-reading companion to the design contract. These are current code paths and schema/interface descriptions, not a report of executed tests. Consult actual source and OpenAPI for authoritative contracts; update this map when code changes.

## Code paths worth discussing

| Location | Design responsibility |
|---|---|
| `agentkernel/api.py` | FastAPI routes under `/api/v1`, Bearer principal dependency, validation/problem responses, local auth rate limit, static dashboard, replay/health |
| `agentkernel/auth.py` | Salted PBKDF2-HMAC-SHA256 passwords, opaque random bearer token (SHA-256 digest stored), expiring sessions, owner/member roles |
| `agentkernel/contracts.py` | Typed, bounded request and capability schemas, graph validation, fixed synthetic costs |
| `agentkernel/schema.sql` | Versioned/tenant-keyed tables, foreign keys, constraints, queue indices, immutable definition/action update triggers |
| `agentkernel/store.py` | SQLite connection, WAL initialization, foreign keys, full synchronization, busy timeout, explicit `BEGIN IMMEDIATE` transactional writes, per-tenant audit linking/verification |
| `agentkernel/kernel.py` | Version publication, pinned run submission, tenant policies, approval digest checks, credit reservation/settlement, claim/reap/finish, cancellation, deterministic tool execution |
| `agentkernel/worker.py` | Separate worker process loop with lease and poll timing; local fault-injection delay |
| `agentkernel/cli.py` and `agentkernel/sdk.py` | Local developer client entry points |
| `agentkernel/static/` | Static browser dashboard backed by actual control-plane calls, not Next.js |
| `tests/` | Targeted verification code; running tests and reporting exact results is distinct from writing test cases |

## Registered local operations

| Capability | Input | Credit reservation | Result / effect |
|---|---|---:|---|
| `model.generate` | Bounded prompt, boolean simulated failure | 3 | Deterministic mock summary/input hash, eligible provider attempt/fallback; no live LLM |
| `document.inspect` | Bounded text | 1 | Word/character counts and digest; does not read arbitrary files |
| `finance.record` | Bounded reference and strictly positive integer amount | 1 | Simulated database ledger row committed with fenced completion; not currency, payment, or external transfer |

Agents select from named `mock-primary` and `mock-backup` providers. `simulate_failure` causes primary to fail and the gateway may try an eligible configured alternative in order. Tool capabilities must be present in the pinned agent definition and allowed by current tenant policy. Workflow nodes contain typed action arguments; the mock is not a general autonomous model planner.

## Data relationships

```text
tenants ──< users ──< sessions
   │
   ├──< agents [immutable version]
   │       └──< workflows [immutable version]
   │                └──< runs [pinned workflow, submitter, budget]
   │                        └──< steps [pinned action, dependencies, lease/fence]
   │                              ├──< approvals [digest, policy version, expiry]
   │                              └──0..1 ledger [simulated, unique logical effect]
   ├──< policies [capability, effect, policy version]
   └──< audit [tenant sequence, previous hash, hash, optional run context]

workers [shared local infrastructure registry]
```

Key guards include composite tenant/object keys for relationships; unique tenant/definition-name/version; unique tenant/idempotency-key for submission; one ledger row per tenant/run/step; nonnegative spent/reserved counters; spent + reserved <= budget for each tenant and run.

- Session tokens expire; this local profile does not implement a separate revocation API or enterprise identity integration.
- A run submission with the same tenant-scoped idempotency key and request hash returns the existing run. Conflicting reuse is rejected.
- Definition versions and pinned step action columns are protected by update triggers as an application-data guard, not as protection from trusted administrators.
- Approval is valid only for a current matching action context and policy version before expiry. Changing policy invalidates approval eligibility; owners can administer policy and provision approvers.
- Unified state and effect transaction boundaries protect simulated ledger inserts. Expired leases release reserved credits, with a fresh reservation on recovery; retries are bounded.
- Worker identities/online counts are shared infrastructure metadata, not private tenant-owned run or task data. Exposing this metadata is a local deployment choice that should be reviewed for a production profile.

## Control-plane request groups

The running app's `/openapi.json` is the machine-readable reference. Use `/docs` for the interactive FastAPI reference where available. Authentication routes issue an opaque bearer token; tenant-scoped routes use `Authorization: Bearer <token>`.

| Route (prefix `/api/v1`) | Purpose / authorization |
|---|---|
| POST `/auth/register`, POST `/auth/login` | Local account registration/login; local attempt limits |
| POST `/members` | Owner provisions an approver |
| GET / POST `/agents`; GET / POST `/workflows` | Tenant-visible definition listing; owner creates new immutable versions |
| POST `/workflows/{wid}/runs` | Owner submits pinned run with required `Idempotency-Key` header |
| GET `/runs`, GET `/runs/{rid}` | Tenant-scoped run listing/detail |
| POST `/runs/{rid}/cancel` | Owner cancels eligible run |
| GET `/runs/{rid}/replay` | Read-only recorded playback of current run and stored events; audit verification guard |
| GET `/policies`, PUT `/policies/{capability}` | Tenant policy inspection; owner changes capability effect/current policy version |
| GET `/approvals` | Tenant approval inspection with action arguments |
| POST `/approvals/{aid}/approve`, POST `/approvals/{aid}/reject` | Authorized approver decides a current same-tenant pending request |
| GET / PUT `/budgets` | Tenant synthetic credits; owner adjusts limit subject to committed/reserved usage |
| GET `/audit-events`, GET `/audit/verify` | Tenant event inspection and chain validation |
| GET `/workers` | Authenticated view of shared local infrastructure workers |
| GET `/dashboard` | Tenant metrics plus shared online-worker count |
| GET `/health/live`, GET `/health/ready` | Local process/storage checks; not evidence of worker availability or production SLA |

## Event and replay interpretation

The audit record stores tenant ID, sequence, event type, timestamp, optional run ID, JSON details, prior hash and current hash. Canonical JSON hashes are ordered and tenant-specific. Event types include registration/version changes, run submission/status, policy decisions, approval lifecycle, claims/lease expiry/failure, model fallback and task completion. Use exact event names in the source, not inferred UI labels.

Read-only replay combines current persistent run detail with scoped, ordered recorded events after chain verification. It does not serve as an event-sourced database reconstruction or prove that all stored execution results/ledger rows are intact just because the event chain verifies.
