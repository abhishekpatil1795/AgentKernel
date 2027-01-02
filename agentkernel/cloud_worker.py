"""Hosted demo execution loop, co-located for Render's free web-service tier."""

import logging
import threading
import time

from .kernel import authorize_local_call, claim, execute, finish
from .store import id_
from .worker import PROVIDER_LEASE, heartbeat


def process_claim(store, task, effect_runtime=None):
    """Run one claimed task, using an active tenant contract when present."""
    if not authorize_local_call(store, task):
        return
    if effect_runtime is not None and effect_runtime.dispatch_claim(task):
        return
    try:
        result = execute(task)
    except (ValueError, RuntimeError):
        finish(store, task, None, "Mock execution failed")
    else:
        finish(store, task, result)


def start_worker(store, *, effect_runtime=None, refund_service=None):
    stop = threading.Event()

    def work():
        worker = "hosted-demo-" + id_()[:8]
        next_reconcile = 0.0
        while not stop.is_set():
            try:
                if effect_runtime is not None and time.monotonic() >= next_reconcile:
                    for tenant_id in effect_runtime.ledger.tenant_ids():
                        effect_runtime.reconcile_tenant_once(tenant_id, worker + "-reconcile")
                        if stop.is_set():
                            break
                    next_reconcile = time.monotonic() + 2
                if refund_service is not None:
                    refund_service.run_pending(reconcile=False)
                    refund_service.run_pending(reconcile=True)
                task = claim(store, worker, PROVIDER_LEASE)
                if not task:
                    stop.wait(3)
                    continue
                with heartbeat(store, task, PROVIDER_LEASE):
                    process_claim(store, task, effect_runtime)
            except Exception:
                logging.getLogger("agentkernel.cloud").warning(
                    "Worker operation failed; lease will be recovered"
                )
                stop.wait(5)

    thread = threading.Thread(target=work, name="hosted-synthetic-worker", daemon=True)
    thread.start()
    return stop, thread
