# AgentKernel 0.2.0 upgrade report

## Scope
Refine the existing local reference kernel rather than replace its architecture.
No production credentials, external model calls, schema migration, new dependency,
or external effects were introduced. The original ZIP remains intact.

| Priority | Finding in 0.1.0 | Resolution in 0.2.0 |
|---|---|---|
| High | Browser sign-out cleared storage but left bearer session usable | Authenticated POST /api/v1/auth/logout deletes exactly the current token digest, exposed in UI, CLI and SDK |
| Medium | Early 413 error omitted standard response headers | Error includes no-store, nosniff, request correlation and problem JSON |
| Medium | Stale auth responses could affect a different session | Browser drops responses when captured token no longer matches |
| Medium | Rate limiter's IP-key cap could remain full forever | Reclaims inactive issued keys when full |
| Medium | Polling could overwrite unsaved policy selections | In-memory policy drafts survive re-render and are discarded on sign-out |
| Medium | Long execution lists lacked a status filter | Filter within the latest bounded API results |
| Medium | Narrow controls and fragmented console hierarchy | Text actions, keyboard-scrollable tables, improved spacing and contrast tokens, responsive hit targets |
| Medium | Windows instructions required unavailable Python launcher runtime | Use installed python executable and compatible Python 3.12+ environment |

The revocation endpoint does not cancel requests already authorized in flight.
If logout cannot reach the API the client clears its session and explicitly warns
that the prior token may remain valid until expiration. The IP limiter remains
process-local; production rate limiting, TLS, public deployment and distributed
execution are outside this release. A policy draft can still become stale if another
owner session changes a policy; version-aware collaborative editing is future work.
The UI filter operates on the server's latest bounded list, not historical search.

## Actual verification (Windows, Python 3.13.15, Node 24.22.1)

- Original unittest suite: 20/20 passed.
- Added regression tests initially failed (missing logout endpoint and header on 413).
  Both passed after implementation.
- Full updated unittest suite: 22/22 passed, including original tenant isolation,
  budget, cancellation, policy/approval, and real-worker crash tests.
- Flagship demo: eight checks passed including worker kill/reclaim, model fallback,
  independent-role approval, replay, default-deny enforcement and budget exhaustion.
- Node JS syntax check passed.
- Isolated UI logic check: real API + worker with a disposable DB passed all nine
  page render functions, provisioning, approval, playback, filtering, policy drafts,
  and revoked-token verification. This is a DOM test double, not a browser test.
- Impeccable screenshot command could not launch Chromium (Crashpad process error).
  Desktop/mobile rendered layout, screen readers, visual contrast and touch gestures
  remain unverified; no numeric UX score is claimed.
- Hosted CI, Docker and production deployment were not executed.
- A Starlette TestClient deprecation warning was observed; it did not prevent tests
  from passing. Older benchmark/demo evidence is historical v0.1.0 evidence.

## Reproduce
From the extracted project directory:

    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    .\.venv\Scripts\python.exe -m unittest discover -s tests -v
    .\.venv\Scripts\python.exe scripts/demo.py
    node --check agentkernel/static/app.js
    .\.venv\Scripts\python.exe scripts/ui_check.py

Node 18+ is required for UI smoke testing. Run the API and worker in separate
terminals as described in README for interactive testing. Review both themes,
all pages, keyboard navigation and mobile widths before shipping.

## Remaining roadmap (not implemented)
Production identity and revocation integration, external audit anchoring, tenant
fair scheduling, multi-host persistence and worker coordination, version-conditional
policy mutations, browser visual tests, production observability and authenticated
deployment. Retain local-only binding and synthetic capabilities until the required
security boundaries are designed and tested.
