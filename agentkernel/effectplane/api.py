"""Tenant-scoped EffectPlane contracts, evidence and operator API."""

from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from ..auth import Principal
from .contracts import EffectContract, OutcomeState
from .ledger import EffectLedgerError, PostgresEffectLedger
from .reconciler import EffectReconciler


class ResolutionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["ACCEPT_REMOTE", "EXECUTE_COMPENSATION", "QUARANTINE", "MANUAL_OVERRIDE"]
    note: str = Field(min_length=3, max_length=1000)
    outcome_state: OutcomeState | None = None


def create_effectplane_router(
    ledger: PostgresEffectLedger,
    principal_dependency,
    *,
    webhook_secrets: dict[str, str],
    reconciler: EffectReconciler | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/effectplane", tags=["EffectPlane"])

    @router.get("/contracts")
    def contracts(p: Principal = Depends(principal_dependency)):
        return ledger.list_contracts(p.tenant_id)

    @router.post("/contracts", status_code=201)
    def create_contract(contract: EffectContract, p: Principal = Depends(principal_dependency)):
        try:
            digest = ledger.create_contract_draft(p.tenant_id, contract, p.user_id)
        except EffectLedgerError as exc:
            raise HTTPException(403, str(exc)) from exc
        return {
            "contract_id": contract.contract_id,
            "version": contract.version,
            "status": "draft",
            "schema_sha256": digest,
        }

    @router.post("/contracts/{contract_id}/{version}/approve")
    def approve_contract(
        contract_id: str, version: int, p: Principal = Depends(principal_dependency)
    ):
        try:
            ledger.approve_contract(p.tenant_id, contract_id, version, p.user_id)
        except EffectLedgerError as exc:
            raise HTTPException(403, str(exc)) from exc
        return {"contract_id": contract_id, "version": version, "status": "active"}

    @router.delete("/contracts/{contract_id}/{version}", status_code=204)
    def delete_contract_draft(
        contract_id: str, version: int, p: Principal = Depends(principal_dependency)
    ):
        try:
            ledger.delete_contract_draft(p.tenant_id, contract_id, version, p.user_id)
        except EffectLedgerError as exc:
            raise HTTPException(403, str(exc)) from exc
        return None

    @router.post("/contracts/{contract_id}/{version}/deprecate")
    def deprecate_contract(
        contract_id: str, version: int, p: Principal = Depends(principal_dependency)
    ):
        try:
            ledger.deprecate_contract(p.tenant_id, contract_id, version, p.user_id)
        except EffectLedgerError as exc:
            raise HTTPException(403, str(exc)) from exc
        return {"contract_id": contract_id, "version": version, "status": "deprecated"}

    @router.get("/intents")
    def intents(limit: int = 100, p: Principal = Depends(principal_dependency)):
        try:
            return ledger.list_intents(p.tenant_id, limit)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/intents/{intent_id}")
    def intent_detail(intent_id: str, p: Principal = Depends(principal_dependency)):
        value = ledger.intent_timeline(p.tenant_id, intent_id)
        if not value:
            raise HTTPException(404, "Effect intent not found")
        return value

    @router.post("/webhooks")
    async def webhook(
        request: Request,
        signature: str | None = Header(default=None, alias="X-EffectPlane-Signature"),
    ):
        if not signature:
            raise HTTPException(401, "Signed webhook required")
        raw = await request.body()
        try:
            event: dict[str, Any] = json.loads(raw)
            tenant_id = event["tenant_id"]
            intent_id = event["intent_id"]
            webhook_id = event["webhook_id"]
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(422, "Webhook envelope is invalid") from exc
        if not all(
            isinstance(value, str) and value for value in (tenant_id, intent_id, webhook_id)
        ):
            raise HTTPException(422, "Webhook envelope is invalid")
        import hmac
        import time

        secret = webhook_secrets.get(tenant_id)
        if not secret or not hmac.compare_digest(
            hmac.digest(secret.encode(), raw, "sha256").hex().encode(),
            signature.encode(),
        ):
            raise HTTPException(401, "Invalid webhook signature")
        timestamp = event.get("timestamp")
        if type(timestamp) is not int or abs(time.time() - timestamp) > 300:
            raise HTTPException(401, "Expired webhook")
        if event.get("event") != "payment.confirmed" or event.get("status") != "CONFIRMED":
            raise HTTPException(422, "Only confirmed payments can settle an intent")
        from uuid import UUID

        try:
            intent_id = str(UUID(intent_id))
        except ValueError as exc:
            raise HTTPException(422, "Invalid intent") from exc
        intent = ledger.get_intent(tenant_id, intent_id)
        if not intent or intent["contract_id"] == "agentkernel-refund":
            raise HTTPException(404, "Payment intent unavailable")
        if (
            intent["operation_handler"] != "payments.create"
            or event.get("digest") != intent["canonical_payload_sha256"]
        ):
            raise HTTPException(409, "Payment does not match intent")
        accepted = ledger.record_result(
            tenant_id=tenant_id,
            intent_id=intent_id,
            fencing_token=intent["fencing_token"],
            outcome=OutcomeState.CONFIRMED,
            receipt_kind="WEBHOOK",
            evidence=event,
            raw_body=raw,
            dedupe_key="webhook:" + webhook_id,
            verified_webhook=True,
        )
        if not accepted:
            return {"accepted": True, "duplicate": True}
        return {"accepted": True, "duplicate": False}

    @router.get("/escalations")
    def escalations(
        open_only: bool = True,
        limit: int = 100,
        p: Principal = Depends(principal_dependency),
    ):
        try:
            return ledger.list_escalations(p.tenant_id, open_only, limit)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/escalations/{escalation_id}/resolve")
    def resolve_escalation(
        escalation_id: str,
        body: ResolutionBody,
        p: Principal = Depends(principal_dependency),
    ):
        if p.role not in {"owner", "approver"}:
            raise HTTPException(403, "Operator role required")
        open_rows = ledger.list_escalations(p.tenant_id, True, 500)
        target = next(
            (row for row in open_rows if str(row["escalation_id"]) == escalation_id),
            None,
        )
        if not target:
            raise HTTPException(404, "Open escalation not found")
        intent_id = str(target["intent_id"])
        if body.action == "ACCEPT_REMOTE":
            intent = ledger.get_intent(p.tenant_id, intent_id)
            if not intent:
                raise HTTPException(404, "Effect intent not found")
            if intent["outcome_state"] == OutcomeState.REJECTED_NO_EFFECT.value:
                raise HTTPException(
                    409,
                    "A proven no-effect rejection cannot be accepted as remote success",
                )
            ledger.record_result(
                tenant_id=p.tenant_id,
                intent_id=intent_id,
                fencing_token=intent["fencing_token"],
                outcome=OutcomeState.CONFIRMED,
                receipt_kind="HUMAN_RESOLUTION",
                evidence={
                    "action": body.action,
                    "operator": p.user_id,
                    "note": body.note,
                },
                trusted_resolution=True,
            )
        elif body.action == "EXECUTE_COMPENSATION":
            if not reconciler:
                raise HTTPException(503, "No reviewed compensation adapter is configured")
            result = reconciler.execute_compensation(p.tenant_id, intent_id)
            if result.outcome != OutcomeState.CONFIRMED:
                raise HTTPException(409, "Compensation did not confirm; escalation remains open")
        elif body.action == "MANUAL_OVERRIDE":
            if body.outcome_state not in {
                OutcomeState.CONFIRMED,
                OutcomeState.REJECTED_NO_EFFECT,
                OutcomeState.PARTIAL_OR_CONFLICT,
            }:
                raise HTTPException(
                    422, "Manual override must specify a terminal or conflict outcome"
                )
            intent = ledger.get_intent(p.tenant_id, intent_id)
            if not intent:
                raise HTTPException(404, "Effect intent not found")
            ledger.record_result(
                tenant_id=p.tenant_id,
                intent_id=intent_id,
                fencing_token=intent["fencing_token"],
                outcome=body.outcome_state,
                receipt_kind="HUMAN_RESOLUTION",
                evidence={
                    "action": body.action,
                    "operator": p.user_id,
                    "note": body.note,
                },
                trusted_resolution=True,
            )
        try:
            return ledger.resolve_escalation(
                p.tenant_id, escalation_id, p.user_id, body.action, body.note
            )
        except EffectLedgerError as exc:
            raise HTTPException(403, str(exc)) from exc

    return router
