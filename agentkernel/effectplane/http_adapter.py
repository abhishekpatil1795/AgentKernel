"""Allow-listed HTTP adapter for approved, fixed Effect Contract handlers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import quote, urlsplit

import httpx

from .dispatcher import ExternalResponse, NotDispatchedError
from .reconciler import LookupResult


@dataclass(frozen=True)
class HttpxRoute:
    method: str
    path: str
    authoritative_404: bool = False

    def __post_init__(self):
        if self.method.upper() not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError("Unsupported EffectPlane HTTP method")
        if (
            not self.path.startswith("/")
            or self.path.startswith("//")
            or "?" in self.path
            or "#" in self.path
        ):
            raise ValueError(
                "EffectPlane route must be a fixed absolute path without query or fragment"
            )


class HttpxEffectAdapter:
    """Resolve only startup-configured handler names to one allow-listed HTTPS host."""

    def __init__(
        self,
        base_url: str,
        routes: Mapping[str, HttpxRoute],
        *,
        allowed_hosts: set[str],
        timeout_seconds: float = 10,
    ):
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "EffectPlane adapter base URL must be an HTTPS origin without credentials or query"
            )
        if parsed.hostname.lower() not in {host.lower() for host in allowed_hosts}:
            raise ValueError("EffectPlane adapter host is not allow-listed")
        if timeout_seconds <= 0 or timeout_seconds > 60:
            raise ValueError("timeout_seconds must be between 0 and 60")
        self.base_url = base_url.rstrip("/")
        self.host = parsed.hostname.lower()
        self.routes = dict(routes)
        self.client = httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=min(timeout_seconds, 3)),
            follow_redirects=False,
            trust_env=False,
        )

    def close(self) -> None:
        self.client.close()

    def _route(self, handler: str) -> HttpxRoute:
        try:
            return self.routes[handler]
        except KeyError as exc:
            raise NotDispatchedError(
                f"No approved HTTP route for Effect Contract handler {handler}"
            ) from exc

    def _path(self, route: HttpxRoute, target_resource_id: str) -> str:
        return route.path.replace("{target}", quote(target_resource_id, safe=""))

    def _request(
        self,
        *,
        handler: str,
        tenant_id: str,
        target_resource_id: str,
        args: Mapping[str, Any] | None,
        idempotency_key: str | None,
        if_match: str | None,
    ) -> httpx.Response:
        route = self._route(handler)
        headers = {"X-Tenant-ID": tenant_id, "Accept": "application/json"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if if_match:
            headers["If-Match"] = if_match
        response = self.client.request(
            route.method.upper(),
            self.base_url + self._path(route, target_resource_id),
            headers=headers,
            json=dict(args) if args is not None and route.method.upper() != "GET" else None,
        )
        parsed = urlsplit(str(response.request.url))
        if (
            parsed.scheme != "https"
            or parsed.hostname is None
            or parsed.hostname.lower() != self.host
        ):
            raise ValueError("EffectPlane HTTP request escaped its configured origin")
        return response

    @staticmethod
    def _response(response: httpx.Response) -> ExternalResponse:
        evidence: dict[str, Any] = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                evidence = parsed
        except ValueError:
            evidence = {}
        return ExternalResponse(
            response.status_code, response.content, dict(response.headers), evidence
        )

    def send(
        self,
        *,
        tenant_id: str,
        tool_name: str,
        target_resource_id: str,
        args: Mapping[str, Any],
        idempotency_key: str | None,
        if_match: str | None,
    ) -> ExternalResponse:
        return self._response(
            self._request(
                handler=tool_name,
                tenant_id=tenant_id,
                target_resource_id=target_resource_id,
                args=args,
                idempotency_key=idempotency_key,
                if_match=if_match,
            )
        )

    def lookup(
        self,
        *,
        handler: str,
        tenant_id: str,
        target_resource_id: str,
        args: Mapping[str, Any],
    ) -> LookupResult:
        route = self._route(handler)
        response = self._request(
            handler=handler,
            tenant_id=tenant_id,
            target_resource_id=target_resource_id,
            args=args,
            idempotency_key=None,
            if_match=None,
        )
        normalized = self._response(response)
        if response.status_code == 404:
            return LookupResult(
                False if route.authoritative_404 else None,
                route.authoritative_404,
                normalized.evidence or {},
                normalized,
            )
        if 200 <= response.status_code < 300:
            return LookupResult(True, True, normalized.evidence or {}, normalized)
        return LookupResult(None, False, normalized.evidence or {}, normalized)

    def compensate(
        self,
        *,
        tenant_id: str,
        handler: str,
        target_resource_id: str,
        args: Mapping[str, Any],
        if_match: str,
    ) -> ExternalResponse:
        return self._response(
            self._request(
                handler=handler,
                tenant_id=tenant_id,
                target_resource_id=target_resource_id,
                args=args,
                idempotency_key=None,
                if_match=if_match,
            )
        )
