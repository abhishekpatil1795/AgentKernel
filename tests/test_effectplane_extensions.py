import unittest

from agentkernel.effectplane.contracts import EffectClass
from agentkernel.effectplane.drafter import draft_openapi_contracts
from agentkernel.effectplane.gateway import EffectGateway, GatewayRequest


class DrafterTests(unittest.TestCase):
    def test_drafts_are_offline_and_never_active(self):
        result = draft_openapi_contracts({"paths": {"/charges": {"post": {
            "operationId": "charges.create",
            "x-effectplane-class": "IDEMPOTENT_WRITE",
            "x-effectplane-idempotency-ttl": 90,
            "x-effectplane-lookup": "charges.by_id",
        }}}})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].status, "draft")
        self.assertEqual(result[0].contract.effect_class, EffectClass.IDEMPOTENT_WRITE)
        self.assertEqual(result[0].contract.idempotency_ttl_seconds, 90)

    def test_effect_operations_require_operation_ids_and_valid_classes(self):
        with self.assertRaisesRegex(ValueError, "requires operationId"):
            draft_openapi_contracts({"paths": {"/x": {"post": {"x-effectplane-class": "READ"}}}})
        with self.assertRaisesRegex(ValueError, "Unsupported EffectPlane class"):
            draft_openapi_contracts({"paths": {"/x": {"post": {"operationId": "x", "x-effectplane-class": "MAYBE"}}}})


class GatewayTests(unittest.TestCase):
    def test_gateway_requires_explicit_tenant_run_and_fence(self):
        gateway = object.__new__(EffectGateway)
        with self.assertRaisesRegex(ValueError, "explicit tenant"):
            gateway.forward(GatewayRequest("", "run", "node", "worker", 1, 1, None, "target", {}))


if __name__ == "__main__":
    unittest.main()
