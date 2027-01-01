# Refund flow validation

Verified against the local PostgreSQL Compose API with Stripe test mode.

- `python -m unittest tests.test_refunds_postgres` with the disposable test database configured: 8 passed, 0 skipped.
- A 15,000-cent Stripe test payment was created and succeeded.
- The API accepted the request with a stable ordinary idempotency key. Replaying the same key returned the same refund request.
- The request waited for approval. The separate approver approved it; EffectPlane dispatched the Stripe refund and the API returned `REFUNDED`.
- Audit history contained `refund.requested`, `refund.approval_granted`, and `refund.completed`.
- No live Stripe key or real funds were used.

The manual browser-to-API verification used the local `.env` and printed no credentials. The repeatable PostgreSQL tests use a local fake Stripe provider.
