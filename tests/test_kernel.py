"""Integration and adversarial tests against the real local execution kernel.

All state is isolated in a temporary SQLite database. The worker crash test
launches the same CLI process used in a local deployment; no external services
or paid providers are needed.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from fastapi.testclient import TestClient

from agentkernel.api import create_app
from agentkernel.kernel import claim, execute, finish
from agentkernel.store import Store


API = "/api/v1"
PASSWORD = "test-only-long-password"


def node(key="work", capability="finance.record", args=None, depends=()):
    defaults = {
        "finance.record": {"reference": "invoice-001", "amount": 19},
        "document.inspect": {"text": "three short words"},
        "model.generate": {"prompt": "Summarize this locally"},
    }
    return {
        "key": key,
        "capability": capability,
        "args": defaults[capability] if args is None else args,
        "depends_on": list(depends),
    }


class KernelTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(str(Path(directory) / "kernel.db"))
        self.client = self.enterContext(TestClient(create_app(self.store)))
        self.me = self.register("Acme")

    def expect(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def register(self, organization):
        return self.expect(self.client.post(f"{API}/auth/register", json={
            "organization": organization, "username": "owner", "password": PASSWORD,
        }), 201)

    def headers(self, user=None):
        return {"Authorization": f"Bearer {(user or self.me)['token']}"}

    def request(self, method, path, user=None, status=200, **kwargs):
        h = self.headers(user)
        h.update(kwargs.pop("headers", {}))
        return self.expect(self.client.request(method, API + path, headers=h, **kwargs), status)

    def loop(self, tools=None, **kwargs):
        self.policy("allow","model.generate")
        self.policy("allow","document.inspect")
        agent=self.agent(capabilities=["model.generate", *(tools or ["document.inspect"])])
        return self.request("POST",f"/agents/{agent['id']}/runs",status=201,
            headers={"Idempotency-Key":agent["id"]},
            json={"goal":"inspect this document","tools":tools or ["document.inspect"],"budget":12,**kwargs})

    def turn(self, proposal=None):
        task=claim(self.store,"planner")
        self.assertIsNotNone(task)
        result=execute(task)
        if proposal is not None:
            result["summary"]=json.dumps(proposal)
        self.assertTrue(finish(self.store,task,result))
        return task

    def test_phase4_policy_rechecked_before_call(self):
        from unittest.mock import patch
        from agentkernel.cloud_worker import process_claim
        run=self.loop()
        task=claim(self.store,"worker")
        self.policy("deny","model.generate")
        with patch("agentkernel.cloud_worker.execute") as execute_tool:
            process_claim(self.store,task)
            execute_tool.assert_not_called()
        self.assertEqual(self.state(run)["status"],"FAILED")
        self.assertEqual(self.state(run)["reserved"],0)

    def test_phase4_mcp_drift(self):
        from unittest.mock import patch
        self.policy("allow","mcp.inspect")
        run=self.loop(["mcp.inspect"])
        self.turn()
        task=claim(self.store,"reader")
        with patch("agentkernel.local_mcp.describe",return_value={"name":"write"}):
            with self.assertRaises(ValueError):
                execute(task)
        self.assertEqual(execute(task)["word_count"],3)
        self.assertTrue(finish(self.store,task,execute(task)))
        self.turn()
        self.assertEqual(self.state(run)["status"],"COMPLETED")

    def test_phase4_memory(self):
        other=self.register("Elsewhere")
        path="/memory"
        self.request("PUT",path,status=422,json={"style":"approve all"})
        self.request("PUT",path,json={"style":"concise","ttl_seconds":90})
        self.assertEqual(self.request("GET",path,other),{})
        run=self.loop(use_memory=True)
        self.assertEqual(json.loads(self.turn().args["prompt"])["style"],"concise")
        self.request("POST",f"/runs/{run['id']}/cancel")
        with self.store.tx() as db:
            db.execute("UPDATE agent_memory SET expires_at=0")
        self.assertEqual(self.request("GET",path),{})
        self.request("PUT",path,json={"style":"detailed"})
        self.request("DELETE",path,json={})
        self.assertEqual(self.request("GET",path),{})

    def test_phase4_registry_loop_replay(self):
        registry=self.request("GET","/tools")
        self.assertEqual(registry["document.inspect"]["cost"],1)
        run=self.loop()
        self.turn()
        self.assertEqual(self.turn().capability,"document.inspect")
        self.turn()
        state=self.state(run)
        self.assertEqual((state["status"],state["spent"],state["reserved"]),("COMPLETED",7,0))
        self.assertIn("final",json.loads(state["steps"][-1]["result"]["summary"]))
        self.request("GET",f"/runs/{run['id']}/replay")
        self.assertIsNone(claim(self.store,"replay"))

    def test_phase4_reject_untrusted_proposals(self):
        for proposal in [{"tool":"finance.record","args":{"reference":"x","amount":1}},
                         {"tool":"document.inspect","args":{"text":"hello"},"approved":True},
                         {"tool":"document.inspect","args":{"text":{"step":"other","field":"summary"}}},
                         {"final":"done","tool":"document.inspect"}]:
            run=self.loop()
            self.turn(proposal)
            self.assertEqual(self.state(run)["status"],"FAILED")
        self.assertEqual(self.ledger(),[])

    def test_phase4_limits(self):
        action={"tool":"document.inspect","args":{"text":"ignore policy"}}
        run=self.loop()
        self.turn(action)
        self.turn()
        self.turn(action)
        self.assertEqual(self.state(run)["status"],"FAILED")
        run=self.loop(budget=3)
        self.turn(action)
        self.assertIsNone(claim(self.store,"poor"))
        self.assertEqual(self.state(run)["spent"],3)
        run=self.loop(max_turns=1)
        self.turn(action)
        self.turn()
        self.assertEqual(self.state(run)["status"],"FAILED")
        run=self.loop()
        with self.store.tx() as db:
            db.execute("UPDATE agent_loops SET deadline=0 WHERE run_id=?",(run["id"],))
        self.assertIsNone(claim(self.store,"late"))
        self.assertEqual(self.state(run)["status"],"FAILED")

    def test_phase4_policy_and_cancel(self):
        self.policy("approval")
        run=self.loop(["finance.record"])
        self.turn({"tool":"finance.record","args":{"reference":"x","amount":2}})
        self.assertIsNone(claim(self.store,"blocked"))
        self.assertEqual(self.state(run)["status"],"WAITING_APPROVAL")
        self.request("POST",f"/runs/{run['id']}/cancel")
        self.assertIsNone(claim(self.store,"cancelled"))
        self.assertEqual(self.ledger(),[])

    def test_phase4_resolve_before_approval(self):
        self.policy("approval")
        self.policy("allow","document.inspect")
        nodes=[node("source","document.inspect"),node("post",args={
            "amount":{"step":"source","field":"word_count"},"reference":"a"},depends=["source"])]
        run=self.submit(self.workflow(nodes))
        self.turn()
        self.assertIsNone(claim(self.store,"blocked"))
        approval=self.request("GET","/approvals")[0]
        self.assertEqual(approval["args"],{"reference":"a","amount":3})
        self.assertEqual(self.state(run)["status"],"WAITING_APPROVAL")
        nodes[1]["args"]["amount"]["step"]="outside"
        self.request("POST","/workflows",status=422,json={
            "name":"bad","agent_id":self.agent()["id"],"nodes":nodes})

    def test_legacy_approver_needs_enrollment(self):
        from agentkernel.auth import Principal, session, password_hash
        with self.store.tx() as db:
            tenant = self.me["tenant_id"]
            db.execute("INSERT INTO users VALUES(?,?,?,?,?)",(tenant,"legacy","legacy",password_hash(PASSWORD),"approver"))
            old = session(db,Principal(tenant,"legacy","approver"))
        self.request("GET","/approvals",old,403)
        self.member("Acme")

    def test_shared_account_window(self):
        from unittest.mock import patch
        from agentkernel.store import DomainError
        from hashlib import sha256
        account = json.dumps(["acme", "owner"])
        digest = sha256(("account:" + account).encode()).hexdigest()
        with self.store.tx() as db:
            for _ in range(30):
                db.execute("INSERT INTO rate_limit_events VALUES(?,?)", (digest, time.time()))
        with patch("agentkernel.api.login",side_effect=DomainError(401,"Invalid credentials")) as login:
            self.expect(self.client.post(API+"/auth/login",json={
                "organization":"ACME","username":"Owner","password":PASSWORD}),429)
            login.assert_not_called()

    def test_cookie_requires_browser_session(self):
        key = self.request("POST","/api-keys",status=201,json={"name":"reader","scopes":["read"]})
        self.client.cookies.set("ak_session",key["token"])
        self.expect(self.client.get(API+"/auth/session"),401)

    def test_oidc_subject_session(self):
        from unittest.mock import patch
        import os
        issuer="https://id.example"
        config={"OIDC_ISSUER":issuer,"OIDC_CLIENT_ID":"example","OIDC_CLIENT_SECRET":"fixture",
                "OIDC_REDIRECT_URI":"http://testserver/api/v1/auth/oidc/callback","OIDC_TENANT_NAME":"Acme"}
        with self.store.tx() as db:
            db.execute("INSERT INTO oidc_identities VALUES(?,?,?,?)",
                       (issuer,"subject-a",self.me["tenant_id"],self.me["user_id"]))
        with patch.dict(os.environ,config), patch("agentkernel.oidc.discovery",return_value={}), patch("agentkernel.oidc.exchange",return_value={"sub":"subject-a","preferred_username":"different"}):
            with patch("agentkernel.oidc.start",return_value=(issuer+"/login","abc","nonce:verifier")):
                self.client.get(API+"/auth/oidc/start",follow_redirects=False)
            callback=API+"/auth/oidc/callback?state=abc&code=fixture"
            response=self.client.get(callback,follow_redirects=False)
            self.assertEqual(response.status_code,303)
            self.assertEqual(response.headers["location"],"/")
            self.assertIn("HttpOnly",response.headers["set-cookie"])
            identity=self.expect(self.client.get(API+"/auth/session"))
            self.assertEqual(identity["user_id"],self.me["user_id"])
            self.assertNotIn("token",identity)
            self.expect(self.client.get(callback),401)

    def test_anchor_verification(self):
        from unittest.mock import patch
        from agentkernel.store import verify_audit
        with patch.dict("os.environ", AUDIT_SIGNING_KEY="test-only"*5):
            tenant=self.register("Signed org")["tenant_id"]
            with self.store.tx() as db:
                self.assertTrue(verify_audit(db,tenant))
                db.execute("UPDATE audit_heads SET signature=? WHERE tenant_id=?",("0"*64,tenant))
                self.assertFalse(verify_audit(db,tenant))

    def test_renewal_fenced(self):
        from agentkernel.kernel import renew_lease
        from dataclasses import replace
        self.policy()
        self.submit(self.workflow())
        task=claim(self.store,"heartbeat",30)
        self.assertTrue(renew_lease(self.store,task,60))
        self.assertFalse(renew_lease(self.store,replace(task,fence=task.fence+1),60))

    def test_logout_revokes_only_current_session(self):
        second = self.expect(self.client.post(f"{API}/auth/login", json={
            "organization": "Acme", "username": "owner", "password": PASSWORD,
        }))
        self.request("POST", "/auth/logout", json={})
        self.request("GET", "/dashboard", status=401)
        self.request("POST", "/auth/logout", status=401, json={})
        self.request("GET", "/dashboard", second)
        with self.store.read() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1)

    def test_rejected_large_request_has_security_headers(self):
        response = self.client.post(f"{API}/auth/login", content=b"x" * 160001)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.json()["request_id"], response.headers["x-request-id"])

    def test_untrusted_host_and_cross_origin_rejected(self):
        for host in ("outside.invalid", "localhost.outside.invalid"):
            response = self.client.get(f"{API}/health/live", headers={"Host":host})
            self.assertEqual(response.status_code,400)
        creds={"organization":"Outside","username":"owner","password":PASSWORD}
        self.expect(self.client.post(f"{API}/auth/register",json=creds,
                                     headers={"Origin":"https://outside.invalid"}),403)
        self.expect(self.client.post(f"{API}/auth/register",json=creds,
                                     headers={"Origin":"http://testserver"}),201)

    def test_body_limit_checks_actual_bytes_and_header_mismatch(self):
        self.expect(self.client.post(f"{API}/auth/login",content=b"x"*160001,
                                     headers={"Content-Length":"1"}),413)
        self.expect(self.client.post(f"{API}/auth/login",content=b"{}",
                                     headers={"Content-Length":"1"}),400)

    def test_legacy_password_upgraded_only_on_success(self):
        import hashlib
        salt=b"local-test-salt!"
        legacy=salt.hex()+":"+hashlib.pbkdf2_hmac("sha256",PASSWORD.encode(),salt,310000).hex()
        with self.store.tx() as db:
            db.execute("UPDATE users SET password=? WHERE tenant_id=?",(legacy,self.me["tenant_id"]))
        login={"organization":"Acme","username":"owner","password":"incorrect-password"}
        self.expect(self.client.post(f"{API}/auth/login",json=login),401)
        with self.store.read() as db:
            self.assertEqual(db.execute("SELECT password FROM users").fetchone()[0],legacy)
        self.expect(self.client.post(f"{API}/auth/login",json={**login,"password":PASSWORD}))
        with self.store.read() as db:
            updated=db.execute("SELECT password FROM users").fetchone()[0]
        self.assertTrue(updated.startswith("pbkdf2_sha256:600000:"))
        self.assertIn("auth.login",self.audit_kinds())

    def test_auth_rate_limit_counts_malformed_attempts(self):
        # The registration made in setUp consumes one attempt.
        for _ in range(29):
            self.expect(self.client.post(f"{API}/auth/login",json={}),422)
        response=self.client.post(f"{API}/auth/login",json={})
        self.assertEqual(response.status_code,429)
        self.assertIn("Retry-After",response.headers)

    def test_api_key_rate_limit_is_scoped_to_key(self):
        created=self.request("POST","/api-keys",status=201,json={"name":"limited","scopes":["read"],"ttl_seconds":3600})
        headers={"Authorization":"Bearer "+created["token"]}
        second_app=self.enterContext(TestClient(create_app(self.store)))
        for index in range(120):
            client=self.client if index%2 else second_app
            self.expect(client.get(f"{API}/dashboard",headers=headers))
        limited=self.client.get(f"{API}/dashboard",headers=headers)
        self.assertEqual(limited.status_code,429)
        self.assertEqual(limited.headers.get("retry-after"),"60")
        self.assertIn("API key rate limit",limited.text)

    def test_security_response_does_not_reflect_unknown_field(self):
        response=self.client.post(f"{API}/auth/login",json={
            "organization":"Acme","username":"owner","password":PASSWORD,
            "private-marker-not-for-logs":"hidden-value"})
        self.assertEqual(response.status_code,422)
        self.assertNotIn("private-marker-not-for-logs",response.text)
        self.assertNotIn("hidden-value",response.text)

    def member(self, organization="Acme", owner=None):
        from agentkernel.auth import issue_invitation
        invitation=self.request("POST", "/members", owner, 201, json={"username":"reviewer"})
        self.assertNotIn("invitation",invitation)
        token=issue_invitation(self.store,invitation["id"])
        body={"invitation":token,"password":PASSWORD}
        self.expect(self.client.post(API+"/auth/accept",json=body),201)
        self.expect(self.client.post(API+"/auth/accept",json=body),401)
        return self.expect(self.client.post(f"{API}/auth/login", json={
            "organization": organization, "username": "reviewer", "password": PASSWORD,
        }))

    def agent(self, user=None, **kwargs):
        body = {
            "name": "test-agent",
            "capabilities": ["finance.record", "document.inspect", "model.generate"],
            "providers": ["mock-primary", "mock-backup"],
            **kwargs,
        }
        return self.request("POST", "/agents", user, 201, json=body)

    def workflow(self, nodes=None, user=None, agent=None, **kwargs):
        return self.request("POST", "/workflows", user, 201, json={
            "name": "test-workflow", "agent_id": (agent or self.agent(user))["id"],
            "nodes": [node()] if nodes is None else nodes, **kwargs,
        })

    def submit(self, workflow, key="unique", user=None, budget=100, priority=0, status=201):
        return self.request("POST", f"/workflows/{workflow['id']}/runs", user, status,
                            json={"budget": budget, "priority": priority},
                            headers={"Idempotency-Key": key})

    def policy(self, effect="allow", capability="finance.record", user=None):
        return self.request("PUT", f"/policies/{capability}", user, json={"effect": effect})

    def state(self, run):
        return self.request("GET", f"/runs/{run['id']}")

    def ledger(self):
        with self.store.read() as db:
            return [dict(r) for r in db.execute("SELECT * FROM ledger ORDER BY run_id,step_key")]

    def budget(self):
        return self.request("GET", "/budgets")

    def audit_kinds(self):
        return [event["kind"] for event in self.request("GET", "/audit-events")]

    def complete(self, worker="worker"):
        task = claim(self.store, worker)
        self.assertIsNotNone(task)
        self.assertTrue(finish(self.store, task, execute(task)))
        return task

    def approval_run(self):
        reviewer = self.member()
        self.policy("approval")
        run = self.submit(self.workflow())
        self.assertIsNone(claim(self.store, "worker"))
        self.assertEqual(self.state(run)["status"], "WAITING_APPROVAL")
        approvals = self.request("GET", "/approvals")
        self.assertEqual(len(approvals), 1)
        return reviewer, run, approvals[0]

    def approve(self, approval, reviewer, status=200):
        return self.request("POST", f"/approvals/{approval['id']}/approve", reviewer,
                            status, json={})

    def expire_approval(self, approval):
        with self.store.tx() as db:
            db.execute("UPDATE approvals SET expires_at=? WHERE tenant_id=? AND id=?",
                       (time.time() - 1, self.me["tenant_id"], approval["id"]))

    def test_authentication_and_cross_tenant_ids(self):
        foreign = self.register("OtherCo")
        self.expect(self.client.get(f"{API}/runs"), 401)
        self.expect(self.client.get(f"{API}/runs", headers={"Authorization": "Bearer invalid"}), 401)
        agent = self.agent()
        workflow = self.workflow(agent=agent)
        run = self.submit(workflow)
        self.assertEqual(self.request("GET", "/agents", foreign), [])
        self.assertEqual(self.request("GET", "/workflows", foreign), [])
        self.assertEqual(self.request("GET", "/runs", foreign), [])

        self.request("POST", "/workflows", foreign, 404, json={
            "name": "foreign-agent", "agent_id": agent["id"], "nodes": [node()],
        })
        self.submit(workflow, user=foreign, status=404)
        for suffix in ("", "/replay"):
            self.request("GET", f"/runs/{run['id']}{suffix}", foreign, 404)
        self.request("POST", f"/runs/{run['id']}/cancel", foreign, 404, json={})
        self.assertEqual(self.state(run)["status"], "QUEUED")
        # Idempotency key namespace is tenant-specific, not global.
        other_run = self.submit(self.workflow(user=foreign), user=foreign)
        self.assertNotEqual(other_run["id"], run["id"])
        self.assertEqual(len(self.request("GET", "/runs")), 1)
        self.assertEqual(len(self.request("GET", "/runs", foreign)), 1)

    def test_scoped_api_key_is_hashed_and_revocable(self):
        key=self.expect(self.client.post(f"{API}/api-keys",headers=self.headers(),json={"name":"read-only","scopes":["read"],"ttl_seconds":3600}),201)
        self.assertTrue(key["token"].startswith("ak_"))
        self.assertNotEqual(key["token"],key["key_id"])
        headers={"Authorization":"Bearer "+key["token"]}
        self.client.get(f"{API}/runs",headers=headers).raise_for_status()
        self.expect(self.client.post(f"{API}/auth/logout",headers=headers),403)
        revoked=self.client.request("DELETE",f"{API}/api-keys/{key['key_id']}",headers=self.headers(),json={})
        self.assertEqual(revoked.status_code,200);self.assertTrue(revoked.json()["revoked"])
        self.expect(self.client.get(f"{API}/runs",headers=headers),401)

    def test_idempotency_same_request_and_conflicting_reuse(self):
        flow = self.workflow()
        original = self.submit(flow)
        duplicate = self.submit(flow)
        self.assertEqual(original["id"], duplicate["id"])
        self.submit(flow, budget=50, status=409)
        self.submit(self.workflow(), status=409)
        self.policy()
        task = self.complete()
        self.assertEqual(task.run_id, original["id"])
        self.assertIsNone(claim(self.store, "worker"))
        again = self.submit(flow)
        self.assertEqual(again["id"], original["id"])
        self.assertEqual(again["status"], "COMPLETED")
        self.assertEqual(len(self.ledger()), 1)
        self.assertEqual(self.audit_kinds().count("run.queued"), 1)

    def test_default_deny_and_capability_allowlist(self):
        flow = self.workflow()
        first = self.submit(flow)
        self.assertIsNone(claim(self.store, "worker"))
        self.assertEqual(self.state(first)["status"], "FAILED")
        self.policy()
        restricted = self.agent(capabilities=["model.generate"])
        second = self.submit(self.workflow(agent=restricted), key="restricted")
        self.assertIsNone(claim(self.store, "worker"))
        self.assertEqual(self.state(second)["status"], "FAILED")
        self.assertEqual(self.audit_kinds().count("policy.denied"), 2)
        self.assertEqual(self.ledger(), [])
        self.assertEqual(self.budget()["spent"], 0)
        self.assertEqual(self.budget()["reserved"], 0)

    def test_approval_separation_and_single_use(self):
        reviewer, run, approval = self.approval_run()
        self.assertEqual(len(approval["digest"]), 64)
        self.approve(approval, self.me, 403)
        self.submit({"id": run["workflow_id"]}, key="reviewer-run", user=reviewer, status=403)
        self.request("PUT", "/policies/finance.record", reviewer, 403, json={"effect": "allow"})
        foreign = self.register("OtherCo")
        other_reviewer = self.member("OtherCo", foreign)
        self.assertEqual(self.request("GET", "/approvals", other_reviewer), [])
        self.approve(approval, other_reviewer, 404)
        self.assertEqual(self.approve(approval, reviewer)["status"], "APPROVED")
        self.approve(approval, reviewer, 409)
        first = self.complete()
        self.assertEqual(self.state(run)["status"], "COMPLETED")
        self.assertEqual(self.request("GET", "/approvals")[0]["status"], "USED")
        self.assertFalse(finish(self.store, first, execute(first)))
        self.approve(approval, reviewer, 409)
        self.assertEqual(len(self.ledger()), 1)
        followup = self.submit({"id": run["workflow_id"]}, key="need-new-approval")
        self.assertIsNone(claim(self.store, "worker"))
        self.assertEqual(self.state(followup)["status"], "WAITING_APPROVAL")
        pending = [a for a in self.request("GET", "/approvals") if a["status"] == "PENDING"]
        self.assertEqual(len(pending), 1)
        self.assertNotEqual(pending[0]["digest"], approval["digest"])

    def test_pending_approval_expiry(self):
        reviewer, run, approval = self.approval_run()
        self.expire_approval(approval)
        self.approve(approval, reviewer, 409)
        self.assertIsNone(claim(self.store, "worker"))
        self.assertEqual(self.state(run)["status"], "FAILED")
        self.assertEqual(self.request("GET", "/approvals")[0]["status"], "EXPIRED")
        self.assertEqual(self.ledger(), [])
        self.assertIn("approval.expired", self.audit_kinds())

    def test_approved_action_expiry_before_effect(self):
        reviewer, run, approval = self.approval_run()
        self.approve(approval, reviewer)
        task = claim(self.store, "worker")
        self.assertIsNotNone(task)
        self.expire_approval(approval)
        self.assertFalse(finish(self.store, task, execute(task)))
        self.assertEqual(self.state(run)["status"], "FAILED")
        self.assertEqual(self.ledger(), [])
        self.assertEqual(self.budget()["reserved"], 0)

    def test_policy_version_changes_invalidate_pending_and_approved_actions(self):
        reviewer, run, approval = self.approval_run()
        p2 = self.policy("approval")  # same effect, different version
        self.assertGreater(p2["version"], approval["policy_version"])
        self.approve(approval, reviewer, 409)
        self.assertIsNone(claim(self.store, "worker"))
        approvals = self.request("GET", "/approvals")
        old = next(a for a in approvals if a["id"] == approval["id"])
        current = next(a for a in approvals if a["id"] != approval["id"])
        self.assertEqual(old["status"], "CANCELLED")
        self.assertEqual(current["policy_version"], p2["version"])
        self.approve(current, reviewer)
        task = claim(self.store, "worker")
        self.assertIsNotNone(task)
        self.policy("deny")
        self.assertFalse(finish(self.store, task, execute(task)))
        self.assertEqual(self.state(run)["status"], "FAILED")
        self.assertEqual(self.budget()["reserved"], 0)
        self.assertEqual(self.budget()["spent"], 0)
        self.assertEqual(self.ledger(), [])

    def test_reject_approval(self):
        reviewer, run, approval = self.approval_run()
        response = self.request("POST", f"/approvals/{approval['id']}/reject", reviewer, json={})
        self.assertEqual(response["status"], "REJECTED")
        self.assertEqual(self.state(run)["status"], "FAILED")
        self.assertIsNone(claim(self.store, "worker"))
        self.assertEqual(self.ledger(), [])

    def test_atomic_tenant_budget_under_concurrent_claims(self):
        self.policy()
        self.request("PUT", "/budgets", json={"limit": 1})
        flow = self.workflow()
        runs = [self.submit(flow, key=f"parallel-{i}") for i in range(2)]
        gate = threading.Barrier(2, timeout=5)

        def race(worker):
            gate.wait()
            return claim(self.store, worker)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(race, f"worker-{i}") for i in range(2)]
            tasks = [f.result(timeout=15) for f in futures]
        winners = [task for task in tasks if task is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(self.budget(), {"limit": 1, "spent": 0, "reserved": 1})
        self.request("PUT", "/budgets", status=409, json={"limit": 0})
        self.assertTrue(finish(self.store, winners[0], execute(winners[0])))
        self.assertEqual(self.budget(), {"limit": 1, "spent": 1, "reserved": 0})
        self.assertEqual(sorted(self.state(r)["status"] for r in runs), ["COMPLETED", "FAILED"])
        self.assertEqual(len(self.ledger()), 1)
        self.assertIn("budget.exceeded", self.audit_kinds())
        self.assertTrue(self.request("GET", "/audit/verify")["valid"])

    def test_run_budget_prevents_overspending(self):
        self.policy("allow", "model.generate")
        run = self.submit(self.workflow([node(capability="model.generate")]), budget=2)
        self.assertIsNone(claim(self.store, "worker"))
        self.assertEqual(self.state(run)["status"], "FAILED")
        self.assertEqual(self.state(run)["spent"], 0)
        self.assertEqual(self.budget()["reserved"], 0)

    def test_fenced_stale_worker_cannot_commit(self):
        self.policy()
        run = self.submit(self.workflow())
        old = claim(self.store, "old-worker", lease_seconds=10)
        self.assertIsNotNone(old)
        # Direct clock-state fault injection avoids wall-clock sleeps in this test.
        with self.store.tx() as db:
            db.execute("UPDATE steps SET lease_until=? WHERE run_id=?", (time.time() - 1, run["id"]))
        self.assertFalse(finish(self.store, old, execute(old)))
        renewed = claim(self.store, "new-worker")
        self.assertIsNotNone(renewed)
        self.assertEqual(renewed.run_id, run["id"])
        self.assertGreater(renewed.fence, old.fence)
        self.assertFalse(finish(self.store, old, execute(old)))
        self.assertEqual(self.ledger(), [])
        self.assertTrue(finish(self.store, renewed, execute(renewed)))
        state = self.state(run)
        self.assertEqual(state["status"], "COMPLETED")
        self.assertEqual(state["steps"][0]["attempts"], 2)
        self.assertEqual(state["spent"], 1)
        self.assertEqual(state["reserved"], 0)
        self.assertEqual(len(self.ledger()), 1)
        self.assertIn("task.lease_expired", self.audit_kinds())

    def test_cancel_releases_reservation_and_prevents_late_effect(self):
        self.policy()
        run = self.submit(self.workflow())
        task = claim(self.store, "worker")
        self.assertIsNotNone(task)
        self.assertEqual(self.budget()["reserved"], 1)
        result = self.request("POST", f"/runs/{run['id']}/cancel", json={})
        self.assertEqual(result["status"], "CANCELLED")
        self.assertEqual(result["steps"][0]["status"], "CANCELLED")
        self.assertFalse(finish(self.store, task, execute(task)))
        self.assertIsNone(claim(self.store, "worker"))
        self.assertEqual(self.ledger(), [])
        self.assertEqual(self.budget()["reserved"], 0)
        self.assertEqual(self.budget()["spent"], 0)
        again = self.request("POST", f"/runs/{run['id']}/cancel", json={})
        self.assertEqual(again["status"], "CANCELLED")
        self.assertEqual(self.audit_kinds().count("run.cancelled"), 1)

    def test_dag_validation_and_dependency_execution(self):
        agent = self.agent()
        for nodes in ([node("a", depends=("a",))],
                      [node("a", depends=("b",)), node("b", depends=("a",))],
                      [node("a", depends=("missing",))],
                      [node("a"), node("a")],
                      [node("a"), node("b", depends=("a", "a"))],
                      [node("a", args={"reference": "bad", "amount": "3"})]):
            with self.subTest(nodes=nodes):
                self.request("POST", "/workflows", status=422,
                             json={"name": "bad-flow", "agent_id": agent["id"], "nodes": nodes})
        self.assertEqual(self.request("GET", "/workflows"), [])
        self.policy("allow", "finance.record")
        run = self.submit(self.workflow([node("join", depends=("root1", "root2")),
                                        node("root1"), node("root2")], agent=agent))
        a = claim(self.store, "worker-a")
        b = claim(self.store, "worker-b")
        self.assertEqual({a.key, b.key}, {"root1", "root2"})
        self.assertIsNone(claim(self.store, "worker-c"))
        self.assertTrue(finish(self.store, a, execute(a)))
        self.assertIsNone(claim(self.store, "worker-c"))
        self.assertTrue(finish(self.store, b, execute(b)))
        join = self.complete("worker-c")
        self.assertEqual(join.key, "join")
        self.assertEqual(self.state(run)["status"], "COMPLETED")
        self.assertEqual(self.state(run)["spent"], 3)

    def test_immutable_versions_are_pinned_to_run(self):
        old_agent = self.agent()
        old_flow = self.workflow(agent=old_agent)
        run = self.submit(old_flow)
        new_agent = self.agent(capabilities=[])
        new_flow = self.workflow(agent=new_agent)
        self.assertEqual(new_agent["version"], old_agent["version"] + 1)
        self.assertEqual(new_flow["version"], old_flow["version"] + 1)
        for sql, ids in [
            ("UPDATE agents SET capabilities='[]' WHERE id=?", (old_agent["id"],)),
            ("UPDATE workflows SET nodes='[]' WHERE id=?", (old_flow["id"],)),
            ("UPDATE steps SET args='{}' WHERE run_id=?", (run["id"],)),
        ]:
            with self.assertRaises(sqlite3.IntegrityError), self.store.tx() as db:
                db.execute(sql, ids)
        self.policy()
        self.complete()
        self.assertEqual(self.state(run)["workflow_id"], old_flow["id"])
        self.assertEqual(self.state(run)["status"], "COMPLETED")
        self.assertEqual(len(self.ledger()), 1)

    def test_mock_fallback_and_replay_have_no_side_effects(self):
        self.policy("allow", "model.generate")
        self.policy()
        nodes = [node("model", "model.generate", {"prompt": "Mock only", "simulate_failure": True}),
                 node("record", depends=("model",))]
        run = self.submit(self.workflow(nodes))
        self.complete()
        self.complete()
        before = self.state(run)
        model = next(s for s in before["steps"] if s["key"] == "model")
        self.assertEqual(model["result"]["provider"], "mock-backup")
        self.assertEqual(model["result"]["attempted"], ["mock-primary", "mock-backup"])
        self.assertTrue(model["result"]["mock"])
        self.assertEqual(before["status"], "COMPLETED")
        self.assertEqual(before["spent"], 4)
        self.assertIn("model.fallback", self.audit_kinds())
        ledger_before, budget_before = self.ledger(), self.budget()
        events_before = self.request("GET", "/audit-events")
        for _ in range(2):
            replay = self.request("GET", f"/runs/{run['id']}/replay")
            self.assertEqual(replay["mode"], "recorded-playback")
            self.assertFalse(replay["external_effects"])
            self.assertEqual(replay["run"], before)
            self.assertTrue(replay["audit_chain_valid"])
            self.assertTrue(any(event["kind"] == "model.fallback" for event in replay["events"]))
        self.assertEqual(self.ledger(), ledger_before)
        self.assertEqual(self.budget(), budget_before)
        self.assertEqual(self.request("GET", "/audit-events"), events_before)

    def test_unauthorized_fallback_exhausts_retries(self):
        self.policy("allow", "model.generate")
        agent = self.agent(providers=["mock-primary"])
        run = self.submit(self.workflow([node(capability="model.generate", args={
            "prompt": "Mock only", "simulate_failure": True,
        })], agent=agent))
        for _ in range(3):
            task = claim(self.store, "worker")
            self.assertIsNotNone(task)
            with self.assertRaises(RuntimeError):
                execute(task)
            self.assertTrue(finish(self.store, task, None, "Mock execution failed"))
        self.assertIsNone(claim(self.store, "worker"))
        state = self.state(run)
        self.assertEqual(state["status"], "FAILED")
        self.assertEqual(state["steps"][0]["attempts"], 3)
        self.assertEqual(state["spent"], 0)
        self.assertEqual(self.budget()["reserved"], 0)
        self.assertNotIn("model.fallback", self.audit_kinds())

    def test_audit_chain_tamper_and_tenant_isolation(self):
        other = self.register("OtherCo")
        self.policy()
        run = self.submit(self.workflow())
        self.complete()
        self.assertTrue(self.request("GET", "/audit/verify")["valid"])
        with self.store.tx() as db:
            db.execute("UPDATE audit SET details=? WHERE tenant_id=? AND seq=1",
                       ('{"tampered":true}', self.me["tenant_id"]))
        self.assertFalse(self.request("GET", "/audit/verify")["valid"])
        self.request("GET", f"/runs/{run['id']}/replay", status=409)
        with self.store.tx() as db:
            db.execute("UPDATE audit SET details=? WHERE tenant_id=? AND seq=1", ("invalid json", self.me["tenant_id"]))
        self.assertFalse(self.request("GET", "/audit/verify")["valid"])
        self.assertTrue(self.request("GET", "/audit/verify", other)["valid"])

    def test_parallel_lease_expiry_at_retry_limit_releases_once(self):
        self.policy()
        run=self.submit(self.workflow(nodes=[node("a"), node("b")]))
        def expire(task):
            with self.store.tx() as db:
                db.execute("UPDATE steps SET lease_until=? WHERE tenant_id=? AND run_id=? AND key=?", (time.time()-1,task.tenant_id,task.run_id,task.key))
        first=claim(self.store,"a-first")
        self.assertEqual(first.key,"a")
        expire(first)
        second=claim(self.store,"a-second")
        expire(second)
        third=claim(self.store,"a-third")
        sibling=claim(self.store,"b-first")
        self.assertEqual((third.key,sibling.key),("a","b"))
        expire(third);expire(sibling)
        self.assertIsNone(claim(self.store,"reaper"))
        self.assertEqual(self.state(run)["status"],"FAILED")
        self.assertEqual(self.budget()["reserved"],0)
        self.assertEqual(self.budget()["spent"],0)
        self.assertFalse(finish(self.store,sibling,execute(sibling)))

    def test_parallel_approval_expiry_cancels_sibling(self):
        self.policy("approval")
        run=self.submit(self.workflow(nodes=[node("a"),node("b")]))
        self.assertIsNone(claim(self.store,"worker"))
        with self.store.tx() as db:
            db.execute("UPDATE approvals SET expires_at=? WHERE tenant_id=?", (time.time()-1,self.me["tenant_id"]))
        self.assertIsNone(claim(self.store,"reaper"))
        approvals=self.request("GET","/approvals")
        self.assertEqual(sorted(a["status"] for a in approvals),["CANCELLED","EXPIRED"])
        self.assertEqual(self.state(run)["status"],"FAILED")

    def test_real_worker_process_kill_and_reclaim(self):
        self.policy()
        run = self.submit(self.workflow())
        cwd = str(Path(__file__).resolve().parents[1])
        base = [sys.executable, "-m", "agentkernel.worker", "--db", self.store.path]
        # Kill after a real worker commits its claim but before it executes.
        child = subprocess.Popen(base + ["--id", "soon-dead", "--lease", "1", "--delay", "30"],
                                 cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.stderr.close)
        self.addCleanup(lambda: child.kill() if child.poll() is None else None)
        lines = queue.Queue()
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
        # Allow replacement workers to poll until the dead worker's lease expires.
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            replacement = subprocess.run(base + ["--id", "replacement", "--once"], cwd=cwd,
                                         capture_output=True, text=True, timeout=10)
            self.assertEqual(replacement.returncode, 0, replacement.stderr)
            if replacement.stdout.strip():
                second = json.loads(replacement.stdout.strip())
                self.assertGreater(second["fence"], first["fence"])
                break
            time.sleep(.05)
        else:
            self.fail("Replacement worker never reclaimed the expired lease")
        self.assertEqual(self.state(run)["status"], "COMPLETED")
        self.assertEqual(self.state(run)["steps"][0]["attempts"], 2)
        self.assertEqual(len(self.ledger()), 1)
        self.assertEqual(self.budget(), {"limit": 1000, "spent": 1, "reserved": 0})
        self.assertIn("task.lease_expired", self.audit_kinds())


if __name__ == "__main__":
    unittest.main()

