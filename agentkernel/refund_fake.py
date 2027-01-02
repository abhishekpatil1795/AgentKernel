"""Local Stripe stand-in. Compose uses PostgreSQL for shared provider state."""

from datetime import datetime, timezone
from threading import Lock
from uuid import uuid4

from .refunds import Payment, ProviderRefund


class FakeStripeTestMode:
    binding = "local-fake"

    def __init__(self, connection=None):
        self.connection = connection
        self.payments = {}
        self.refunds = {}
        self.lock = Lock()
        self.timeout_after_accept = False
        self.add_payment("pi_demo_1000", 50000)

    def add_payment(self, payment_id: str, amount: int, created_at=None):
        self.payments[payment_id] = Payment(
            payment_id, amount, created_at or datetime.now(timezone.utc)
        )

    def get_payment(self, payment_id):
        return self.payments[payment_id]

    def refund(self, payment_id, amount, idempotency_key, **_):
        if self.connection:
            with self.connection() as db:
                db.execute(
                    """INSERT INTO refund_fake_effects(idempotency_key,refund_id,payment_id,amount)
                              VALUES (%s,%s,%s,%s) ON CONFLICT (idempotency_key) DO NOTHING""",
                    (idempotency_key, "re_" + uuid4().hex, payment_id, amount),
                )
                return self._lookup_row(db, payment_id, amount, idempotency_key)
        with self.lock:
            ref, saved_payment, saved_amount = self.refunds.setdefault(
                idempotency_key, ("re_" + uuid4().hex, payment_id, amount)
            )
            if (saved_payment, saved_amount) != (payment_id, amount):
                raise ValueError("Provider key already binds a different refund")
            if self.timeout_after_accept:
                self.timeout_after_accept = False
                raise TimeoutError("simulated lost response after provider acceptance")
            return ProviderRefund(ref, "succeeded")

    def lookup(self, payment_id, amount, idempotency_key, **_):
        if self.connection:
            with self.connection() as db:
                return self._lookup_row(db, payment_id, amount, idempotency_key)
        with self.lock:
            found = self.refunds.get(idempotency_key)
            if found and found[1:] == (payment_id, amount):
                return ProviderRefund(found[0], "succeeded")
        return None

    @staticmethod
    def _lookup_row(db, payment_id, amount, key):
        row = db.execute(
            "SELECT refund_id,payment_id,amount FROM refund_fake_effects WHERE idempotency_key=%s",
            (key,),
        ).fetchone()
        if row:
            if (row["payment_id"], row["amount"]) != (payment_id, amount):
                raise ValueError("Provider key already binds a different refund")
            return ProviderRefund(row["refund_id"], "succeeded")
