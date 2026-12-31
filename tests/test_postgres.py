"""Run kernel regressions on an isolated disposable Postgres schema."""
import os
import uuid
import unittest
import json
import subprocess
import sys
import threading
import time
from queue import Queue
from fastapi.testclient import TestClient
from agentkernel.api import create_app
if os.getenv("AGENTKERNEL_TEST_POSTGRES"):
    from psycopg import connect, sql
    from agentkernel.postgres import PostgresStore
import test_kernel
from agentkernel.kernel import claim, execute, finish

@unittest.skipUnless(os.getenv("AGENTKERNEL_TEST_POSTGRES"),"Disposable Postgres DSN not configured")
class PostgresKernelTests(test_kernel.KernelTests):
    def setUp(self):
        dsn=os.environ["AGENTKERNEL_TEST_POSTGRES"]
        schema="test_"+uuid.uuid4().hex
        with connect(dsn,autocommit=True) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        def clean():
            with connect(dsn,autocommit=True) as db:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        self.addCleanup(clean)
        self.store=PostgresStore(dsn,schema=schema,testing=True)
        self.client=self.enterContext(TestClient(create_app(self.store)))
        self.me=self.register("Acme")
    def test_real_worker_process_kill_and_reclaim(self):
        self.policy()
        run = self.submit(self.workflow())
        worker_code = """import json, os, sys
from agentkernel.postgres import PostgresStore
from agentkernel.kernel import claim
store = PostgresStore(os.environ['AGENTKERNEL_TEST_POSTGRES'], schema=sys.argv[1], testing=True)
task = claim(store, 'postgres-soon-dead', 30)
print(json.dumps({'event':'claimed','run_id':task.run_id,'fence':task.fence}), flush=True)
sys.stdin.read()
"""
        child = subprocess.Popen([sys.executable, "-c", worker_code, self.store.schema], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 cwd=str(__import__("pathlib").Path(__file__).resolve().parents[1]))
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.stderr.close)
        lines = Queue()
        threading.Thread(target=lambda: lines.put(child.stdout.readline()), daemon=True).start()
        try:
            first = json.loads(lines.get(timeout=10))
            self.assertEqual(first["event"], "claimed")
            self.assertEqual(first["run_id"], run["id"])
            self.assertEqual(self.budget()["reserved"], 1)
            self.assertEqual(self.ledger(), [])
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
        self.assertNotEqual(child.returncode, 0)
        with self.store.tx() as db:
            db.execute("UPDATE steps SET lease_until=? WHERE tenant_id=? AND run_id=?", (time.time()-1, self.me["tenant_id"], run["id"]))
        replacement = claim(self.store, "postgres-replacement", 30)
        self.assertIsNotNone(replacement)
        self.assertGreater(replacement.fence, first["fence"])
        finish(self.store, replacement, execute(replacement))
        self.assertEqual(self.state(run)["status"], "COMPLETED")
        self.assertEqual(self.state(run)["steps"][0]["attempts"], 2)
        self.assertEqual(len(self.ledger()), 1)
        self.assertEqual(self.budget(), {"limit": 1000, "spent": 1, "reserved": 0})
        self.assertIn("task.lease_expired", self.audit_kinds())
