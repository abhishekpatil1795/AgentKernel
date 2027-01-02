"""Small adapters to AgentKernel approval, worker fencing, audit and credits."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from .contracts import OutcomeState
from .ledger import PostgresEffectLedger


class WorkerFenceBridge:
    def __init__(self, ledger: PostgresEffectLedger):
        self.ledger = ledger

    def prepare(self, **dispatch_fields: Any) -> str:
        """Delegate lease and fence verification to the ledger's Tx 1 boundary."""
        return self.ledger.prepare_dispatch(**dispatch_fields)


class ApprovalBridge:
    def __init__(self, ledger: PostgresEffectLedger):
        self.ledger = ledger

    def approve(
        self,
        *,
        tenant_id: str,
        run_id: str,
        node_id: str,
        canonical_digest: str,
        approver_id: str,
        expires_at: datetime,
    ) -> str:
        return self.ledger.approve_action(
            tenant_id=tenant_id,
            run_id=run_id,
            node_id=node_id,
            canonical_digest=canonical_digest,
            approver_id=approver_id,
            expires_at=expires_at,
        )


class AuditBridge:
    def __init__(self, ledger: PostgresEffectLedger):
        self.ledger = ledger

    def verify_tenant_chain(self, tenant_id: str) -> bool:
        with self.ledger._tx() as db:
            previous = "0" * 64
            rows = db.execute(
                "SELECT * FROM audit WHERE tenant_id=%s ORDER BY seq", (tenant_id,)
            ).fetchall()
            from ..store import hash_

            for index, event in enumerate(rows, 1):
                try:
                    details = __import__("json").loads(event["details"])
                    expected = hash_(
                        {
                            "tenant_id": tenant_id,
                            "seq": index,
                            "kind": event["kind"],
                            "time": event["time"],
                            "run_id": event["run_id"],
                            "details": details,
                            "prev_hash": previous,
                        }
                    )
                except (ValueError, TypeError):
                    return False
                if (
                    event["seq"] != index
                    or event["prev_hash"] != previous
                    or event["hash"] != expected
                ):
                    return False
                previous = event["hash"]
            return True


class CreditBridge:
    def __init__(self, ledger: PostgresEffectLedger):
        self.ledger = ledger

    def settle(
        self,
        *,
        tenant_id: str,
        intent_id: str,
        fencing_token: int,
        actual_amount: Decimal | int,
    ) -> bool:
        """Settlement is performed atomically with the receipt by record_result()."""
        return self.ledger.record_result(
            tenant_id=tenant_id,
            intent_id=intent_id,
            fencing_token=fencing_token,
            outcome=OutcomeState.CONFIRMED,
            receipt_kind="HUMAN_RESOLUTION",
            evidence={"settled_by_bridge": True},
            actual_amount=actual_amount,
        )


class AgentKernelBridges:
    def __init__(self, ledger: PostgresEffectLedger):
        self.worker_fence = WorkerFenceBridge(ledger)
        self.approvals = ApprovalBridge(ledger)
        self.audit = AuditBridge(ledger)
        self.credits = CreditBridge(ledger)
