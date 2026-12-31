"""EffectPlane constraints and triggers against a disposable real PostgreSQL schema."""

from __future__ import annotations

import os
import json
import unittest
import uuid

if os.getenv("AGENTKERNEL_TEST_POSTGRES"):
    from psycopg import connect, errors, sql
    from psycopg.types.json import Jsonb
    from agentkernel.postgres import PostgresStore
    from agentkernel.effectplane.contracts import EffectClass, EffectContract
    from agentkernel.effectplane.ledger import PostgresEffectLedger
    from agentkernel.effectplane.runtime import WorkflowEffectRuntime
    from agentkernel.cloud_worker import process_claim


@unittest.skipUnless(os.getenv("AGENTKERNEL_TEST_POSTGRES"), "Disposable Postgres DSN not configured")
class EffectPlanePostgresTests(unittest.TestCase):
    def setUp(self):
        self.dsn = os.environ["AGENTKERNEL_TEST_POSTGRES"]
        self.schema = "effect_test_" + uuid.uuid4().hex
        with connect(self.dsn, autocommit=True) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.store = PostgresStore(self.dsn, schema=self.schema, testing=True)
        self.store.initialize()
        self.store.initialize()
        with connect(self.dsn, autocommit=True) as db:
            db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(self.schema)))
            db.execute("INSERT INTO tenants(id,name) VALUES ('tenant-a','Tenant A')")
            db.execute("INSERT INTO users(tenant_id,id,username,password,role) VALUES ('tenant-a','user-a','owner','x','owner')")
            db.execute("INSERT INTO agents(tenant_id,id,name,version,capabilities,providers) VALUES ('tenant-a','agent-a','Agent',1,'[]','[]')")
            db.execute("INSERT INTO workflows(tenant_id,id,name,version,agent_id,nodes) VALUES ('tenant-a','flow-a','Flow',1,'agent-a','[]')")
            db.execute("INSERT INTO runs(tenant_id,id,workflow_id,submitted_by,idempotency_key,request_hash,status,created_at,updated_at,budget,priority) VALUES ('tenant-a','run-a','flow-a','user-a','run-key','hash','QUEUED',1,1,100,0)")
            db.execute("INSERT INTO steps(tenant_id,run_id,key,capability,args,depends_on,digest) VALUES ('tenant-a','run-a','node-a','mock.write','{}','[]','digest')")
            db.execute("INSERT INTO effect_contracts(tenant_id,contract_id,version,status,effect_class,contract_json,schema_sha256,created_by,approved_by) VALUES ('tenant-a','contract-a',1,'active','IDEMPOTENT_WRITE',%s,%s,'user-a','user-a')", (Jsonb({"tool_name": "mock.write"}), "a" * 64))
            self.intent_id = str(uuid.uuid4())
            db.execute("""INSERT INTO effect_intents(intent_id,tenant_id,run_id,node_id,contract_id,contract_version,effect_class,operation_handler,idempotency_key,canonical_payload_sha256,canonical_args,target_resource_id,outcome_state,dispatch_phase)
                          VALUES (%s,'tenant-a','run-a','node-a','contract-a',1,'IDEMPOTENT_WRITE','mock.write','effect-key',%s,%s,'target-a','NOT_DISPATCHED','PLANNED')""", (self.intent_id, "b" * 64, Jsonb({"amount": 1})))
        self.addCleanup(self._drop_schema)

    def _drop_schema(self):
        with connect(self.dsn, autocommit=True) as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))

    def _db(self):
        db = connect(self.dsn, autocommit=True)
        db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(self.schema)))
        return db

    def test_migration_is_idempotent_and_tenant_scoped(self):
        with self._db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM effectplane_schema_migrations WHERE version='001_effectplane.sql'").fetchone()[0], 1)
            with self.assertRaises(errors.ForeignKeyViolation):
                db.execute("INSERT INTO effect_receipts(receipt_id,tenant_id,intent_id,receipt_kind) VALUES (%s,'tenant-b',%s,'LOOKUP')", (str(uuid.uuid4()), self.intent_id))

    def test_fencing_digest_key_and_phase_rewinds_are_rejected(self):
        with self._db() as db:
            db.execute("UPDATE effect_intents SET dispatch_phase='DISPATCHED',outcome_state='INDETERMINATE',fencing_token=9 WHERE tenant_id='tenant-a' AND intent_id=%s", (self.intent_id,))
            with self.assertRaises(errors.CheckViolation):
                db.execute("UPDATE effect_intents SET fencing_token=8 WHERE tenant_id='tenant-a' AND intent_id=%s", (self.intent_id,))
            with self.assertRaises(errors.CheckViolation):
                db.execute("UPDATE effect_intents SET canonical_payload_sha256=%s WHERE tenant_id='tenant-a' AND intent_id=%s", ("c" * 64, self.intent_id))
            with self.assertRaises(errors.CheckViolation):
                db.execute("UPDATE effect_intents SET dispatch_phase='PLANNED',outcome_state='NOT_DISPATCHED' WHERE tenant_id='tenant-a' AND intent_id=%s", (self.intent_id,))

    def test_budget_conservation_and_receipt_append_only(self):
        with self._db() as db:
            hold = str(uuid.uuid4())
            db.execute("INSERT INTO effect_budget_holds(hold_id,tenant_id,intent_id,reserved_amount,hold_state) VALUES (%s,'tenant-a',%s,10,'RESERVED')", (hold, self.intent_id))
            with self.assertRaises(errors.CheckViolation):
                db.execute("UPDATE effect_budget_holds SET settled_amount=9,hold_state='SETTLED' WHERE hold_id=%s", (hold,))
            db.execute("UPDATE effect_budget_holds SET settled_amount=10,hold_state='SETTLED' WHERE hold_id=%s", (hold,))
            with self.assertRaises(errors.CheckViolation):
                db.execute("UPDATE effect_budget_holds SET hold_state='RELEASED',released_amount=10,settled_amount=0 WHERE hold_id=%s", (hold,))
            receipt = str(uuid.uuid4())
            db.execute("INSERT INTO effect_receipts(receipt_id,tenant_id,intent_id,receipt_kind) VALUES (%s,'tenant-a',%s,'LOOKUP')", (receipt, self.intent_id))
            with self.assertRaises(errors.CheckViolation):
                db.execute("DELETE FROM effect_receipts WHERE receipt_id=%s", (receipt,))

    def test_workflow_worker_dispatches_local_tx_through_effectplane(self):
        contract = EffectContract(
            contract_id="local-finance", version=1, tool_name="finance.record",
            effect_class=EffectClass.LOCAL_TX, lookup_handler="agentkernel.local.tx",
        )
        with self._db() as db:
            db.execute("INSERT INTO agents(tenant_id,id,name,version,capabilities,providers) VALUES ('tenant-a','agent-local','Local Agent',1,%s,'[]')", (json.dumps(["finance.record"]),))
            db.execute("INSERT INTO workflows(tenant_id,id,name,version,agent_id,nodes) VALUES ('tenant-a','flow-local','Local Flow',1,'agent-local','[]')")
            db.execute("INSERT INTO runs(tenant_id,id,workflow_id,submitted_by,idempotency_key,request_hash,status,created_at,updated_at,budget,priority) VALUES ('tenant-a','run-local','flow-local','user-a','run-local-key','hash','QUEUED',1,1,100,0)")
            db.execute("INSERT INTO steps(tenant_id,run_id,key,capability,args,depends_on,digest) VALUES ('tenant-a','run-local','node-local','finance.record',%s,'[]','digest')", (json.dumps({"reference":"invoice-local","amount":19}),))
            db.execute("INSERT INTO policies(tenant_id,capability,effect) VALUES ('tenant-a','finance.record','allow')")
            db.execute("INSERT INTO effect_contracts(tenant_id,contract_id,version,status,effect_class,contract_json,schema_sha256,created_by,approved_by) VALUES ('tenant-a',%s,1,'active','LOCAL_TX',%s,%s,'user-a','user-a')", (contract.contract_id, Jsonb(contract.model_dump(mode="json")), "d" * 64))
        task = __import__("agentkernel.kernel", fromlist=["claim"]).claim(self.store, "effect-worker")
        self.assertIsNotNone(task)
        self.assertEqual(task.run_id, "run-local")
        runtime = WorkflowEffectRuntime(PostgresEffectLedger(self.dsn, schema=self.schema, testing=True))
        process_claim(self.store, task, runtime)
        with self._db() as db:
            intent = db.execute("SELECT outcome_state,dispatch_phase FROM effect_intents WHERE tenant_id='tenant-a' AND run_id='run-local' AND node_id='node-local'").fetchone()
            hold = db.execute("SELECT reserved_amount,settled_amount,released_amount,hold_state FROM effect_budget_holds WHERE tenant_id='tenant-a' AND intent_id=(SELECT intent_id FROM effect_intents WHERE tenant_id='tenant-a' AND run_id='run-local' AND node_id='node-local')").fetchone()
            ledger = db.execute("SELECT reference,amount FROM ledger WHERE tenant_id='tenant-a' AND run_id='run-local' AND step_key='node-local'").fetchone()
            step = db.execute("SELECT status FROM steps WHERE tenant_id='tenant-a' AND run_id='run-local' AND key='node-local'").fetchone()
        self.assertEqual(tuple(intent), ("CONFIRMED", "FINALIZED"))
        self.assertEqual(tuple(hold), (1, 1, 0, "SETTLED"))
        self.assertEqual(tuple(ledger), ("invoice-local", 19))
        self.assertEqual(step[0], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
