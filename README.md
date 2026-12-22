# AgentKernel

**Governed execution infrastructure for autonomous AI agents.**

A security-first Python reference kernel for registering capabilities, orchestrating durable workflows, enforcing policy and credit limits, and recording auditable outcomes.

[**Live hosted demo — Render + Neon**](https://agentkernel-cloud-demo.onrender.com/) · [Browser-only sandbox](https://abhishekpatil1795.github.io/AgentKernel/) · [Architecture](docs/architecture.md) · [Security assessment](docs/security-audit-0.3.0.md) · [Run locally](#run-on-windows) · [CI](https://github.com/abhishekpatil1795/AgentKernel/actions)

![Python](https://img.shields.io/badge/Python-3.12%2B-306998?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-control%20plane-009688?logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-local-003B57?logo=sqlite&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Neon-4169E1?logo=postgresql&logoColor=white)
![Version](https://img.shields.io/badge/release-v0.3.0-574C42)
![Verification](https://img.shields.io/badge/local%20tests-27%20passed-387A54)

> Local reference release, not production infrastructure. Model calls, credits and invoice effects are simulated. The public sandbox reproduces all nine dashboard screens, sign-in/sign-up/logout, light/dark themes, workflow creation, simulated policy and approvals, budget controls, audit history and JSON export. Use **Try demo owner** or **Try demo approver**. The sandbox uses a fixed public demo code and tab-local fictional records; it is not real authentication and never connects to the backend. [Sandbox security review](docs/sandbox-security-review.md).

## Hosted demo

**[Open AgentKernel](https://agentkernel-cloud-demo.onrender.com/)** — create a fictional workspace, sign in, toggle light/dark mode, provision a synthetic workflow and inspect its execution. All account and workflow state is persisted in a dedicated Neon PostgreSQL database. A free Render web service serves the console and runs a co-located synthetic worker. Free services may sleep; allow time for a cold start. Use fictional data and a unique demo password. No live model calls or financial effects occur.

```mermaid
flowchart LR
  U[Developer / approver] -->|HTTPS| R[Render: FastAPI and console]
  R --> G[Authentication and policy gate]
  G --> W[Synthetic worker loop]
  R -->|TLS| N[(Neon PostgreSQL)]
  W -->|TLS| N
  N --> A[Persisted execution and audit history]
```

[Readiness endpoint](https://agentkernel-cloud-demo.onrender.com/api/v1/health/ready) · [Cloud deployment and verification](docs/cloud-deployment.md) · [PostgreSQL CI](https://github.com/abhishekpatil1795/AgentKernel/actions/runs/50981629989)

## Local architecture at a glance

```mermaid
flowchart LR
  User["Developer / approver"] --> API["FastAPI control plane"]
  SDK["Python SDK and CLI"] --> API
  API --> DB[("SQLite WAL: workflow state, sessions, policy, ledger")]
  W1["Worker A"] <--> DB
  W2["Worker B"] <--> DB
  W1 --> Gate["Capability and policy gate"]
  W2 --> Gate
  Gate --> Approval["Role-scoped approval"]
  Approval --> DB
  Gate --> Tools["Registered synthetic tools"]
  Tools --> DB
  DB --> Audit["Linked audit history and read-only replay"]
```

## Governed execution lifecycle

```mermaid
flowchart TD
  Start["Submit immutable workflow"] --> Claim["Worker claims leased task"]
  Claim --> Auth{"Capability and policy allowed?"}
  Auth -->|No| Denied["Deny and record"]
  Auth -->|Approval required| Wait["Await exact-action approval"]
  Wait -->|Reject or expire| Denied
  Wait -->|Approve and recheck| Claim
  Auth -->|Allow| Budget{"Credits available?"}
  Budget -->|No| Denied
  Budget -->|Yes| Execute["Execute registered synthetic tool"]
  Execute --> Commit["Fence and settle in transaction"]
  Commit --> History["Record outcome and audit history"]
  Claim -. "Lease expires" .-> Claim
```

## Validation evidence

| Local verification | Evidence |
| --- | --- |
| 27 passing regression tests | [Security assessment](docs/security-audit-0.3.0.md) |
| 8 scripted demo checks | [Reproducible demo](scripts/demo.py) |
| 9 dashboard views | [UI smoke notes](docs/ui-smoke-results.md) |
| Threat model and tradeoffs | [Threat model](docs/threat-model.md) · [ADRs](docs/adr/decisions.md) |

The counts describe recorded local testing, not hosted CI results or a security certification.

## Run on Windows

Clone the repository with `git clone https://github.com/abhishekpatil1795/AgentKernel.git`, enter `AgentKernel` and open two PowerShell terminals. Python 3.12 or 3.13 is supported; install compatible dependencies locally.

Terminal 1 — API and dashboard:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m agentkernel
```

Terminal 2 — worker:

```powershell
.\.venv\Scripts\python.exe -m agentkernel.worker --id worker-a
```

Optional third terminal: run another worker with `--id worker-b`. No PowerShell activation script is required. Open **http://127.0.0.1:8000/**. Register a workspace with a password of at least ten characters. Use a synthetic workspace and test data. The API creates `data/agentkernel.db`; API and workers must use the same path and working directory.

## Linux / macOS

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m agentkernel
# in another terminal
.venv/bin/python -m agentkernel.worker --id worker-a
```

API: http://127.0.0.1:8000/docs (Swagger UI assets ordinarily require internet; OpenAPI JSON is local at /openapi.json).

### Dashboard walkthrough

1. Register a workspace; open Overview.
2. Provision the included synthetic demo workflow. This explicitly creates the three demo policies (document allow, model allow, simulated finance approval).
3. Create a separate approver account from Settings. Sign in as owner and start the demo run from Workflows.
4. Inspect the run. Once the document and model steps finish, a finance action waits for approval.
5. Sign out and use the approver account to approve. A worker resumes the run. Inspect history, budget, audit hash and recorded playback.
6. Use Policies to deny a registered capability, then submit another run to see the denial. Change the run budget to a value below the required synthetic credits to observe budget enforcement.

The owner creates approver credentials and controls policies: role/account separation is tested, not proof of independent humans. Workers show shared host telemetry (not tenant-specific allocations).

## Automated flagship demo

```bash
python scripts/demo.py
```

Use your venv Python when invoking this command. The demo starts an API on a free localhost port and two real worker processes with a disposable database. It registers two tenants, submits a fork/join workflow, kills a worker after it obtains a lease, observes a reclaimed task, uses an authorized mock fallback, requests and resolves an approval, verifies denial and budget exhaustion, and replays recorded history without effects. The temporary database is discarded. To retain a new demo database:

```bash
python scripts/demo.py --db data/demo.db --report demo-results.json
```

The path must not exist. Demo's passwords/tokens are random and not printed. Use the default ephemeral mode for repeatable demonstrations. v0.3.0 accepts existing password records and upgrades legacy hashes on successful login; see the security report for rollback considerations.

## Tests and performance

```bash
python -m unittest discover -s tests -v
node --check agentkernel/static/app.js
python scripts/ui_check.py
python scripts/demo.py
python -m benchmarks.local --runs 100 --workers 4
```

- Security assessment and validation: [v0.3.0 security report](docs/security-audit-0.3.0.md)
- Earlier upgrade evidence: [v0.2.0 verification report](docs/upgrade-0.2.0.md)
- Historical v0.1.0 tests: [test output](docs/test-results.txt)
- Demonstration: [recorded checks](docs/demo-results.json)
- Local benchmark: [100-run measurement](docs/benchmark-results.json), [1,000-run measurement](docs/benchmark-1000-results.json)
- Manual acceptance contract: [matrix](docs/acceptance-matrix.md)
- Detailed release status: [implementation report](docs/implementation-report.md)

The benchmark uses direct kernel calls against SQLite, one host, one tenant, four threads, synthetic one-step DAGs. It is not HTTP throughput, production traffic, distributed performance, real model cost or proof of meeting the master prompt's performance targets.

## API and SDK

Base path: `/api/v1`. All tenant endpoints require a bearer session. Auth tokens expire after 12 hours; use role-specific accounts. Submit requires an `Idempotency-Key` header.

| Area | Representative endpoints |
|---|---|
| Identity | POST /auth/register, /auth/login, /auth/logout, /members |
| Registry | GET, POST /agents, /workflows |
| Execution | POST /workflows/{id}/runs; GET /runs, /runs/{id}; POST /runs/{id}/cancel |
| Policy | GET /policies; PUT /policies/{capability} |
| Approval | GET /approvals; POST /approvals/{id}/approve or /reject |
| Credits | GET, PUT /budgets |
| Observability | GET /dashboard, /workers, /audit-events, /audit/verify |
| Playback | GET /runs/{id}/replay |
| Service health | GET /health/live, /health/ready |

Python CLI (from repository):

```bash
python -m agentkernel.cli --help
python -m agentkernel.cli login <organization> <username>
```

The CLI prompts for the password; it returns a short-lived token. Treat that token as a secret and set `AGENTKERNEL_TOKEN` in your terminal using your preferred secure method. Do not paste tokens into Git or logs. Example:

```bash
python -m agentkernel.cli dashboard
python -m agentkernel.cli agents
python -m agentkernel.cli create-agent examples/agent.json
python -m agentkernel.cli runs
python -m agentkernel.cli inspect RUN_ID
```

See `agentkernel/sdk.py` for the typed Python client. A JSON workflow example is provided; replace its agent ID with an actual registered ID.

## Core design

- **Control plane:** FastAPI endpoints, local tenant credential sessions and two roles.
- **Execution plane:** independent trusted Python worker processes; persisted DAG task states, leases, fences, bounded retry count.
- **Persistence:** SQLite WAL on a single local disk, foreign keys and composite tenant relationships, explicit transactions.
- **Firewall:** registered argument schema, agent capability allowlist, current tenant policy default-deny, role-scoped approval bound to immutable task digest, version and deadline.
- **Accounting:** integer credits reserved against both tenant and run caps. Mock model 3 credits, document & simulated record 1 credit each. There are no real charges.
- **Effects:** the simulated invoice ledger inserts transactionally with completion. No shell, URL fetch, arbitrary code, external payment, or provider network call.
- **History:** linked, unanchored audit hashes. Recorded replay is a read-only snapshot; it is not live model re-execution.

See the [architecture](docs/architecture.md), [threat model](docs/threat-model.md), [ADRs](docs/adr/decisions.md), [runbooks](docs/runbooks/local-operations.md) and [interview preparation](docs/interview-preparation.md).

## Optional Docker Compose

```bash
docker compose up --build --scale worker=2
```

Configuration supplied; **not executed or validated** in the build environment (Docker not installed). The API remains bound to localhost and both service types share the named SQLite volume. Containers do not provide hostile tenant isolation; workers execute only the built-in trusted tools.

## Known limits

- The local backend uses single-host SQLite. The hosted profile uses PostgreSQL with a serialized writer lock and one co-located worker loop; neither is a distributed production scheduler. Claim scans may become expensive; no fair tenant scheduler or multi-host guarantees.
- The models and ledger are synthetic. Model fallback is deterministic, no real provider signatures/usage, privacy routing, circuit breakers or streaming.
- Only three registered static capabilities; no arbitrary code/sandbox, dynamic agent tool selection, external effects, memory, realtime tracing, webhook, event streaming, external audit anchoring, or genuine compliance posture.
- Simple role sessions, owner-provisioned approver credentials, per-session logout revocation, but no enterprise OIDC/MFA or tenant identity integration. The local profile must bind locally only; the hosted profile has HTTPS, same-origin controls, bounded requests and demo resource limits. These are not comprehensive production abuse controls.
- The dashboard is dependency-free HTML/CSS/JavaScript, not Next.js/React. Backend lists are bounded rather than paginated. Live data refresh uses polling.
- GitHub Actions passed local and hosted PostgreSQL regression checks on the deployed candidate. The live hosted demo was smoke-tested against actual Render and Neon services; the static Pages sandbox remains available. Docker images remain unverified.
- No exactly-once claim for external effects. The demo ledger guarantees consistency only within its database transaction and application trust boundary.

## Repository

```text
agentkernel/
  agentkernel/       control plane, contracts, persistence, runtime, worker, SDK, CLI, dashboard
  tests/             integration, security, concurrency and failure injection
  scripts/demo.py    reproducible flagship demonstration
  benchmarks/        local measurement
  examples/          JSON agent/workflow definitions
  docs/              architecture, threat model, ADRs, runbooks, evidence, interview Q&A
  Dockerfile         optional non-root container
  docker-compose.yml optional single-host services
  site/              browser-only interactive project showcase
  .github/workflows/ CI and static Pages deployment
```
