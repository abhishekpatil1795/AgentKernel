"""Run kernel regressions on an isolated disposable Postgres schema."""
import os
import uuid
import unittest
from fastapi.testclient import TestClient
from agentkernel.api import create_app
if os.getenv("AGENTKERNEL_TEST_POSTGRES"):
    from psycopg import connect, sql
    from agentkernel.postgres import PostgresStore
import test_kernel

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
    @unittest.skip("Local SQLite subprocess CLI is covered by original suite")
    def test_real_worker_process_kill_and_reclaim(self): pass
