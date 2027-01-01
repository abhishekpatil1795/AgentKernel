"""Postgres persistence adapter for the isolated hosted demo profile.

A transaction-scoped advisory lock serializes all kernel writers, matching the
SQLite BEGIN IMMEDIATE correctness contract. This is deliberately not a
high-throughput distributed scheduler.
"""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from psycopg import IntegrityError, connect, sql
from psycopg.conninfo import conninfo_to_dict


class Row:
    def __init__(self, keys, values):
        self._keys = keys
        self._values = values

    def keys(self):
        return self._keys

    def __getitem__(self, key):
        return self._values[key] if isinstance(key, int) else self._values[self._keys.index(key)]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


def row_factory(cursor):
    keys = tuple(c.name for c in cursor.description) if cursor.description else ()
    return lambda values: Row(keys, values)


class Connection:
    def __init__(self, db):
        self.db = db

    def execute(self, query, params=()):
        # Only internal, parameterized SQL passes through this adapter.
        if query == "BEGIN":
            query = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
        query = (
            query.replace("?", "%s")
            .replace("AS 'limit'", 'AS "limit"')
            .replace("version=version+1", "version=policies.version+1")
        )
        try:
            return self.db.execute(query, params, prepare=False)
        except IntegrityError as exc:
            raise sqlite3.IntegrityError("database constraint rejected operation") from exc


class PostgresStore:
    hosted = True

    def __init__(self, dsn, *, schema="public", testing=False):
        if not dsn:
            raise RuntimeError("DATABASE_URL is required")
        if not testing and (
            schema != "public"
            or conninfo_to_dict(dsn).get("sslmode") not in {"require", "verify-ca", "verify-full"}
        ):
            raise RuntimeError("A TLS-enabled database connection is required")
        self.dsn = dsn
        self.schema = schema
        self.testing = testing

    @contextmanager
    def _connect(self):
        options = {
            "connect_timeout": 10,
            "autocommit": True,
            "row_factory": row_factory,
            "prepare_threshold": None,
        }
        with connect(self.dsn, **options) as raw:
            with raw.transaction():
                raw.execute(
                    sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(
                        sql.Identifier(self.schema)
                    )
                )
                raw.execute("SET LOCAL statement_timeout = '10s'")
                raw.execute("SET LOCAL lock_timeout = '5s'")
                yield raw

    @contextmanager
    def read(self):
        with self._connect() as raw:
            raw.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")

            # Existing API requests explicitly begin snapshots. This context already has one.
            class ReadConnection(Connection):
                def execute(self, query, params=()):
                    if query == "BEGIN":
                        return None
                    return super().execute(query, params)

            yield ReadConnection(raw)

    @contextmanager
    def tx(self):
        with self._connect() as raw:
            raw.execute("SELECT pg_advisory_xact_lock(781644012)")
            yield Connection(raw)

    def initialize(self):
        with self._connect() as raw:
            raw.execute("SELECT pg_advisory_xact_lock(781644012)")
            raw.execute(
                Path(__file__).with_name("schema-postgres.sql").read_text(),
                prepare=False,
            )
            raw.execute("""CREATE TABLE IF NOT EXISTS effectplane_schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )""")
            migration_dir = Path(__file__).with_name("migrations")
            for migration in sorted(migration_dir.glob("*.sql")):
                version = migration.name
                applied = raw.execute(
                    "SELECT 1 FROM effectplane_schema_migrations WHERE version=%s",
                    (version,),
                ).fetchone()
                if applied:
                    continue
                raw.execute(migration.read_text(encoding="utf-8"), prepare=False)
                raw.execute(
                    "INSERT INTO effectplane_schema_migrations(version) VALUES (%s)",
                    (version,),
                )
