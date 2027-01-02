"""Local HTTP request boundary; no external network dependencies."""

import asyncio

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

MAX_BODY = 160_000
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def problem(scope, status, title):
    return JSONResponse(
        {
            "title": title,
            "status": status,
            "request_id": scope.get("state", {}).get("request_id"),
        },
        status_code=status,
        media_type="application/problem+json",
    )


class BoundedBody:
    """Bound actual bytes before JSON parsing; replay only accepted body."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in WRITE_METHODS:
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        length = headers.get("content-length")
        if (
            length is None
            or not length.isascii()
            or not length.isdecimal()
            or len(length) > 10
            or int(length) > MAX_BODY
        ):
            return await problem(scope, 413, "Request body too large or missing Content-Length")(
                scope, receive, send
            )
        # Reject ambiguous framing instead of trusting a proxy or client claim.
        if (
            len(headers.getlist("content-length")) != 1
            or headers.get("transfer-encoding") is not None
        ):
            return await problem(scope, 400, "Ambiguous request framing")(scope, receive, send)
        body = bytearray()
        try:
            async with asyncio.timeout(10):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    part = message.get("body", b"")
                    if len(body) + len(part) > MAX_BODY:
                        return await problem(scope, 413, "Request body too large")(
                            scope, receive, send
                        )
                    body.extend(part)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            return await problem(scope, 408, "Request body timed out")(scope, receive, send)
        if len(body) != int(length):
            return await problem(scope, 400, "Content-Length does not match body")(
                scope, receive, send
            )
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)
