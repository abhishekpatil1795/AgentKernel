"""Query-first reconciliation policy; all decisions are deterministic and local."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Callable, Mapping, Protocol

import httpx

from .contracts import ContractRegistry, EffectContract, OutcomeState
from .dispatcher import (
    ExternalResponse,
    NotDispatchedError,
    classify_http_status,
    classify_transport_error,
)
from .ledger import PostgresEffectLedger, ReconcileClaim
from .state_machine import can_retry_blind


@dataclass(frozen=True)
class LookupResult:
    found: bool | None
    authoritative: bool
    evidence: Mapping[str, Any]
    response: ExternalResponse | None = None


class ReconcileAdapter(Protocol):
    def lookup(
        self,
        *,
        handler: str,
        tenant_id: str,
        target_resource_id: str,
        args: Mapping[str, Any],
    ) -> LookupResult: ...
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
    def compensate(
        self,
        *,
        tenant_id: str,
        handler: str,
        target_resource_id: str,
        args: Mapping[str, Any],
        if_match: str,
    ) -> ExternalResponse: ...


@dataclass(frozen=True)
class ReconcileResult:
    intent_id: str
    action: str
    outcome: OutcomeState | None
    fencing_token: int


class EffectReconciler:
    def __init__(
        self,
        ledger: PostgresEffectLedger,
        contracts: ContractRegistry | Callable[[str, str, int], EffectContract],
        adapter: ReconcileAdapter,
    ):
        self.ledger = ledger
        self.contracts = contracts
        self.adapter = adapter

    def _contract(self, tenant_id: str, contract_id: str, version: int) -> EffectContract:
        if callable(self.contracts):
            return self.contracts(tenant_id, contract_id, version)
        return self.contracts.get(contract_id, version)

    def reconcile_once(
        self,
        tenant_id: str,
        worker_id: str,
        lease_seconds: int = 30,
        *,
        run_id: str | None = None,
        intent_id: str | None = None,
        exclude_contract: str | None = None,
    ) -> ReconcileResult | None:
        claim = self.ledger.claim_reconciliation(
            tenant_id,
            worker_id,
            lease_seconds,
            run_id=run_id,
            intent_id=intent_id,
            exclude_contract=exclude_contract,
        )
        if claim is None:
            return None
        contract = self._contract(tenant_id, claim.contract_id, claim.contract_version)
        adapter = self.adapter
        if claim.contract_id == "agentkernel-refund":
            from ..refunds import RefundAdapter

            if not isinstance(adapter, RefundAdapter) or run_id != claim.run_id:
                self._escalate(claim, "REFUND_ADAPTER_REQUIRED", {})
                return ReconcileResult(claim.intent_id, "escalated", None, claim.fencing_token)
        if contract.effect_class.value == "LOCAL_TX":
            from .runtime import LocalTxAdapter

            adapter = LocalTxAdapter()
        if claim.attempt_count > contract.max_reconcile_attempts:
            self._escalate(
                claim,
                "RECONCILE_ATTEMPTS_EXHAUSTED",
                {"maximum": contract.max_reconcile_attempts},
            )
            return ReconcileResult(claim.intent_id, "escalated", None, claim.fencing_token)
        if claim.dispatch_phase.value == "COMPENSATING":
            return self._compensate(claim, contract)

        now = self.ledger.clock.now()
        retry_inside_horizon = can_retry_blind(contract, now, claim.idempotency_expires_at)
        authoritative_absence = False
        lookup_handler = (
            contract.compensation_lookup_handler
            if claim.compensation_parent_intent_id
            else contract.lookup_handler
        )
        if lookup_handler:
            try:
                lookup = adapter.lookup(
                    handler=lookup_handler,
                    tenant_id=tenant_id,
                    target_resource_id=claim.target_resource_id,
                    args=claim.canonical_args,
                )
            except NotDispatchedError:
                self._escalate(
                    claim,
                    "LOOKUP_HANDLER_UNAVAILABLE",
                    {"lookup_handler": lookup_handler},
                )
                return ReconcileResult(claim.intent_id, "escalated", None, claim.fencing_token)
            if lookup.found is True and lookup.response is not None:
                return self._record_response(
                    claim, contract, lookup.response, "LOOKUP", lookup.evidence
                )
            if lookup.found is True:
                return self._record_outcome(
                    claim, OutcomeState.CONFIRMED, "LOOKUP", lookup.evidence
                )
            authoritative_absence = lookup.found is False and lookup.authoritative
            if lookup.found is None and (
                not retry_inside_horizon or claim.contract_id == "agentkernel-refund"
            ):
                self._reschedule(claim, "LOOKUP_INDETERMINATE", lookup.evidence)
                return ReconcileResult(
                    claim.intent_id,
                    "rescheduled",
                    OutcomeState.INDETERMINATE,
                    claim.fencing_token,
                )

        if not authoritative_absence and not retry_inside_horizon:
            self._escalate(
                claim,
                "UNSAFE_BLIND_RETRY",
                {
                    "lookup_handler": contract.lookup_handler,
                    "idempotency_expires_at": claim.idempotency_expires_at.isoformat()
                    if claim.idempotency_expires_at
                    else None,
                },
            )
            return ReconcileResult(claim.intent_id, "escalated", None, claim.fencing_token)

        try:
            response = adapter.send(
                tenant_id=tenant_id,
                tool_name=claim.operation_handler,
                target_resource_id=claim.target_resource_id,
                args=claim.canonical_args,
                idempotency_key=claim.idempotency_key,
                if_match=claim.precondition_etag,
            )
        except NotDispatchedError:
            self._escalate(claim, "RETRY_ROUTE_UNAVAILABLE", {"handler": claim.operation_handler})
            return ReconcileResult(claim.intent_id, "escalated", None, claim.fencing_token)
        except httpx.TransportError as exc:
            outcome = OutcomeState.INDETERMINATE
            evidence = {
                "transport_error": type(exc).__name__,
                "message": str(exc)[:300],
            }
            if outcome == OutcomeState.INDETERMINATE:
                self._reschedule(claim, "RETRY_TRANSPORT_INDETERMINATE", evidence)
                return ReconcileResult(claim.intent_id, "rescheduled", outcome, claim.fencing_token)
            self._record_outcome(claim, outcome, "TRANSPORT_ERROR", evidence)
            return ReconcileResult(claim.intent_id, "recorded", outcome, claim.fencing_token)
        return self._record_response(
            claim,
            contract,
            response,
            "DISPATCH_RESPONSE",
            {"reconciliation_retry": True},
        )

    def ingest_webhook(
        self,
        *,
        tenant_id: str,
        intent_id: str,
        webhook_id: str,
        body: bytes,
        signature: str,
        secret: bytes,
        fencing_token: int | None = None,
    ) -> bool:
        import hashlib
        import hmac

        expected = hmac.new(secret, body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            return False
        try:
            import json

            evidence = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return False
        if not isinstance(evidence, dict) or evidence.get("tenant_id") != tenant_id:
            return False
        payment = evidence.get("payment")
        timestamp = evidence.get("timestamp")
        if (
            evidence.get("event") != "payment.confirmed"
            or not isinstance(payment, dict)
            or payment.get("status") != "CONFIRMED"
            or type(timestamp) is not int
            or abs(self.ledger.clock.now().timestamp() - timestamp) > 300
        ):
            return False
        intent = self.ledger.get_intent(tenant_id, intent_id)
        if (
            not intent
            or intent["operation_handler"] != "payments.create"
            or intent["target_resource_id"] != payment.get("client_ref")
            or intent["canonical_args"].get("amount") != payment.get("amount")
        ):
            return False
        if fencing_token is None:
            fencing_token = intent["fencing_token"]
        return self.ledger.record_result(
            tenant_id=tenant_id,
            intent_id=intent_id,
            fencing_token=fencing_token,
            outcome=OutcomeState.CONFIRMED,
            receipt_kind="WEBHOOK",
            evidence=evidence,
            raw_body=body,
            dedupe_key="webhook:" + webhook_id,
            verified_webhook=True,
        )

    def execute_compensation(self, tenant_id: str, source_intent_id: str) -> ReconcileResult:
        """Verify live remote state, then pre-commit a separate compensation intent."""
        source = self.ledger.compensation_source(tenant_id, source_intent_id)
        if not source or source["outcome_state"] != OutcomeState.CONFIRMED.value:
            raise ValueError("Compensation requires a tenant-owned confirmed intent")
        contract = self._contract(tenant_id, source["contract_id"], source["contract_version"])
        if (
            not contract.compensate_handler
            or not contract.lookup_handler
            or not contract.compensation_lookup_handler
            or contract.precondition_mode == "none"
        ):
            raise ValueError(
                "Compensation requires primary lookup, compensation lookup, handler, and ETag/version precondition"
            )
        existing = self.ledger.compensation_child(tenant_id, source_intent_id)
        if existing:
            if existing["outcome_state"] == OutcomeState.CONFIRMED.value:
                return ReconcileResult(
                    str(existing["intent_id"]),
                    "compensation_confirmed",
                    OutcomeState.CONFIRMED,
                    existing["fencing_token"],
                )
            return ReconcileResult(
                str(existing["intent_id"]),
                "compensation_pending",
                OutcomeState(existing["outcome_state"]),
                existing["fencing_token"],
            )
        expected_etag = source["expected_postcondition_etag"]
        if not expected_etag:
            self.ledger.create_escalation(
                tenant_id,
                source_intent_id,
                "COMPENSATION_PRECONDITION_MISSING",
                {"precondition_mode": contract.precondition_mode},
                {"etag": None},
            )
            return ReconcileResult(
                source_intent_id,
                "escalated",
                OutcomeState.PARTIAL_OR_CONFLICT,
                source["fencing_token"],
            )
        current = self.adapter.lookup(
            handler=contract.lookup_handler,
            tenant_id=tenant_id,
            target_resource_id=source["target_resource_id"],
            args=source["canonical_args"],
        )
        live_etag = None
        if current.response and current.response.headers:
            live_etag = {key.lower(): value for key, value in current.response.headers.items()}.get(
                "etag"
            )
        live_etag = live_etag or current.evidence.get("etag")
        if not current.found or live_etag != expected_etag:
            self.ledger.create_escalation(
                tenant_id,
                source_intent_id,
                "COMPENSATION_PRECONDITION_MISMATCH",
                {"etag": expected_etag},
                {"etag": live_etag, **dict(current.evidence)},
            )
            return ReconcileResult(
                source_intent_id,
                "escalated",
                OutcomeState.PARTIAL_OR_CONFLICT,
                source["fencing_token"],
            )
        child_id, fence, etag, created = self.ledger.schedule_compensation(
            tenant_id, source_intent_id, contract
        )
        if not created:
            return ReconcileResult(
                child_id, "compensation_pending", OutcomeState.INDETERMINATE, fence
            )
        arguments = {
            "compensates_intent_id": source_intent_id,
            "original_args": source["canonical_args"],
        }
        try:
            response = self.adapter.compensate(
                tenant_id=tenant_id,
                handler=contract.compensate_handler,
                target_resource_id=source["target_resource_id"],
                args=arguments,
                if_match=etag,
            )
        except httpx.TransportError as exc:
            outcome = classify_transport_error(exc)
            self.ledger.record_result(
                tenant_id=tenant_id,
                intent_id=child_id,
                fencing_token=fence,
                outcome=outcome,
                receipt_kind="TRANSPORT_ERROR",
                evidence={
                    "transport_error": type(exc).__name__,
                    "message": str(exc)[:300],
                    "source_intent_id": source_intent_id,
                },
                raw_body=str(exc).encode("utf-8", errors="replace"),
                next_reconcile_at=self.ledger.clock.now() + timedelta(seconds=2)
                if outcome == OutcomeState.INDETERMINATE
                else None,
            )
            return ReconcileResult(child_id, "compensation_recorded", outcome, fence)
        outcome = classify_http_status(
            response.status_code, precondition_mode=contract.precondition_mode
        )
        headers = {key.lower(): value for key, value in (response.headers or {}).items()}
        self.ledger.record_result(
            tenant_id=tenant_id,
            intent_id=child_id,
            fencing_token=fence,
            outcome=outcome,
            receipt_kind="COMPENSATION",
            evidence={
                **dict(response.evidence or {}),
                "status_code": response.status_code,
                "source_intent_id": source_intent_id,
            },
            http_status=response.status_code,
            external_etag=headers.get("etag"),
            raw_body=response.body,
            next_reconcile_at=self.ledger.clock.now() + timedelta(seconds=2)
            if outcome == OutcomeState.INDETERMINATE
            else None,
        )
        return ReconcileResult(child_id, "compensation_recorded", outcome, fence)

    def _record_response(
        self,
        claim: ReconcileClaim,
        contract: EffectContract,
        response: ExternalResponse,
        receipt: str,
        extra: Mapping[str, Any],
    ) -> ReconcileResult:
        outcome = classify_http_status(
            response.status_code, precondition_mode=contract.precondition_mode
        )
        evidence = {
            **dict(extra),
            **dict(response.evidence or {}),
            "status_code": response.status_code,
        }
        headers = {key.lower(): value for key, value in (response.headers or {}).items()}
        # Receipt persistence and outcome settlement remain one fenced Tx 2.
        self.ledger.record_result(
            tenant_id=claim.tenant_id,
            intent_id=claim.intent_id,
            fencing_token=claim.fencing_token,
            outcome=outcome,
            receipt_kind=receipt,
            evidence=evidence,
            http_status=response.status_code,
            external_etag=headers.get("etag"),
            raw_body=response.body,
            next_reconcile_at=self.ledger.clock.now() + timedelta(seconds=2)
            if outcome == OutcomeState.INDETERMINATE
            else None,
        )
        if outcome == OutcomeState.CONFIRMED and claim.compensation_parent_intent_id:
            self.ledger.finalize_compensated_parent(claim.tenant_id, claim.intent_id)
        return ReconcileResult(claim.intent_id, "recorded", outcome, claim.fencing_token)

    def _compensate(self, claim: ReconcileClaim, contract: EffectContract) -> ReconcileResult:
        if (
            not contract.compensate_handler
            or not contract.lookup_handler
            or not claim.expected_postcondition_etag
        ):
            self.ledger.record_result(
                tenant_id=claim.tenant_id,
                intent_id=claim.intent_id,
                fencing_token=claim.fencing_token,
                outcome=OutcomeState.PARTIAL_OR_CONFLICT,
                receipt_kind="HUMAN_RESOLUTION",
                evidence={"reason": "compensation_precondition_unavailable"},
            )
            return ReconcileResult(
                claim.intent_id,
                "escalated",
                OutcomeState.PARTIAL_OR_CONFLICT,
                claim.fencing_token,
            )
        child = self.ledger.compensation_child(claim.tenant_id, claim.intent_id)
        if child:
            if child["outcome_state"] == OutcomeState.CONFIRMED.value:
                self.ledger.finalize_compensated_source(claim, str(child["intent_id"]))
                return ReconcileResult(
                    claim.intent_id,
                    "compensation_confirmed",
                    OutcomeState.CONFIRMED,
                    claim.fencing_token,
                )
            self.ledger.reschedule_claim(claim, 2)
            return ReconcileResult(
                claim.intent_id,
                "compensation_pending",
                OutcomeState.INDETERMINATE,
                claim.fencing_token,
            )
        lookup = self.adapter.lookup(
            handler=contract.lookup_handler,
            tenant_id=claim.tenant_id,
            target_resource_id=claim.target_resource_id,
            args=claim.canonical_args,
        )
        current_etag = None
        if lookup.response and lookup.response.headers:
            current_etag = {
                key.lower(): value for key, value in lookup.response.headers.items()
            }.get("etag")
        current_etag = current_etag or lookup.evidence.get("etag")
        if not lookup.found or current_etag != claim.expected_postcondition_etag:
            self.ledger.record_result(
                tenant_id=claim.tenant_id,
                intent_id=claim.intent_id,
                fencing_token=claim.fencing_token,
                outcome=OutcomeState.PARTIAL_OR_CONFLICT,
                receipt_kind="LOOKUP",
                evidence={
                    **dict(lookup.evidence),
                    "expected_etag": claim.expected_postcondition_etag,
                    "observed_etag": current_etag,
                    "reason": "compensation_precondition_mismatch",
                },
            )
            return ReconcileResult(
                claim.intent_id,
                "escalated",
                OutcomeState.PARTIAL_OR_CONFLICT,
                claim.fencing_token,
            )
        child_id, child_fence, created = self.ledger.prepare_compensation_intent(
            claim, contract, contract.compensate_handler
        )
        if not created:
            self.ledger.reschedule_claim(claim, 2)
            return ReconcileResult(
                claim.intent_id,
                "compensation_pending",
                OutcomeState.INDETERMINATE,
                claim.fencing_token,
            )
        try:
            response = self.adapter.compensate(
                tenant_id=claim.tenant_id,
                handler=contract.compensate_handler,
                target_resource_id=claim.target_resource_id,
                args=claim.canonical_args,
                if_match=claim.expected_postcondition_etag,
            )
        except httpx.TransportError as exc:
            outcome = classify_transport_error(exc)
            self.ledger.record_result(
                tenant_id=claim.tenant_id,
                intent_id=child_id,
                fencing_token=child_fence,
                outcome=outcome,
                receipt_kind="TRANSPORT_ERROR",
                evidence={
                    "transport_error": type(exc).__name__,
                    "message": str(exc)[:300],
                },
                raw_body=str(exc).encode("utf-8", errors="replace"),
                next_reconcile_at=self.ledger.clock.now() + timedelta(seconds=2)
                if outcome == OutcomeState.INDETERMINATE
                else None,
            )
            self.ledger.reschedule_claim(claim, 2)
            return ReconcileResult(child_id, "compensation_indeterminate", outcome, child_fence)
        headers = {key.lower(): value for key, value in (response.headers or {}).items()}
        outcome = classify_http_status(
            response.status_code, precondition_mode=contract.precondition_mode
        )
        self.ledger.record_result(
            tenant_id=claim.tenant_id,
            intent_id=child_id,
            fencing_token=child_fence,
            outcome=outcome,
            receipt_kind="COMPENSATION",
            evidence={
                **dict(response.evidence or {}),
                "status_code": response.status_code,
                "source_intent_id": claim.intent_id,
            },
            http_status=response.status_code,
            external_etag=headers.get("etag"),
            raw_body=response.body,
        )
        if outcome == OutcomeState.CONFIRMED:
            self.ledger.finalize_compensated_source(claim, child_id)
        else:
            self.ledger.reschedule_claim(claim, 2)
        return ReconcileResult(child_id, "compensation_recorded", outcome, child_fence)

    def _record_outcome(
        self,
        claim: ReconcileClaim,
        outcome: OutcomeState,
        receipt: str,
        evidence: Mapping[str, Any],
    ) -> ReconcileResult:
        self.ledger.record_result(
            tenant_id=claim.tenant_id,
            intent_id=claim.intent_id,
            fencing_token=claim.fencing_token,
            outcome=outcome,
            receipt_kind=receipt,
            evidence=dict(evidence),
        )
        return ReconcileResult(claim.intent_id, "recorded", outcome, claim.fencing_token)

    def _reschedule(self, claim: ReconcileClaim, reason: str, evidence: Mapping[str, Any]) -> None:
        delay = min(300, 2 ** min(claim.attempt_count, 8))
        self.ledger.record_result(
            tenant_id=claim.tenant_id,
            intent_id=claim.intent_id,
            fencing_token=claim.fencing_token,
            outcome=OutcomeState.INDETERMINATE,
            receipt_kind="LOOKUP" if reason.startswith("LOOKUP") else "TRANSPORT_ERROR",
            evidence={"reason": reason, **dict(evidence)},
            next_reconcile_at=self.ledger.clock.now() + timedelta(seconds=delay),
        )

    def _escalate(self, claim: ReconcileClaim, reason: str, expected: Mapping[str, Any]) -> None:
        self.ledger.escalate_indeterminate(
            tenant_id=claim.tenant_id,
            intent_id=claim.intent_id,
            fencing_token=claim.fencing_token,
            reason_code=reason,
            expected_state=dict(expected),
            observed_state={"outcome_state": claim.outcome_state.value},
        )
