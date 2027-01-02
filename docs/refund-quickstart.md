# Refund flow quickstart

The refund API is hosted-mode PostgreSQL functionality. Local SQLite and the public browser sandbox do not run this flow. Provider calls use Stripe test mode only when `STRIPE_SECRET_KEY` begins with `sk_test_`; an unset key selects the local fake provider with the synthetic payment `pi_demo_1000` (50,000 cents). The app reports which adapter is active.

## Current policy defaults

- Maximum one request: 50,000 cents.
- Payment age: at most 30 days.
- Daily tenant budget: 100,000 cents (`REFUND_DAILY_LIMIT_CENTS` overrides it).
- Human approval: required above 10,000 cumulative cents per payment or for a customer note. Only the separate `approver` role can decide.
- A payment cannot be refunded for more than its original amount across non-rejected requests.

All amounts are integer minor currency units. Configure your business values before pilot use.

## API sequence

1. Use an eligible USD test payment tagged with the tenant ID in `metadata.agentkernel_tenant`, or the local fixture. Authenticate through `/api/v1/auth/login` and retain the returned bearer token securely.
2. Create a request with a stable `Idempotency-Key` (up to 200 characters):

   ```http
   POST /api/v1/refunds
   Authorization: Bearer <token>
   Idempotency-Key: order-123-refund-1
   Content-Type: application/json

   {"payment_id":"pi_<test-payment-id>","amount":5000}
   ```

3. Enroll the approver through the [operator delivery flow](../README.md#reviewer-enrollment-and-credentials). Read `/api/v1/refunds` or `/api/v1/refunds/{request_id}`. An amount above the approval threshold is `PENDING_APPROVAL`.
4. An approver posts `{"approved":true}` or `false` to `/api/v1/refunds/{request_id}/decision`.
5. Poll the status endpoint. `CHECKING` means the outcome is uncertain; the reconciler looks up the EffectPlane intent before another dispatch. Inspect `/api/v1/refunds/{request_id}/audit` for request, decision, uncertain and terminal events.

The API derives a tenant-scoped request UUID from the key. Reuse the same key after a client timeout. A changed payment or amount with the same key is rejected. Never send a live Stripe key to this deployment.

## Model worker configuration

Model calls happen in the worker process. `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` are optional; both APIs use bounded 15-second requests. Configure secrets in the worker’s secret store, never source control. Ordered `openai` / `anthropic` fallbacks can be selected per immutable agent version. The UI and demo default to mock providers. Model responses are stored as untrusted output and do not grant capability or approval.

See [EffectPlane runtime](effectplane-runtime.md) for dispatch and reconciliation details, and [local operations](runbooks/local-operations.md) for the current local setup. This quickstart does not claim a production deployment recipe.
