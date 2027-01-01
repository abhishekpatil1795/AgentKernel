"""Run EffectPlane and stable-key simple retries against the local chaos API.

Requires AGENTKERNEL_TEST_POSTGRES, used only to create and drop a temporary schema.
The provider is an in-process ASGI mock; this benchmark never reaches external APIs.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from psycopg import connect, sql

from agentkernel.effectplane.chaos_mocks import create_chaos_app
from agentkernel.effectplane.clock import FakeClock
from agentkernel.effectplane.contracts import ContractRegistry, EffectClass, EffectContract, OutcomeState
from agentkernel.effectplane.dispatcher import EffectDispatcher, ExternalResponse
from agentkernel.effectplane.ledger import PostgresEffectLedger
from agentkernel.effectplane.reconciler import EffectReconciler, LookupResult
from agentkernel.postgres import PostgresStore


class ChaosAdapter:
    def __init__(self, client: TestClient):
        self.client = client

    def send(self, *, tenant_id, tool_name, target_resource_id, args, idempotency_key, if_match):
        response = self.client.post("/payments", headers={"X-Tenant-ID": tenant_id, "Idempotency-Key": idempotency_key or ""}, json={"client_ref": target_resource_id, "amount": args["amount"], "currency": "USD"})
        data = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        return ExternalResponse(response.status_code, response.content, evidence={"external_ref": data.get("id")} if data.get("id") else {})

    def lookup(self, *, handler, tenant_id, target_resource_id, args):
        response = self.client.get("/payments/by-ref/" + target_resource_id, headers={"X-Tenant-ID": tenant_id})
        if response.status_code == 404:
            return LookupResult(False, True, {"status_code": 404})
        data = response.json()
        return LookupResult(True, True, {"external_ref": data["id"], "status": data["status"]}, ExternalResponse(response.status_code, response.content, evidence={"external_ref": data["id"]}))

    def compensate(self, **kwargs):
        return ExternalResponse(501)


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    return round(sorted(values)[min(len(values)-1, int((len(values)-1)*.95 + .999999))], 6)


def run_benchmark(runs: int, seed: int, dsn: str) -> dict:
    if runs < 1 or runs > 1000:
        raise ValueError("runs must be between 1 and 1000")
    schema = "bench_" + uuid4().hex
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=timezone.utc))
    app = create_chaos_app(seed=seed, clock=clock, idempotency_ttl_seconds=300)
    client = TestClient(app)
    adapter = ChaosAdapter(client)
    contract = EffectContract(contract_id="benchmark-payments", version=1, tool_name="payments.create", effect_class=EffectClass.IDEMPOTENT_WRITE, supports_idempotency_key=True, idempotency_ttl_seconds=300, lookup_handler="payments.by_ref")
    workload_rng = random.Random(seed)
    faults = ["none", "lost_response_after_commit", "dropped_request_before_commit"]
    fault_counts = {fault: 0 for fault in faults}
    report = {name: {"confirmed": 0, "missing": 0, "duplicate_effects": 0, "reconciliations": 0, "latencies_seconds": []} for name in ("simple_retry", "effectplane")}
    try:
        with connect(dsn, autocommit=True) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        store = PostgresStore(dsn, schema=schema, testing=True)
        store.initialize()
        ledger = PostgresEffectLedger(dsn, schema=schema, testing=True, clock=clock)
        with connect(dsn, autocommit=True) as db:
            db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
            db.execute("INSERT INTO tenants(id,name,budget) VALUES ('bench','Benchmark',10000000)")
            db.execute("INSERT INTO users(tenant_id,id,username,password,role) VALUES ('bench','owner','owner','x','owner'),('bench','approver','approver','x','approver')")
            db.execute("INSERT INTO agents(tenant_id,id,name,version,capabilities,providers) VALUES ('bench','agent','Benchmark',1,%s,'[]')", (json.dumps([contract.tool_name]),))
            db.execute("INSERT INTO policies(tenant_id,capability,effect) VALUES ('bench',%s,'allow')", (contract.tool_name,))
            db.execute("INSERT INTO workflows(tenant_id,id,name,version,agent_id,nodes) VALUES ('bench','flow','Benchmark',1,'agent','[]')")
        ledger.create_contract_draft("bench", contract, "owner")
        ledger.approve_contract("bench", contract.contract_id, contract.version, "approver")
        for index in range(runs):
            fault = workload_rng.choice(faults)
            fault_counts[fault] += 1
            for strategy in ("simple_retry", "effectplane"):
                reference = f"{strategy}-{index}-{uuid4().hex[:8]}"
                key = f"{strategy}-key-{index}-{uuid4().hex}"
                if fault != "none":
                    app.state.faults.arm(fault)
                start = time.perf_counter()
                if strategy == "simple_retry":
                    headers = {"X-Tenant-ID": "bench", "Idempotency-Key": key}
                    body = {"client_ref": reference, "amount": 7, "currency": "USD"}
                    response = client.post("/payments", headers=headers, json=body)
                    if response.status_code >= 500:
                        response = client.post("/payments", headers=headers, json=body)
                    confirmed = response.status_code == 201
                else:
                    now = clock.now().timestamp()
                    run_id = uuid4().hex
                    with connect(dsn, autocommit=True) as db:
                        db.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
                        db.execute("INSERT INTO runs(tenant_id,id,workflow_id,submitted_by,idempotency_key,request_hash,status,created_at,updated_at,budget,priority) VALUES ('bench',%s,'flow','owner',%s,%s,'RUNNING',%s,%s,1000000,0)", (run_id, run_id, run_id, now, now))
                        db.execute("INSERT INTO steps(tenant_id,run_id,key,capability,args,depends_on,digest,status,attempts,fence,worker_id,lease_until,reserved) VALUES ('bench',%s,'refund',%s,%s,'[]','digest','RUNNING',1,1,'benchmark',%s,0)", (run_id, contract.tool_name, json.dumps({"amount": 7}), now + 60))
                    result = EffectDispatcher(ledger, adapter).dispatch(tenant_id="bench", run_id=run_id, node_id="refund", contract=contract, target_resource_id=reference, canonical_args={"amount": 7}, worker_id="benchmark", fencing_token=1, reserved_amount=7, idempotency_key=key, idempotency_expires_at=clock.now() + timedelta(seconds=300))
                    confirmed = result.outcome == OutcomeState.CONFIRMED
                    if result.outcome == OutcomeState.INDETERMINATE:
                        clock.advance(2)
                        recovered = EffectReconciler(ledger, ContractRegistry([contract]), adapter).reconcile_once("bench", "bench-reconciler")
                        report[strategy]["reconciliations"] += 1
                        confirmed = bool(recovered and recovered.outcome == OutcomeState.CONFIRMED)
                report[strategy]["latencies_seconds"].append(time.perf_counter() - start)
                matching = sum(payment["client_ref"] == reference for (tenant, _), payment in app.state.payments.items() if tenant == "bench")
                report[strategy]["confirmed"] += int(confirmed)
                report[strategy]["missing"] += int(matching == 0)
                report[strategy]["duplicate_effects"] += max(0, matching - 1)
        results = {}
        for strategy, metrics in report.items():
            results[strategy] = {"confirmed": metrics["confirmed"], "missing_effects": metrics["missing"], "duplicate_effects": metrics["duplicate_effects"], "reconciliations": metrics["reconciliations"], "p95_wall_seconds": _p95(metrics["latencies_seconds"])}
        return {"benchmark": "AgentKernel EffectPlane vs stable-key simple retry against local chaos API", "seed": seed, "workload_count": runs, "fault_counts": fault_counts, "results": results, "transport": "in-process ASGI chaos API; PostgreSQL temporary schema", "live_external_calls": 0}
    finally:
        client.close()
        with connect(dsn, autocommit=True) as db:
            db.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


def render_markdown(report: dict) -> str:
    rows = ["# EffectPlane benchmark", "", f"Seed `{report['seed']}` · {report['workload_count']} paired runs · fault-injected ASGI mock · PostgreSQL temporary schema.", "", "| Strategy | Confirmed | Missing | Duplicates | Reconciliations | p95 wall seconds |", "|---|---:|---:|---:|---:|---:|"]
    for strategy, values in report["results"].items():
        rows.append(f"| {strategy} | {values['confirmed']} | {values['missing_effects']} | {values['duplicate_effects']} | {values['reconciliations']} | {values['p95_wall_seconds']} |")
    rows += ["", "The simple-retry baseline uses a stable idempotency key and retries one 5xx once. EffectPlane persists dispatch intent, then reconciles uncertain outcomes through lookup. This run is local test infrastructure, not a live-provider performance claim.", ""]
    return "\n".join(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=100)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--output", default="benchmarks/benchmark_results.json")
    parser.add_argument("--summary", default="benchmarks/benchmark_summary.md")
    args = parser.parse_args()
    dsn = os.environ.get("AGENTKERNEL_TEST_POSTGRES")
    if not dsn and Path(".env").is_file():
        for line in Path(".env").read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("AGENTKERNEL_TEST_POSTGRES="):
                dsn = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    if not dsn:
        parser.error("AGENTKERNEL_TEST_POSTGRES must name a disposable PostgreSQL database")
    report = run_benchmark(args.runs, args.seed, dsn)
    Path(args.output).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    Path(args.summary).write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
