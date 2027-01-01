# Security self-review

Date: 2027-01-01 · Scope: current local PostgreSQL/API, API-key authentication,
refund webhook boundary, OIDC state handling, and Compose configuration. This is
the project team's own code review and targeted local verification. It is not an
outside review, penetration test, certification, or production security claim.

## Findings and fixes

| ID | Severity | Status | Evidence and impact | Fix and verification |
|---|---|---|---|---|
| SELF-01 | Medium | Fixed | API-key request counts were process-local, so multiple API replicas each allowed a separate 120/minute budget. | Store a minute bucket by API-key digest in PostgreSQL with an atomic upsert. Two API instances share the counter; the PostgreSQL test alternates 121 requests and observes request 121 return 429 with `Retry-After: 60`. |
| SELF-02 | Medium | Fixed | Login and registration throttles were process-local and could be multiplied across API replicas. | Added a PostgreSQL/SQLite-backed per-client digest bucket with an atomic upsert. The PostgreSQL test alternates login attempts between two API instances and observes attempt 31 return 429. |
| SELF-03 | Medium | Fixed | The refund API had no Stripe webhook signature verification or durable delivery deduplication boundary. An unsigned event or replay could be treated as trusted by a future consumer. | Added Stripe timestamp and HMAC-SHA256 validation, a one-megabyte body cap, constant-time signature comparisons, and a PostgreSQL unique event-ID receipt table. Invalid signature returns 400; first signed delivery is acknowledged once and a replay returns `duplicate: true`. Stripe CLI test-mode `refund.created` trigger was forwarded and one receipt row was observed. |

## Controls checked

- API-key scopes and revocation remain enforced by the API; key digests are
  stored, and rate buckets persist only a digest, minute, and count.
- Refund rules, exact approval role, stable EffectPlane idempotency key, and
  tenant-scoped request/audit reads remain enforced by server code. Refund
  status reconciliation remains authoritative; webhook receipt does not itself
  assert refund completion.
- OIDC login state is stored durably, expires, and is consumed with a delete
  before callback validation, preventing state replay. Local Keycloak login was
  previously exercised by `npm run test:oidc`.
- `.env` is ignored by Git (`git check-ignore .env` returned `.env`). No secret
  values were recorded in this document or added to tracked files.
- The Python advisory scan found advisories affecting pinned `PyJWT 2.10.1`.
  The pin is now `PyJWT 2.15.0`; the final scan of both requirements files
  reported no known vulnerabilities.
- Compose binds API and observability ports to loopback. The PostgreSQL service
  is not published to the host. These are local Compose settings, not a review
  of a hosted network perimeter.

## Residual risks and coverage limits

- Authentication limits are per client address. Distributed attacks from many
  addresses can still spread attempts; add identity-aware abuse controls and
  operational alerting before a public deployment.
- Webhook receipts are deduplicated but have no retention cleanup yet. The
  endpoint records receipt metadata and does not apply refund state transitions;
  the EffectPlane result and reconciler remain the source of refund state.
- The backup volume is local and unencrypted. The restore drill below proves a
  same-host restore only. There is no off-host recovery proof or production RPO.
- A local self-review cannot validate a future host's secret store, TLS/proxy
  behavior, provider account permissions, incident response, or production
  tenant isolation under its actual topology. No outside security review was
  performed.
- This review did not include live scanning, hostile tenant code, source-history
  secret scanning, comprehensive dependency advisory analysis, or production
  load/chaos testing.

## Targeted verification

```text
python -m unittest tests.test_refunds_postgres.RefundPostgresTests.test_api_key_limit_is_shared_by_api_instances tests.test_refunds_postgres.RefundPostgresTests.test_authentication_rate_limit_is_shared_by_api_instances tests.test_refunds_postgres.RefundPostgresTests.test_stripe_webhook_signature_and_duplicate_delivery
Ran 3 tests ... OK
python -m unittest discover -s tests
Ran 107 tests in 100.287s
OK
npm.cmd audit --audit-level=moderate
found 0 vulnerabilities
python -m pip_audit -r requirements.txt -r requirements-cloud.txt
No known vulnerabilities found
```

After the `PyJWT 2.15.0` pin was installed into the temporary test environment,
`python -m unittest discover -s tests` also passed all 107 tests in 98.810s.

The Stripe CLI verification used a test-mode key only. `stripe trigger
refund.created` succeeded, the local listener forwarded the signed event, and
PostgreSQL showed `refund.created|1`. The local API was recreated without the
ephemeral listener signing secret after the drill; set a new listener secret
when repeating the test.

Release recommendation: continue local/pilot preparation only. Production
customer onboarding still requires the listed operational controls, legal
review, and an outside security review.

`pip-audit` was installed in a temporary environment under the system temp
directory; it is not an application dependency. The final scan covers the
pinned runtime requirements. As with all advisory scans, zero findings does
not establish absence of vulnerabilities or replace review of reachable code.
