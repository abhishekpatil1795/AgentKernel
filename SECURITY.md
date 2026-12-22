# Security

This project is a local reference implementation, not certified enterprise infrastructure. Do not expose it on public interfaces, connect real payment systems, use production secrets or run arbitrary untrusted code.

Read [the threat model](docs/threat-model.md). A simulated ledger write is a SQLite transaction, not a live finance operation. All provider output is synthetic. Be explicit when reporting security findings: reproduce with a temporary local database, state the affected route or invariant, and avoid including credentials or private data. Do not test systems you do not own or have permission to test.
