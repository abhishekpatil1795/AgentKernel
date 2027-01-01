"""SQLite repository. All correctness-sensitive writes use BEGIN IMMEDIATE."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


def id_() -> str:
    return uuid.uuid4().hex


def canonical(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def hash_(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class DomainError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)


def get_db() -> str:
    return os.getenv("AGENTKERNEL_DB", "data/agentkernel.db")


class Store:
    def __init__(self, path: str | None = None):
        self.path = path or get_db()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def initialize(self) -> None:
        with self.read() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
                raise RuntimeError("Unsupported database schema version")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(Path(__file__).with_name("schema.sql").read_text())

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        db = self.connect()
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self.read() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise


def row(db: sqlite3.Connection, query: str, params: tuple = ()) -> sqlite3.Row:
    result = db.execute(query, params).fetchone()
    if result is None:
        raise DomainError(404, "Resource not found")
    return result


def rows(db: sqlite3.Connection, query: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in db.execute(query, params)]


def sign_head(tenant: str, seq: int, digest: str) -> str:
    key = os.environ.get("AUDIT_SIGNING_KEY", "")
    if len(key) < 32:
        raise RuntimeError("AUDIT_SIGNING_KEY must have at least 32 characters")
    return hmac.digest(key.encode(), canonical([tenant, seq, digest]).encode(), "sha256").hex()


def valid_head(db, tenant, seq, digest):
    head = db.execute("SELECT signature FROM audit_heads WHERE tenant_id=?", (tenant,)).fetchone()
    if not head:
        return not seq or not os.getenv("AUDIT_SIGNING_KEY")
    return bool(os.getenv("AUDIT_SIGNING_KEY")) and hmac.compare_digest(
        head["signature"], sign_head(tenant, seq, digest)
    )


def anchor(db, tenant, seq, prev, digest):
    if not valid_head(db, tenant, seq - 1, prev):
        raise DomainError(409, "Audit anchor mismatch or missing signing key")
    if os.getenv("AUDIT_SIGNING_KEY"):
        db.execute(
            """INSERT INTO audit_heads(tenant_id,signature) VALUES(?,?)
            ON CONFLICT(tenant_id) DO UPDATE SET signature=excluded.signature""",
            (tenant, sign_head(tenant, seq, digest)),
        )


def audit(
    db: sqlite3.Connection,
    tenant: str,
    kind: str,
    run_id: str | None = None,
    **details: Any,
) -> None:
    # The Postgres adapter serializes audit appends per tenant without a
    # session-level lock; SQLite already holds BEGIN IMMEDIATE at this point.
    if hasattr(db, "db"):
        db.execute("SELECT id FROM tenants WHERE id=? FOR UPDATE", (tenant,))
    previous = db.execute(
        "SELECT seq,hash FROM audit WHERE tenant_id=? ORDER BY seq DESC LIMIT 1",
        (tenant,),
    ).fetchone()
    seq, prev = (previous["seq"] + 1, previous["hash"]) if previous else (1, "0" * 64)
    timestamp = time.time()
    digest = hash_(
        {
            "tenant_id": tenant,
            "seq": seq,
            "kind": kind,
            "time": timestamp,
            "run_id": run_id,
            "details": details,
            "prev_hash": prev,
        }
    )
    anchor(db, tenant, seq, prev, digest)
    db.execute(
        "INSERT INTO audit VALUES (?,?,?,?,?,?,?,?)",
        (tenant, seq, kind, timestamp, run_id, canonical(details), prev, digest),
    )


def verify_audit(db: sqlite3.Connection, tenant: str) -> bool:
    i = 0
    prev = "0" * 64
    for i, r in enumerate(
        db.execute("SELECT * FROM audit WHERE tenant_id=? ORDER BY seq", (tenant,)), 1
    ):
        try:
            expected = hash_(
                {
                    "tenant_id": tenant,
                    "seq": i,
                    "kind": r["kind"],
                    "time": r["time"],
                    "run_id": r["run_id"],
                    "details": json.loads(r["details"]),
                    "prev_hash": prev,
                }
            )
        except (ValueError, TypeError):
            return False
        if r["seq"] != i or r["prev_hash"] != prev or r["hash"] != expected:
            return False
        prev = r["hash"]
    return valid_head(db, tenant, i, prev)
