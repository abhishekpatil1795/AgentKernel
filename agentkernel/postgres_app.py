"""Loopback PostgreSQL service entry point for the local Compose stack."""

import os

from .api import create_app
from .postgres import PostgresStore

app = create_app(
    PostgresStore(os.environ["DATABASE_URL"], testing=True),
    hosted_origin="http://localhost:8000",
)
