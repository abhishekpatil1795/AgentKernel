# Public sandbox security review

Date: 2026-12-22. Scope: browser-only GitHub Pages UI, mock adapter and static deployment. Mode: greenfield, harden and verify (product-security-audit toolkit). No production backend changes or live third-party scanning. Only fictional data is appropriate.

## Findings and mitigation

| ID | Severity | Status | Control | Evidence / impact | Mitigation and verification |
|---|---|---|---|---|---|
| DEMO-01 | High if misrepresented | Accepted for synthetic demo only | 1, 9, 29, 30, 31 | All browser code/storage is controlled by the visitor. There is no trusted identity or tenant boundary. | Explicit simulation disclosure on login/dashboard/README. Shared public code, no actual credentials or real session tokens. Simulated owner/approver separation tested. No production authorization claim. |
| DEMO-02 | Medium | Mitigated for scope | 2, 13, 14, 16, 33, 36, 44, 47 | A public login lookalike could collect sensitive passwords or connect to a local API. | Read-only fictional code; no fetch, no remote API, no external execution; meta CSP restricts connections and form submissions, script/style sources same-origin. Existing escaped HTML render helpers retained. CSP browser enforcement and header-level framing not exhaustively verified. |
| DEMO-03 | Medium | Mitigated in mock logic | 6, 40, 41, 42, 49 | Malformed workflows, approval replay, budget bypass, arbitrary capability, unbounded records. | Bounded input and records; dependency validation; default-deny capability logic, credit checks and state checks. Node regression test exercises cycle, duplicate submission, insufficient budget, approval role and replay, tenant-scoped lookup. |
| DEMO-04 | Informational | Accepted | 8, 35, 43, 50 | Browser state and illustrative hashes can be edited or cleared, no durable evidence. | Explicit labels; export fictional JSON, reset tab state. Actual local kernel security report is separate. |
| DEMO-05 | Informational | Partial | 21, 23, 24, 37, 38, 39 | Static surface only, repository remains public. | Pages workflow uploads only site; no new package dependencies. No comprehensive credential-history or CVE scan performed. |

## Tests

- node --check site/app.js: passed.
- node --check site/sandbox.js: passed.
- node tests/sandbox-smoke.cjs: passed (mock login, sign-up, unauthenticated access, separate workspaces, policy denial, credit limits, lifecycle and replay, DAG cycle validation, JSON export and reset).
- Real backend remains unchanged; existing backend CI retained and sandbox test added.
- Not a penetration test, certification, or production security guarantee. CSS/browser interaction coverage and deployed security headers not fully verified.

## Release recommendation

Suitable for a public portfolio simulation with fictional data only. Block actual credentials, real payments, real tools, customer data, and public backend deployment until a separately scoped trusted-service security architecture and production review exist.

References: [MDN CSP connect-src](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/connect-src), [MDN CSP form-action](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/form-action).
