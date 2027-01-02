"""Separate trusted worker process. Kill/restart safe for built-in simulated tools."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sqlite3
import threading
import time
from contextlib import contextmanager

import psycopg

from .kernel import authorize_local_call, claim, execute, finish, renew_lease
from .store import Store, id_


@contextmanager
def heartbeat(store, task, lease):
    stop = threading.Event()

    def renew():
        while not stop.wait(lease / 3):
            try:
                if not renew_lease(store, task, lease):
                    return
            except (sqlite3.OperationalError, psycopg.Error):
                logging.getLogger(__name__).warning("Lease renewal failed")

    thread = threading.Thread(target=renew, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)


PROVIDER_LEASE = 150


def work(
    store: Store,
    worker_id: str,
    lease: float,
    poll: float,
    delay: float = 0,
    once: bool = False,
    effect_runtime=None,
    refund_service=None,
) -> None:
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    while not stopped:
        try:
            if refund_service is not None:
                refund_service.run_pending(reconcile=False)
            if effect_runtime is not None:
                lease = max(PROVIDER_LEASE, lease)
            c = claim(store, worker_id, lease)
            if c:
                print(
                    json.dumps(
                        {
                            "event": "claimed",
                            "worker": worker_id,
                            "run_id": c.run_id,
                            "step": c.key,
                            "fence": c.fence,
                        }
                    ),
                    flush=True,
                )
                if delay:
                    time.sleep(delay)
                with heartbeat(store, c, lease):
                    if not authorize_local_call(store, c):
                        pass
                    elif effect_runtime is not None and effect_runtime.dispatch_claim(c):
                        pass
                    else:
                        try:
                            result = execute(c)
                        except (ValueError, RuntimeError):
                            finish(store, c, None, "Execution failed")
                        else:
                            finish(store, c, result)
            elif not once:
                time.sleep(poll)
        except (
            psycopg.OperationalError,
            psycopg.InterfaceError,
            sqlite3.OperationalError,
        ):
            logging.getLogger(__name__).warning("Database unavailable, retrying worker poll")
            if once:
                raise
            time.sleep(max(1, poll))
        if once:
            break


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default=None)
    p.add_argument("--id", default=None)
    p.add_argument("--lease", type=float, default=PROVIDER_LEASE)
    p.add_argument("--poll", type=float, default=0.2)
    p.add_argument(
        "--delay",
        type=float,
        default=0,
        help="Local fault-injection delay before execution",
    )
    p.add_argument("--once", action="store_true")
    a = p.parse_args()
    if not 0 < a.lease <= 600 or not 0.01 <= a.poll <= 60 or not 0 <= a.delay <= 60:
        p.error("Invalid timing limits")
    runtime = None
    refund_service = None
    if os.getenv("DATABASE_URL"):
        from .effectplane.ledger import PostgresEffectLedger
        from .effectplane.runtime import (
            WorkflowEffectRuntime,
            configured_http_adapter_from_env,
        )
        from .postgres import PostgresStore
        from .refunds import RefundService

        s = PostgresStore(os.environ["DATABASE_URL"], testing=True)
        s.initialize()
        refund_service = RefundService.from_env(s.dsn)
        runtime = WorkflowEffectRuntime(
            PostgresEffectLedger(s.dsn, testing=True),
            configured_http_adapter_from_env(),
        )
    else:
        s = Store(a.db)
        s.initialize()
    work(
        s,
        a.id or f"worker-{id_()[:8]}",
        a.lease,
        a.poll,
        a.delay,
        a.once,
        runtime,
        refund_service,
    )


if __name__ == "__main__":
    main()
