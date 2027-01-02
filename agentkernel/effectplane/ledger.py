"""Tenant-scoped PostgreSQL EffectPlane ledger.

Each method owns a short database transaction. No transaction context escapes a
method, so callers can safely perform HTTP or adapter I/O between ledger calls.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Iterator
from uuid import uuid4

from psycopg import connect, sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from ..store import canonical, hash_
from .clock import Clock, SystemClock
from .contracts import (
    DispatchPhase,
    EffectContract,
    OutcomeState,
    canonical_payload_sha256,
)


class EffectLedgerError(RuntimeError):
    pass


class StaleFencingToken(EffectLedgerError):
    pass


class ApprovalDigestMismatch(EffectLedgerError):
    pass


@dataclass(frozen=True)
class ReconcileClaim:
    tenant_id: str
    intent_id: str
    run_id: str
    node_id: str
    contract_id: str
    contract_version: int
    effect_class: str
    operation_handler: str
    idempotency_key: str | None
    idempotency_expires_at: datetime | None
    canonical_payload_sha256: str
    canonical_args: dict[str, Any]
    target_resource_id: str
    precondition_etag: str | None
    expected_postcondition_etag: str | None
    fencing_token: int
    outcome_state: OutcomeState
    dispatch_phase: DispatchPhase
    attempt_count: int
    compensation_parent_intent_id: str | None


class PostgresEffectLedger:
    def __init__(
        self,
        dsn: str,
        *,
        schema: str = "public",
        testing: bool = False,
        clock: Clock | None = None,
    ):
        if not dsn:
            raise RuntimeError("DATABASE_URL is required")
        if not testing and (
            schema != "public"
            or conninfo_to_dict(dsn).get("sslmode") not in {"require", "verify-ca", "verify-full"}
        ):
            raise RuntimeError("A TLS-enabled database connection is required")
        self.dsn = dsn
        self.schema = schema
        self.clock = clock or SystemClock()

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        options: dict[str, Any] = {
            "connect_timeout": 10,
            "autocommit": True,
            "row_factory": dict_row,
            "prepare_threshold": None,
        }
        with connect(self.dsn, **options) as raw:
            with raw.transaction():
                raw.execute(
                    sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(
                        sql.Identifier(self.schema)
                    )
                )
                raw.execute("SET LOCAL statement_timeout = '10s'")
                raw.execute("SET LOCAL lock_timeout = '5s'")
                yield raw

    def approve_action(
        self,
        *,
        tenant_id: str,
        run_id: str,
        node_id: str,
        canonical_digest: str,
        approver_id: str,
        expires_at: datetime,
    ) -> str:
        now = self.clock.now()
        if expires_at.tzinfo is None or expires_at.utcoffset() is None or expires_at <= now:
            raise EffectLedgerError("Action approval expiry must be a future UTC timestamp")
        with self._tx() as db:
            context = db.execute(
                """SELECT r.submitted_by,u.role FROM runs r
                JOIN users u ON u.tenant_id=r.tenant_id
                WHERE r.tenant_id=%s AND r.id=%s AND u.id=%s FOR UPDATE OF r""",
                (tenant_id, run_id, approver_id),
            ).fetchone()
            if not context:
                raise EffectLedgerError("Run or approver not found in tenant")
            if context["role"] != "approver" or context["submitted_by"] == approver_id:
                raise EffectLedgerError("An independent approver is required")
            step = db.execute(
                "SELECT 1 FROM steps WHERE tenant_id=%s AND run_id=%s AND key=%s",
                (tenant_id, run_id, node_id),
            ).fetchone()
            if not step:
                raise EffectLedgerError("Node not found in tenant run")
            approval_id = str(uuid4())
            db.execute(
                """INSERT INTO effect_action_approvals(approval_id,tenant_id,run_id,node_id,canonical_payload_sha256,approved_by,expires_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (tenant_id,run_id,node_id,canonical_payload_sha256)
                DO UPDATE SET approved_by=EXCLUDED.approved_by,expires_at=EXCLUDED.expires_at,consumed_at=NULL,created_at=now()""",
                (
                    approval_id,
                    tenant_id,
                    run_id,
                    node_id,
                    canonical_digest,
                    approver_id,
                    expires_at,
                ),
            )
            self._audit(
                db,
                tenant_id,
                "effect.approval.granted",
                run_id,
                node_id=node_id,
                approval_id=approval_id,
                digest=canonical_digest,
                actor=approver_id,
            )
            return approval_id

    def create_contract_draft(self, tenant_id: str, contract: EffectContract, actor_id: str) -> str:
        document = contract.model_dump(mode="json")
        schema_hash = hashlib.sha256(
            json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        with self._tx() as db:
            actor = db.execute(
                "SELECT role FROM users WHERE tenant_id=%s AND id=%s",
                (tenant_id, actor_id),
            ).fetchone()
            if not actor or actor["role"] != "owner":
                raise EffectLedgerError("Owner permission required to create contract drafts")
            db.execute(
                """INSERT INTO effect_contracts(tenant_id,contract_id,version,status,effect_class,contract_json,schema_sha256,created_by)
                VALUES (%s,%s,%s,'draft',%s,%s,%s,%s)""",
                (
                    tenant_id,
                    contract.contract_id,
                    contract.version,
                    contract.effect_class.value,
                    json.dumps(document, sort_keys=True, separators=(",", ":")),
                    schema_hash,
                    actor_id,
                ),
            )
            self._audit(
                db,
                tenant_id,
                "effect.contract.drafted",
                contract_id=contract.contract_id,
                version=contract.version,
                schema_sha256=schema_hash,
                actor=actor_id,
            )
            return schema_hash

    def approve_contract(
        self, tenant_id: str, contract_id: str, version: int, approver_id: str
    ) -> None:
        with self._tx() as db:
            contract = db.execute(
                "SELECT status,created_by FROM effect_contracts WHERE tenant_id=%s AND contract_id=%s AND version=%s FOR UPDATE",
                (tenant_id, contract_id, version),
            ).fetchone()
            approver = db.execute(
                "SELECT role FROM users WHERE tenant_id=%s AND id=%s",
                (tenant_id, approver_id),
            ).fetchone()
            if not contract or not approver:
                raise EffectLedgerError("Contract or approver not found in tenant")
            if approver["role"] != "approver" or contract["created_by"] == approver_id:
                raise EffectLedgerError("Independent approver required")
            if contract["status"] != "draft":
                raise EffectLedgerError("Only draft contracts can be approved")
            db.execute(
                "UPDATE effect_contracts SET status='active',approved_by=%s,approved_at=%s WHERE tenant_id=%s AND contract_id=%s AND version=%s",
                (approver_id, self.clock.now(), tenant_id, contract_id, version),
            )
            self._audit(
                db,
                tenant_id,
                "effect.contract.approved",
                contract_id=contract_id,
                version=version,
                actor=approver_id,
            )

    def delete_contract_draft(
        self, tenant_id: str, contract_id: str, version: int, actor_id: str
    ) -> None:
        with self._tx() as db:
            actor = db.execute(
                "SELECT role FROM users WHERE tenant_id=%s AND id=%s",
                (tenant_id, actor_id),
            ).fetchone()
            contract = db.execute(
                "SELECT status FROM effect_contracts WHERE tenant_id=%s AND contract_id=%s AND version=%s FOR UPDATE",
                (tenant_id, contract_id, version),
            ).fetchone()
            if not actor or actor["role"] != "owner":
                raise EffectLedgerError("Owner permission required to delete draft contracts")
            if not contract or contract["status"] != "draft":
                raise EffectLedgerError("Only unused draft contracts can be deleted")
            db.execute(
                "DELETE FROM effect_contracts WHERE tenant_id=%s AND contract_id=%s AND version=%s",
                (tenant_id, contract_id, version),
            )
            self._audit(
                db,
                tenant_id,
                "effect.contract.draft_deleted",
                contract_id=contract_id,
                version=version,
                actor=actor_id,
            )

    def deprecate_contract(
        self, tenant_id: str, contract_id: str, version: int, actor_id: str
    ) -> None:
        with self._tx() as db:
            actor = db.execute(
                "SELECT role FROM users WHERE tenant_id=%s AND id=%s",
                (tenant_id, actor_id),
            ).fetchone()
            contract = db.execute(
                "SELECT status FROM effect_contracts WHERE tenant_id=%s AND contract_id=%s AND version=%s FOR UPDATE",
                (tenant_id, contract_id, version),
            ).fetchone()
            if not actor or actor["role"] != "owner":
                raise EffectLedgerError("Owner permission required to deprecate contracts")
            if not contract or contract["status"] != "active":
                raise EffectLedgerError("Only active contracts can be deprecated")
            db.execute(
                "UPDATE effect_contracts SET status='deprecated' WHERE tenant_id=%s AND contract_id=%s AND version=%s",
                (tenant_id, contract_id, version),
            )
            self._audit(
                db,
                tenant_id,
                "effect.contract.deprecated",
                contract_id=contract_id,
                version=version,
                actor=actor_id,
            )

    def list_contracts(self, tenant_id: str) -> list[dict[str, Any]]:
        with self._tx() as db:
            return db.execute(
                "SELECT contract_id,version,status,effect_class,contract_json,schema_sha256,created_by,approved_by,approved_at,created_at FROM effect_contracts WHERE tenant_id=%s ORDER BY contract_id,version DESC",
                (tenant_id,),
            ).fetchall()

    def get_contract(self, tenant_id: str, contract_id: str, version: int) -> EffectContract:
        with self._tx() as db:
            row = db.execute(
                "SELECT status,contract_json FROM effect_contracts WHERE tenant_id=%s AND contract_id=%s AND version=%s",
                (tenant_id, contract_id, version),
            ).fetchone()
            if not row or row["status"] != "active":
                raise EffectLedgerError("Active Effect Contract not found in tenant")
            return EffectContract.model_validate(row["contract_json"])

    def active_contract_for_tool(self, tenant_id: str, tool_name: str) -> EffectContract | None:
        """Return the tenant's newest active contract for a registered tool."""
        with self._tx() as db:
            row = db.execute(
                """SELECT contract_json FROM effect_contracts
                WHERE tenant_id=%s AND status='active' AND contract_json->>'tool_name'=%s
                ORDER BY version DESC LIMIT 1""",
                (tenant_id, tool_name),
            ).fetchone()
            return EffectContract.model_validate(row["contract_json"]) if row else None

    def tenant_ids(self) -> tuple[str, ...]:
        with self._tx() as db:
            return tuple(
                row["id"] for row in db.execute("SELECT id FROM tenants ORDER BY id").fetchall()
            )

    def list_intents(self, tenant_id: str, limit: int = 100) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._tx() as db:
            return db.execute(
                "SELECT intent_id,run_id,node_id,contract_id,contract_version,effect_class,outcome_state,dispatch_phase,attempt_count,idempotency_expires_at,external_ref,created_at,updated_at FROM effect_intents WHERE tenant_id=%s ORDER BY created_at DESC LIMIT %s",
                (tenant_id, limit),
            ).fetchall()

    def intent_timeline(self, tenant_id: str, intent_id: str) -> dict[str, Any] | None:
        with self._tx() as db:
            intent = db.execute(
                "SELECT * FROM effect_intents WHERE tenant_id=%s AND intent_id=%s",
                (tenant_id, intent_id),
            ).fetchone()
            if not intent:
                return None
            receipts = db.execute(
                "SELECT receipt_id,receipt_kind,http_status,external_etag,raw_body_sha256,normalized_evidence,audit_event_ref,observed_at FROM effect_receipts WHERE tenant_id=%s AND intent_id=%s ORDER BY observed_at,receipt_id",
                (tenant_id, intent_id),
            ).fetchall()
            return {"intent": intent, "receipts": receipts}

    def list_escalations(
        self, tenant_id: str, open_only: bool = True, limit: int = 100
    ) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._tx() as db:
            if open_only:
                return db.execute(
                    "SELECT * FROM effect_escalations WHERE tenant_id=%s AND resolved_at IS NULL ORDER BY created_at DESC LIMIT %s",
                    (tenant_id, limit),
                ).fetchall()
            return db.execute(
                "SELECT * FROM effect_escalations WHERE tenant_id=%s ORDER BY created_at DESC LIMIT %s",
                (tenant_id, limit),
            ).fetchall()

    def resolve_escalation(
        self,
        tenant_id: str,
        escalation_id: str,
        operator_id: str,
        action: str,
        note: str,
    ) -> dict[str, Any]:
        with self._tx() as db:
            operator = db.execute(
                "SELECT role FROM users WHERE tenant_id=%s AND id=%s",
                (tenant_id, operator_id),
            ).fetchone()
            if not operator or operator["role"] not in {"owner", "approver"}:
                raise EffectLedgerError("Operator role required")
            escalation = db.execute(
                "SELECT intent_id FROM effect_escalations WHERE tenant_id=%s AND escalation_id=%s AND resolved_at IS NULL FOR UPDATE",
                (tenant_id, escalation_id),
            ).fetchone()
            if not escalation:
                raise EffectLedgerError("Open tenant escalation not found")
            now = self.clock.now()
            db.execute(
                "UPDATE effect_escalations SET resolution_action=%s,resolved_by=%s,resolution_note=%s,resolved_at=%s WHERE tenant_id=%s AND escalation_id=%s",
                (action, operator_id, note, now, tenant_id, escalation_id),
            )
            intent = db.execute(
                "SELECT run_id FROM effect_intents WHERE tenant_id=%s AND intent_id=%s",
                (tenant_id, escalation["intent_id"]),
            ).fetchone()
            self._audit(
                db,
                tenant_id,
                "effect.escalation.resolved",
                intent["run_id"] if intent else None,
                escalation_id=escalation_id,
                intent_id=str(escalation["intent_id"]),
                action=action,
                actor=operator_id,
            )
            return {"intent_id": str(escalation["intent_id"]), "action": action}

    def prepare_dispatch(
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
        reserved_amount: Decimal | int | str,
        idempotency_key: str | None = None,
        idempotency_expires_at: datetime | None = None,
        approval_digest_sha256: str | None = None,
        precondition_etag: str | None = None,
    ) -> str:
        amount = Decimal(str(reserved_amount))
        if not amount.is_finite() or amount < 0 or amount != amount.to_integral_value():
            raise ValueError("AgentKernel credit reservations must be non-negative whole credits")
        if contract.supports_idempotency_key and (
            not idempotency_key or not idempotency_expires_at
        ):
            raise ValueError("Idempotent contracts require a key and expiry")
        digest = canonical_payload_sha256(
            tenant_id,
            contract.contract_id,
            contract.version,
            contract.tool_name,
            target_resource_id,
            canonical_args,
        )
        if contract.requires_pre_approval and approval_digest_sha256 != digest:
            raise ApprovalDigestMismatch(
                "Approval digest does not bind the exact canonical payload"
            )
        if approval_digest_sha256 is not None and approval_digest_sha256 != digest:
            raise ApprovalDigestMismatch(
                "Approval digest does not bind the exact canonical payload"
            )
        now = self.clock.now()
        if idempotency_expires_at and (
            idempotency_expires_at.tzinfo is None or idempotency_expires_at.utcoffset() is None
        ):
            raise ValueError("Idempotency expiry must be timezone-aware")
        intent_id = str(uuid4())
        with self._tx() as db:
            ctx = db.execute(
                """SELECT s.status,s.fence,s.worker_id,s.lease_until,s.capability,s.reserved AS step_reserved,
                a.capabilities,p.effect AS policy_effect,r.status AS run_status
                FROM steps s JOIN runs r ON r.tenant_id=s.tenant_id AND r.id=s.run_id
                JOIN workflows w ON w.tenant_id=r.tenant_id AND w.id=r.workflow_id
                JOIN agents a ON a.tenant_id=w.tenant_id AND a.id=w.agent_id
                LEFT JOIN policies p ON p.tenant_id=s.tenant_id AND p.capability=s.capability
                WHERE s.tenant_id=%s AND s.run_id=%s AND s.key=%s FOR UPDATE OF s,r""",
                (tenant_id, run_id, node_id),
            ).fetchone()
            if not ctx:
                raise EffectLedgerError("Run node not found in tenant")
            if (
                ctx["status"] != "RUNNING"
                or ctx["worker_id"] != worker_id
                or ctx["fence"] != fencing_token
                or ctx["lease_until"] <= now.timestamp()
            ):
                raise StaleFencingToken("Worker lease fence is stale or expired")
            if ctx["run_status"] in {"COMPLETED", "FAILED", "CANCELLED"}:
                raise EffectLedgerError("Terminal run cannot dispatch an effect")
            if (
                ctx["capability"] != contract.tool_name
                or ctx["policy_effect"] not in {"allow", "approval"}
                or ctx["capability"] not in json.loads(ctx["capabilities"])
            ):
                raise EffectLedgerError(
                    "Current tenant policy or agent capability blocks this effect"
                )
            if ctx["policy_effect"] == "approval" and not contract.requires_pre_approval:
                raise EffectLedgerError(
                    "Current policy requires a digest-bound pre-dispatch approval"
                )
            saved_contract = db.execute(
                "SELECT status,effect_class FROM effect_contracts WHERE tenant_id=%s AND contract_id=%s AND version=%s",
                (tenant_id, contract.contract_id, contract.version),
            ).fetchone()
            if (
                not saved_contract
                or saved_contract["status"] != "active"
                or saved_contract["effect_class"] != contract.effect_class.value
            ):
                raise EffectLedgerError(
                    "Effect Contract is missing, inactive, or differs from registry"
                )
            if contract.requires_pre_approval:
                approval = db.execute(
                    """SELECT approval_id FROM effect_action_approvals
                    WHERE tenant_id=%s AND run_id=%s AND node_id=%s AND canonical_payload_sha256=%s
                      AND expires_at>%s AND consumed_at IS NULL FOR UPDATE""",
                    (tenant_id, run_id, node_id, digest, now),
                ).fetchone()
                if not approval:
                    raise ApprovalDigestMismatch("No unexpired approval binds this exact payload")
            tenant = db.execute(
                "SELECT budget,spent,reserved FROM tenants WHERE id=%s FOR UPDATE",
                (tenant_id,),
            ).fetchone()
            run = db.execute(
                "SELECT budget,spent,reserved FROM runs WHERE tenant_id=%s AND id=%s FOR UPDATE",
                (tenant_id, run_id),
            ).fetchone()
            step_reserved = Decimal(ctx["step_reserved"])
            hold_amount = max(amount, step_reserved)
            additional = hold_amount - step_reserved
            if (
                additional > tenant["budget"] - tenant["spent"] - tenant["reserved"]
                or additional > run["budget"] - run["spent"] - run["reserved"]
            ):
                raise EffectLedgerError("Insufficient tenant or run credits")
            if additional:
                db.execute(
                    "UPDATE tenants SET reserved=reserved+%s WHERE id=%s",
                    (int(additional), tenant_id),
                )
                db.execute(
                    "UPDATE runs SET reserved=reserved+%s WHERE tenant_id=%s AND id=%s",
                    (int(additional), tenant_id, run_id),
                )
            if contract.requires_pre_approval:
                db.execute(
                    "UPDATE effect_action_approvals SET consumed_at=%s WHERE tenant_id=%s AND run_id=%s AND node_id=%s AND canonical_payload_sha256=%s AND consumed_at IS NULL",
                    (now, tenant_id, run_id, node_id, digest),
                )
                db.execute(
                    "UPDATE approvals SET status='USED' WHERE tenant_id=%s AND run_id=%s AND step_key=%s AND status='APPROVED'",
                    (tenant_id, run_id, node_id),
                )
            db.execute(
                """INSERT INTO effect_intents(intent_id,tenant_id,run_id,node_id,contract_id,contract_version,effect_class,operation_handler,
                idempotency_key,idempotency_expires_at,canonical_payload_sha256,canonical_args,target_resource_id,approval_digest_sha256,precondition_etag,
                fencing_token,outcome_state,dispatch_phase,attempt_count,next_reconcile_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'INDETERMINATE','DISPATCHED',1,%s)""",
                (
                    intent_id,
                    tenant_id,
                    run_id,
                    node_id,
                    contract.contract_id,
                    contract.version,
                    contract.effect_class.value,
                    contract.tool_name,
                    idempotency_key,
                    idempotency_expires_at,
                    digest,
                    json.dumps(canonical_args, sort_keys=True, separators=(",", ":")),
                    target_resource_id,
                    approval_digest_sha256,
                    precondition_etag,
                    fencing_token,
                    now + timedelta(seconds=30),
                ),
            )
            db.execute(
                """INSERT INTO effect_budget_holds(hold_id,tenant_id,intent_id,reserved_amount,hold_state)
                VALUES (%s,%s,%s,%s,'RESERVED')""",
                (str(uuid4()), tenant_id, intent_id, hold_amount),
            )
            self._audit(
                db,
                tenant_id,
                "effect.dispatched",
                run_id,
                intent_id=intent_id,
                node_id=node_id,
                contract_id=contract.contract_id,
                contract_version=contract.version,
                digest=digest,
                fencing_token=fencing_token,
                reserved=str(amount),
            )
        return intent_id

    def record_result(
        self,
        *,
        tenant_id: str,
        intent_id: str,
        fencing_token: int,
        outcome: OutcomeState,
        receipt_kind: str,
        evidence: dict[str, Any],
        http_status: int | None = None,
        external_etag: str | None = None,
        raw_body: bytes | None = None,
        actual_amount: Decimal | int | str | None = None,
        dedupe_key: str | None = None,
        next_reconcile_at: datetime | None = None,
        verified_webhook: bool = False,
        trusted_resolution: bool = False,
    ) -> bool:
        now = self.clock.now()
        body_hash = hashlib.sha256(raw_body).hexdigest() if raw_body is not None else None
        with self._tx() as db:
            intent = db.execute(
                "SELECT * FROM effect_intents WHERE tenant_id=%s AND intent_id=%s FOR UPDATE",
                (tenant_id, intent_id),
            ).fetchone()
            if not intent or intent["fencing_token"] != fencing_token:
                raise StaleFencingToken("Effect intent fencing token is stale")
            db.execute("SELECT id FROM tenants WHERE id=%s FOR UPDATE", (tenant_id,))
            if (
                dedupe_key
                and db.execute(
                    "SELECT 1 FROM effect_receipts WHERE tenant_id=%s AND dedupe_key=%s",
                    (tenant_id, dedupe_key),
                ).fetchone()
            ):
                return False
            if verified_webhook and receipt_kind != "WEBHOOK":
                raise EffectLedgerError("Verified webhook path only accepts WEBHOOK receipts")
            if verified_webhook or trusted_resolution:
                if receipt_kind != "WEBHOOK":
                    if not trusted_resolution:
                        raise EffectLedgerError(
                            "Verified webhook path only accepts WEBHOOK receipts"
                        )
            elif intent["reconcile_worker_id"]:
                if not intent["reconcile_lease_until"] or intent["reconcile_lease_until"] <= now:
                    raise StaleFencingToken("Reconciliation lease expired")
            elif intent["compensation_parent_intent_id"] is None:
                lease = db.execute(
                    "SELECT status,fence,lease_until FROM steps WHERE tenant_id=%s AND run_id=%s AND key=%s",
                    (tenant_id, intent["run_id"], intent["node_id"]),
                ).fetchone()
                if (
                    not lease
                    or lease["status"] != "RUNNING"
                    or lease["fence"] != fencing_token
                    or lease["lease_until"] <= now.timestamp()
                ):
                    raise StaleFencingToken("Worker lease expired before receipt commit")
            if outcome == OutcomeState.INDETERMINATE:
                phase = DispatchPhase.RECONCILING.value
            elif outcome == OutcomeState.PARTIAL_OR_CONFLICT:
                phase = DispatchPhase.ESCALATED.value
            else:
                phase = DispatchPhase.FINALIZED.value
            changed = db.execute(
                """UPDATE effect_intents SET outcome_state=%s,dispatch_phase=%s,next_reconcile_at=%s,
                external_ref=COALESCE(%s,external_ref),reconcile_worker_id=NULL,reconcile_lease_until=NULL
                WHERE tenant_id=%s AND intent_id=%s AND fencing_token=%s""",
                (
                    outcome.value,
                    phase,
                    next_reconcile_at,
                    evidence.get("external_ref"),
                    tenant_id,
                    intent_id,
                    fencing_token,
                ),
            ).rowcount
            if changed != 1:
                raise StaleFencingToken("Effect intent update lost its fence")
            hold = db.execute(
                "SELECT * FROM effect_budget_holds WHERE tenant_id=%s AND intent_id=%s FOR UPDATE",
                (tenant_id, intent_id),
            ).fetchone()
            if hold["hold_state"] in {"SETTLED", "RELEASED"}:
                pass
            elif outcome == OutcomeState.CONFIRMED:
                settled = Decimal(
                    str(actual_amount if actual_amount is not None else hold["reserved_amount"])
                )
                if (
                    settled < 0
                    or settled > hold["reserved_amount"]
                    or settled != settled.to_integral_value()
                ):
                    raise EffectLedgerError(
                        "Settled credits exceed reservation or use unsupported fractions"
                    )
                released = hold["reserved_amount"] - settled
                self._settle_existing_budget(db, intent, hold, settled)
                db.execute(
                    "UPDATE effect_budget_holds SET settled_amount=%s,released_amount=%s,hold_state='SETTLED' WHERE tenant_id=%s AND intent_id=%s",
                    (settled, released, tenant_id, intent_id),
                )
            elif outcome in {
                OutcomeState.NOT_DISPATCHED,
                OutcomeState.REJECTED_NO_EFFECT,
            }:
                released = (
                    hold["reserved_amount"] - hold["settled_amount"] - hold["released_amount"]
                )
                self._release_existing_budget(db, intent, released)
                db.execute(
                    "UPDATE effect_budget_holds SET released_amount=reserved_amount-settled_amount,hold_state='RELEASED' WHERE tenant_id=%s AND intent_id=%s",
                    (tenant_id, intent_id),
                )
            else:
                db.execute(
                    "UPDATE effect_budget_holds SET hold_state='HELD_INDETERMINATE' WHERE tenant_id=%s AND intent_id=%s",
                    (tenant_id, intent_id),
                )
            if outcome == OutcomeState.CONFIRMED and intent["effect_class"] == "LOCAL_TX":
                if intent["operation_handler"] != "finance.record":
                    raise EffectLedgerError("Unsupported LOCAL_TX handler")
                local_args = intent["canonical_args"]
                inserted = db.execute(
                    """INSERT INTO ledger(tenant_id,run_id,step_key,reference,amount)
                    VALUES (%s,%s,%s,%s,%s) ON CONFLICT (tenant_id,run_id,step_key) DO NOTHING""",
                    (
                        tenant_id,
                        intent["run_id"],
                        intent["node_id"],
                        local_args["reference"],
                        local_args["amount"],
                    ),
                ).rowcount
                if inserted == 0:
                    prior = db.execute(
                        "SELECT reference,amount FROM ledger WHERE tenant_id=%s AND run_id=%s AND step_key=%s",
                        (tenant_id, intent["run_id"], intent["node_id"]),
                    ).fetchone()
                    if (
                        not prior
                        or prior["reference"] != local_args["reference"]
                        or prior["amount"] != local_args["amount"]
                    ):
                        raise EffectLedgerError(
                            "LOCAL_TX ledger row conflicts with the canonical intent"
                        )
            if hold["hold_state"] not in {"SETTLED", "RELEASED"} and outcome in {
                OutcomeState.CONFIRMED,
                OutcomeState.NOT_DISPATCHED,
                OutcomeState.REJECTED_NO_EFFECT,
            }:
                db.execute(
                    "UPDATE steps SET reserved=0 WHERE tenant_id=%s AND run_id=%s AND key=%s",
                    (tenant_id, intent["run_id"], intent["node_id"]),
                )
            if intent["compensation_parent_intent_id"] is None:
                if outcome == OutcomeState.CONFIRMED:
                    db.execute(
                        "UPDATE steps SET status='COMPLETED',result=%s,error=NULL,lease_until=NULL,worker_id=NULL,reserved=0 WHERE tenant_id=%s AND run_id=%s AND key=%s AND status IN ('RUNNING','WAITING_EFFECT_RECONCILIATION')",
                        (
                            json.dumps(evidence, sort_keys=True, separators=(",", ":")),
                            tenant_id,
                            intent["run_id"],
                            intent["node_id"],
                        ),
                    )
                    from ..kernel import refresh
                    from ..postgres import Connection

                    refresh(Connection(db), tenant_id, intent["run_id"])
                elif outcome in {
                    OutcomeState.NOT_DISPATCHED,
                    OutcomeState.REJECTED_NO_EFFECT,
                }:
                    from ..kernel import stop_run
                    from ..postgres import Connection

                    stop_run(
                        Connection(db),
                        tenant_id,
                        intent["run_id"],
                        "FAILED",
                        "External effect rejected without effect",
                        intent["node_id"],
                    )
                elif outcome in {
                    OutcomeState.INDETERMINATE,
                    OutcomeState.PARTIAL_OR_CONFLICT,
                }:
                    db.execute(
                        "UPDATE steps SET status='WAITING_EFFECT_RECONCILIATION',fence=fence+1,worker_id=NULL,lease_until=NULL WHERE tenant_id=%s AND run_id=%s AND key=%s AND status='RUNNING'",
                        (tenant_id, intent["run_id"], intent["node_id"]),
                    )
            audit_ref = self._audit(
                db,
                tenant_id,
                "effect.receipt." + outcome.value.lower(),
                intent["run_id"],
                intent_id=intent_id,
                receipt_kind=receipt_kind,
                status=http_status,
                digest=intent["canonical_payload_sha256"],
                fencing_token=fencing_token,
            )
            db.execute(
                """INSERT INTO effect_receipts(receipt_id,tenant_id,intent_id,receipt_kind,http_status,external_etag,raw_body_sha256,normalized_evidence,dedupe_key,audit_event_ref,observed_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    str(uuid4()),
                    tenant_id,
                    intent_id,
                    receipt_kind,
                    http_status,
                    external_etag,
                    body_hash,
                    json.dumps(evidence, sort_keys=True, separators=(",", ":")),
                    dedupe_key,
                    audit_ref,
                    now,
                ),
            )
            if outcome == OutcomeState.PARTIAL_OR_CONFLICT:
                self._escalate(
                    db,
                    tenant_id,
                    intent_id,
                    "PARTIAL_OR_CONFLICT",
                    {"expected_etag": intent["precondition_etag"]},
                    evidence,
                )
            return True

    def escalate_indeterminate(
        self,
        *,
        tenant_id: str,
        intent_id: str,
        fencing_token: int,
        reason_code: str,
        expected_state: dict[str, Any],
        observed_state: dict[str, Any],
    ) -> str:
        with self._tx() as db:
            intent = db.execute(
                "SELECT * FROM effect_intents WHERE tenant_id=%s AND intent_id=%s FOR UPDATE",
                (tenant_id, intent_id),
            ).fetchone()
            if not intent or intent["fencing_token"] != fencing_token:
                raise StaleFencingToken("Effect intent fencing token is stale")
            if intent["outcome_state"] != OutcomeState.INDETERMINATE.value:
                raise EffectLedgerError("Only indeterminate intents may use this escalation path")
            db.execute(
                "UPDATE effect_intents SET dispatch_phase='ESCALATED',next_reconcile_at=NULL,reconcile_worker_id=NULL,reconcile_lease_until=NULL WHERE tenant_id=%s AND intent_id=%s AND fencing_token=%s",
                (tenant_id, intent_id, fencing_token),
            )
            db.execute(
                "UPDATE effect_budget_holds SET hold_state='HELD_INDETERMINATE' WHERE tenant_id=%s AND intent_id=%s",
                (tenant_id, intent_id),
            )
            escalation_id = self._escalate(
                db, tenant_id, intent_id, reason_code, expected_state, observed_state
            )
            self._audit(
                db,
                tenant_id,
                "effect.escalated",
                intent["run_id"],
                intent_id=intent_id,
                escalation_id=escalation_id,
                reason_code=reason_code,
            )
            return escalation_id

    def claim_reconciliation(
        self,
        tenant_id: str,
        worker_id: str,
        lease_seconds: int = 30,
        *,
        run_id: str | None = None,
        intent_id: str | None = None,
        exclude_contract: str | None = None,
    ) -> ReconcileClaim | None:
        if lease_seconds < 1:
            raise ValueError("lease_seconds must be positive")
        now = self.clock.now()
        with self._tx() as db:
            row = db.execute(
                """SELECT i.*,
                    (SELECT r.external_etag FROM effect_receipts r WHERE r.tenant_id=i.tenant_id AND r.intent_id=i.intent_id AND r.external_etag IS NOT NULL ORDER BY r.observed_at DESC,r.receipt_id DESC LIMIT 1) AS expected_postcondition_etag
                FROM effect_intents i
                WHERE i.tenant_id=%s AND i.dispatch_phase IN ('DISPATCHED','RECONCILING','COMPENSATING')
                  AND (%s::text IS NULL OR i.run_id=%s)
                  AND (%s::uuid IS NULL OR i.intent_id=%s::uuid)
                  AND (%s::text IS NULL OR i.contract_id<>%s)
                  AND (i.next_reconcile_at IS NULL OR i.next_reconcile_at<=%s)
                  AND (i.reconcile_lease_until IS NULL OR i.reconcile_lease_until<=%s)
                ORDER BY COALESCE(i.next_reconcile_at,i.created_at),i.created_at
                LIMIT 1 FOR UPDATE OF i SKIP LOCKED""",
                (
                    tenant_id,
                    run_id,
                    run_id,
                    intent_id,
                    intent_id,
                    exclude_contract,
                    exclude_contract,
                    now,
                    now,
                ),
            ).fetchone()
            if not row:
                return None
            fence = row["fencing_token"] + 1
            phase = (
                "RECONCILING" if row["dispatch_phase"] == "DISPATCHED" else row["dispatch_phase"]
            )
            db.execute(
                """UPDATE effect_intents SET fencing_token=%s,dispatch_phase=%s,reconcile_worker_id=%s,
                reconcile_lease_until=%s,attempt_count=attempt_count+1 WHERE tenant_id=%s AND intent_id=%s""",
                (
                    fence,
                    phase,
                    worker_id,
                    now + timedelta(seconds=lease_seconds),
                    tenant_id,
                    row["intent_id"],
                ),
            )
            self._audit(
                db,
                tenant_id,
                "effect.reconcile.claimed",
                row["run_id"],
                intent_id=str(row["intent_id"]),
                worker_id=worker_id,
                fencing_token=fence,
            )
            return ReconcileClaim(
                tenant_id,
                str(row["intent_id"]),
                row["run_id"],
                row["node_id"],
                row["contract_id"],
                row["contract_version"],
                row["effect_class"],
                row["operation_handler"],
                row["idempotency_key"],
                row["idempotency_expires_at"],
                row["canonical_payload_sha256"],
                row["canonical_args"],
                row["target_resource_id"],
                row["precondition_etag"],
                row["expected_postcondition_etag"],
                fence,
                OutcomeState(row["outcome_state"]),
                DispatchPhase(phase),
                row["attempt_count"] + 1,
                str(row["compensation_parent_intent_id"])
                if row["compensation_parent_intent_id"]
                else None,
            )

    def prepare_compensation_intent(
        self, claim: ReconcileClaim, contract: EffectContract, handler: str
    ) -> tuple[str, int, bool]:
        if not handler or contract.effect_class.value != "REVERSIBLE_VIA_COMPENSATION":
            raise EffectLedgerError("Compensation requires a reversible contract and handler")
        now = self.clock.now()
        child_node = "compensate-" + claim.intent_id
        arguments = {
            "compensates_intent_id": claim.intent_id,
            "original_args": claim.canonical_args,
        }
        digest = canonical_payload_sha256(
            claim.tenant_id,
            contract.contract_id,
            contract.version,
            handler,
            claim.target_resource_id,
            arguments,
        )
        with self._tx() as db:
            parent = db.execute(
                "SELECT * FROM effect_intents WHERE tenant_id=%s AND intent_id=%s FOR UPDATE",
                (claim.tenant_id, claim.intent_id),
            ).fetchone()
            if (
                not parent
                or parent["fencing_token"] != claim.fencing_token
                or parent["dispatch_phase"] not in {"COMPENSATING", "FINALIZED"}
                or parent["outcome_state"] != "CONFIRMED"
            ):
                raise StaleFencingToken("Compensation source is stale or not confirmed")
            saved_contract = db.execute(
                "SELECT status,effect_class FROM effect_contracts WHERE tenant_id=%s AND contract_id=%s AND version=%s",
                (claim.tenant_id, contract.contract_id, contract.version),
            ).fetchone()
            if (
                not saved_contract
                or saved_contract["status"] != "active"
                or saved_contract["effect_class"] != contract.effect_class.value
            ):
                raise EffectLedgerError("Compensation contract is missing or inactive")
            existing = db.execute(
                "SELECT intent_id,fencing_token FROM effect_intents WHERE tenant_id=%s AND run_id=%s AND node_id=%s",
                (claim.tenant_id, claim.run_id, child_node),
            ).fetchone()
            if existing:
                return str(existing["intent_id"]), existing["fencing_token"], False
            child_id = str(uuid4())
            # Compensation idempotency is not implied by the primary write's contract.
            idem_key = None
            expiry = None
            db.execute(
                """INSERT INTO effect_intents(intent_id,tenant_id,run_id,node_id,contract_id,contract_version,effect_class,operation_handler,
                idempotency_key,idempotency_expires_at,canonical_payload_sha256,canonical_args,target_resource_id,precondition_etag,
                fencing_token,outcome_state,dispatch_phase,attempt_count,next_reconcile_at,compensation_parent_intent_id,compensation_parent_fencing_token)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'INDETERMINATE','DISPATCHED',1,%s,%s,%s)""",
                (
                    child_id,
                    claim.tenant_id,
                    claim.run_id,
                    child_node,
                    contract.contract_id,
                    contract.version,
                    contract.effect_class.value,
                    handler,
                    idem_key,
                    expiry,
                    digest,
                    json.dumps(arguments, sort_keys=True, separators=(",", ":")),
                    claim.target_resource_id,
                    claim.expected_postcondition_etag,
                    claim.fencing_token,
                    now,
                    claim.intent_id,
                    claim.fencing_token,
                ),
            )
            db.execute(
                "INSERT INTO effect_budget_holds(hold_id,tenant_id,intent_id,reserved_amount,hold_state) VALUES (%s,%s,%s,0,'RESERVED')",
                (str(uuid4()), claim.tenant_id, child_id),
            )
            self._audit(
                db,
                claim.tenant_id,
                "effect.compensation.dispatched",
                claim.run_id,
                source_intent_id=claim.intent_id,
                compensation_intent_id=child_id,
                handler=handler,
                fencing_token=claim.fencing_token,
                expected_etag=claim.expected_postcondition_etag,
            )
            return child_id, claim.fencing_token, True

    def schedule_compensation(
        self, tenant_id: str, source_intent_id: str, contract: EffectContract
    ) -> tuple[str, int, str, bool]:
        if (
            contract.effect_class.value != "REVERSIBLE_VIA_COMPENSATION"
            or not contract.compensate_handler
            or contract.precondition_mode == "none"
        ):
            raise EffectLedgerError("Compensation requires a handler and ETag/version precondition")
        with self._tx() as db:
            row = db.execute(
                """SELECT i.*,
                (SELECT r.external_etag FROM effect_receipts r WHERE r.tenant_id=i.tenant_id AND r.intent_id=i.intent_id AND r.external_etag IS NOT NULL ORDER BY r.observed_at DESC,r.receipt_id DESC LIMIT 1) AS expected_postcondition_etag
                FROM effect_intents i WHERE i.tenant_id=%s AND i.intent_id=%s FOR UPDATE OF i""",
                (tenant_id, source_intent_id),
            ).fetchone()
            if (
                not row
                or row["outcome_state"] != "CONFIRMED"
                or row["dispatch_phase"] != "FINALIZED"
            ):
                raise EffectLedgerError("Only a finalized confirmed effect can be compensated")
            if not row["expected_postcondition_etag"]:
                raise EffectLedgerError("Confirmed effect has no recorded post-commit ETag")
            claim = ReconcileClaim(
                tenant_id,
                str(row["intent_id"]),
                row["run_id"],
                row["node_id"],
                row["contract_id"],
                row["contract_version"],
                row["effect_class"],
                row["operation_handler"],
                row["idempotency_key"],
                row["idempotency_expires_at"],
                row["canonical_payload_sha256"],
                row["canonical_args"],
                row["target_resource_id"],
                row["precondition_etag"],
                row["expected_postcondition_etag"],
                row["fencing_token"],
                OutcomeState(row["outcome_state"]),
                DispatchPhase(row["dispatch_phase"]),
                row["attempt_count"],
                None,
            )
        child_id, fence, created = self.prepare_compensation_intent(
            claim, contract, contract.compensate_handler
        )
        return child_id, fence, row["expected_postcondition_etag"], created

    def compensation_source(self, tenant_id: str, source_intent_id: str) -> dict[str, Any] | None:
        with self._tx() as db:
            return db.execute(
                """SELECT i.*,
                (SELECT r.external_etag FROM effect_receipts r WHERE r.tenant_id=i.tenant_id AND r.intent_id=i.intent_id AND r.external_etag IS NOT NULL ORDER BY r.observed_at DESC,r.receipt_id DESC LIMIT 1) AS expected_postcondition_etag
                FROM effect_intents i WHERE i.tenant_id=%s AND i.intent_id=%s""",
                (tenant_id, source_intent_id),
            ).fetchone()

    def begin_compensation(self, claim: ReconcileClaim) -> None:
        with self._tx() as db:
            changed = db.execute(
                "UPDATE effect_intents SET dispatch_phase='COMPENSATING' WHERE tenant_id=%s AND intent_id=%s AND fencing_token=%s AND outcome_state='CONFIRMED' AND dispatch_phase IN ('RECONCILING','ESCALATED')",
                (claim.tenant_id, claim.intent_id, claim.fencing_token),
            ).rowcount
            if changed != 1:
                raise StaleFencingToken(
                    "Confirmed effect cannot enter compensation with this fence"
                )
            self._audit(
                db,
                claim.tenant_id,
                "effect.compensation.started",
                claim.run_id,
                intent_id=claim.intent_id,
                fencing_token=claim.fencing_token,
            )

    def compensation_child(self, tenant_id: str, source_intent_id: str) -> dict[str, Any] | None:
        with self._tx() as db:
            return db.execute(
                "SELECT intent_id,outcome_state,dispatch_phase,fencing_token FROM effect_intents WHERE tenant_id=%s AND compensation_parent_intent_id=%s",
                (tenant_id, source_intent_id),
            ).fetchone()

    def reschedule_claim(self, claim: ReconcileClaim, delay_seconds: int) -> None:
        with self._tx() as db:
            changed = db.execute(
                "UPDATE effect_intents SET next_reconcile_at=%s,reconcile_worker_id=NULL,reconcile_lease_until=NULL WHERE tenant_id=%s AND intent_id=%s AND fencing_token=%s",
                (
                    self.clock.now() + timedelta(seconds=max(1, delay_seconds)),
                    claim.tenant_id,
                    claim.intent_id,
                    claim.fencing_token,
                ),
            ).rowcount
            if changed != 1:
                raise StaleFencingToken("Effect intent fencing token is stale")

    def finalize_compensated_source(
        self, claim: ReconcileClaim, compensation_intent_id: str
    ) -> None:
        with self._tx() as db:
            changed = db.execute(
                "UPDATE effect_intents SET dispatch_phase='FINALIZED',next_reconcile_at=NULL,reconcile_worker_id=NULL,reconcile_lease_until=NULL WHERE tenant_id=%s AND intent_id=%s AND fencing_token=%s AND dispatch_phase='COMPENSATING' AND outcome_state='CONFIRMED'",
                (claim.tenant_id, claim.intent_id, claim.fencing_token),
            ).rowcount
            if changed != 1:
                raise StaleFencingToken("Compensation source changed during completion")
            self._audit(
                db,
                claim.tenant_id,
                "effect.compensation.completed",
                claim.run_id,
                source_intent_id=claim.intent_id,
                compensation_intent_id=compensation_intent_id,
                fencing_token=claim.fencing_token,
            )

    def finalize_compensated_parent(self, tenant_id: str, compensation_intent_id: str) -> bool:
        with self._tx() as db:
            child = db.execute(
                "SELECT run_id,compensation_parent_intent_id,compensation_parent_fencing_token FROM effect_intents WHERE tenant_id=%s AND intent_id=%s AND outcome_state='CONFIRMED'",
                (tenant_id, compensation_intent_id),
            ).fetchone()
            if not child or not child["compensation_parent_intent_id"]:
                return False
            changed = db.execute(
                """UPDATE effect_intents SET dispatch_phase='FINALIZED',next_reconcile_at=NULL,reconcile_worker_id=NULL,reconcile_lease_until=NULL
                WHERE tenant_id=%s AND intent_id=%s AND fencing_token=%s AND dispatch_phase='COMPENSATING' AND outcome_state='CONFIRMED'""",
                (
                    tenant_id,
                    child["compensation_parent_intent_id"],
                    child["compensation_parent_fencing_token"],
                ),
            ).rowcount
            if changed:
                self._audit(
                    db,
                    tenant_id,
                    "effect.compensation.completed",
                    child["run_id"],
                    source_intent_id=str(child["compensation_parent_intent_id"]),
                    compensation_intent_id=compensation_intent_id,
                    fencing_token=child["compensation_parent_fencing_token"],
                )
            return bool(changed)

    def create_escalation(
        self,
        tenant_id: str,
        intent_id: str,
        reason_code: str,
        expected_state: dict[str, Any],
        observed_state: dict[str, Any],
    ) -> str:
        with self._tx() as db:
            intent = db.execute(
                "SELECT run_id FROM effect_intents WHERE tenant_id=%s AND intent_id=%s FOR UPDATE",
                (tenant_id, intent_id),
            ).fetchone()
            if not intent:
                raise EffectLedgerError("Effect intent not found in tenant")
            escalation_id = str(uuid4())
            self._escalate(
                db,
                tenant_id,
                intent_id,
                reason_code,
                expected_state,
                observed_state,
                escalation_id,
            )
            self._audit(
                db,
                tenant_id,
                "effect.escalated",
                intent["run_id"],
                intent_id=intent_id,
                escalation_id=escalation_id,
                reason_code=reason_code,
            )
            return escalation_id

    def get_intent(self, tenant_id: str, intent_id: str) -> dict[str, Any] | None:
        with self._tx() as db:
            return db.execute(
                "SELECT * FROM effect_intents WHERE tenant_id=%s AND intent_id=%s",
                (tenant_id, intent_id),
            ).fetchone()

    def _settle_existing_budget(
        self, db: Any, intent: dict[str, Any], hold: dict[str, Any], settled: Decimal
    ) -> None:
        remaining = hold["reserved_amount"] - hold["settled_amount"] - hold["released_amount"]
        settle_units = int(settled - hold["settled_amount"])
        db.execute(
            "UPDATE runs SET reserved=reserved-%s,spent=spent+%s WHERE tenant_id=%s AND id=%s",
            (int(remaining), settle_units, intent["tenant_id"], intent["run_id"]),
        )
        db.execute(
            "UPDATE tenants SET reserved=reserved-%s,spent=spent+%s WHERE id=%s",
            (int(remaining), settle_units, intent["tenant_id"]),
        )

    def _release_existing_budget(self, db: Any, intent: dict[str, Any], released: Decimal) -> None:
        units = int(released)
        db.execute(
            "UPDATE runs SET reserved=reserved-%s WHERE tenant_id=%s AND id=%s",
            (units, intent["tenant_id"], intent["run_id"]),
        )
        db.execute(
            "UPDATE tenants SET reserved=reserved-%s WHERE id=%s",
            (units, intent["tenant_id"]),
        )

    def _escalate(
        self,
        db: Any,
        tenant_id: str,
        intent_id: str,
        reason_code: str,
        expected: dict[str, Any],
        observed: dict[str, Any],
        escalation_id: str | None = None,
    ) -> str:
        value = escalation_id or str(uuid4())
        db.execute(
            """INSERT INTO effect_escalations(escalation_id,tenant_id,intent_id,reason_code,expected_state,observed_state)
            VALUES (%s,%s,%s,%s,%s,%s)""",
            (
                value,
                tenant_id,
                intent_id,
                reason_code,
                json.dumps(expected, sort_keys=True),
                json.dumps(observed, sort_keys=True),
            ),
        )
        return value

    def _audit(
        self,
        db: Any,
        tenant_id: str,
        kind: str,
        run_id: str | None = None,
        **details: Any,
    ) -> str:
        db.execute("SELECT id FROM tenants WHERE id=%s FOR UPDATE", (tenant_id,))
        previous = db.execute(
            "SELECT seq,hash FROM audit WHERE tenant_id=%s ORDER BY seq DESC LIMIT 1",
            (tenant_id,),
        ).fetchone()
        seq, prev = (previous["seq"] + 1, previous["hash"]) if previous else (1, "0" * 64)
        timestamp = self.clock.now().timestamp()
        digest = hash_(
            {
                "tenant_id": tenant_id,
                "seq": seq,
                "kind": kind,
                "time": timestamp,
                "run_id": run_id,
                "details": details,
                "prev_hash": prev,
            }
        )
        from ..postgres import Connection
        from ..store import anchor

        anchor(Connection(db), tenant_id, seq, prev, digest)
        db.execute(
            "INSERT INTO audit(tenant_id,seq,kind,time,run_id,details,prev_hash,hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (tenant_id, seq, kind, timestamp, run_id, canonical(details), prev, digest),
        )
        return f"{tenant_id}:{seq}:{digest}"
