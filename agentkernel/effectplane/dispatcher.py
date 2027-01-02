"""Two-transaction EffectPlane dispatcher and transport classifier."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Mapping, Protocol

import httpx

from .contracts import EffectContract, OutcomeState
from .ledger import PostgresEffectLedger


@dataclass(frozen=True)
class ExternalResponse:
    status_code: int
    body: bytes = b""
    headers: Mapping[str, str] | None = None
    evidence: Mapping[str, Any] | None = None


class EffectAdapter(Protocol):
    def send(
        self,
        *,
        tenant_id: str,
        tool_name: str,
        target_resource_id: str,
        args: Mapping[str, Any],
        idempotency_key: str | None,
        if_match: str | None,
    ) -> ExternalResponse: ...


@dataclass(frozen=True)
class DispatchResult:
    intent_id: str
    outcome: OutcomeState
    status_code: int | None
    external_etag: str | None
    evidence: Mapping[str, Any]


class NotDispatchedError(RuntimeError):
    """Adapter proves it blocked the request before any outbound bytes left."""


def classify_http_status(status_code: int, *, precondition_mode: str = "none") -> OutcomeState:
    if 200 <= status_code < 300:
        return OutcomeState.CONFIRMED
    if status_code in {400, 401, 403, 409, 422}:
        return OutcomeState.REJECTED_NO_EFFECT
    if status_code == 412 and precondition_mode in {"etag", "version"}:
        return OutcomeState.PARTIAL_OR_CONFLICT
    return OutcomeState.INDETERMINATE


def classify_transport_error(error: httpx.TransportError) -> OutcomeState:
    # These failures happen before the request can reach the provider.
    if isinstance(
        error,
        (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError),
    ):
        return OutcomeState.REJECTED_NO_EFFECT
    # Read/write timeouts, protocol errors and mid-stream drops remain uncertain.
    return OutcomeState.INDETERMINATE


class EffectDispatcher:
    """Commits intent + hold + audit before invoking the adapter, then records evidence."""

    def __init__(self, ledger: PostgresEffectLedger, adapter: EffectAdapter):
        self.ledger = ledger
        self.adapter = adapter

    def dispatch(
        self,
        *,
        tenant_id: str,
        run_id: str,
        node_id: str,
        contract: EffectContract,
        target_resource_id: str,
        canonical_args: dict[str, Any],
        worker_id: str,
        fencing_token: int,
        reserved_amount: int,
        idempotency_key: str | None = None,
        idempotency_expires_at=None,
        approval_digest_sha256: str | None = None,
        precondition_etag: str | None = None,
    ) -> DispatchResult:
        # prepare_dispatch returns only after Tx 1 has committed.
        intent_id = self.ledger.prepare_dispatch(
            tenant_id=tenant_id,
            run_id=run_id,
            node_id=node_id,
            contract=contract,
            target_resource_id=target_resource_id,
            canonical_args=canonical_args,
            worker_id=worker_id,
            fencing_token=fencing_token,
            reserved_amount=reserved_amount,
            idempotency_key=idempotency_key,
            idempotency_expires_at=idempotency_expires_at,
            approval_digest_sha256=approval_digest_sha256,
            precondition_etag=precondition_etag,
        )

        try:
            response = self.adapter.send(
                tenant_id=tenant_id,
                tool_name=contract.tool_name,
                target_resource_id=target_resource_id,
                args=canonical_args,
                idempotency_key=idempotency_key,
                if_match=precondition_etag,
            )
        except NotDispatchedError as exc:
            evidence = {"blocked_before_send": True, "reason": str(exc)[:300]}
            self.ledger.record_result(
                tenant_id=tenant_id,
                intent_id=intent_id,
                fencing_token=fencing_token,
                # The host's adapter boundary proves no request reached the
                # provider. Treat this as an authoritative pre-connect no-effect.
                outcome=OutcomeState.REJECTED_NO_EFFECT,
                receipt_kind="TRANSPORT_ERROR",
                evidence=evidence,
                raw_body=str(exc).encode("utf-8", errors="replace"),
            )
            return DispatchResult(intent_id, OutcomeState.REJECTED_NO_EFFECT, None, None, evidence)
        except httpx.TransportError as exc:
            outcome = classify_transport_error(exc)
            evidence = {
                "transport_error": type(exc).__name__,
                "message": str(exc)[:300],
            }
            next_reconcile = (
                self.ledger.clock.now() + timedelta(seconds=2)
                if outcome == OutcomeState.INDETERMINATE
                else None
            )
            self.ledger.record_result(
                tenant_id=tenant_id,
                intent_id=intent_id,
                fencing_token=fencing_token,
                outcome=outcome,
                receipt_kind="TRANSPORT_ERROR",
                evidence=evidence,
                raw_body=str(exc).encode("utf-8", errors="replace"),
                next_reconcile_at=next_reconcile,
            )
            return DispatchResult(intent_id, outcome, None, None, evidence)

        evidence = dict(response.evidence or {})
        if not evidence and response.body:
            evidence = {"response_body_sha256": hashlib.sha256(response.body).hexdigest()}
        headers = {key.lower(): value for key, value in (response.headers or {}).items()}
        etag = headers.get("etag")
        outcome = classify_http_status(
            response.status_code, precondition_mode=contract.precondition_mode
        )
        next_reconcile = (
            self.ledger.clock.now() + timedelta(seconds=2)
            if outcome == OutcomeState.INDETERMINATE
            else None
        )
        self.ledger.record_result(
            tenant_id=tenant_id,
            intent_id=intent_id,
            fencing_token=fencing_token,
            outcome=outcome,
            receipt_kind="DISPATCH_RESPONSE",
            evidence={**evidence, "status_code": response.status_code},
            http_status=response.status_code,
            external_etag=etag,
            raw_body=response.body,
            next_reconcile_at=next_reconcile,
        )
        return DispatchResult(intent_id, outcome, response.status_code, etag, evidence)
