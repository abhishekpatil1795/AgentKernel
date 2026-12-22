# Local operations runbook

This is an operator checklist for the single-host development/demo profile, not an on-call SLA or validated production procedure. Exact application entry points and configuration names are in the repository README. Prefer those documented commands over inventing deployment flags.

## Before startup

- Create an isolated local working directory and, if supported by the local install instructions, a virtual environment.
- Install the application's declared dependencies using the README. Use one supported Python version and verify it with `python --version` (`py --version` is an alternative on Windows).
- Choose a database file on local storage, accessible by every intended local API/worker process. Do not point at parallel copies of the same initial database.
- Keep the API on loopback. Do not place real secrets or personal data in fixtures. Protect the database, its journal/WAL files, configuration and process outputs.
- Start API and worker(s) using the same environment, database path and code revision. On Windows, run each documented command in its own PowerShell window with the same configuration; on Linux/macOS use separate terminals.
- Confirm the documented API health/status endpoint and a tenant-scoped authenticated request. FastAPI commonly serves its interactive API at `/docs` when enabled. Ensure a deliberately unauthorized request fails.
- Inspect a sample run with an already registered permitted action; confirm persistent task transitions and corresponding audit evidence.

## Run submitted but not progressing

**Detect:** Status/history persists but an expected task has no progress.

1. Confirm workers are alive, using the same local database file as the API (absolute resolved paths are useful).
2. Inspect required predecessor states; a blocked task is not necessarily runnable.
3. Inspect policy, approval and credit outcomes. Waiting for authorization or being denied is expected and must not be bypassed by direct SQL.
4. Check for active vs expired lease, scheduler errors, database lock contention, filesystem permissions or insufficient disk space.
5. Restore a trusted worker process using the README and monitor recovery.

**Do not:** Reset task states manually, edit old version rows, bypass a pending approval, or delete journal/WAL files to "fix" a lock.

## Controlled worker-crash drill

Use demo data and a disposable database.

1. Start at least two workers. Submit a workflow whose task stays in execution long enough to observe a claim or use the documented test fixture.
2. Identify and record the owning worker and the lease/ownership epoch from application evidence.
3. Interrupt the process during execution. On POSIX use a deliberately selected PID; on Windows choose the correct process with Task Manager or PowerShell. Do not terminate unrelated workers or random systems.
4. Observe a quiet period while ownership remains authoritative. Wait longer than the configured lease plus polling interval.
5. Confirm another worker can claim recoverable work. Compare the old and new ownership epochs.
6. Use a test exercising a stale epoch to verify it cannot commit. A dead process alone does not prove stale-worker fencing.
7. Check run status, audit trail, credit records and simulated ledger uniqueness after recovery.

**Recovery expectation:** Under healthy local storage and a live worker, eligible work is recoverable after lease expiration. A surviving process may compute the same logical action again, but must not multiply the protected local effect. No guarantee of hard recovery time or remote-effect exactly-once behavior.

## Budget or approval blocks execution

- Review the affected run limit and tenant aggregate reservation/settlement state; credits are synthetic.
- For approvals, inspect the exact tenant/run/task and action details. Route the decision to a distinct authorized approver using the supported API/UI.
- Never increase limits, approve, or directly alter state as a hidden workaround. If a new limit or corrected action is necessary, use an authorized, documented operation; a changed action requires new authorization.
- A rejection or policy denial is an expected governed outcome. Record it and inspect dependent tasks.
- If a budget remains reserved unexpectedly after terminal work or recovery, preserve the database and report the invariant violation; avoid issuing manual untracked refunds.

## Cancellation drill

- Choose a test run with active work and capture the authoritative task status.
- Issue cancellation through an authorized API/UI request.
- Inspect later task status, budget state, history and ledger. Already-committed effects may remain. New effects admitted after cancellation are forbidden by the design contract.
- Verify the competing completion using a deterministic race test; eyeballing a UI alone cannot establish absence of races.

## Suspected authorization or audit inconsistency

1. Stop affected demo workers and restrict API access if a cross-tenant disclosure, unexpected effect or inconsistent chain appears.
2. Preserve a consistent copy of the database and relevant process/test output. Do not rehash, delete or edit evidence to repair it.
3. Identify affected principal, tenant, run/task, action digest, ownership epoch and event IDs. Avoid disclosing credentials and payload contents in reports.
4. Reproduce using non-sensitive fixtures in a separate environment.
5. Fix the violated invariant and add a targeted regression test before restarting untrusted workloads.

A hash chain does not establish the integrity of a store controlled by the suspected attacker. If the local operator is compromised, treat the host and evidence as untrusted.

## SQLite diagnostics and backup

SQLite is a single local store; an ordinary file copy during active WAL transactions may miss committed changes. Use the standard SQLite backup interface under appropriate operational controls, or a verified quiesced offline-copy procedure. Do not discard WAL/journal files.

Inspect a disposable/read-authorized database using standard-library Python:

```sh
python -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print('journal_mode', c.execute('PRAGMA journal_mode').fetchone()); print('quick_check', c.execute('PRAGMA quick_check').fetchone()); c.close()" PATH_TO_EXISTING_DB
```

Be certain the path exists before opening; Python SQLite may create a new file for a wrong path. The check characterizes database structural consistency, not tenant security or audit validity.

Create a consistent backup at a new, access-controlled path using Python's backup interface (replace both placeholders; never overwrite the live database):

```sh
python -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()" PATH_TO_EXISTING_DB PATH_TO_NEW_BACKUP
```

Guardrails:
- Confirm source exists and is the correct database; verify backup destination is new and distinct. Avoid credential disclosure.
- Prefer stopping writers for an easy-to-reason-about development snapshot. A running system's backup can contain legitimately in-progress tasks/leases.
- Verify restore to a separate location using an isolated API and workers, not the live path. Check schema, definitions, tenant access, ledger and history, and whether recovered work conforms to the documented restart semantics.
- Treat restoring an older database as losing later state. It cannot undo real external effects; this matters before future integrations.
- Do not weaken SQLite locking/durability settings to hide contention. Diagnose write transaction length, polling rate, worker count and storage behavior first.

## Change and performance management

Before upgrading code, retain a consistent backup and document schema/version compatibility. Exercise the clean startup, security, concurrency, crash and replay acceptance cases with disposable data. Rollback may require restoring prior data and losing newer writes; confirm before replacing any real state.

For benchmarks record machine/OS, Python and dependencies, storage path/type, DB settings, workers, workflow graph, provider mock behavior, input size, warmup, run count/duration, throughput/latency units, errors, and test revision. Compare like-for-like conditions; mock-provider local timings are not production model throughput. Inspect correctness after load, not just completions per second.
