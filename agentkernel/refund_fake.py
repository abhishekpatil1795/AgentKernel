"""In-process Stripe test stand-in; no network access or real money movement."""
from datetime import datetime, timezone
from uuid import uuid4
from .refunds import Payment


class FakeStripeTestMode:
    def __init__(self):
        self.payments = {}
        self.refunds = {}
        self.timeout_after_accept = False
        self.add_payment("pi_demo_1000", 50000)

    def add_payment(self, payment_id: str, amount: int, created_at=None):
        self.payments[payment_id] = Payment(payment_id, amount, created_at or datetime.now(timezone.utc))

    def get_payment(self, payment_id):
        return self.payments[payment_id]

    def refund(self, payment_id, amount, idempotency_key):
        if idempotency_key not in self.refunds:
            self.refunds[idempotency_key] = ("re_" + uuid4().hex, payment_id, amount)
        if self.timeout_after_accept:
            self.timeout_after_accept = False
            raise TimeoutError("simulated lost response after provider acceptance")
        return self.refunds[idempotency_key][0]
