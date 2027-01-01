# Stripe test webhook verification

The API accepts Stripe events only after validating the `Stripe-Signature`
timestamp and v1 HMAC with `STRIPE_WEBHOOK_SECRET`. The event ID and type are
stored in PostgreSQL with a unique event ID. Replayed deliveries are acknowledged
with `duplicate: true`; webhook payloads are not persisted. Refund completion is
still decided by the EffectPlane result and reconciliation path.

## Local test-mode listener

1. Set `STRIPE_SECRET_KEY` to a test key beginning with `sk_test_` in the ignored
   local `.env` file. Never use `stripe listen --live`.
2. Start `stripe listen --forward-to localhost:8000/api/v1/stripe/webhook` and
   pass its printed `whsec_...` value as `STRIPE_WEBHOOK_SECRET` to the API
   process. Recreate the API after changing this variable.
3. Run `stripe trigger refund.created`. Check the listener reports a successful
   HTTP 200 delivery and query `stripe_webhook_events` for the receipt.
4. To verify rejection and replay handling without sharing a signing secret,
   run `python -m unittest tests.test_refunds_postgres.RefundPostgresTests.test_stripe_webhook_signature_and_duplicate_delivery`.

Stripe CLI and event fixtures use the test account only. CLI verification also
requires network access to Stripe and a valid test account key.

## Current local test session

On 2027-01-01, the CLI listener was started in test mode and its generated
signing secret was saved only in the ignored local `.env`; the API was recreated
with that value. `stripe trigger refund.created` then succeeded and PostgreSQL
recorded the event. Keep the local listener running for that generated secret to
remain useful. Restarting the listener may create a new secret; update `.env`
and recreate the API again. No webhook secret is committed or printed.
