# AgentKernel v0.1.0 — implementation and verification report

## Council decision

Five independent advisor agents reviewed the attached master engineering specification, followed by five anonymous peer reviews. Their strongest common recommendation was to ship a narrow, executable security-and-durability kernel before introducing unverified distributed infrastructure. The reviewers specifically warned that fenced leases cannot guarantee exactly-once network side effects. The implementation therefore restricts execution to deterministic mock providers and three built-in tools, including a simulated local transaction ledger.

The master specification's enterprise product vision remains the long-term target. This release does **not** satisfy its full definition of done.

## Environment

- Linux x86-64 (kernel 6.18.64); Python 3.12.16, Node 24.24.0.
- Visible CPU: AMD EPYC 9V74; 9 logical CPUs reported by `nproc`; approximately 9.7 GiB memory visible. Shared sandbox with unknown resource contention.
- Existing installed dependencies: FastAPI 0.141.1, Uvicorn 0.52.1, Pydantic 2.13.4, HTTPX 0.28.1.
- No Docker, PostgreSQL, Redis, Temporal, TypeScript compiler or usable Chromium binary. Network restricted. No software, secrets or paid infrastructure installed.
- No Git repository was supplied; no external repository or deployment created.

## Evidence inventory

| Evidence | Command | Outcome |
|---|---|---|
| Python syntax | `python -m compileall -q agentkernel tests scripts benchmarks` | passed |
| JavaScript syntax | `node --check agentkernel/static/app.js` | passed |
| Local functional/security/fault suite | `python -m unittest discover -s tests -v` | 20 passed; details in test-results.txt. Installed FastAPI TestClient emitted an HTTPX deprecation warning. |
| Flagship demonstration | `python scripts/demo.py --report docs/demo-results.json` | passed: real API subprocess + killed worker + replacement workers; eight checks; reported recovery/fallback/approval wait reached in 1.667 seconds; total 3.129 seconds in this run |
| 100-workflow test | `python -m benchmarks.local --runs 100 --workers 4 --output docs/benchmark-results.json` | 100/100 completed, zero errors; 634.16 runs/s during execution interval; 20.223 ms P95 direct claim/execute/commit |
| 1,000-workflow test | `python -m benchmarks.local --runs 1000 --workers 8 --output docs/benchmark-1000-results.json` | 1,000/1,000 completed, zero errors; 467.38 runs/s; 55.661 ms P95 and 431.938 ms P99 direct claim/execute/commit |
| UI logic and API smoke | Node VM harness + actual local API/worker | Register, demo provision, submit, pending approval, separate role login and resolution, completion, fallback, detail and replay, nine rendered view handlers; no actual browser rendering |
| Browser UI | Playwright launch with Chromium | blocked: wrapper installed but actual browser binary missing. Visual quality, keyboard interactions, mobile layout and browser-specific behavior not independently verified. |
| Docker + CI | Not run | Optional config provided; no runtime verification |
| Fresh installation | Not run | Dependencies preinstalled in sandbox; clean install on Windows, Linux and macOS not executed |

The measurements use a synthetic single-step workload, independent threads (not 1,000 simultaneously active agents), a local SQLite file and no real model latency or external costs. The comparison demonstrates contention at higher queue depth; do not use it as a production SLO or throughput claim. CPU capacity available to this shared environment may fluctuate. The demo recovery measurement combines recovery, subsequent workflow processing, fallback and reaching approval, not an isolated worker failure recovery SLO.

## Implemented and verified

- Tenant-scoped owner and approver identities; hashed expiring local bearer sessions; PBKDF2 password hashing. Tests cover invalid/absent token, cross-tenant IDs and role enforcement. Owner-created approver credentials do **not** establish independent human identity.
- Immutable agent/workflow versions and typed bounded DAG definitions; run idempotency scoped to tenant; current-policy enforcement at claim and commit.
- Persistent queue with dependency checks, multiple trusted worker processes, lease expiry and ownership fencing. Three-attempt limit and recovery; no claim of exactly-once external effects.
- Default-deny capability firewall, typed tool arguments, versioned current policy, action-digest/tenant/run/task/deadline-bound approval and consumption. Approval policy is controlled by owner and cannot be treated as immutable governance.
- Atomic tenant and run credit reservation and settlement, compare-and-commit, rejection on hard budget cap. Credits are synthetic and concurrent reservation can cause fail-fast run failure rather than waiting.
- Deterministic primary/fallback mock providers with configured authorized provider list and bounded retries.
- Simulated ledger INSERT committed atomically with task state, budget settlement and audit event. No real payment, external tool or arbitrary execution.
- Cancellation fences late results; correct release under simultaneous lease expiry and retry cap.
- Recorded history and hash-linked audit; validation detects tested record tampering, replay blocked if hash verification fails. Privileged writer can rewrite an unanchored chain.
- Demo and test evidence, README, local operations and 70 technical Q&A.

## Implemented but not fully verified

- API schema and SDK/CLI: endpoints exercised by tests/demo; complete CLI interaction and all edge cases not independently tested.
- Dashboard: static HTML, CSS and JavaScript with real API state, owner/approver controls and dark/light theme; Node logic smoke passed, browser visual/accessibility review blocked.
- Optional non-root Dockerfile and Compose, CI YAML, initial SQLite schema bootstrap. No docker build, hosted CI, OS installation, migration rollback or supply-chain scanning executed.
- Local readiness/liveness and worker heartbeat plus API request IDs; no full observability stack, TLS, OIDC or production environment.

## Experimental

- Direct single-host benchmark and mock workload, useful for comparative local engineering only.
- Simple priority scheduler scans candidate rows under one SQLite write lock; no tenant fairness, scalable ready queue, adaptive concurrency or multi-host scheduling.
- Role/account separation and local audit evidence are demonstration-grade governance; infrastructure owner remains trusted.

## Blocked

- Actual browser render and Playwright browser E2E test: no usable executable.
- Clean dependency install and Docker/Compose validation in a fresh environment: unavailable execution capabilities.
- Production-grade database/queue/orchestration integration and remote runtime infrastructure: absent services.

## Not implemented

- PostgreSQL/Alembic, Redis, Temporal, Kafka/Redpanda, object storage, pgvector, a distributed multi-host or multi-region execution plane, gVisor/sandbox for hostile code, OPA, full RBAC/ABAC and enterprise SSO, provider credential vault.
- Real OpenAI/Anthropic/Gemini/Ollama providers, circuit-breaker and streaming, dynamic autonomous LLM tool planning, prompt-injection classifier, memory/context engine, event bus/outbox, webhooks, full tracing/Prometheus/Grafana/Jaeger, formal compliance or security certification.
- Next.js/React dashboard, all 24 requested pages, TypeScript SDK, Kubernetes/Helm/Terraform/Argo infrastructure, SBOM/release signing and OpenAPI-generated clients.
- Full load targets, 100,000 simulated executions, 10,000 registered agents, 90% measured coverage, API HTTP P95 SLA and all requested integration benchmarks. Local failure-injection is not a production recovery guarantee.
- License selection and public repository publishing; owner must select license and authorize publication.

## Known security and reliability limits

This reference deployment assumes trusted host, DB writer and worker code. Direct DB write compromise, malicious host administrators, dependency compromise, clock jumps, disk loss and denial of service are not solved. TLS, secure secret custody, session revocation, invite-based approver identity/true separation of duties, globally fair scheduling, complete pagination, audit anchoring and operational monitoring are all needed before remotely exposing the platform. Workers share opaque global worker heartbeat information. The local authentication limiter is process-local and not appropriate for public traffic.

Most review findings were fixed: stale batch lease double release, canceled sibling approval overwrites, inconsistent read snapshots, invalid audit JSON verification and replay on invalid chains. A privileged local DB writer remains outside the threat model. The application does not retry external side effects because no external side-effecting operations are implemented.

## Resume guidance (only verified facts)

Suggested bullets, assuming you personally understand, run and can defend the source:

- Built a Python/FastAPI security-governed DAG execution prototype featuring durable SQLite leases with fencing tokens, tenant-scoped APIs, transactional credit accounting and capability-bound approvals.
- Validated security and reliability with 20 automated integration/failure tests and a deterministic worker-kill recovery demo, covering cross-tenant isolation, policy denial, expired approvals and stale worker commits.
- Benchmarked 1,000 synthetic local workflow executions across eight worker threads, completing all with zero errors; documented queue contention and the single-host deployment trade-offs.

Do not claim production users, scale, revenue or SWE III professional experience. Portfolio evidence supports interview discussion, not a guarantee of hiring level.
