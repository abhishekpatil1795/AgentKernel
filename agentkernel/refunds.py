"""Tenant-scoped refund requests with policy, approval and stable provider keys."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol
from uuid import uuid4

from psycopg import connect
from psycopg.rows import dict_row
from psycopg import sql
from datetime import timedelta
import hashlib
import json
import httpx
from .effectplane.contracts import EffectContract, EffectClass, OutcomeState
from .effectplane.dispatcher import EffectDispatcher, ExternalResponse
from .effectplane.ledger import PostgresEffectLedger
from pydantic import BaseModel, ConfigDict, Field


class RefundRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_id: str = Field(min_length=4, max_length=128, pattern=r"^pi_[A-Za-z0-9]+$")
    amount: int = Field(gt=0, le=100000000)


class RefundDecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approved: bool


@dataclass(frozen=True)
class Payment:
    payment_id: str
    amount: int
    created_at: datetime


class RefundProvider(Protocol):
    def get_payment(self, payment_id: str) -> Payment: ...
    def refund(self, payment_id: str, amount: int, idempotency_key: str) -> str: ...


class RefundService:
    def __init__(self, dsn: str, provider: RefundProvider, *, schema: str = "public", max_amount: int = 50000, window_days: int = 30, approval_amount: int = 10000, daily_limit: int = 100000):
        self.dsn, self.provider, self.schema = dsn, provider, schema
        self.max_amount, self.window_days, self.approval_amount, self.daily_limit = max_amount, window_days, approval_amount, daily_limit

    def _tx(self):
        db = connect(self.dsn, autocommit=True, row_factory=dict_row)
        db.execute(sql.SQL("SET search_path TO {}, pg_catalog").format(sql.Identifier(self.schema)))
        return db

    def initialize(self):
        with self._tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS refund_requests (
                tenant_id TEXT NOT NULL, request_id UUID NOT NULL, payment_id TEXT NOT NULL,
                amount BIGINT NOT NULL CHECK(amount > 0), status TEXT NOT NULL,
                approval_required BOOLEAN NOT NULL, approved_by TEXT, provider_refund_id TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY(tenant_id, request_id), UNIQUE(tenant_id, payment_id, request_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS refund_audit (
                tenant_id TEXT NOT NULL, seq BIGSERIAL, request_id UUID NOT NULL, event TEXT NOT NULL,
                details JSONB NOT NULL DEFAULT '{}'::jsonb, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY(tenant_id, seq), FOREIGN KEY(tenant_id,request_id) REFERENCES refund_requests(tenant_id,request_id))""")


    def _prepare_effect_context(self, tenant_id: str, request_id: str, payment_id: str, amount: int):
        from uuid import uuid5, UUID
        now = datetime.now(timezone.utc).timestamp()
        agent_id = uuid5(UUID("4e5b0d81-6763-485a-9a75-602e8df5fadb"), tenant_id + ":refund-agent").hex
        workflow_id = uuid5(UUID("4e5b0d81-6763-485a-9a75-602e8df5fadb"), tenant_id + ":refund-workflow").hex
        contract = EffectContract(contract_id="agentkernel-refund", version=1, tool_name="refund.create", effect_class=EffectClass.IDEMPOTENT_WRITE, supports_idempotency_key=True, idempotency_ttl_seconds=86400)
        document = contract.model_dump(mode="json")
        schema_hash = hashlib.sha256(json.dumps(document,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        with self._tx() as db:
            with db.transaction():
                owner = db.execute("SELECT id FROM users WHERE tenant_id=%s AND role='owner' ORDER BY id LIMIT 1",(tenant_id,)).fetchone()
                if not owner: raise ValueError("Refund tenant has no owner")
                actor = owner["id"]
                db.execute("INSERT INTO agents(tenant_id,id,name,version,capabilities,providers) VALUES(%s,%s,'Refund agent',1,%s,'[]') ON CONFLICT(tenant_id,id) DO NOTHING",(tenant_id,agent_id,json.dumps(["refund.create"])))
                nodes=json.dumps([{"key":"refund","capability":"refund.create","args":{"amount":amount},"depends_on":[]}])
                db.execute("INSERT INTO workflows(tenant_id,id,name,version,agent_id,nodes) VALUES(%s,%s,'Refund execution',1,%s,%s) ON CONFLICT(tenant_id,id) DO NOTHING",(tenant_id,workflow_id,agent_id,nodes))
                db.execute("INSERT INTO policies(tenant_id,capability,effect) VALUES(%s,'refund.create','allow') ON CONFLICT(tenant_id,capability) DO NOTHING",(tenant_id,))
                db.execute("INSERT INTO effect_contracts(tenant_id,contract_id,version,status,effect_class,contract_json,schema_sha256,created_by,approved_by,approved_at) VALUES(%s,%s,1,'active',%s,%s,%s,%s,%s,now()) ON CONFLICT(tenant_id,contract_id,version) DO NOTHING",(tenant_id,contract.contract_id,contract.effect_class.value,json.dumps(document),schema_hash,actor,actor))
                db.execute("INSERT INTO runs(tenant_id,id,workflow_id,submitted_by,idempotency_key,request_hash,status,created_at,updated_at,budget,priority) VALUES(%s,%s,%s,%s,%s,%s,'RUNNING',%s,%s,100,0) ON CONFLICT(tenant_id,id) DO NOTHING",(tenant_id,request_id,workflow_id,actor,request_id,hashlib.sha256((payment_id+str(amount)).encode()).hexdigest(),now,now))
                db.execute("INSERT INTO steps(tenant_id,run_id,key,capability,args,depends_on,digest,status,attempts,fence,worker_id,lease_until,reserved) VALUES(%s,%s,'refund','refund.create',%s,'[]',%s,'RUNNING',1,1,'refund-service',%s,0) ON CONFLICT(tenant_id,run_id,key) DO NOTHING",(tenant_id,request_id,json.dumps({"amount":amount}),hashlib.sha256((request_id+payment_id+str(amount)).encode()).hexdigest(),now+900))

    def _dispatch(self, tenant_id: str, request_id: str, rec: dict):
        self._prepare_effect_context(tenant_id,request_id,rec["payment_id"],rec["amount"])
        contract=EffectContract(contract_id="agentkernel-refund",version=1,tool_name="refund.create",effect_class=EffectClass.IDEMPOTENT_WRITE,supports_idempotency_key=True,idempotency_ttl_seconds=86400)
        ledger=PostgresEffectLedger(self.dsn,schema=self.schema,testing=True)
        if rec["status"]=="CHECKING":
            from .effectplane.reconciler import EffectReconciler
            outcome=EffectReconciler(ledger,ledger.get_contract,self._Adapter(self)).reconcile_once(tenant_id,"refund-reconciler")
            return outcome
        return EffectDispatcher(ledger,self._Adapter(self)).dispatch(tenant_id=tenant_id,run_id=request_id,node_id="refund",contract=contract,target_resource_id=rec["payment_id"],canonical_args={"amount":rec["amount"]},worker_id="refund-service",fencing_token=1,reserved_amount=0,idempotency_key=f"agentkernel-refund-{request_id}",idempotency_expires_at=datetime.now(timezone.utc)+timedelta(hours=24))

    class _Adapter:
        def __init__(self, service): self.service=service
        def send(self, *, target_resource_id, args, idempotency_key, **_):
            try: ref=self.service.provider.refund(target_resource_id,int(args["amount"]),idempotency_key)
            except (TimeoutError,httpx.TimeoutException) as exc: raise httpx.ReadTimeout(str(exc)) from exc
            return ExternalResponse(200,json.dumps({"id":ref}).encode(),evidence={"external_ref":ref})

    def request(self, tenant_id: str, payment_id: str, amount: int, request_id: str):
        if amount <= 0 or amount > self.max_amount:
            raise ValueError("Refund amount is outside the configured maximum")
        payment = self.provider.get_payment(payment_id)
        now = datetime.now(timezone.utc)
        if payment.payment_id != payment_id or amount > payment.amount or payment.created_at < now - timedelta(days=self.window_days):
            raise ValueError("Payment is not eligible under refund policy")
        approval = amount > self.approval_amount
        status = "PENDING_APPROVAL" if approval else "READY"
        with self._tx() as db:
            with db.transaction():
                # Serialize policy accounting per tenant so concurrent requests cannot exceed budgets.
                db.execute("SELECT id FROM tenants WHERE id=%s FOR UPDATE",(tenant_id,))
                prior=db.execute("SELECT * FROM refund_requests WHERE tenant_id=%s AND request_id=%s FOR UPDATE",(tenant_id,request_id)).fetchone()
                if prior:
                    if prior["payment_id"]!=payment_id or prior["amount"]!=amount: raise ValueError("Idempotency key already binds a different refund")
                    return dict(prior)
                totals=db.execute("SELECT COALESCE(sum(amount),0) AS daily, COALESCE(sum(amount) FILTER (WHERE payment_id=%s),0) AS payment_total FROM refund_requests WHERE tenant_id=%s AND created_at>=date_trunc('day',now()) AND status NOT IN ('REJECTED','FAILED')",(payment_id,tenant_id)).fetchone()
                if int(totals["daily"])+amount>self.daily_limit: raise ValueError("Tenant daily refund budget would be exceeded")
                if int(totals["payment_total"])+amount>payment.amount: raise ValueError("Refund would exceed the remaining payment amount")
                db.execute("INSERT INTO refund_requests(tenant_id,request_id,payment_id,amount,status,approval_required) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(tenant_id,request_id) DO NOTHING", (tenant_id, request_id, payment_id, amount, status, approval))
                rec = db.execute("SELECT * FROM refund_requests WHERE tenant_id=%s AND request_id=%s FOR UPDATE", (tenant_id,request_id)).fetchone()
                if rec["payment_id"] != payment_id or rec["amount"] != amount:
                    raise ValueError("Request ID already binds a different refund")
                if db.execute("SELECT 1 FROM refund_audit WHERE tenant_id=%s AND request_id=%s",(tenant_id,request_id)).fetchone() is None:
                    db.execute("INSERT INTO refund_audit(tenant_id,request_id,event) VALUES(%s,%s,'refund.requested')",(tenant_id,request_id))
                return dict(rec)

    def approve_and_refund(self, tenant_id: str, request_id: str, approver_id: str, *, approved: bool):
        with self._tx() as db:
            with db.transaction():
                rec=db.execute("SELECT * FROM refund_requests WHERE tenant_id=%s AND request_id=%s FOR UPDATE",(tenant_id,request_id)).fetchone()
                if not rec: raise KeyError("Refund request not found")
                if rec["status"] in {"REFUNDED","REJECTED"}: return dict(rec)
                if rec["approval_required"] and rec["status"]=="PENDING_APPROVAL":
                    if not approved:
                        db.execute("UPDATE refund_requests SET status='REJECTED',approved_by=%s,updated_at=now() WHERE tenant_id=%s AND request_id=%s",(approver_id,tenant_id,request_id))
                        db.execute("INSERT INTO refund_audit(tenant_id,request_id,event) VALUES(%s,%s,'refund.approval_rejected')",(tenant_id,request_id))
                        return dict(db.execute("SELECT * FROM refund_requests WHERE tenant_id=%s AND request_id=%s",(tenant_id,request_id)).fetchone())
                    db.execute("UPDATE refund_requests SET status='PROCESSING',approved_by=%s,updated_at=now() WHERE tenant_id=%s AND request_id=%s",(approver_id,tenant_id,request_id))
                    db.execute("INSERT INTO refund_audit(tenant_id,request_id,event,details) VALUES(%s,%s,'refund.approval_granted',jsonb_build_object('approver_id',%s::text))",(tenant_id,request_id,approver_id))
                elif rec["status"] not in {"READY","PROCESSING","CHECKING"}: return dict(rec)
        result=self._dispatch(tenant_id,request_id,rec)
        if result is None:
            with self._tx() as db: return dict(db.execute("SELECT * FROM refund_requests WHERE tenant_id=%s AND request_id=%s",(tenant_id,request_id)).fetchone())
        with self._tx() as db:
            if result.outcome==OutcomeState.INDETERMINATE:
                db.execute("UPDATE refund_requests SET status='CHECKING' WHERE tenant_id=%s AND request_id=%s",(tenant_id,request_id))
                event="refund.checking"
            elif getattr(result,"outcome",None)==OutcomeState.CONFIRMED:
                if hasattr(result,"evidence"):
                    ref=result.evidence.get("external_ref")
                else:
                    timeline=PostgresEffectLedger(self.dsn,schema=self.schema,testing=True).intent_timeline(tenant_id,result.intent_id)
                    ref=(timeline or {}).get("intent",{}).get("external_ref")
                db.execute("UPDATE refund_requests SET status='REFUNDED',provider_refund_id=%s,updated_at=now() WHERE tenant_id=%s AND request_id=%s",(ref,tenant_id,request_id))
                db.execute("INSERT INTO refund_audit(tenant_id,request_id,event,details) VALUES(%s,%s,'refund.completed',jsonb_build_object('provider_refund_id',%s::text))",(tenant_id,request_id,ref or ""))
            elif getattr(result,"outcome",None)==OutcomeState.REJECTED_NO_EFFECT:
                db.execute("UPDATE refund_requests SET status='FAILED',updated_at=now() WHERE tenant_id=%s AND request_id=%s",(tenant_id,request_id))
                db.execute("INSERT INTO refund_audit(tenant_id,request_id,event) VALUES(%s,%s,'refund.failed')",(tenant_id,request_id))
            if result.outcome==OutcomeState.INDETERMINATE:
                db.execute("INSERT INTO refund_audit(tenant_id,request_id,event) VALUES(%s,%s,%s)",(tenant_id,request_id,event))
        with self._tx() as db: return dict(db.execute("SELECT * FROM refund_requests WHERE tenant_id=%s AND request_id=%s",(tenant_id,request_id)).fetchone())
