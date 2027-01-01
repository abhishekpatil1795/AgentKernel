"""Three deterministic mock APIs with explicit, seeded failure controls.

This simulator is test infrastructure. It performs no calls outside the process.
Every business resource is partitioned by the required X-Tenant-ID header.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import random
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid5

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..clock import Clock, SystemClock

FAULT_NAMES = frozenset(
    {
        "lost_response_after_commit",
        "dropped_request_before_commit",
        "delayed_webhook_racing_compensation",
        "expired_idempotency_ttl",
        "concurrent_human_edit",
        "zombie_worker_lease_takeover",
    }
)
_NAMESPACE = UUID("4354b7e4-899c-4d7f-9fc9-74cb4b36bd4f")


class FaultController:
    def __init__(self, seed: int = 0):
        self.rng = random.Random(seed)
        self._armed: dict[str, int] = {}
        self.lease_fence = 0

    def arm(self, name: str, count: int = 1) -> None:
        if name not in FAULT_NAMES:
            raise ValueError(f"Unknown fault: {name}")
        if count < 1:
            raise ValueError("Fault count must be positive")
        self._armed[name] = self._armed.get(name, 0) + count

    def consume(self, name: str) -> bool:
        remaining = self._armed.get(name, 0)
        if remaining <= 0:
            return False
        if remaining == 1:
            del self._armed[name]
        else:
            self._armed[name] = remaining - 1
        return True

    @property
    def armed(self) -> dict[str, int]:
        return dict(self._armed)


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PaymentBody(StrictBody):
    client_ref: str = Field(min_length=1, max_length=200)
    amount: int = Field(gt=0)
    currency: str = Field(default="USD", min_length=3, max_length=3)


class LedgerBody(StrictBody):
    reference: str = Field(min_length=1, max_length=200)
    amount: int
    memo: str = Field(default="", max_length=500)


class NotifyBody(StrictBody):
    recipient: str = Field(min_length=1, max_length=320)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10000)


class FaultBody(StrictBody):
    name: str
    count: int = Field(default=1, ge=1, le=1000)


class DeliveryBody(StrictBody):
    webhook_id: str


def create_chaos_app(
    *,
    seed: int = 0,
    clock: Clock | None = None,
    idempotency_ttl_seconds: int = 60,
    webhook_secret: bytes = b"effectplane-chaos-webhook-secret",
    notification_lookup_enabled: bool = False,
) -> FastAPI:
    if idempotency_ttl_seconds < 0:
        raise ValueError("idempotency_ttl_seconds cannot be negative")
    app = FastAPI(title="EffectPlane Chaos APIs", docs_url=None, redoc_url=None)
    app.state.clock = clock or SystemClock()
    app.state.faults = FaultController(seed)
    app.state.idempotency_ttl_seconds = idempotency_ttl_seconds
    app.state.webhook_secret = webhook_secret
    app.state.notification_lookup_enabled = notification_lookup_enabled
    app.state.payments = {}
    app.state.payment_keys = {}
    app.state.ledger = {}
    app.state.notifications = {}
    app.state.webhooks = {}

    def now() -> datetime:
        return app.state.clock.now().astimezone(timezone.utc)

    def fault(name: str) -> bool:
        return app.state.faults.consume(name)

    def before_commit() -> None:
        if fault("dropped_request_before_commit"):
            raise HTTPException(503, "simulated request drop before commit")

    def after_commit() -> None:
        if fault("lost_response_after_commit"):
            raise HTTPException(504, "simulated response loss after commit")

    def payment_event(tenant_id: str, payment: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        body = {
            "tenant_id": tenant_id,
            "event": "payment.confirmed",
            "timestamp": int(now().timestamp()),
            "payment": payment,
        }
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        signature = hmac.new(app.state.webhook_secret, encoded, hashlib.sha256).hexdigest()
        webhook_id = hashlib.sha256(encoded).hexdigest()[:32]
        return webhook_id, body, signature

    @app.post("/__control/faults", status_code=202)
    def arm_fault(body: FaultBody):
        try:
            app.state.faults.arm(body.name, body.count)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"armed": app.state.faults.armed}

    @app.get("/__control/faults")
    def fault_status():
        return {"armed": app.state.faults.armed, "seed": seed}

    @app.post("/__control/lease-takeover", status_code=202)
    def lease_takeover():
        if not fault("zombie_worker_lease_takeover"):
            raise HTTPException(409, "zombie_worker_lease_takeover fault is not armed")
        app.state.faults.lease_fence += 1
        return {"fencing_token": app.state.faults.lease_fence}

    @app.post("/payments", status_code=201)
    def create_payment(
        body: PaymentBody,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        tenant_id: str = Header(alias="X-Tenant-ID"),
    ):
        if idempotency_key:
            key = (tenant_id, idempotency_key)
            if fault("expired_idempotency_ttl") and key in app.state.payment_keys:
                _, prior = app.state.payment_keys[key]
                app.state.payment_keys[key] = (now() - timedelta(seconds=1), prior)
            cached = app.state.payment_keys.get(key)
            if cached and now() < cached[0]:
                return {**cached[1], "idempotent_replay": True}
        before_commit()
        payment_id = uuid5(
            _NAMESPACE,
            f"payment:{tenant_id}:{body.client_ref}:{app.state.faults.rng.getrandbits(64)}",
        ).hex
        payment = {
            "id": payment_id,
            "client_ref": body.client_ref,
            "amount": body.amount,
            "currency": body.currency.upper(),
            "status": "CONFIRMED",
            "etag": '"1"',
        }
        app.state.payments[(tenant_id, payment_id)] = payment
        if idempotency_key:
            expires_at = now() + timedelta(seconds=app.state.idempotency_ttl_seconds)
            app.state.payment_keys[(tenant_id, idempotency_key)] = (expires_at, payment)
        webhook_id, event, signature = payment_event(tenant_id, payment)
        delay = 0
        if fault("delayed_webhook_racing_compensation"):
            delay = 30
        app.state.webhooks[webhook_id] = {
            "tenant_id": tenant_id,
            "body": event,
            "signature": signature,
            "deliver_at": now() + timedelta(seconds=delay),
            "delivered": False,
        }
        after_commit()
        return payment

    @app.get("/payments/by-ref/{client_ref}")
    def lookup_payment(client_ref: str, tenant_id: str = Header(alias="X-Tenant-ID")):
        for (owner, _), payment in app.state.payments.items():
            if owner == tenant_id and payment["client_ref"] == client_ref:
                return payment
        raise HTTPException(404, "payment not found")

    def payment_action(payment_id: str, action: str, tenant_id: str) -> dict[str, Any]:
        payment = app.state.payments.get((tenant_id, payment_id))
        if not payment:
            raise HTTPException(404, "payment not found")
        if payment["status"] != "CONFIRMED":
            raise HTTPException(409, "payment is no longer confirmable")
        before_commit()
        changed = {
            **payment,
            "status": "VOIDED" if action == "void" else "REFUNDED",
            "etag": f'"{int(payment["etag"].strip(chr(34))) + 1}"',
        }
        app.state.payments[(tenant_id, payment_id)] = changed
        after_commit()
        return changed

    @app.post("/payments/{payment_id}/void")
    def void_payment(payment_id: str, tenant_id: str = Header(alias="X-Tenant-ID")):
        return payment_action(payment_id, "void", tenant_id)

    @app.post("/payments/{payment_id}/refund")
    def refund_payment(payment_id: str, tenant_id: str = Header(alias="X-Tenant-ID")):
        return payment_action(payment_id, "refund", tenant_id)

    @app.post("/payments/{payment_id}/human-edit")
    def human_edit_payment(
        payment_id: str, body: PaymentBody, tenant_id: str = Header(alias="X-Tenant-ID")
    ):
        payment = app.state.payments.get((tenant_id, payment_id))
        if not payment:
            raise HTTPException(404, "payment not found")
        version = int(payment["etag"].strip('"')) + 1
        changed = {
            **payment,
            "client_ref": body.client_ref,
            "amount": body.amount,
            "currency": body.currency.upper(),
            "etag": f'"{version}"',
        }
        app.state.payments[(tenant_id, payment_id)] = changed
        return changed

    @app.get("/__control/webhooks/pending")
    def pending_webhooks(tenant_id: str = Header(alias="X-Tenant-ID")):
        current = now()
        return [
            {
                "webhook_id": key,
                "body": item["body"],
                "signature": item["signature"],
                "ready": item["deliver_at"] <= current,
                "delivered": item["delivered"],
            }
            for key, item in app.state.webhooks.items()
            if item["tenant_id"] == tenant_id and not item["delivered"]
        ]

    @app.post("/__control/webhooks/deliver", status_code=202)
    def deliver_webhook(body: DeliveryBody, tenant_id: str = Header(alias="X-Tenant-ID")):
        item = app.state.webhooks.get(body.webhook_id)
        if not item or item["tenant_id"] != tenant_id:
            raise HTTPException(404, "webhook not found")
        if item["delivered"]:
            return {
                "delivered": True,
                "duplicate": True,
                "body": item["body"],
                "signature": item["signature"],
            }
        if now() < item["deliver_at"]:
            raise HTTPException(409, "webhook delivery is delayed")
        item["delivered"] = True
        return {
            "delivered": True,
            "duplicate": False,
            "body": item["body"],
            "signature": item["signature"],
        }

    @app.post("/ledger/entries", status_code=201)
    def create_entry(body: LedgerBody, tenant_id: str = Header(alias="X-Tenant-ID")):
        before_commit()
        entry_id = uuid5(
            _NAMESPACE, f"ledger:{tenant_id}:{app.state.faults.rng.getrandbits(64)}"
        ).hex
        entry = {
            "id": entry_id,
            **body.model_dump(),
            "version": 1,
            "etag": '"1"',
            "status": "POSTED",
        }
        app.state.ledger[(tenant_id, entry_id)] = entry
        after_commit()
        return entry

    @app.get("/ledger/entries/{entry_id}")
    def get_entry(entry_id: str, tenant_id: str = Header(alias="X-Tenant-ID")):
        entry = app.state.ledger.get((tenant_id, entry_id))
        if not entry:
            raise HTTPException(404, "ledger entry not found")
        return entry

    def require_etag(entry: dict[str, Any], if_match: str | None) -> None:
        if not if_match:
            raise HTTPException(428, "If-Match is required")
        if if_match != entry["etag"]:
            raise HTTPException(412, "ETag precondition failed")

    @app.patch("/ledger/entries/{entry_id}")
    def patch_entry(
        entry_id: str,
        body: LedgerBody,
        if_match: str | None = Header(default=None, alias="If-Match"),
        tenant_id: str = Header(alias="X-Tenant-ID"),
    ):
        entry = app.state.ledger.get((tenant_id, entry_id))
        if not entry:
            raise HTTPException(404, "ledger entry not found")
        if fault("concurrent_human_edit"):
            version = entry["version"] + 1
            entry = {
                **entry,
                "memo": "external human edit",
                "version": version,
                "etag": f'"{version}"',
            }
            app.state.ledger[(tenant_id, entry_id)] = entry
        require_etag(entry, if_match)
        before_commit()
        version = entry["version"] + 1
        changed = {
            **entry,
            **body.model_dump(),
            "version": version,
            "etag": f'"{version}"',
        }
        app.state.ledger[(tenant_id, entry_id)] = changed
        after_commit()
        return changed

    @app.post("/ledger/entries/{entry_id}/reverse", status_code=201)
    def reverse_entry(
        entry_id: str,
        if_match: str | None = Header(default=None, alias="If-Match"),
        tenant_id: str = Header(alias="X-Tenant-ID"),
    ):
        entry = app.state.ledger.get((tenant_id, entry_id))
        if not entry:
            raise HTTPException(404, "ledger entry not found")
        require_etag(entry, if_match)
        if entry["status"] != "POSTED":
            raise HTTPException(409, "ledger entry is not reversible")
        before_commit()
        reverse_id = uuid5(_NAMESPACE, f"reverse:{tenant_id}:{entry_id}").hex
        reversed_entry = {
            "id": reverse_id,
            "reference": f"reversal:{entry['reference']}",
            "amount": -entry["amount"],
            "memo": f"Reversal of {entry_id}",
            "version": 1,
            "etag": '"1"',
            "status": "POSTED",
            "reverses": entry_id,
        }
        app.state.ledger[(tenant_id, reverse_id)] = reversed_entry
        app.state.ledger[(tenant_id, entry_id)] = {
            **entry,
            "status": "REVERSED",
            "version": entry["version"] + 1,
            "etag": f'"{entry["version"] + 1}"',
        }
        after_commit()
        return reversed_entry

    @app.post("/ledger/entries/{entry_id}/human-edit")
    def human_edit(entry_id: str, body: LedgerBody, tenant_id: str = Header(alias="X-Tenant-ID")):
        entry = app.state.ledger.get((tenant_id, entry_id))
        if not entry:
            raise HTTPException(404, "ledger entry not found")
        version = entry["version"] + 1
        changed = {
            **entry,
            **body.model_dump(),
            "version": version,
            "etag": f'"{version}"',
        }
        app.state.ledger[(tenant_id, entry_id)] = changed
        return changed

    @app.post("/notify/send", status_code=202)
    def send_notification(body: NotifyBody, tenant_id: str = Header(alias="X-Tenant-ID")):
        before_commit()
        notification_id = uuid5(
            _NAMESPACE, f"notify:{tenant_id}:{app.state.faults.rng.getrandbits(64)}"
        ).hex
        notification = {
            "id": notification_id,
            **body.model_dump(),
            "status": "SENT",
            "accepted_at": now().isoformat(),
        }
        app.state.notifications[(tenant_id, notification_id)] = notification
        after_commit()
        return notification

    @app.get("/notify/status/{notification_id}")
    def notification_status(notification_id: str, tenant_id: str = Header(alias="X-Tenant-ID")):
        if not app.state.notification_lookup_enabled:
            raise HTTPException(404, "notification lookup is not supported by this vendor")
        notification = app.state.notifications.get((tenant_id, notification_id))
        if not notification:
            raise HTTPException(404, "notification not found")
        return notification

    return app
