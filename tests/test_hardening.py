import unittest
from agentkernel import auth, contracts, store, worker, oidc
from unittest.mock import Mock, patch


class HardeningTests(unittest.TestCase):
    def test_scope_policy(self):
        for path in (
            "/members",
            "/api-keys",
            "/api-keys/id",
            "/approvals/id/approve",
            "/refunds/id/decision",
            "/effectplane/contracts/id/1/approve",
        ):
            self.assertFalse(auth.key_permitted("POST", path, ("write", "read")))
        self.assertTrue(auth.key_permitted("POST", "/refunds", ("write",)))
        self.assertFalse(auth.key_permitted("GET", "/refunds", ("write",)))

    def test_invitation_contract(self):
        self.assertEqual(set(contracts.Member.model_fields), {"username"})
        self.assertEqual(set(contracts.AcceptInvitation.model_fields), {"invitation", "password"})

    def test_worker_database_recovery(self):
        import sqlite3

        with patch.object(
            worker, "claim", side_effect=[sqlite3.OperationalError("busy"), None]
        ) as claim:
            with patch.object(worker.time, "sleep", side_effect=[None, KeyboardInterrupt]):
                with self.assertRaises(KeyboardInterrupt):
                    worker.work(Mock(), "worker", 60, 0.1)
            self.assertEqual(claim.call_count, 2)

    def test_lease_heartbeat(self):
        from agentkernel.kernel import renew_lease

        self.assertTrue(callable(renew_lease))

    def test_signed_head(self):
        with patch.dict("os.environ", AUDIT_SIGNING_KEY="test-only" * 5):
            first = store.sign_head("tenant", 1, "hash")
            self.assertTrue(first)
            self.assertNotEqual(first, store.sign_head("tenant", 2, "hash"))
            self.assertNotEqual(first, store.sign_head("other", 1, "hash"))

    def test_proxy_boundary(self):
        from agentkernel.api import client_address

        with patch.dict("os.environ", TRUSTED_PROXY_CIDRS="127.0.0.1/32"):
            self.assertEqual(client_address("127.0.0.1", "192.0.2.1, 192.0.2.2"), "192.0.2.2")
            self.assertEqual(client_address("192.0.2.3", "192.0.2.1"), "192.0.2.3")

    def test_browser_binding(self):
        self.assertFalse(oidc.browser_matches("a", None))
        self.assertFalse(oidc.browser_matches("a", "b"))
        self.assertTrue(oidc.browser_matches("a", "a"))

    def test_provider_lease_floor(self):
        with patch.object(worker, "claim", return_value=None) as claim:
            worker.work(Mock(), "worker", 10, 0.1, once=True, effect_runtime=Mock())
            self.assertGreater(claim.call_args.args[2], 120)
