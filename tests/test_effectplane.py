from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient

from agentkernel.effectplane.clock import FakeClock, SystemClock
from agentkernel.effectplane.contracts import (
    ContractRegistry,
    DispatchPhase,
    EffectClass,
    EffectContract,
    OutcomeState,
    canonical_json,
    canonical_payload_sha256,
)
from agentkernel.effectplane.planner import (
    EffectNode,
    PlanValidationError,
    barrier_allows_dispatch,
    validate_plan,
)
from agentkernel.effectplane.state_machine import can_compensate, can_retry_blind, must_reconcile, validate_transition
from agentkernel.effectplane.chaos_mocks import FAULT_NAMES, create_chaos_app
from agentkernel.effectplane.dispatcher import classify_http_status, classify_transport_error
from agentkernel.effectplane.http_adapter import HttpxEffectAdapter, HttpxRoute


class ClockAndCanonicalTests(unittest.TestCase):
    def test_fake_clock_is_utc_and_monotonic(self):
        initial = datetime(2026, 2, 3, 9, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        clock = FakeClock(initial)
        self.assertEqual(clock.now(), datetime(2026, 2, 3, 3, 30, tzinfo=timezone.utc))
        self.assertEqual(clock.advance(2).second, 2)
        with self.assertRaises(ValueError):
            clock.set(initial - timedelta(days=1))
        self.assertIsNotNone(SystemClock().now().tzinfo)

    def test_canonical_json_normalizes_keys_numbers_and_timestamps(self):
        stamp = datetime(2026, 1, 1, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        value = {"z": Decimal("1.0000"), "a": [1.0, -0.0, stamp]}
        self.assertEqual(canonical_json(value), '{"a":[1,0,"2026-01-01T00:00:00.000000Z"],"z":1}')
        self.assertEqual(canonical_json("2026-01-01T05:30:00+05:30"), '"2026-01-01T00:00:00.000000Z"')

    def test_payload_digest_is_stable_and_binds_every_identity_field(self):
        digest = canonical_payload_sha256("t1", "pay", 2, "payments.create", "customer-9", {"amount": 1.0, "currency": "USD"})
        self.assertEqual(digest, canonical_payload_sha256("t1", "pay", 2, "payments.create", "customer-9", {"currency": "USD", "amount": 1}))
        self.assertEqual(len(digest), 64)
        variants = [
            ("t2", "pay", 2, "payments.create", "customer-9", {"amount": 1}),
            ("t1", "pay", 3, "payments.create", "customer-9", {"amount": 1}),
            ("t1", "pay", 2, "payments.refund", "customer-9", {"amount": 1}),
            ("t1", "pay", 2, "payments.create", "customer-10", {"amount": 1}),
            ("t1", "pay", 2, "payments.create", "customer-9", {"amount": 2}),
        ]
        self.assertTrue(all(canonical_payload_sha256(*args) != digest for args in variants))

    def test_contract_registry_is_validated_and_read_only(self):
        contract = EffectContract(contract_id="payment", version=1, tool_name="payment.create", effect_class=EffectClass.IDEMPOTENT_WRITE, supports_idempotency_key=True, idempotency_ttl_seconds=30)
        registry = ContractRegistry([contract])
        self.assertIs(registry.for_tool("payment.create"), contract)
        with self.assertRaises(TypeError):
            registry._contracts[("x", 1)] = contract
        with self.assertRaises(ValueError):
            ContractRegistry([contract, contract])
        with self.assertRaises(ValueError):
            EffectContract(contract_id="bad", version=1, tool_name="bad", effect_class=EffectClass.IDEMPOTENT_WRITE, supports_idempotency_key=True)


class StateMachineTests(unittest.TestCase):
    def contract(self, **overrides):
        values = dict(contract_id="c", version=1, tool_name="tool", effect_class=EffectClass.IDEMPOTENT_WRITE, supports_idempotency_key=True, idempotency_ttl_seconds=20, clock_skew_margin_seconds=3)
        values.update(overrides)
        return EffectContract(**values)

    def test_phase_transition_table_legal_edges(self):
        legal = [
            (DispatchPhase.PLANNED, OutcomeState.NOT_DISPATCHED, DispatchPhase.AWAITING_APPROVAL, OutcomeState.NOT_DISPATCHED),
            (DispatchPhase.PLANNED, OutcomeState.NOT_DISPATCHED, DispatchPhase.DISPATCHED, OutcomeState.INDETERMINATE),
            (DispatchPhase.PLANNED, OutcomeState.NOT_DISPATCHED, DispatchPhase.FINALIZED, OutcomeState.NOT_DISPATCHED),
            (DispatchPhase.AWAITING_APPROVAL, OutcomeState.NOT_DISPATCHED, DispatchPhase.DISPATCHED, OutcomeState.INDETERMINATE),
            (DispatchPhase.AWAITING_APPROVAL, OutcomeState.NOT_DISPATCHED, DispatchPhase.FINALIZED, OutcomeState.REJECTED_NO_EFFECT),
            (DispatchPhase.DISPATCHED, OutcomeState.INDETERMINATE, DispatchPhase.RECONCILING, OutcomeState.INDETERMINATE),
            (DispatchPhase.DISPATCHED, OutcomeState.CONFIRMED, DispatchPhase.COMPENSATING, OutcomeState.CONFIRMED),
            (DispatchPhase.DISPATCHED, OutcomeState.INDETERMINATE, DispatchPhase.ESCALATED, OutcomeState.INDETERMINATE),
            (DispatchPhase.DISPATCHED, OutcomeState.CONFIRMED, DispatchPhase.FINALIZED, OutcomeState.CONFIRMED),
            (DispatchPhase.RECONCILING, OutcomeState.INDETERMINATE, DispatchPhase.DISPATCHED, OutcomeState.INDETERMINATE),
            (DispatchPhase.RECONCILING, OutcomeState.INDETERMINATE, DispatchPhase.RECONCILING, OutcomeState.PARTIAL_OR_CONFLICT),
            (DispatchPhase.RECONCILING, OutcomeState.INDETERMINATE, DispatchPhase.COMPENSATING, OutcomeState.CONFIRMED),
            (DispatchPhase.RECONCILING, OutcomeState.INDETERMINATE, DispatchPhase.ESCALATED, OutcomeState.INDETERMINATE),
            (DispatchPhase.RECONCILING, OutcomeState.CONFIRMED, DispatchPhase.FINALIZED, OutcomeState.CONFIRMED),
            (DispatchPhase.COMPENSATING, OutcomeState.CONFIRMED, DispatchPhase.COMPENSATING, OutcomeState.CONFIRMED),
            (DispatchPhase.COMPENSATING, OutcomeState.CONFIRMED, DispatchPhase.RECONCILING, OutcomeState.CONFIRMED),
            (DispatchPhase.COMPENSATING, OutcomeState.PARTIAL_OR_CONFLICT, DispatchPhase.ESCALATED, OutcomeState.PARTIAL_OR_CONFLICT),
            (DispatchPhase.COMPENSATING, OutcomeState.CONFIRMED, DispatchPhase.FINALIZED, OutcomeState.CONFIRMED),
            (DispatchPhase.ESCALATED, OutcomeState.INDETERMINATE, DispatchPhase.RECONCILING, OutcomeState.INDETERMINATE),
            (DispatchPhase.ESCALATED, OutcomeState.INDETERMINATE, DispatchPhase.COMPENSATING, OutcomeState.CONFIRMED),
            (DispatchPhase.ESCALATED, OutcomeState.PARTIAL_OR_CONFLICT, DispatchPhase.FINALIZED, OutcomeState.PARTIAL_OR_CONFLICT),
        ]
        for transition in legal:
            with self.subTest(transition=transition):
                validate_transition(*transition)

    def test_phase_transition_table_rejects_rewinds_and_terminal_moves(self):
        illegal = [
            (DispatchPhase.DISPATCHED, OutcomeState.INDETERMINATE, DispatchPhase.PLANNED, OutcomeState.NOT_DISPATCHED),
            (DispatchPhase.AWAITING_APPROVAL, OutcomeState.NOT_DISPATCHED, DispatchPhase.PLANNED, OutcomeState.NOT_DISPATCHED),
            (DispatchPhase.DISPATCHED, OutcomeState.CONFIRMED, DispatchPhase.RECONCILING, OutcomeState.INDETERMINATE),
            (DispatchPhase.DISPATCHED, OutcomeState.REJECTED_NO_EFFECT, DispatchPhase.DISPATCHED, OutcomeState.CONFIRMED),
            (DispatchPhase.FINALIZED, OutcomeState.CONFIRMED, DispatchPhase.RECONCILING, OutcomeState.CONFIRMED),
            (DispatchPhase.DISPATCHED, OutcomeState.NOT_DISPATCHED, DispatchPhase.FINALIZED, OutcomeState.NOT_DISPATCHED),
            (DispatchPhase.RECONCILING, OutcomeState.INDETERMINATE, DispatchPhase.FINALIZED, OutcomeState.INDETERMINATE),
        ]
        for transition in illegal:
            with self.subTest(transition=transition), self.assertRaises(ValueError):
                validate_transition(*transition)

    def test_idempotency_horizon_and_clock_skew_boundary(self):
        contract = self.contract()
        expiry = datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc)
        self.assertTrue(can_retry_blind(contract, expiry - timedelta(seconds=3, microseconds=1), expiry))
        self.assertFalse(can_retry_blind(contract, expiry - timedelta(seconds=3), expiry))
        self.assertTrue(must_reconcile(OutcomeState.INDETERMINATE, contract, expiry - timedelta(seconds=3), expiry))
        self.assertFalse(can_retry_blind(self.contract(supports_idempotency_key=False, idempotency_ttl_seconds=0), expiry, expiry + timedelta(hours=1)))

    def test_compensation_requires_confirmed_effect_and_matching_precondition(self):
        contract = self.contract(effect_class=EffectClass.REVERSIBLE_VIA_COMPENSATION, compensate_handler="reverse", precondition_mode="etag")
        self.assertFalse(can_compensate(contract, OutcomeState.INDETERMINATE, live_precondition_matches=True))
        self.assertFalse(can_compensate(contract, OutcomeState.CONFIRMED, live_precondition_matches=False))
        self.assertTrue(can_compensate(contract, OutcomeState.CONFIRMED, live_precondition_matches=True))

    def test_transport_and_http_outcome_classifier_preserves_uncertainty(self):
        import httpx
        for status in (400, 401, 403, 409, 422):
            self.assertEqual(classify_http_status(status), OutcomeState.REJECTED_NO_EFFECT)
        for status in (500, 502, 503, 504):
            self.assertEqual(classify_http_status(status), OutcomeState.INDETERMINATE)
        self.assertEqual(classify_http_status(412, precondition_mode="etag"), OutcomeState.PARTIAL_OR_CONFLICT)
        self.assertEqual(classify_transport_error(httpx.ConnectTimeout("preconnect")), OutcomeState.REJECTED_NO_EFFECT)
        for error in (httpx.ReadTimeout("read"), httpx.WriteTimeout("write"), httpx.RemoteProtocolError("drop")):
            self.assertEqual(classify_transport_error(error), OutcomeState.INDETERMINATE)

    def test_http_adapter_requires_an_explicit_https_host_allowlist(self):
        with self.assertRaises(ValueError):
            HttpxEffectAdapter("http://api.example.test", {}, allowed_hosts={"api.example.test"})
        with self.assertRaises(ValueError):
            HttpxEffectAdapter("https://api.example.test", {}, allowed_hosts={"other.example.test"})
        with self.assertRaises(ValueError):
            HttpxRoute("TRACE", "/payments")
        adapter = HttpxEffectAdapter("https://api.example.test", {"pay": HttpxRoute("POST", "/payments/{target}")}, allowed_hosts={"api.example.test"})
        self.assertEqual(adapter._path(adapter.routes["pay"], "a/b"), "/payments/a%2Fb")
        adapter.close()


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.read = EffectContract(contract_id="read", version=1, tool_name="read", effect_class=EffectClass.READ)
        self.write = EffectContract(contract_id="write", version=1, tool_name="write", effect_class=EffectClass.IDEMPOTENT_WRITE)
        self.irreversible = EffectContract(contract_id="send", version=1, tool_name="send", effect_class=EffectClass.IRREVERSIBLE)
        self.reversible_bad = EffectContract(contract_id="bad", version=1, tool_name="bad", effect_class=EffectClass.REVERSIBLE_VIA_COMPENSATION)
        self.contracts = {item.contract_id: item for item in (self.read, self.write, self.irreversible, self.reversible_bad)}

    def test_plan_warns_for_non_read_without_lookup(self):
        warnings = validate_plan([EffectNode("w", "write")], self.contracts)
        self.assertEqual([warning.code for warning in warnings], ["lookup_missing"])
        self.assertEqual(validate_plan([EffectNode("r", "read")], self.contracts), ())

    def test_plan_rejects_missing_compensation_and_invalid_dags(self):
        with self.assertRaises(PlanValidationError):
            validate_plan([EffectNode("bad", "bad")], self.contracts)
        with self.assertRaises(PlanValidationError):
            validate_plan([EffectNode("a", "read", ("b",)), EffectNode("b", "read", ("a",))], self.contracts)
        with self.assertRaises(PlanValidationError):
            validate_plan([EffectNode("a", "missing")], self.contracts)

    def test_irreversible_barrier_waits_for_upstream_and_uncertain_siblings(self):
        nodes = [EffectNode("upstream", "write"), EffectNode("sibling", "write", stage=1), EffectNode("send", "send", ("upstream",), stage=1)]
        self.assertFalse(barrier_allows_dispatch("send", nodes, self.contracts, {"upstream": OutcomeState.INDETERMINATE, "sibling": OutcomeState.CONFIRMED}))
        self.assertFalse(barrier_allows_dispatch("send", nodes, self.contracts, {"upstream": OutcomeState.CONFIRMED, "sibling": OutcomeState.PARTIAL_OR_CONFLICT}))
        self.assertTrue(barrier_allows_dispatch("send", nodes, self.contracts, {"upstream": OutcomeState.CONFIRMED, "sibling": OutcomeState.CONFIRMED}))


class ChaosMockTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock(datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.app = create_chaos_app(seed=71, clock=self.clock, idempotency_ttl_seconds=20)
        self.client = TestClient(self.app)
        self.headers = {"X-Tenant-ID": "tenant-a"}

    def test_fault_controls_are_seeded_and_named(self):
        self.assertEqual(len(FAULT_NAMES), 6)
        response = self.client.post("/__control/faults", json={"name": "zombie_worker_lease_takeover"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.client.post("/__control/lease-takeover").json(), {"fencing_token": 1})
        self.assertEqual(self.client.post("/__control/faults", json={"name": "unknown"}).status_code, 422)

    def test_payments_lookup_idempotency_and_lost_response(self):
        self.app.state.faults.arm("lost_response_after_commit")
        body = {"client_ref": "invoice-a", "amount": 120}
        response = self.client.post("/payments", headers={**self.headers, "Idempotency-Key": "key-a"}, json=body)
        self.assertEqual(response.status_code, 504)
        payment = self.client.get("/payments/by-ref/invoice-a", headers=self.headers).json()
        retry = self.client.post("/payments", headers={**self.headers, "Idempotency-Key": "key-a"}, json=body)
        self.assertEqual(retry.status_code, 201)
        self.assertTrue(retry.json().get("idempotent_replay"))
        self.assertEqual(retry.json()["id"], payment["id"])

    def test_drop_before_commit_and_idempotency_expiration(self):
        self.app.state.faults.arm("dropped_request_before_commit")
        headers = {**self.headers, "Idempotency-Key": "retry-key"}
        body = {"client_ref": "retry", "amount": 5}
        self.assertEqual(self.client.post("/payments", headers=headers, json=body).status_code, 503)
        self.assertEqual(self.client.get("/payments/by-ref/retry", headers=self.headers).status_code, 404)
        first = self.client.post("/payments", headers=headers, json=body).json()
        self.app.state.faults.arm("expired_idempotency_ttl")
        second = self.client.post("/payments", headers=headers, json=body).json()
        self.assertNotEqual(first["id"], second["id"])

    def test_delayed_signed_webhook_and_deduplicated_delivery(self):
        self.app.state.faults.arm("delayed_webhook_racing_compensation")
        response = self.client.post("/payments", headers=self.headers, json={"client_ref": "slow-hook", "amount": 9})
        self.assertEqual(response.status_code, 201)
        pending = self.client.get("/__control/webhooks/pending", headers=self.headers).json()
        self.assertFalse(pending[0]["ready"])
        webhook_id = pending[0]["webhook_id"]
        self.assertEqual(self.client.post("/__control/webhooks/deliver", headers=self.headers, json={"webhook_id": webhook_id}).status_code, 409)
        self.clock.advance(30)
        delivered = self.client.post("/__control/webhooks/deliver", headers=self.headers, json={"webhook_id": webhook_id}).json()
        duplicate = self.client.post("/__control/webhooks/deliver", headers=self.headers, json={"webhook_id": webhook_id}).json()
        self.assertFalse(delivered["duplicate"])
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(len(delivered["signature"]), 64)

    def test_ledger_etag_and_concurrent_human_edit(self):
        created = self.client.post("/ledger/entries", headers=self.headers, json={"reference": "r1", "amount": 50}).json()
        self.app.state.faults.arm("concurrent_human_edit")
        response = self.client.patch("/ledger/entries/" + created["id"], headers={**self.headers, "If-Match": created["etag"]}, json={"reference": "r1", "amount": 25})
        self.assertEqual(response.status_code, 412)
        current = self.client.get("/ledger/entries/" + created["id"], headers=self.headers).json()
        self.assertEqual(current["memo"], "external human edit")
        self.assertNotEqual(current["etag"], created["etag"])
        reverse = self.client.post("/ledger/entries/" + created["id"] + "/reverse", headers={**self.headers, "If-Match": current["etag"]})
        self.assertEqual(reverse.status_code, 201)

    def test_cross_tenant_isolation_and_lookup_less_notify(self):
        payment = self.client.post("/payments", headers=self.headers, json={"client_ref": "private", "amount": 1}).json()
        other = {"X-Tenant-ID": "tenant-b"}
        self.assertEqual(self.client.get("/payments/by-ref/private", headers=other).status_code, 404)
        self.assertEqual(self.client.post("/payments/" + payment["id"] + "/void", headers=other).status_code, 404)
        notification = self.client.post("/notify/send", headers=self.headers, json={"recipient": "a@example.test", "subject": "s", "body": "b"}).json()
        self.assertEqual(self.client.get("/notify/status/" + notification["id"], headers=self.headers).status_code, 404)


if __name__ == "__main__":
    unittest.main()
