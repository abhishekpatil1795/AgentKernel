"""Fixed-origin Stripe test-mode adapter and provider status lookup."""

from datetime import datetime, timezone
from hashlib import sha256

import httpx

from .refunds import Payment, ProviderRefund


class StripeTestMode:
    def __init__(self, secret_key: str, *, timeout: float = 8, transport=None):
        if not secret_key.startswith("sk_test_"):
            raise ValueError("Refund service requires a Stripe test-mode secret key")
        self.binding = "stripe-test:" + sha256(secret_key.encode()).hexdigest()
        self.client = httpx.Client(
            base_url="https://api.stripe.com/v1",
            auth=(secret_key, ""),
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def get_payment(self, payment_id: str) -> Payment:
        response = self.client.get("/payment_intents/" + payment_id)
        if response.status_code == 404:
            raise ValueError("Payment is not eligible under refund policy")
        response.raise_for_status()
        data = response.json()
        if (
            data.get("livemode") is not False
            or data.get("status") != "succeeded"
            or data.get("currency") != "usd"
        ):
            raise ValueError("Payment is not eligible under refund policy")
        return Payment(
            data["id"],
            int(data["amount_received"]),
            datetime.fromtimestamp(int(data["created"]), timezone.utc),
            data.get("metadata", {}).get("agentkernel_tenant"),
            True,
        )

    @staticmethod
    def parse_refund(
        data: dict, payment_id: str, amount: int, tenant_id: str, request_id: str
    ) -> ProviderRefund:
        meta = data.get("metadata") or {}
        if (
            data.get("livemode") is not False
            or data.get("payment_intent") != payment_id
            or data.get("amount") != amount
            or data.get("currency") != "usd"
            or meta.get("agentkernel_request") != request_id
            or meta.get("agentkernel_tenant") != tenant_id
            or not isinstance(data.get("id"), str)
            or not data["id"].startswith("re_")
        ):
            raise ValueError("Stripe refund evidence does not match the authorized request")
        return ProviderRefund(data["id"], data.get("status", "unknown"))

    def refund(self, payment_id, amount, idempotency_key, *, tenant_id, request_id):
        response = self.client.post(
            "/refunds",
            data={
                "payment_intent": payment_id,
                "amount": amount,
                "metadata[agentkernel_request]": request_id,
                "metadata[agentkernel_tenant]": tenant_id,
            },
            headers={"Idempotency-Key": idempotency_key},
        )
        response.raise_for_status()
        return self.parse_refund(response.json(), payment_id, amount, tenant_id, request_id)

    def lookup(self, payment_id, amount, idempotency_key, *, tenant_id, request_id):
        params = {"payment_intent": payment_id, "limit": 100}
        for _ in range(3):
            response = self.client.get("/refunds", params=params)
            response.raise_for_status()
            page = response.json()
            for data in page["data"]:
                if (data.get("metadata") or {}).get("agentkernel_request") == request_id:
                    return self.parse_refund(data, payment_id, amount, tenant_id, request_id)
            if not page["has_more"]:
                return None
            params["starting_after"] = page["data"][-1]["id"]
        raise ValueError("Stripe refund lookup exceeded its page limit")
