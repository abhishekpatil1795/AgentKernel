"""Tenant-bound outbound gateway routed through EffectPlane's safe dispatcher."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..contracts import EffectContract
from ..dispatcher import DispatchResult, EffectAdapter, EffectDispatcher
from ..ledger import PostgresEffectLedger


@dataclass(frozen=True)
class GatewayRequest:
    tenant_id: str
    run_id: str
    node_id: str
    worker_id: str
    fencing_token: int
    reserved_amount: int
    contract: EffectContract
    target_resource_id: str
    canonical_args: dict[str, Any]
    approval_digest_sha256: str | None = None
    idempotency_key: str | None = None
    idempotency_expires_at: Any | None = None
    precondition_etag: str | None = None


class EffectGateway:
    """Restricted facade that requires tenant, run, contract and lease fence per call."""

    def __init__(self, ledger: PostgresEffectLedger, adapter: EffectAdapter):
        self.dispatcher = EffectDispatcher(ledger, adapter)

    def forward(self, request: GatewayRequest) -> DispatchResult:
        if not request.tenant_id or not request.run_id or not request.node_id:
            raise ValueError("Gateway requests require explicit tenant, run, and node scope")
        if request.contract.tool_name == "" or request.fencing_token < 1:
            raise ValueError(
                "Gateway requires a registered tool contract and positive worker fence"
            )
        return self.dispatcher.dispatch(
            tenant_id=request.tenant_id,
            run_id=request.run_id,
            node_id=request.node_id,
            contract=request.contract,
            target_resource_id=request.target_resource_id,
            canonical_args=request.canonical_args,
            worker_id=request.worker_id,
            fencing_token=request.fencing_token,
            reserved_amount=request.reserved_amount,
            idempotency_key=request.idempotency_key,
            idempotency_expires_at=request.idempotency_expires_at,
            approval_digest_sha256=request.approval_digest_sha256,
            precondition_etag=request.precondition_etag,
        )
