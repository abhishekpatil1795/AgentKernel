"""Stripe test-mode provider using only fixed Stripe API paths."""
from datetime import datetime, timezone
import httpx
from .refunds import Payment


class StripeTestMode:
    def __init__(self, secret_key: str, *, timeout: float = 10):
        if not secret_key.startswith("sk_test_"):
            raise ValueError("Refund service requires a Stripe test-mode secret key")
        self.client = httpx.Client(base_url="https://api.stripe.com/v1", auth=(secret_key, ""), timeout=timeout, follow_redirects=False, trust_env=False)

    def get_payment(self, payment_id: str) -> Payment:
        response = self.client.get("/payment_intents/" + payment_id)
        response.raise_for_status(); data = response.json()
        return Payment(data["id"], int(data["amount"]), datetime.fromtimestamp(int(data["created"]), timezone.utc))

    def refund(self, payment_id: str, amount: int, idempotency_key: str) -> str:
        response = self.client.post("/refunds", data={"payment_intent": payment_id, "amount": amount}, headers={"Idempotency-Key": idempotency_key})
        response.raise_for_status(); return response.json()["id"]
