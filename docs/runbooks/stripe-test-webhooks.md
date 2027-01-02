# Tenant webhook configuration

Provide separate JSON objects in `STRIPE_WEBHOOK_SECRETS` and `EFFECTPLANE_WEBHOOK_SECRETS`, mapping each tenant ID to its own signing secret. Use unique secrets for each tenant and protocol. Keep values in the deployment secret store. Missing entries fail closed.

Stripe test deliveries go to `POST /api/v1/stripe/webhook`. Configure separate test destinations for tenant keys. Only the matching destination can authenticate an event. Shared Stripe accounts require upstream isolation or filtering to avoid unrelated deliveries. PaymentIntent metadata must include `agentkernel_tenant`. The adapter writes that ID and `agentkernel_request` to the refund. Signed refund.created, refund.updated and refund.failed events require test mode, a recognized status and a signature within five minutes. Only a matching successful refund can confirm an uncertain ledger entry. Polling resolves other outcomes. Event IDs are deduplicated per tenant.

Generic test payment deliveries use `POST /api/v1/effectplane/webhooks`. Send a JSON object with tenant_id, intent_id, webhook_id, integer Unix timestamp, event payment.confirmed, status CONFIRMED and digest equal to the canonical intent payload digest. Supply the lowercase hexadecimal HMAC-SHA256 over the raw body as X-EffectPlane-Signature. The API requires a five-minute window and a payments.create operation. Stripe refund intents are excluded.

Invalid signatures return 401. A duplicate verified delivery returns a success acknowledgement. Monitor CHECKING and ESCALATED requests, compare provider evidence against tenant, payment and amount, and retain the original idempotency key. Never use a live Stripe credential.
