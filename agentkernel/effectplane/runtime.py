"""Workflow-worker bridge for approved tenant Effect Contracts."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import timedelta
from typing import Any, Mapping

from ..kernel import Claim, execute
from ..store import canonical
from .contracts import EffectClass, EffectContract, workflow_target_resource_id
from .dispatcher import EffectDispatcher, ExternalResponse, NotDispatchedError
from .http_adapter import HttpxEffectAdapter, HttpxRoute
from .ledger import PostgresEffectLedger
from .reconciler import EffectReconciler, LookupResult


class BlockedAdapter:
    """Closed adapter used when no outbound host/route policy is configured."""

    def send(self, **_: Any) -> ExternalResponse:
        raise NotDispatchedError("No allow-listed EffectPlane HTTP adapter is configured")

    def lookup(self, **_: Any) -> LookupResult:
        return LookupResult(None, False, {"blocked": "adapter_not_configured"})

    def compensate(self, **_: Any) -> ExternalResponse:
        raise NotDispatchedError("No allow-listed EffectPlane HTTP adapter is configured")


class LocalTxAdapter:
    """Pure adapter for the existing synthetic finance operation.

    The actual simulated ledger row is inserted with the intent receipt and
    credit settlement in EffectPlane's second PostgreSQL transaction.
    """

    def __init__(self, task: Claim | None = None):
        self.task = task

    def _result(self, tool_name: str, args: Mapping[str, Any]) -> dict[str, Any]:
        if tool_name != "finance.record":
            raise NotDispatchedError("LOCAL_TX contracts currently support finance.record only")
        return {
            "reference": args["reference"],
            "amount": args["amount"],
            "simulated": True,
        }

    def send(
        self,
        *,
        tenant_id: str,
        tool_name: str,
        target_resource_id: str,
        args: Mapping[str, Any],
        idempotency_key: str | None,
        if_match: str | None,
    ) -> ExternalResponse:
        if tool_name != "finance.record":
            raise NotDispatchedError("LOCAL_TX contracts currently support finance.record only")
        if self.task is not None:
            result = execute(self.task)
        else:
            result = self._result(tool_name, args)
        return ExternalResponse(
            200,
            canonical(result).encode("utf-8"),
            {"content-type": "application/json"},
            result,
        )

    def lookup(
        self,
        *,
        handler: str,
        tenant_id: str,
        target_resource_id: str,
        args: Mapping[str, Any],
    ) -> LookupResult:
        if handler != "agentkernel.local.tx":
            return LookupResult(None, False, {"unsupported_handler": handler})
        # The local effect row and terminal intent commit atomically in Tx 2.
        return LookupResult(False, True, {"local_transaction_absent": True})

    def compensate(self, **_: Any) -> ExternalResponse:
        raise NotDispatchedError("LOCAL_TX effects do not use external compensation")


def configured_http_adapter_from_env() -> HttpxEffectAdapter | None:
    base_url = os.environ.get("EFFECTPLANE_BASE_URL", "").strip()
    routes_text = os.environ.get("EFFECTPLANE_ROUTES_JSON", "").strip()
    allowed_hosts = {
        host.strip().lower()
        for host in os.environ.get("EFFECTPLANE_ALLOWED_HOSTS", "").split(",")
        if host.strip()
    }
    if not base_url and not routes_text and not allowed_hosts:
        return None
    if not base_url or not routes_text or not allowed_hosts:
        raise RuntimeError(
            "EffectPlane HTTP setup requires BASE_URL, ROUTES_JSON, and ALLOWED_HOSTS together"
        )
    raw_routes = json.loads(routes_text)
    if not isinstance(raw_routes, dict) or not raw_routes:
        raise ValueError("EFFECTPLANE_ROUTES_JSON must be a non-empty handler-to-route object")
    routes: dict[str, HttpxRoute] = {}
    for handler, value in raw_routes.items():
        if not isinstance(handler, str) or not isinstance(value, dict):
            raise ValueError("EffectPlane route entries must be objects keyed by handler name")
        routes[handler] = HttpxRoute(
            method=value.get("method", "GET"),
            path=value.get("path", ""),
            authoritative_404=bool(value.get("authoritative_404", False)),
        )
    return HttpxEffectAdapter(base_url, routes, allowed_hosts=allowed_hosts)


class WorkflowEffectRuntime:
    def __init__(self, ledger: PostgresEffectLedger, external_adapter: Any | None = None):
        self.ledger = ledger
        self.external_adapter = external_adapter or BlockedAdapter()

    def _adapter(self, contract: EffectContract, task: Claim | None = None):
        if contract.effect_class == EffectClass.LOCAL_TX:
            return LocalTxAdapter(task)
        return self.external_adapter

    def reconciler(self) -> EffectReconciler:
        return EffectReconciler(self.ledger, self.ledger.get_contract, self.external_adapter)

    def dispatch_claim(self, task: Claim) -> bool:
        if task.planning or task.capability == "mcp.inspect":
            return False
        contract = self.ledger.active_contract_for_tool(task.tenant_id, task.capability)
        if contract is None:
            return False
        args = dict(task.args)
        target = workflow_target_resource_id(args, task.run_id, task.key)
        idempotency_key = None
        expiry = None
        if contract.supports_idempotency_key:
            material = f"{task.tenant_id}\0{task.run_id}\0{task.key}\0{contract.contract_id}\0{contract.version}"
            idempotency_key = hashlib.sha256(material.encode("utf-8")).hexdigest()
            expiry = self.ledger.clock.now() + timedelta(seconds=contract.idempotency_ttl_seconds)
        approval_digest = None
        if contract.requires_pre_approval:
            from .contracts import canonical_payload_sha256

            approval_digest = canonical_payload_sha256(
                task.tenant_id,
                contract.contract_id,
                contract.version,
                contract.tool_name,
                target,
                args,
            )
        adapter = self._adapter(contract, task)
        precondition = (
            args.get("precondition_etag")
            if contract.precondition_mode in {"etag", "version"}
            else None
        )
        if contract.precondition_mode in {"etag", "version"} and not isinstance(precondition, str):
            if contract.lookup_handler and hasattr(adapter, "lookup"):
                lookup = adapter.lookup(
                    handler=contract.lookup_handler,
                    tenant_id=task.tenant_id,
                    target_resource_id=target,
                    args=args,
                )
                if lookup.found is True:
                    precondition = lookup.evidence.get("etag")
                    if not precondition and lookup.response and lookup.response.headers:
                        precondition = {
                            key.lower(): value for key, value in lookup.response.headers.items()
                        }.get("etag")
        if contract.precondition_mode in {"etag", "version"} and not isinstance(precondition, str):
            # Record the failed precondition gate and release the worker's hold;
            # guessing a remote version would be unsafe.
            return self._blocked_claim(
                task, contract, target, args, idempotency_key, expiry, approval_digest
            )
        EffectDispatcher(self.ledger, adapter).dispatch(
            tenant_id=task.tenant_id,
            run_id=task.run_id,
            node_id=task.key,
            contract=contract,
            target_resource_id=target,
            canonical_args=args,
            worker_id=task.worker_id,
            fencing_token=task.fence,
            reserved_amount=self._reserved_amount(task),
            idempotency_key=idempotency_key,
            idempotency_expires_at=expiry,
            approval_digest_sha256=approval_digest,
            precondition_etag=precondition,
        )
        return True

    @staticmethod
    def _reserved_amount(task: Claim) -> int:
        from ..contracts import COST

        return COST[task.capability]

    def _blocked_claim(self, task, contract, target, args, key, expiry, approval_digest) -> bool:
        # `NotDispatchedError` is caught by the dispatcher after Tx 1, so this
        # produces an auditable, released hold while keeping the guard strict.
        class MissingPreconditionAdapter(BlockedAdapter):
            def send(self, **_: Any) -> ExternalResponse:
                raise NotDispatchedError(
                    "Contract requires a precondition_etag bound in validated workflow arguments"
                )

        EffectDispatcher(self.ledger, MissingPreconditionAdapter()).dispatch(
            tenant_id=task.tenant_id,
            run_id=task.run_id,
            node_id=task.key,
            contract=contract,
            target_resource_id=target,
            canonical_args=args,
            worker_id=task.worker_id,
            fencing_token=task.fence,
            reserved_amount=self._reserved_amount(task),
            idempotency_key=key,
            idempotency_expires_at=expiry,
            approval_digest_sha256=approval_digest,
        )
        return True

    def reconcile_tenant_once(self, tenant_id: str, worker_id: str):
        return self.reconciler().reconcile_once(
            tenant_id, worker_id, exclude_contract="agentkernel-refund"
        )
