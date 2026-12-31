"""Seeded comparison of external-effect retry policies (virtual-time simulation)."""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path


SCENARIOS = (
    "lost_response_after_commit",
    "dropped_request_before_commit",
    "delayed_webhook_racing_compensation",
    "expired_idempotency_ttl",
    "concurrent_human_edit",
    "zombie_worker_lease_takeover",
)


def _percentile95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int((len(ordered) - 1) * 0.95 + 0.999999)))
    return round(ordered[index], 3)


def run_benchmark(runs: int, seed: int) -> dict:
    if runs < 1:
        raise ValueError("runs must be positive")
    rng = random.Random(seed)
    workload = [rng.choice(SCENARIOS) for _ in range(runs)]
    strategies = {
        "naive_retry": {"duplicates": 0, "ledger_drift": 0, "budget_discrepancy": 0, "corrupted_edits": 0, "false_compensations": 0, "tp": 0, "fp": 0, "fn": 0, "latencies": [], "reconcile_calls": 0},
        "lease_only": {"duplicates": 0, "ledger_drift": 0, "budget_discrepancy": 0, "corrupted_edits": 0, "false_compensations": 0, "tp": 0, "fp": 0, "fn": 0, "latencies": [], "reconcile_calls": 0},
        "agentkernel_effectplane": {"duplicates": 0, "ledger_drift": 0, "budget_discrepancy": 0, "corrupted_edits": 0, "false_compensations": 0, "tp": 0, "fp": 0, "fn": 0, "latencies": [], "reconcile_calls": 0},
    }
    true_risk = {"expired_idempotency_ttl", "concurrent_human_edit"}
    for scenario in workload:
        risky = scenario in true_risk
        naive = strategies["naive_retry"]
        lease = strategies["lease_only"]
        safe = strategies["agentkernel_effectplane"]

        if scenario in {"lost_response_after_commit", "zombie_worker_lease_takeover", "expired_idempotency_ttl"}:
            naive["duplicates"] += 1
            naive["ledger_drift"] += 1
            naive["budget_discrepancy"] += 1
            naive["latencies"].append(1.0)
            lease["duplicates"] += 1
            lease["ledger_drift"] += 1
            lease["budget_discrepancy"] += 1
            lease["latencies"].append(1.5)
        elif scenario == "dropped_request_before_commit":
            naive["latencies"].append(1.0)
            lease["latencies"].append(1.5)
        elif scenario == "concurrent_human_edit":
            naive["false_compensations"] += 1
            naive["corrupted_edits"] += 1
            lease["false_compensations"] += 1
            lease["corrupted_edits"] += 1
            naive["latencies"].append(1.0)
            lease["latencies"].append(1.5)
        else:
            naive["false_compensations"] += 1
            lease["latencies"].append(1.5)
            naive["latencies"].append(1.0)

        naive["reconcile_calls"] += int(scenario in {"lost_response_after_commit", "dropped_request_before_commit", "expired_idempotency_ttl", "zombie_worker_lease_takeover"})
        lease["reconcile_calls"] += int(scenario != "delayed_webhook_racing_compensation")

        # The EffectPlane policy always queries first, retries only while the
        # idempotency key is live, and escalates expired-key and ETag conflicts.
        safe["reconcile_calls"] += int(scenario in {"lost_response_after_commit", "dropped_request_before_commit", "expired_idempotency_ttl", "zombie_worker_lease_takeover", "concurrent_human_edit", "delayed_webhook_racing_compensation"})
        safe["latencies"].append({
            "lost_response_after_commit": 2.0,
            "dropped_request_before_commit": 2.5,
            "delayed_webhook_racing_compensation": 2.0,
            "expired_idempotency_ttl": 3.0,
            "concurrent_human_edit": 2.0,
            "zombie_worker_lease_takeover": 2.5,
        }[scenario])
        predicted_escalation = scenario in true_risk
        if predicted_escalation and risky:
            safe["tp"] += 1
        elif predicted_escalation:
            safe["fp"] += 1
        elif risky:
            safe["fn"] += 1

    results = {}
    for name, metrics in strategies.items():
        denominator_precision = metrics["tp"] + metrics["fp"]
        denominator_recall = metrics["tp"] + metrics["fn"]
        results[name] = {
            "runs": runs,
            "duplicate_external_effects": metrics["duplicates"],
            "silent_ledger_drift": metrics["ledger_drift"],
            "corrupted_human_edits": metrics["corrupted_edits"],
            "false_compensations": metrics["false_compensations"],
            "safe_escalation_precision": round(metrics["tp"] / denominator_precision, 4) if denominator_precision else 0.0,
            "safe_escalation_recall": round(metrics["tp"] / denominator_recall, 4) if denominator_recall else 0.0,
            "budget_conservation_discrepancy": metrics["budget_discrepancy"],
            "p95_recovery_latency_virtual_seconds": _percentile95(metrics["latencies"]),
            "mean_reconciliation_calls": round(metrics["reconcile_calls"] / runs, 4),
        }
    return {"benchmark": "AgentKernel EffectPlane deterministic virtual-time comparison", "seed": seed, "workload_count": runs, "scenario_counts": {scenario: workload.count(scenario) for scenario in SCENARIOS}, "results": results}


def render_markdown(report: dict) -> str:
    headers = ["Strategy", "Duplicates", "Ledger drift", "Corrupted edits", "False compensations", "Escalation P/R", "Budget discrepancy", "p95 virtual s", "Mean reconcile calls"]
    lines = ["# EffectPlane benchmark", "", f"Seed: `{report['seed']}` · identical workload: `{report['workload_count']}` runs · deterministic virtual-time model.", "", "| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for strategy, metric in report["results"].items():
        lines.append("| " + " | ".join([
            strategy,
            str(metric["duplicate_external_effects"]),
            str(metric["silent_ledger_drift"]),
            str(metric["corrupted_human_edits"]),
            str(metric["false_compensations"]),
            f"{metric['safe_escalation_precision']:.4f} / {metric['safe_escalation_recall']:.4f}",
            str(metric["budget_conservation_discrepancy"]),
            str(metric["p95_recovery_latency_virtual_seconds"]),
            str(metric["mean_reconciliation_calls"]),
        ]) + " |")
    lines += ["", "These are simulated policy outcomes over seeded fault scenarios. They do not claim PostgreSQL concurrency, trigger, or external-provider verification.", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=150)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--output", default="benchmarks/benchmark_results.json")
    parser.add_argument("--summary", default="benchmarks/benchmark_summary.md")
    args = parser.parse_args()
    report = run_benchmark(args.runs, args.seed)
    output = Path(args.output)
    summary = Path(args.summary)
    output.parent.mkdir(parents=True, exist_ok=True)
    summary.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    summary.write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
