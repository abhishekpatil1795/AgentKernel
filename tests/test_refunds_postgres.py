import os
import unittest
import uuid
import hashlib
import hmac
import json
import time
from unittest.mock import patch
from psycopg import connect, sql
from fastapi.testclient import TestClient

from agentkernel.refunds import RefundService
from agentkernel.refund_fake import FakeStripeTestMode
from agentkernel.postgres import PostgresStore
from agentkernel.api import create_app
from agentkernel.effectplane.ledger import PostgresEffectLedger


@unittest.skipUnless(
    os.getenv("AGENTKERNEL_TEST_POSTGRES"), "Disposable Postgres DSN not configured"
)
class RefundPostgresTests(unittest.TestCase):
    def setUp(self):
        self.dsn = os.environ["AGENTKERNEL_TEST_POSTGRES"]
        self.schema = "refund_test_" + uuid.uuid4().hex
        with connect(self.dsn, autocommit=True) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.store = PostgresStore(self.dsn, schema=self.schema, testing=True)
        self.store.initialize()
        with connect(self.dsn, autocommit=True) as db:
            db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(self.schema)))
            db.execute("INSERT INTO tenants(id,name) VALUES('tenant-a','Tenant A')")
            db.execute(
                "INSERT INTO users(tenant_id,id,username,password,role) VALUES('tenant-a','owner-a','owner','x','owner'),('tenant-a','approver-a','approver','x','approver')"
            )
        self.provider = FakeStripeTestMode()
        self.provider.add_payment("pi_test", 50000)
        self.service = RefundService(
            self.dsn, self.provider, schema=self.schema, max_amount=50000, approval_amount=10000
        )
        self.addCleanup(self.drop)

    def drop(self):
        with connect(self.dsn, autocommit=True) as db:
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))

    def request(self, amount=5000, key=None):
        return self.service.request("tenant-a", "pi_test", amount, key or str(uuid.uuid4()))

    def test_provider_http_errors_preserve_uncertainty(self):
        import httpx

        for status in (400, 403, 429, 500, 503):
            with self.subTest(status=status):
                key = str(self.request(100)["request_id"])
                request = httpx.Request("POST", "https://example.invalid/refunds")
                response = httpx.Response(status, request=request)
                error = httpx.HTTPStatusError("fixture", request=request, response=response)
                with patch.object(self.provider, "refund", side_effect=error):
                    result = self.service.process("tenant-a", key)
                self.assertEqual(result["status"], "CHECKING")
                with self.service._tx() as db:
                    intent = self.service._intent(db, result)
                    self.assertEqual(intent["outcome_state"], "INDETERMINATE")
                    self.assertIsNotNone(intent["next_reconcile_at"])
        self.assertFalse(self.provider.refunds)

    def test_empty_compose_webhook_settings(self):
        with patch.dict(os.environ, EFFECTPLANE_WEBHOOK_SECRETS=""):
            app = create_app(self.store, hosted_origin="http://testserver")
            with TestClient(app) as client:
                self.assertEqual(
                    client.post("/api/v1/effectplane/webhooks", json={}).status_code, 401
                )

    def test_only_requested_intent_is_claimed(self):
        ids = []
        for _ in range(2):
            key = str(self.request(100)["request_id"])
            self.provider.timeout_after_accept = True
            self.assertEqual(self.service.process("tenant-a", key)["status"], "CHECKING")
            ids.append(key)
        with self.service._tx() as db:
            db.execute("UPDATE effect_intents SET next_reconcile_at=now()")
            target = self.service._intent(db, self.service._get(db, "tenant-a", ids[1]))
        with patch.object(
            self.service.ledger,
            "claim_reconciliation",
            wraps=self.service.ledger.claim_reconciliation,
        ) as claim:
            self.assertEqual(self.service.process("tenant-a", ids[1])["status"], "REFUNDED")
            self.assertEqual(claim.call_args.kwargs["intent_id"], str(target["intent_id"]))
        with self.service._tx() as db:
            other = self.service._intent(db, self.service._get(db, "tenant-a", ids[0]))
            self.assertEqual(other["attempt_count"], 1)

    def test_harden_negative_decision_never_sends(self):
        for state in (
            "ASSESSING",
            "READY",
            "PROCESSING",
            "CHECKING",
            "PENDING_APPROVAL",
            "REJECTED",
            "FAILED",
            "REFUNDED",
            "ESCALATED",
        ):
            key = str(self.request(50)["request_id"])
            with self.service._tx() as db:
                db.execute("UPDATE refund_requests SET status=%s WHERE request_id=%s", (state, key))
            with patch.object(self.service, "process") as process:
                self.service.approve_and_refund("tenant-a", key, "approver-a", approved=False)
                process.assert_not_called()
        self.assertFalse(self.provider.refunds)

    def test_harden_cumulative(self):
        first = self.request(8000)
        with self.service._tx() as db:
            db.execute(
                "UPDATE refund_requests SET created_at=now()-interval '2 days' WHERE request_id=%s",
                (first["request_id"],),
            )
        self.assertEqual(self.request(2001)["status"], "PENDING_APPROVAL")
        with self.assertRaisesRegex(ValueError, "remaining payment"):
            self.request(41000)

    def test_harden_requester(self):
        rec = self.request(12000)
        self.assertEqual(rec["requested_by"], "owner-a")
        with self.service._tx() as db:
            db.execute("UPDATE users SET role='approver' WHERE id='owner-a'")
        with self.assertRaises(PermissionError):
            self.service.approve_and_refund(
                "tenant-a", str(rec["request_id"]), "owner-a", approved=True
            )

    def test_harden_provider_outage(self):
        import httpx

        key = str(self.request()["request_id"])
        with self.service._tx() as db:
            db.execute("UPDATE refund_requests SET status='PROCESSING' WHERE request_id=%s", (key,))
        with patch.object(self.provider, "get_payment", side_effect=httpx.ReadTimeout("down")):
            self.service.run_pending(reconcile=True)
        with self.service._tx() as db:
            self.assertEqual(self.service._get(db, "tenant-a", key)["status"], "ESCALATED")

    def test_success_approval_path_refunds_and_audits(self):
        req = self.request(20000)
        self.assertEqual(req["status"], "PENDING_APPROVAL")
        done = self.service.approve_and_refund(
            "tenant-a", str(req["request_id"]), "approver-a", approved=True
        )
        self.assertEqual(done["status"], "REFUNDED")
        self.assertTrue(done["provider_refund_id"])
        timeline = PostgresEffectLedger(self.dsn, schema=self.schema, testing=True).list_intents(
            "tenant-a"
        )
        intent = next(item for item in timeline if item["run_id"] == str(req["request_id"]))
        self.assertEqual(intent["outcome_state"], "CONFIRMED")

    def test_rejected_approval_has_no_refund(self):
        req = self.request(20000)
        done = self.service.approve_and_refund(
            "tenant-a", str(req["request_id"]), "approver-a", approved=False
        )
        self.assertEqual(done["status"], "REJECTED")
        self.assertEqual(len(self.provider.refunds), 0)

    def test_amount_over_limit_rejected(self):
        with self.assertRaises(ValueError):
            self.request(50001)

    def test_daily_budget_is_enforced_under_tenant_lock(self):
        self.service.daily_limit = 25000
        self.request(20000)
        with self.assertRaisesRegex(ValueError, "daily refund budget"):
            self.request(6000)

    def test_refunds_cannot_exceed_payment_balance(self):
        self.request(30000)
        with self.assertRaisesRegex(ValueError, "remaining payment amount"):
            self.request(20001)

    def test_same_request_twice_is_idempotent(self):
        key = str(uuid.uuid4())
        first = self.request(5000, key)
        second = self.request(5000, key)
        self.assertEqual(first["request_id"], second["request_id"])
        result = self.service.approve_and_refund("tenant-a", key, "owner", approved=True)
        again = self.service.approve_and_refund("tenant-a", key, "owner", approved=True)
        self.assertEqual(result["provider_refund_id"], again["provider_refund_id"])
        self.assertEqual(len(self.provider.refunds), 1)

    def test_timeout_after_acceptance_retries_without_duplicate(self):
        req = self.request(5000)
        key = str(req["request_id"])
        self.provider.timeout_after_accept = True
        checking = self.service.approve_and_refund("tenant-a", key, "owner", approved=True)
        self.assertEqual(checking["status"], "CHECKING")
        with connect(self.dsn, autocommit=True) as db:
            db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(self.schema)))
            db.execute(
                "UPDATE effect_intents SET next_reconcile_at=now() WHERE tenant_id='tenant-a' AND run_id=%s",
                (key,),
            )
        done = self.service.approve_and_refund("tenant-a", key, "owner", approved=True)
        self.assertEqual(done["status"], "REFUNDED")
        self.assertEqual(len(self.provider.refunds), 1)

    def test_authenticated_api_request_approval_and_status(self):
        app = create_app(self.store, hosted_origin="http://testserver")
        with TestClient(app, base_url="http://testserver") as client:
            self.assertIn('data-refunds-enabled="true"', client.get("/").text)
            service = app.state.refund_service
            service.provider = self.provider
            owner = client.post(
                "/api/v1/auth/register",
                json={
                    "organization": "Api Refund Org",
                    "username": "owner",
                    "password": "owner-password-123",
                },
            )
            self.assertEqual(owner.status_code, 201)
            owner_headers = {"Authorization": "Bearer " + owner.json()["token"]}
            self.assertEqual(
                client.get("/api/v1/refunds/config", headers=owner_headers).json()["provider"],
                "local_fake",
            )
            member = client.post(
                "/api/v1/members", headers=owner_headers, json={"username": "approver"}
            )
            self.assertEqual(member.status_code, 201)
            from agentkernel.auth import issue_invitation

            invitation = issue_invitation(self.store, member.json()["id"])
            accepted = client.post(
                "/api/v1/auth/accept",
                json={"invitation": invitation, "password": "approver-password-123"},
            )
            self.assertEqual(accepted.status_code, 201)
            approver = client.post(
                "/api/v1/auth/login",
                json={
                    "organization": "Api Refund Org",
                    "username": "approver",
                    "password": "approver-password-123",
                },
            )
            approver_headers = {"Authorization": "Bearer " + approver.json()["token"]}
            forbidden = client.post(
                "/api/v1/refunds",
                headers={**approver_headers, "Idempotency-Key": "forbidden"},
                json={"payment_id": "pi_test", "amount": 500},
            )
            self.assertEqual(forbidden.status_code, 403)
            idempotency_key = "api-refund-request-once"
            requested = client.post(
                "/api/v1/refunds",
                headers={**owner_headers, "Idempotency-Key": idempotency_key},
                json={"payment_id": "pi_test", "amount": 20000},
            )
            self.assertEqual(requested.status_code, 201, requested.text)
            self.assertEqual(requested.json()["requested_by"], owner.json()["user_id"])
            rid = requested.json()["request_id"]
            self.assertEqual(requested.json()["status"], "PENDING_APPROVAL")
            repeated = client.post(
                "/api/v1/refunds",
                headers={**owner_headers, "Idempotency-Key": idempotency_key},
                json={"payment_id": "pi_test", "amount": 20000},
            )
            self.assertEqual(repeated.status_code, 201, repeated.text)
            self.assertEqual(repeated.json()["request_id"], rid)
            self.assertEqual(
                client.get("/api/v1/refunds", headers=owner_headers).json()[0]["request_id"], rid
            )
            approved = client.post(
                f"/api/v1/refunds/{rid}/decision", headers=approver_headers, json={"approved": True}
            )
            self.assertEqual(approved.status_code, 200)
            self.assertEqual(approved.json()["status"], "REFUNDED")
            self.assertEqual(
                client.get(f"/api/v1/refunds/{rid}", headers=owner_headers).json()["status"],
                "REFUNDED",
            )
            events = client.get(f"/api/v1/refunds/{rid}/audit", headers=owner_headers).json()
            self.assertEqual(
                [event["event"] for event in events],
                ["refund.requested", "refund.approval_granted", "refund.completed"],
            )

    def test_api_key_limit_is_shared_by_api_instances(self):
        app_a = create_app(self.store, hosted_origin="http://testserver")
        app_b = create_app(self.store, hosted_origin="http://testserver")
        with (
            TestClient(app_a, base_url="http://testserver") as a,
            TestClient(app_b, base_url="http://testserver") as b,
        ):
            auth = a.post(
                "/api/v1/auth/register",
                json={
                    "organization": "Rate Limit Org",
                    "username": "owner",
                    "password": "owner-password-123",
                },
            )
            self.assertEqual(auth.status_code, 201)
            key = a.post(
                "/api/v1/api-keys",
                headers={"Authorization": "Bearer " + auth.json()["token"]},
                json={"name": "shared-limit", "scopes": ["read"], "ttl_seconds": 3600},
            )
            self.assertEqual(key.status_code, 201)
            headers = {"Authorization": "Bearer " + key.json()["token"]}
            last = None
            for index in range(121):
                last = (a if index % 2 else b).get("/api/v1/agents", headers=headers)
            self.assertEqual(last.status_code, 429)
            self.assertEqual(last.headers.get("retry-after"), "60")

    def test_stripe_webhook_signature_and_duplicate_delivery(self):
        secret = "whsec_local_test_only"
        payload = json.dumps(
            {
                "id": "evt_webhook_dedupe_test",
                "type": "refund.created",
                "livemode": False,
                "data": {
                    "object": {
                        "id": "re_test",
                        "status": "succeeded",
                        "metadata": {"agentkernel_tenant": "tenant-a"},
                    }
                },
            },
            separators=(",", ":"),
        ).encode()
        timestamp = int(time.time())
        digest = hmac.new(
            secret.encode(), str(timestamp).encode() + b"." + payload, hashlib.sha256
        ).hexdigest()
        signature = f"t={timestamp},v1={digest}"
        with patch.dict(
            os.environ,
            {
                "STRIPE_SECRET_KEY": "sk_test_webhook_local",
                "STRIPE_WEBHOOK_SECRETS": json.dumps({"tenant-a": secret}),
            },
        ):
            app = create_app(self.store, hosted_origin="http://testserver")
            app.state.refund_service.provider = self.provider
            with TestClient(app, base_url="http://testserver") as client:
                bad = client.post(
                    "/api/v1/stripe/webhook",
                    content=payload,
                    headers={"Stripe-Signature": signature.replace(digest, "0" * 64)},
                )
                self.assertEqual(bad.status_code, 401)
                first = client.post(
                    "/api/v1/stripe/webhook",
                    content=payload,
                    headers={"Stripe-Signature": signature},
                )
                second = client.post(
                    "/api/v1/stripe/webhook",
                    content=payload,
                    headers={"Stripe-Signature": signature},
                )
        self.assertEqual(first.json(), {"received": True, "duplicate": False})
        self.assertEqual(second.json(), {"received": True, "duplicate": True})

    def test_authentication_rate_limit_is_shared_by_api_instances(self):
        app_a = create_app(self.store, hosted_origin="http://testserver")
        app_b = create_app(self.store, hosted_origin="http://testserver")
        with (
            TestClient(app_a, base_url="http://testserver") as a,
            TestClient(app_b, base_url="http://testserver") as b,
        ):
            last = None
            for index in range(31):
                with patch("agentkernel.api.rate_time", return_value=59.5 if index < 30 else 60.5):
                    last = (a if index % 2 else b).post(
                        "/api/v1/auth/login",
                        json={
                            "organization": "absent-org",
                            "username": "owner",
                            "password": "wrong-password-123",
                        },
                    )
                self.assertEqual(last.status_code, 401 if index < 30 else 429)
            with patch("agentkernel.api.rate_time", return_value=120):
                response = b.post(
                    "/api/v1/auth/login",
                    json={
                        "organization": "absent-org",
                        "username": "owner",
                        "password": "wrong-password-123",
                    },
                )
            self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
