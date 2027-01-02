# AgentKernel

AgentKernel is a Python control plane for building and running governed AI agent workflows. It stores workflow state, checks tenant policy and approvals, tracks simulated credits, and records an auditable execution history.

**EffectPlane** adds durable tracking for external actions that may time out or return an uncertain result. It records intent before dispatch, keeps evidence, and reconciles uncertain outcomes instead of blindly repeating a write.

[Hosted demo](https://agentkernel-cloud-demo.onrender.com/) · [Browser sandbox](https://abhishekpatil1795.github.io/AgentKernel/sandbox.html) · [Architecture](docs/architecture.md) · [EffectPlane runtime](docs/effectplane-runtime.md) · [CI](https://github.com/abhishekpatil1795/AgentKernel/actions)

> AgentKernel is a reference project. The built-in tools use synthetic data. The demo does not make real model calls, send email, or move money. EffectPlane's outbound adapter is opt-in and must be configured with reviewed contracts and fixed routes.

## What it does

- Runs persistent workflow DAGs with leased workers and fenced task recovery.
- Applies tenant-scoped capabilities, policy checks, role-based approvals, and credit limits.
- Records linked audit events and supports read-only run inspection.
- Uses EffectPlane contracts and a PostgreSQL ledger to track external effect intent, receipts, idempotency windows, reconciliation, and compensation.
- Includes a static browser dashboard and a local SQLite profile.

## How execution works

```mermaid
flowchart LR
  Client --> API[FastAPI control plane]
  API --> Gate[Tenant policy and approval checks]
  Gate --> Queue[Persistent workflow DAG]
  Worker[Leased worker] --> Queue
  Worker --> EP[EffectPlane contract and intent ledger]
  EP --> Adapter[Configured adapter]
  Adapter --> Provider[External service]
  EP --> Evidence[Receipts, reconciliation, audit]
  Evidence --> DB[(PostgreSQL)]
```

The local profile uses SQLite for the existing synthetic workflow tools. The hosted PostgreSQL profile runs the EffectPlane ledger and worker integration. EffectPlane commits a dispatch intent and budget hold before adapter I/O, then records the response or transport evidence in a second transaction. An uncertain result is not treated as a confirmed failure. The system reconciles through an authoritative lookup or escalates when safe recovery cannot be established.

EffectPlane reduces duplicate effects under the tested contract and failure assumptions; it cannot promise exactly-once behavior from an arbitrary provider. See [runtime configuration and limits](docs/effectplane-runtime.md).

## Try the hosted demo

Open the [AgentKernel hosted demo](https://agentkernel-cloud-demo.onrender.com/) to create a fictional workspace, start the synthetic workflow, and inspect its approval and audit history. The service may sleep when idle. Use fictional data and a unique demo password.

The [browser sandbox](https://abhishekpatil1795.github.io/AgentKernel/sandbox.html) is separate from the backend. It uses fictional records in the browser and is not real authentication.

### First workspace

1. Create a workspace or accept an invitation.
2. Under **Agents**, choose the tools your AI helper may use. Under **Rules**, choose which tools need a reviewer.
3. Under **Workflows**, choose a sample template. Use **Start with a goal** for an eligible agent.
4. Use **Approvals** to review a step, **Run history** to see what happened, and **Activity log** to look up decisions.

The [public home](https://abhishekpatil1795.github.io/AgentKernel/) shows an interactive example. The browser sandbox offers demo owner and reviewer entry. The sign-in page and the public home share a new mark, an animated desert background, and pause controls.

### Model providers

`model.generate` supports ordered `openai` and `anthropic` providers as well as local `mock-primary` / `mock-backup`. Configure `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` only in the worker environment; the hosted API adapters use 15-second HTTP timeouts and optional local Ollama uses 120 seconds and responses never authorize tools or refunds. Each result and audit event records provider, model, input/output tokens and an estimated `cost_microusd`, using default rates of $0.10/$0.50 per million input/output tokens. Override rates with the corresponding `*_INPUT_USD_PER_MILLION` and `*_OUTPUT_USD_PER_MILLION` variables. The demo and new agents default to mocks, so running them does not make paid calls. Rates checked against the [OpenAI API pricing table](https://developers.openai.com/api/docs/pricing) and [Claude Haiku 5.5 API pricing](https://platform.claude.com/docs/en/models/haiku-5-5/overview).

## Run locally

Python 3.12 or newer is required. Create a virtual environment and install the pinned dependencies:

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\python.exe
# Linux/macOS:        .venv/bin/python
python -m pip install -r requirements.txt
python -m agentkernel
```

Open `http://127.0.0.1:8000/`. In a second terminal, start a worker:

```bash
python -m agentkernel.worker --id worker-a
```

The API and workers use `data/agentkernel.db` by default. They must run from the same project directory and share the same database path. The API binds to localhost for development.

## Bounded agent runs

Use `GET /api/v1/tools` to inspect the registry. An owner submits a goal, tool names and a credit budget to `POST /api/v1/agents/{agent_id}/runs` with an idempotency key. Include `model.generate` and the requested tool capabilities in the agent version and configure tenant policies for each. Track, approve, cancel and replay execution through the existing run and approval endpoints.

The loop defaults to eight model turns and a 120-second scheduling deadline, including time spent waiting for approval. A provider call already in progress follows its provider timeout. A goal sent to a configured model provider should contain only data approved for that provider. The published tools run locally, including simulated finance recording and a read-only MCP inspector with a pinned in-process transport. Agent runs do not dispatch through external EffectPlane bindings.

Workflow arguments can reference a direct predecessor with `{"step":"inspect","field":"word_count"}`. Only declared scalar outputs with compatible types are eligible. The worker resolves them before creating an approval or claiming the dependent step.

Interactive callers can save an expiring response-style preference through `PUT /api/v1/memory` with `{"style":"concise","ttl_seconds":86400}`. Opt in per run with `"use_memory":true`. Delete the preference with `DELETE /api/v1/memory` and an empty JSON body. Existing run records retain their original prompt for replay.

## EffectPlane Phase 4 extensions

The offline OpenAPI drafter reads explicit `x-effectplane-*` extensions and returns contracts with `status="draft"`. It makes no model or network calls and cannot activate a contract. A person must review and approve a contract before runtime use.

The gateway is a Python facade over the fenced dispatcher. It requires explicit tenant, run, node, contract, worker fence, and reservation data. It is not an open URL proxy and does not add a public route. Hosts must supply an adapter that enforces their reviewed destination policy.

See [Phase 4 extension guide](docs/effectplane-extensions.md) for the supported extensions and integration boundaries.

## Verification

Run the local regression suite and checks:

```bash
python -m unittest discover -s tests -v
node --check agentkernel/static/app.js
python scripts/ui_check.py
python scripts/demo.py
```

For tests requiring PostgreSQL, set `AGENTKERNEL_TEST_POSTGRES` to a disposable PostgreSQL database URL, then run:

```bash
python -m unittest discover -s tests -v
python scripts/demo.py
python -m benchmarks.run_effect_benchmark --runs 150 --seed 17
```

The PostgreSQL benchmark drives EffectPlane and stable-key simple retry code against the same local flaky ASGI server. A historical 100-run result confirmed all 100 effects with zero missing or duplicate effects for both strategies; EffectPlane reconciled 69 outcomes and had a higher local p95 (197 ms versus 9 ms). That result does not show a correctness advantage over this simple retry baseline or establish provider throughput. The separate chaos tests cover expired idempotency horizons and stale-worker fences. Results are in [benchmark_results.json](benchmarks/benchmark_results.json) and [benchmark_summary.md](benchmarks/benchmark_summary.md).

## Project map

| Path | Purpose |
| --- | --- |
| `agentkernel/` | API, workflow runtime, persistence, worker, SDK, CLI, and dashboard |
| `agentkernel/effectplane/` | Contracts, dispatcher, ledger, reconciliation, bridges, API, drafter, and gateway |
| `agentkernel/migrations/` | PostgreSQL EffectPlane schema migration |
| `tests/` | Regression, PostgreSQL, EffectPlane, and fault-injection tests |
| `chaos_mocks/` | Simulated hostile service behavior used by EffectPlane tests |
| `benchmarks/` | Reproducible benchmark scripts and result artifacts |
| `docs/` | Architecture, security model, runtime setup, and operations guidance |

## Current boundaries

- The default model providers and finance ledger are synthetic. Optional OpenAI/Anthropic calls send prompts to those providers; the refund path can call Stripe test mode only and routes the financial effect through EffectPlane.
- The hosted single-service mode can run worker and reconciler in-process. The local Compose stack also supports separate API, worker, and reconciler containers; neither mode is a claim of multi-region or production scheduler guarantees.
- Contract approval, tenant scope, current database state, and fencing remain runtime requirements. A drafted contract is never executable by itself.
- PostgreSQL locking and trigger behavior must be verified on PostgreSQL; SQLite tests do not prove those guarantees.
- Login limits use a shared rolling 60-second window of 30 admissions per client and 30 per normalized organization and username. API credentials have a separate 120-per-minute limit per key. Run Uvicorn with `--no-proxy-headers` and set `TRUSTED_PROXY_CIDRS` only for reverse proxies you administer that append the actual peer. An empty list trusts the direct peer only. Hosts must synchronize clocks.
- OIDC requires explicit issuer and subject provisioning. Browser sessions from SSO use HttpOnly cookies. Password sign-in still uses bearer sessions in tab storage. See [local OIDC](docs/oidc-local.md).
- The local Compose stack supplies a daily dump job, Prometheus scrape and local Alertmanager receiver. Remote delivery, recovery objectives and independent security review remain deployment responsibilities.

## Reviewer enrollment and credentials

1. A signed-in owner submits a username to `POST /api/v1/members`. The response contains an invitation reference. Password fields are rejected.
2. An independent administrator checks the tenant, proposed username and intended recipient against their own directory. Run `python -m agentkernel.invite REFERENCE` on the trusted host against the same database. For local Compose use `docker compose exec api python -m agentkernel.invite REFERENCE`. Deliver the printed one-use code directly to that reviewer through a private channel. It expires after 15 minutes. The initial invitation expires after 24 hours.
3. The reviewer chooses **Accept invitation** on the sign-in screen or submits `invitation` and a new `password` to `POST /api/v1/auth/accept`. Existing approvers created through the old owner-password flow must enroll under a fresh username. Retire their old credentials and review outstanding approvals before resuming processing.

The administrator controls delivery. A compromised directory, administrator or recipient can defeat human independence. The application cannot establish that two identities belong to different people.

Owners can create expiring keys with `POST /api/v1/api-keys` and revoke them by ID. Available scopes are `read` and `write`. Key management, enrollment, approval decisions and EffectPlane writes require interactive sessions. A write key can initiate a refund within policy. Rotate previously issued keys after reviewing access.

## Audit signing and refunds

Provide the same randomly generated `AUDIT_SIGNING_KEY` of at least 32 characters to all writers before initializing a new signed tenant. Store it outside the database. The kernel and EffectPlane sign each tenant’s latest sequence and chain hash with HMAC-SHA256 in the append transaction. Without the key, fresh stores use hash linking alone. Existing signed chains reject appends when the key is missing or wrong. For an existing unsigned store, independently verify and archive the chain before a supervised initial anchor migration. Automatic trust of existing unsigned history is disabled. A database rollback that restores a previously valid signed head still requires an independently retained checkpoint for detection. The separate refund event table has no independent signature.

PostgreSQL refund intake requires an owner. The API stores the requester and requires a different, enrolled approver for reviewed requests. Legacy requests without a recorded requester need manual review. The payment ceiling and approval threshold count all non-failed, non-rejected requests for that payment across all dates. The daily budget counts requests by UTC intake date. Any customer note requires human review. Unknown outcomes retain exposure. Cancellation returns 409 while an effect is unresolved. Recover through the original intent and key. Never create a replacement request solely because an outcome is uncertain.

The local fake provider is shared across services. Stripe test payments must be succeeded USD PaymentIntents with `metadata.agentkernel_tenant` equal to the AgentKernel tenant ID. See [webhook setup](docs/runbooks/stripe-test-webhooks.md). Real-money operation is outside this release.

For design details, start with the [architecture](docs/architecture.md), [threat model](docs/threat-model.md), [EffectPlane runtime guide](docs/effectplane-runtime.md), and [extension guide](docs/effectplane-extensions.md).

The [refund quickstart](docs/refund-quickstart.md) documents the PostgreSQL API flow, policy defaults, Stripe test mode boundary and stable idempotency key requirements.

Run the local system benchmark with `make benchmark`. It reads only `AGENTKERNEL_TEST_POSTGRES` from the process environment or `.env`, creates and drops a temporary schema, and sends requests only to the in-process chaos API. It does not call Stripe or model providers. Results are written to `benchmarks/benchmark_results.json` and `benchmarks/benchmark_summary.md`.
