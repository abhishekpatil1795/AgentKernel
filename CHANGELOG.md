# Changelog

## Frontend refresh

- Redesigned the homepage, sandbox entry, sign-in and workspace screens.
- Added a shared brand mark, animated workspace and site backgrounds, a high-contrast sidebar, contextual help and workflow templates.
- New sandbox sessions start with zero agents and no background workers. Sample data is added on request.
- Added a goal-based run form for eligible agents.


## 0.3.0 - security boundary and Coral console

- Local Host and same-origin write validation; actual request body and deadline checks.
- Pre-validation auth rate limits; redacted validation errors and auth audit events.
- Versioned 600,000-iteration PBKDF2 password records with successful-login legacy upgrade.
- Secure default loopback binding, proxy headers disabled, explicit container-local mode.
- Hallmark Coral console redesign, light default and preserved dark mode, table-first overview.
- Product security coverage report and five new regression tests.

## 0.2.0 - local reliability and console refinement

- Revocable bearer sessions across API, SDK, CLI and dashboard; expired session cleanup.
- Normalized oversized-request security responses and inactive authentication limiter cleanup.
- Execution status filter, retained unsaved policy selections, session-aware async requests and improved keyboard access.
- Refined dark/light console surfaces, typography, responsive controls and sign-in layout.
- Two new backend regression tests, isolated UI logic verification runner and CI smoke check.
- Windows instructions support installed Python 3.13 without invoking the Windows Python launcher.

## 0.1.0 — local verification release

- Tenant-scoped authenticated API, immutable agent and workflow versions.
- SQLite durable DAG execution, separate worker processes, fenced lease recovery and local atomic ledger.
- Default-deny capability policies, exact approval records, synthetic credit reservations.
- Local dashboard, Python SDK and CLI, recorded playback and hash-linked auditing.
- Adversarial unittest suite, real worker-kill demonstration and local benchmark.
- Optional container/CI configuration, unvalidated on hosted infrastructure.
