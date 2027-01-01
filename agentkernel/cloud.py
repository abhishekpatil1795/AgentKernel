"""Explicit hosted demo entrypoint. Never imports a permissive local bind profile."""

import os
from urllib.parse import urlsplit

from .api import create_app
from .postgres import PostgresStore

origin = os.environ["RENDER_EXTERNAL_URL"].rstrip("/")
parsed = urlsplit(origin)
if (
    parsed.scheme != "https"
    or not parsed.hostname
    or not parsed.hostname.endswith(".onrender.com")
    or parsed.path
    or parsed.query
    or parsed.fragment
    or parsed.username
    or parsed.port
):
    raise RuntimeError("Expected exact HTTPS Render origin")
app = create_app(PostgresStore(os.environ["DATABASE_URL"]), hosted_origin=origin)
