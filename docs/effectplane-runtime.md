# EffectPlane workflow runtime

The hosted PostgreSQL worker checks for the newest active Effect Contract for each claimed, tenant-scoped tool. Claims without an active contract keep the existing synthetic execution path. An active `LOCAL_TX` contract for `finance.record` uses the in-process synthetic adapter; its intent, receipt, simulated ledger row, run budget settlement, and step completion commit together in EffectPlane transaction 2. Reconciliation runs from the hosted worker loop and uses the same per-tenant ledger and fencing checks.

External contracts use the allow-listed HTTP adapter. Configure all three values together:

- `EFFECTPLANE_BASE_URL`: HTTPS origin only.
- `EFFECTPLANE_ALLOWED_HOSTS`: comma-separated exact hostnames. The origin hostname must appear here.
- `EFFECTPLANE_ROUTES_JSON`: fixed handler-to-route map, for example `{"payments.create":{"method":"POST","path":"/payments"},"payments.by_ref":{"method":"GET","path":"/payments/by-ref/{target}","authoritative_404":true}}`.

Handler names in route configuration must match the approved contract's tool, lookup, and compensation handlers. The adapter rejects redirects, disables environment proxy inheritance, requires HTTPS, and sends requests only to the configured origin. If no adapter is configured, an external contract is recorded as a pre-connect no-effect and its budget is released; the worker never falls back to the legacy synthetic tool after a contract is active.

Effect Contracts currently bind to AgentKernel's registered capability names and their existing validated argument models. A reversible external write must supply lookup, compensation, compensation lookup, and an ETag/version precondition contract. For preconditioned dispatch, the worker obtains a live ETag through the contract's configured lookup handler before it commits the intent, then forwards it with `If-Match`.

The reconciliation worker is co-located with the hosted worker for the current single-service deployment. It scans tenant IDs and leases due intents using PostgreSQL `FOR UPDATE SKIP LOCKED`; it opens no database transaction across adapter I/O. Configure `EFFECTPLANE_WEBHOOK_SECRET` to enable signed webhook ingestion.

The PostgreSQL worker integration regression is `test_workflow_worker_dispatches_local_tx_through_effectplane` in `tests/test_effectplane_postgres.py`. Run it and the full Postgres EffectPlane checks with `AGENTKERNEL_TEST_POSTGRES` set to a disposable database URL.
