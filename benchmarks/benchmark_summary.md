# EffectPlane benchmark

Seed: `17` · identical workload: `150` runs · deterministic virtual-time model.

| Strategy | Duplicates | Ledger drift | Corrupted edits | False compensations | Escalation P/R | Budget discrepancy | p95 virtual s | Mean reconcile calls |
|---|---|---|---|---|---|---|---|---|
| naive_retry | 71 | 71 | 26 | 58 | 0.0000 / 0.0000 | 71 | 1.0 | 0.6133 |
| lease_only | 71 | 71 | 26 | 26 | 0.0000 / 0.0000 | 71 | 1.5 | 0.7867 |
| agentkernel_effectplane | 0 | 0 | 0 | 0 | 1.0000 / 1.0000 | 0 | 3.0 | 1.0 |

These are simulated policy outcomes over seeded fault scenarios. They do not claim PostgreSQL concurrency, trigger, or external-provider verification.
