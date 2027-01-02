"""Independent PostgreSQL EffectPlane reconciler process."""

import logging
import os
import signal
import threading

from .effectplane.ledger import PostgresEffectLedger
from .effectplane.runtime import WorkflowEffectRuntime, configured_http_adapter_from_env
from .refunds import RefundService


def main():
    ledger = PostgresEffectLedger(os.environ["DATABASE_URL"], testing=True)
    runtime = WorkflowEffectRuntime(ledger, configured_http_adapter_from_env())
    refunds = RefundService.from_env(os.environ["DATABASE_URL"])
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    worker = "reconciler-" + os.urandom(5).hex()
    while not stop.is_set():
        try:
            refunds.run_pending(reconcile=True)
            for tenant in ledger.tenant_ids():
                runtime.reconcile_tenant_once(tenant, worker)
        except Exception:
            logging.getLogger("agentkernel.reconciler").exception("Reconciliation pass failed")
        stop.wait(float(os.getenv("RECONCILE_POLL_SECONDS", "2")))


if __name__ == "__main__":
    main()
