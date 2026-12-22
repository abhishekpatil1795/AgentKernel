# AgentKernel v0.3.0 product security assessment

**Date:** 2026-12-21. **Mode:** audit, harden, verify. **Scope:** local FastAPI control plane, trusted worker processes, SQLite, UI, SDK, CLI, repository configuration. Python 3.13.15, Node 24.22.1; disposable databases only. All tools and finance effects remain synthetic. No live external service, credentials, customer data, public endpoint or third-party target was tested.

**Release decision:** release for local developer demonstration with accepted residual risks. Block public/production or confidential-data use. This is an engineering audit, not a certification or exhaustive penetration test.

## Findings and remediation

| ID | Severity | Status | Control | Evidence/location and impact | Fix / verification |
|---|---|---|---|---|---|
| SEC-001 | High (local browser boundary) | Fixed for tested scope | 13, 44, 49 | Previously accepted arbitrary HTTP Host and cross-origin write requests; local API exposed to browser-origin confusion and DNS rebinding scenarios. | TrustedHostMiddleware limits names to localhost/127.0.0.1 (testserver only injected store). Present foreign Origin rejected for writes. Tests reproduced 200 on untrusted host then passed 400/403 and accepted same origin. Does not replace network isolation. |
| SEC-002 | Medium | Fixed | 6, 40 | api.py trusted declared Content-Length; ASGI test supplied excess bytes and reached validation instead of size rejection. | BoundedBody validates single length, rejects transfer encoding, checks actual byte count and mismatch, applies 10s body deadline, replays capped body. Regression initially 422, now 413/400. HTTP server framing also applies. Timeout branch not separately stress-tested. |
| SEC-003 | Medium | Fixed with legacy transition | 5, 31 | auth.py used unversioned PBKDF2-HMAC-SHA256 at 310k iterations. | 600k work factor, versioned salt/hash; legacy records upgrade after successful login, wrong password leaves old record untouched. Test passes. OWASP Password Storage Cheat Sheet provides the PBKDF2 work-factor guidance. Existing records not used since upgrade remain legacy. Back up before upgrading; older code cannot verify upgraded format, so rollback requires original DB snapshot or compatible code. |
| SEC-004 | Medium | Fixed for local auth limiter | 8, 12, 40 | Malformed login calls were validated before limiter and not counted. | Count register/login requests before body parsing; 429 with Retry-After after 30 per IP per minute. Generic warnings omit organization, username, token and password. Test reproduced 422 instead of 429, now passes. Still process-local; no general network DDoS protection. |
| SEC-005 | Medium | Fixed | 6, 42 | Validation error reflected arbitrary JSON field names. | Only trusted location category and error type, max 30 errors, request ID; test marker no longer reflected. Detailed field locations are intentionally less specific. |
| SEC-006 | Medium | Fixed by default | 37, 49 | CLI accepted non-loopback bind; proxy headers defaulted on in Uvicorn. | Reject other bind addresses unless explicit container-local mode for 0.0.0.0; disable forwarded header trust. CLI rejected attempted public bind. Docker recipe uses explicit mode and localhost published port. Docker execution not tested; container mode must not be published publicly. |
| SEC-007 | Medium | Mitigated | 7, 14, 31 | Sign-in form previously defaulted to GET if JS listener failed. | Explicit POST and same-origin login action, CSP form-action self, noscript note. Dynamic forms POST by default. Permissions-Policy and COOP added. Existing CSP and escaped text rendering retained. Static inspection only for no-script browser behavior. |
| SEC-008 | Low | Fixed | 8, 31 | Login/logout events absent from tenant audit chain. | Record successful login and revoked-session logout with actor ID only; generic login failure and rate-limit logs. Legacy-upgrade test verifies auth.login; existing audit-chain test passes. No production alert pipeline. |
| SEC-009 | High for production | Open | 4, 17, 30, 35, 37 | Local HTTP, bearer token in browser tab session storage, owner provisions approvers, SQLite unencrypted at rest. | Local-only scope. Independently managed identity/MFA, TLS, secure browser credential architecture, encryption and role review required for production. |
| SEC-010 | Medium | Open | 21, 24, 38, 39 | No complete transitive lock/SBOM or vulnerability scanner; source ZIP lacks Git history; CI actions use version tags. | Align requirements and project dependencies to locally tested installed versions and explicitly declare Starlette; read-only CI permissions and pip check. Fresh installation and hosted CI, advisory scan, SBOM and history scan remain pending. |
| SEC-011 | Medium | Open | 36, 40, 43, 47 | Bounded lists and active runs but total retained records, replay audit scans, disk and tenant count not fully bounded; workers trusted; audit chain unanchored. | Production retention/quota design, protected backups/restoration, independent external audit anchor and isolated workers. Existing fence, exact approval, default-deny registry, synthetic ledger remain tested. |

## Control coverage (50 checks)

Pass means observed in the local code or test scope, not production certification. Partial means meaningful control plus residual risk or a verification gap.

| # | Control | Result | Evidence / boundary |
|---|---|---|---|
| 1 | Authentication | Pass | Opaque bearer resolution, expiry, logout, auth/cross-tenant tests. No external identity. |
| 2 | Hide API keys | Partial | No real providers or bundled service keys were required; narrow redacted source scan only, no full secret scanner. |
| 3 | Secure database | Partial | SQLite scoped parameter bindings, foreign keys and transaction tests; OS file ACL/encryption not assessed. |
| 4 | HTTPS | Partial | Local HTTP is deliberate. Public TLS absent. |
| 5 | Password hashing | Pass | Unique random salts, 600k PBKDF2-HMAC-SHA256 and legacy rehash regression. |
| 6 | Server validation | Pass | Bounded typed contracts, actual request size, DAG checks and redacted errors. |
| 7 | XSS | Partial | CSP, e() escaping, textContent and no inline handlers; actual browser payload/DOM tests unavailable. |
| 8 | Monitoring | Partial | Auth login/logout audit and generic security warnings; no external monitoring or alerting. |
| 9 | Admin routes | Pass | Owner checks and separate approver role; negative tests. |
| 10 | Parameterized queries | Pass | Reviewed API/auth/kernel SQL binds user-supplied values. |
| 11 | Environment | Partial | Local DB config and loopback default; no production environment schema. |
| 12 | Rate limiting | Partial | Auth 30 requests/minute per IP, malformed inputs counted, bounded key map; no distributed/general policy. |
| 13 | CORS | Pass | No CORS grant; present foreign write Origin denied; local host allowlist. |
| 14 | Security headers | Pass | CSP, no-store, frame denial, nosniff, referrer, permissions and COOP. Docs UI CSP exception retained. |
| 15 | Session cookies | N/A | No cookie-based session; bearer token reviewed under 31. |
| 16 | CSRF | Partial | Explicit bearer header not ambient cookies, same-origin write guard, POST form. Browser test unavailable. |
| 17 | Password reset | N/A | No password reset endpoint. Recovery capability still a production gap. |
| 18 | File uploads | N/A | No upload endpoint. JSON contracts bounded. |
| 19 | Payments | N/A | Simulated local ledger only, no real payment, prices or webhook. |
| 20 | Debug mode | Pass | FastAPI default debug false; app handled validation and domain errors without stack traces. |
| 21 | Vulnerable dependencies | Not tested | pip check passed compatibility only. pip-audit unavailable; no authoritative CVE scan completed. |
| 22 | Unused packages | Partial | Direct runtime imports inspected; all declared main packages serve API, client or transport. No full dependency pruning scan. |
| 23 | Exposed files | Partial | Static mount limited to static folder; package excludes databases, venv, hidden secrets. No production asset scan. |
| 24 | Git history | Not tested | Source ZIP has no Git history. Narrow source scan is not a history scan. |
| 25 | Compromised keys | N/A | No confirmed live key leak. Do not rotate credentials on speculation. |
| 26 | Thorough review | Partial | Architecture, trust boundaries, source/config and local negative tests reviewed; not full pentest. |
| 27 | Protection tests | Pass | 27 backend tests, demo and UI logic check passed. |
| 28 | Report | Pass | This report tracks fixes, evidence and residual risk. |
| 29 | Object authorization | Pass | Tenant-scoped runs, workflows, approvals, history; cross-tenant and tamper tests. |
| 30 | Least privilege | Partial | Owner/approver roles; owner provisions identities, no enterprise identity lifecycle. |
| 31 | Token lifecycle | Pass | 12-hour opaque hashes, logout revocation, expired cleanup; tab storage still XSS-sensitive. |
| 32 | Other injection | Pass | Fixed commands/capabilities, structured JSON and bound SQL; no arbitrary execution. |
| 33 | SSRF | N/A | Mock tools do not accept URLs or make outbound calls. CLI target is operator supplied. |
| 34 | Path traversal | Partial | No user download path or uploads; Starlette static mount reviewed, no traversal-specific probe. |
| 35 | Encryption/key management | Partial | Password/session hashes; no data-at-rest encryption or key vault. |
| 36 | Privacy/minimization | Partial | Synthetic data, avoid credentials in error/log responses; no retention/deletion policy. |
| 37 | Infrastructure | Partial | Loopback default, non-root container configuration, capability drop; Docker not run. |
| 38 | Supply chain | Partial | Exact direct tested pins; no complete reproducible lock, SBOM, signatures or advisory scan. |
| 39 | CI/CD | Partial | Read-only workflow permissions, tests and compatibility check; hosted CI/branch policies unavailable. |
| 40 | Resilience | Partial | Actual body cap, timeout, auth limiter, bounded DAG/active runs and leases; no resource exhaustion testing. |
| 41 | Business logic/race | Pass | Budget reservation, duplicate submissions, fences, approval and cancellation regressions. |
| 42 | Safe failures | Pass | Generic auth failure, redacted validation and problem replies; exception smoke checks limited. |
| 43 | Backups/incident response | Partial | Local runbook; no tested recovery drill or incident program. |
| 44 | APIs/integrations | Pass | Typed local API, host/origin checks, idempotency, mocks only. |
| 45 | Mobile | N/A | Responsive site, no native mobile client. |
| 46 | Desktop | N/A | Local CLI/browser service, no installed native desktop bridge. |
| 47 | AI/agent security | Partial | Typed registry, budget, policy, approval digests and fenced execution verified. No real model/sandbox/prompt-injection evaluation. |
| 48 | Embedded/IoT | N/A | No embedded devices. |
| 49 | Secure defaults | Pass | Local binding default, deny unconfigured policies, explicit synthetic demo confirmation. |
| 50 | Release governance | Partial | Findings and test automation; no formal acceptance owner or production release approval. |

## Actual verification

- Original v0.2.0 tests: historical 22 pass. Five new negative tests initially failed on the v0.2.0 code.
- Final suite: 27/27 pass, including the five new regressions and existing worker crash/reclaim, policy, budget, tenant and approval tests.
- Flagship demo eight checks passed; UI logic smoke passed all nine views against local API/worker, including role flow, filter, policy draft, replay, logout.
- JS syntax and Python compilation checked. pip check reported no broken requirements in installed environment, not a CVE check or a fresh install. pip-audit not installed.
- Manual CLI guard check: attempted non-loopback host rejected before server start.
- Hallmark static before: 29 FAIL, 103 REFLEX, 8 WARN. Final static: zero FAIL/REFLEX/WARN. Keeper scan retained 1/1 recorded links and 3/3 fields, UI smoke verified nine page logic paths. Browser rendering unavailable: puppeteer-core missing. No rendered contrast, physical-device, keyboard traversal or pixel-level pass claimed. Local font fallbacks used instead of externally hosted fonts.
- Historical v0.1/0.2 benchmark and demo files remain historical. No new throughput result claimed.
- Narrow redacted source scan returned zero matches for the selected private-key/common credential prefixes and literal bearer patterns. This is not a comprehensive secret scan.
- No full scanner, network exploitation, penetration test, hosted CI, Docker, TLS, deployment, migration of user's real database or external audit certification performed.

## Sources for control choices

- OWASP Password Storage Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html
- Starlette Middleware: https://starlette.dev/middleware/
- OWASP WSTG API Rate Limiting and Resource Consumption: https://wstg.owasp.org/latest/16-API_Testing/06-Rate_Limiting_and_Resource_Consumption/

## Before production

Block public deployment until identity/TLS/credential storage, tenant fairness and resource quotas, restore tests, isolated worker runtime, vulnerability scan, reproducible supply chain and independently anchored audit evidence are addressed. Add browser end-to-end/visual checks. Do not weaken the existing approvals or allow arbitrary effects. Use a fresh local database for this release or back up existing data before the password format upgrade.
