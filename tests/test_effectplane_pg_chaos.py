"""Six EffectPlane failure-path checks against PostgreSQL and the hostile API simulator."""

from __future__ import annotations

import json
import os
import unittest
import uuid
from datetime import datetime, timedelta, timezone

if os.getenv("AGENTKERNEL_TEST_POSTGRES"):
    from fastapi.testclient import TestClient
    from psycopg import connect, sql
    from agentkernel.effectplane.clock import FakeClock
    from agentkernel.effectplane.contracts import ContractRegistry, EffectClass, EffectContract, OutcomeState
    from agentkernel.effectplane.dispatcher import EffectDispatcher, ExternalResponse
    from agentkernel.effectplane.chaos_mocks import create_chaos_app
    from agentkernel.effectplane.ledger import PostgresEffectLedger, StaleFencingToken
    from agentkernel.effectplane.reconciler import EffectReconciler, LookupResult
    from agentkernel.postgres import PostgresStore
    from agentkernel.kernel import claim


class ChaosAdapter:
    def __init__(self, client: TestClient, tenant_id: str):
        self.client = client
        self.headers = {"X-Tenant-ID": tenant_id}

    def send(self, *, tenant_id, tool_name, target_resource_id, args, idempotency_key, if_match):
        headers = dict(self.headers)
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if tool_name == "payments.void":
            current = self.lookup(handler="payments.by_ref", tenant_id=tenant_id, target_resource_id=target_resource_id, args={})
            if not current.found:
                return ExternalResponse(404)
            response = self.client.post("/payments/" + current.evidence["external_ref"] + "/void", headers={**headers, "If-Match": if_match or current.evidence["etag"]})
            data = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
            return ExternalResponse(response.status_code, response.content, {"etag": data["etag"]} if data.get("etag") else {}, data)
        response = self.client.post("/payments", headers=headers, json={"client_ref": target_resource_id, "amount": args["amount"], "currency": args.get("currency", "USD")})
        data = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        return ExternalResponse(response.status_code, response.content, {"etag": data["etag"]} if data.get("etag") else {}, {"external_ref": data.get("id")} if data.get("id") else {})

    def lookup(self, *, handler, tenant_id, target_resource_id, args):
        response = self.client.get("/payments/by-ref/" + target_resource_id, headers={"X-Tenant-ID": tenant_id})
        if response.status_code == 404:
            return LookupResult(False, True, {"status_code": 404})
        data = response.json()
        if args.get("compensates_intent_id") and data["status"] != "VOIDED":
            return LookupResult(False, True, {"etag": data["etag"], "status": data["status"]})
        receipt = ExternalResponse(response.status_code, response.content, {"etag": data["etag"]}, {"external_ref": data["id"], "status": data["status"]})
        return LookupResult(True, True, {"etag": data["etag"], "external_ref": data["id"], "status": data["status"]}, receipt)

    def compensate(self, *, tenant_id, handler, target_resource_id, args, if_match):
        original_args = args.get("original_args", args)
        current = self.lookup(handler="payments.by_ref", tenant_id=tenant_id, target_resource_id=target_resource_id, args=original_args)
        if not current.found:
            return ExternalResponse(404)
        payment_id = current.evidence["external_ref"]
        response = self.client.post("/payments/" + payment_id + "/void", headers={**self.headers, "If-Match": if_match})
        data = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        return ExternalResponse(response.status_code, response.content, {"etag": data["etag"]} if data.get("etag") else {}, data)


@unittest.skipUnless(os.getenv("AGENTKERNEL_TEST_POSTGRES"), "Disposable Postgres DSN not configured")
class EffectPlaneChaosPostgresTests(unittest.TestCase):
    def setUp(self):
        self.dsn = os.environ["AGENTKERNEL_TEST_POSTGRES"]
        self.schema = "effect_chaos_" + uuid.uuid4().hex
        with connect(self.dsn, autocommit=True) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.store = PostgresStore(self.dsn, schema=self.schema, testing=True)
        self.store.initialize()
        self.clock = FakeClock(datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.ledger = PostgresEffectLedger(self.dsn, schema=self.schema, testing=True, clock=self.clock)
        self.app = create_chaos_app(seed=9, clock=self.clock, idempotency_ttl_seconds=30)
        self.client = TestClient(self.app)
        self.adapter = ChaosAdapter(self.client, "tenant-a")
        self.addCleanup(self._drop_schema)

    def _drop_schema(self):
        with connect(self.dsn, autocommit=True) as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))

    def contract(self, *, lookup=True, reversible=False):
        return EffectContract(
            contract_id="payments", version=1, tool_name="payments.create",
            effect_class=EffectClass.REVERSIBLE_VIA_COMPENSATION if reversible else EffectClass.IDEMPOTENT_WRITE,
            supports_idempotency_key=True, idempotency_ttl_seconds=30,
            lookup_handler="payments.by_ref" if lookup else None,
            compensate_handler="payments.void" if reversible else None,
            compensation_lookup_handler="payments.void_by_ref" if reversible else None,
            precondition_mode="etag" if reversible else "none",
            max_reconcile_attempts=4,
        )

    def seed(self, contract):
        now = self.clock.now().timestamp()
        with connect(self.dsn, autocommit=True) as db:
            db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(self.schema)))
            db.execute("INSERT INTO tenants(id,name,budget) VALUES ('tenant-a','Tenant A',100)")
            db.execute("INSERT INTO users(tenant_id,id,username,password,role) VALUES ('tenant-a','owner','owner','x','owner'),('tenant-a','approver','approver','x','approver')")
            db.execute("INSERT INTO agents(tenant_id,id,name,version,capabilities,providers) VALUES ('tenant-a','agent','Agent',1,%s,'[]')", (json.dumps([contract.tool_name]),))
            db.execute("INSERT INTO policies(tenant_id,capability,effect) VALUES ('tenant-a',%s,'allow')", (contract.tool_name,))
            db.execute("INSERT INTO workflows(tenant_id,id,name,version,agent_id,nodes) VALUES ('tenant-a','flow','Flow',1,'agent','[]')")
            db.execute("INSERT INTO runs(tenant_id,id,workflow_id,submitted_by,idempotency_key,request_hash,status,created_at,updated_at,budget,priority) VALUES ('tenant-a','run','flow','owner','run-key','hash','RUNNING',%s,%s,100,0)", (now, now))
            db.execute("INSERT INTO steps(tenant_id,run_id,key,capability,args,depends_on,digest,status,attempts,fence,worker_id,lease_until,reserved) VALUES ('tenant-a','run','node',%s,%s,'[]','digest','RUNNING',1,1,'worker-a',%s,0)", (contract.tool_name, json.dumps({"amount": 7}), now + 60))
        self.ledger.create_contract_draft("tenant-a", contract, "owner")
        self.ledger.approve_contract("tenant-a", contract.contract_id, contract.version, "approver")
        return contract

    def start(self, contract, reference, *, lost=False, dropped=False):
        self.seed(contract)
        if lost:
            self.app.state.faults.arm("lost_response_after_commit")
        if dropped:
            self.app.state.faults.arm("dropped_request_before_commit")
        dispatcher = EffectDispatcher(self.ledger, self.adapter)
        return dispatcher.dispatch(tenant_id="tenant-a", run_id="run", node_id="node", contract=contract,
            target_resource_id=reference, canonical_args={"amount": 7}, worker_id="worker-a", fencing_token=1,
            reserved_amount=7, idempotency_key="effect-key", idempotency_expires_at=self.clock.now() + timedelta(seconds=30))

    def reconciler(self, contract):
        return EffectReconciler(self.ledger, ContractRegistry([contract]), self.adapter)

    def test_invalid_payment_evidence(self):
        import hmac
        contract = self.contract()
        result = self.start(contract,"awaiting",lost=True)
        recovery = self.reconciler(contract)
        for name,status,age in [("payment.failed","FAILED",0),("payment.confirmed","PENDING",0),("payment.confirmed","CONFIRMED",301)]:
            raw=json.dumps({"tenant_id":"tenant-a","event":name,"timestamp":int(self.clock.now().timestamp())-age,
                            "payment":{"status":status,"client_ref":"awaiting","amount":7}}).encode()
            secret=self.app.state.webhook_secret
            signature=hmac.digest(secret,raw,"sha256").hex()
            accepted=recovery.ingest_webhook(tenant_id="tenant-a",intent_id=result.intent_id,webhook_id="example",body=raw,signature=signature,secret=secret)
            self.assertFalse(accepted)
        self.assertEqual(self.ledger.get_intent("tenant-a",result.intent_id)["outcome_state"],"INDETERMINATE")

    def test_harden_cancel_pending(self):
        from agentkernel.kernel import cancel
        from agentkernel.auth import Principal
        from agentkernel.store import DomainError
        self.start(self.contract(),"pending",lost=True)
        with self.assertRaises(DomainError):
            cancel(self.store,Principal("tenant-a","owner","owner"),"run")
        with self.store.read() as db:
            self.assertEqual(db.execute("SELECT reserved FROM tenants WHERE id='tenant-a'").fetchone()[0],7)

    def test_harden_missing_adapter(self):
        from agentkernel.effectplane.runtime import BlockedAdapter
        contract = self.contract(lookup=False)
        result = self.start(contract,"no-route",lost=True)
        self.clock.advance(3)
        recovery = EffectReconciler(self.ledger, ContractRegistry([contract]), BlockedAdapter())
        self.assertEqual(recovery.reconcile_once("tenant-a","recovery").action,"escalated")
        self.assertEqual(self.ledger.get_intent("tenant-a",result.intent_id)["outcome_state"],"INDETERMINATE")

    def test_lost_response_after_commit_uses_lookup_without_duplicate(self):
        contract = self.contract()
        result = self.start(contract, "lost", lost=True)
        self.assertEqual(result.outcome, OutcomeState.INDETERMINATE)
        self.clock.advance(2)
        recovered = self.reconciler(contract).reconcile_once("tenant-a", "reconciler")
        self.assertEqual(recovered.outcome, OutcomeState.CONFIRMED)
        self.assertEqual(len(self.app.state.payments), 1)
        self.assertEqual(self.ledger.get_intent("tenant-a", result.intent_id)["outcome_state"], "CONFIRMED")

    def test_initial_dispatch_has_grace_before_reconciliation_can_fence_it(self):
        contract = self.contract()
        self.seed(contract)
        intent_id = self.ledger.prepare_dispatch(tenant_id="tenant-a", run_id="run", node_id="node", contract=contract,
            target_resource_id="dispatch-in-flight", canonical_args={"amount": 7}, worker_id="worker-a", fencing_token=1,
            reserved_amount=7, idempotency_key="dispatch-in-flight-key", idempotency_expires_at=self.clock.now() + timedelta(seconds=60))
        self.assertIsNone(self.ledger.claim_reconciliation("tenant-a", "reconciler"))
        self.clock.advance(30)
        claim = self.ledger.claim_reconciliation("tenant-a", "reconciler")
        self.assertIsNotNone(claim)
        self.assertEqual(claim.intent_id, intent_id)

    def test_dropped_before_commit_lookup_absence_allows_safe_recovery(self):
        contract = self.contract()
        result = self.start(contract, "dropped", dropped=True)
        self.assertEqual(result.outcome, OutcomeState.INDETERMINATE)
        self.clock.advance(2)
        recovered = self.reconciler(contract).reconcile_once("tenant-a", "reconciler")
        self.assertEqual(recovered.outcome, OutcomeState.CONFIRMED)
        self.assertEqual(len(self.app.state.payments), 1)
        with connect(self.dsn) as db:
            db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(self.schema)))
            hold = db.execute("SELECT reserved_amount,settled_amount,released_amount,hold_state FROM effect_budget_holds").fetchone()
            self.assertEqual(tuple(hold), (7, 7, 0, "SETTLED"))

    def test_delayed_webhook_after_compensation_is_deduped(self):
        contract = self.contract(reversible=True)
        self.app.state.faults.arm("delayed_webhook_racing_compensation")
        result = self.start(contract, "compensate")
        self.assertEqual(result.outcome, OutcomeState.CONFIRMED)
        pending = self.client.get("/__control/webhooks/pending", headers={"X-Tenant-ID": "tenant-a"}).json()[0]
        self.clock.advance(30)
        reconciler = self.reconciler(contract)
        compensation = reconciler.execute_compensation("tenant-a", result.intent_id)
        self.assertEqual(compensation.outcome, OutcomeState.CONFIRMED)
        delivered = self.client.post("/__control/webhooks/deliver", headers={"X-Tenant-ID": "tenant-a"}, json={"webhook_id": pending["webhook_id"]}).json()
        raw = json.dumps(delivered["body"], sort_keys=True, separators=(",", ":")).encode()
        self.assertTrue(reconciler.ingest_webhook(tenant_id="tenant-a", intent_id=result.intent_id, webhook_id=pending["webhook_id"], body=raw, signature=delivered["signature"], secret=self.app.state.webhook_secret))
        self.assertFalse(reconciler.ingest_webhook(tenant_id="tenant-a", intent_id=result.intent_id, webhook_id=pending["webhook_id"], body=raw, signature=delivered["signature"], secret=self.app.state.webhook_secret))
        payment = self.adapter.lookup(handler="payments.by_ref", tenant_id="tenant-a", target_resource_id="compensate", args={})
        self.assertEqual(payment.evidence["status"], "VOIDED")
        self.assertEqual(len(self.app.state.payments), 1)

    def test_expired_idempotency_horizon_escalates_without_retry(self):
        contract = self.contract(lookup=False)
        result = self.start(contract, "expired", lost=True)
        self.clock.advance(31)
        state = self.reconciler(contract).reconcile_once("tenant-a", "reconciler")
        self.assertEqual(state.action, "escalated")
        self.assertEqual(len(self.app.state.payments), 1)
        self.assertEqual(len(self.ledger.list_escalations("tenant-a")), 1)
        self.assertEqual(self.ledger.get_intent("tenant-a", result.intent_id)["outcome_state"], "INDETERMINATE")

    def test_human_edit_etag_drift_blocks_compensation(self):
        contract = self.contract(reversible=True)
        result = self.start(contract, "human-edit")
        source = self.ledger.get_intent("tenant-a", result.intent_id)
        self.client.post("/payments/" + source["external_ref"] + "/human-edit", headers={"X-Tenant-ID": "tenant-a"}, json={"client_ref": "human-edit", "amount": 99})
        outcome = self.reconciler(contract).execute_compensation("tenant-a", result.intent_id)
        self.assertEqual(outcome.outcome, OutcomeState.PARTIAL_OR_CONFLICT)
        self.assertEqual(len(self.ledger.list_escalations("tenant-a")), 1)
        current = self.adapter.lookup(handler="payments.by_ref", tenant_id="tenant-a", target_resource_id="human-edit", args={})
        self.assertEqual(current.evidence["status"], "CONFIRMED")

    def test_zombie_worker_fence_rejects_stale_tx2_and_reconciles(self):
        contract = self.contract()
        self.seed(contract)
        intent_id = self.ledger.prepare_dispatch(tenant_id="tenant-a", run_id="run", node_id="node", contract=contract,
            target_resource_id="zombie", canonical_args={"amount": 7}, worker_id="worker-a", fencing_token=1,
            reserved_amount=7, idempotency_key="zombie-key", idempotency_expires_at=self.clock.now() + timedelta(seconds=30))
        self.adapter.send(tenant_id="tenant-a", tool_name=contract.tool_name, target_resource_id="zombie", args={"amount": 7}, idempotency_key="zombie-key", if_match=None)
        self.clock.advance(61)
        self.assertIsNone(claim(self.store, "worker-b"))
        with self.assertRaises(StaleFencingToken):
            self.ledger.record_result(tenant_id="tenant-a", intent_id=intent_id, fencing_token=1, outcome=OutcomeState.CONFIRMED, receipt_kind="DISPATCH_RESPONSE", evidence={"stale": True})
        self.clock.advance(31)
        recovered = self.reconciler(contract).reconcile_once("tenant-a", "worker-c")
        self.assertEqual(recovered.outcome, OutcomeState.CONFIRMED)
        self.assertEqual(len(self.app.state.payments), 1)


if __name__ == "__main__":
    unittest.main()
