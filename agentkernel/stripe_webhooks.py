"""Stripe webhook signature verification and durable event deduplication."""

from __future__ import annotations

import hashlib
import hmac
import json
import time


class InvalidStripeSignature(ValueError):
    pass


def verify_event(
    payload: bytes,
    signature_header: str | None,
    secret: str,
    *,
    now: int | None = None,
    tolerance: int = 300,
) -> dict:
    if not signature_header or not secret or len(payload) > 1_000_000:
        raise InvalidStripeSignature("Invalid Stripe webhook signature")
    values: dict[str, list[str]] = {}
    try:
        for part in signature_header.split(","):
            key, value = part.split("=", 1)
            values.setdefault(key, []).append(value)
        timestamp = int(values["t"][0])
        signatures = values["v1"]
    except (KeyError, ValueError, IndexError) as exc:
        raise InvalidStripeSignature("Invalid Stripe webhook signature") from exc
    current = int(time.time()) if now is None else now
    if abs(current - timestamp) > tolerance:
        raise InvalidStripeSignature("Stale Stripe webhook signature")
    signed = str(timestamp).encode() + b"." + payload
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, supplied) for supplied in signatures):
        raise InvalidStripeSignature("Invalid Stripe webhook signature")
    try:
        event = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidStripeSignature("Invalid Stripe event body") from exc
    if (
        not isinstance(event, dict)
        or not isinstance(event.get("id"), str)
        or not event["id"].startswith("evt_")
        or not isinstance(event.get("type"), str)
    ):
        raise InvalidStripeSignature("Invalid Stripe event body")
    return event
