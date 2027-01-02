"""FastAPI control plane. Local trusted deployment; bind to loopback by default."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from ipaddress import ip_address, ip_network
from pathlib import Path
from time import time as rate_time
from uuid import UUID, uuid4, uuid5

import httpx
from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .agents import LoopRequest, Preference, memory, registry, remember
from .auth import (
    Principal,
    accept_invitation,
    create_api_key,
    invite,
    login,
    logout,
    owner,
    register,
    resolve,
    revoke_api_key,
    session,
)
from .contracts import (
    AcceptInvitation,
    Agent,
    Budget,
    Credentials,
    Member,
    Policy,
    RunRequest,
    Workflow,
)
from .kernel import (
    cancel,
    create_agent,
    create_workflow,
    decide,
    decoded,
    detail,
    public_run,
    set_policy,
    submit,
)
from .postgres import PostgresStore
from .refunds import RefundDecisionBody, RefundRequestBody
from .security import WRITE_METHODS, BoundedBody
from .store import DomainError, Store, audit, row, rows, verify_audit


def client_address(peer: str, forwarded: str) -> str:
    networks = [
        ip_network(value.strip())
        for value in os.getenv("TRUSTED_PROXY_CIDRS", "").split(",")
        if value.strip()
    ]
    if not networks:
        return peer
    try:
        address = ip_address(peer)
        for hop in reversed(forwarded.split(",")):
            if not any(address in network for network in networks):
                break
            address = ip_address(hop.strip())
        return str(address)
    except ValueError:
        return peer


def create_app(
    store: Store | PostgresStore | None = None, *, hosted_origin: str | None = None
) -> FastAPI:
    s = store or Store()
    effect_runtime = None
    effect_adapter = None
    refund_service = None

    @asynccontextmanager
    async def lifespan(_):
        s.initialize()
        if not hosted_origin:
            yield
            return
        if os.getenv("AGENTKERNEL_EXTERNAL_WORKERS") == "true":
            yield
            return
        from .cloud_worker import start_worker

        stop, thread = start_worker(s, effect_runtime=effect_runtime, refund_service=refund_service)
        try:
            yield
        finally:
            stop.set()
            thread.join(timeout=12)
            if effect_adapter is not None:
                effect_adapter.close()

    app = FastAPI(
        title="AgentKernel",
        version="0.3.0",
        description="Governed refund requests and workflow execution. Stripe test mode only.",
        lifespan=lifespan,
    )
    app.state.store = s
    app.add_middleware(BoundedBody)
    # testserver is reserved for explicit injected test stores.
    allowed_hosts = ["localhost", "127.0.0.1"] + (["testserver"] if store is not None else [])
    if hosted_origin:
        from urllib.parse import urlsplit

        hostname = urlsplit(hosted_origin).hostname
        if not hostname:
            raise ValueError("Hosted origin requires a hostname")
        allowed_hosts = [hostname]
        if os.getenv("AGENTKERNEL_EXTERNAL_WORKERS") == "true":
            allowed_hosts.append("api")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts, www_redirect=False)
    prefix = "/api/v1"

    def rate_limit(digest: str, maximum: int, message: str) -> None:
        # Store admitted events in a shared rolling window. Kernel writers already
        # serialize the cleanup, count and insert in one transaction.
        with s.tx() as db:
            now = rate_time()
            db.execute("DELETE FROM rate_limit_events WHERE occurred_at<=?", (now - 60,))
            hits = db.execute(
                "SELECT count(*) AS hits FROM rate_limit_events WHERE digest=?",
                (digest,),
            ).fetchone()
            if hits["hits"] >= maximum:
                raise DomainError(429, message)
            db.execute(
                "INSERT INTO rate_limit_events(digest,occurred_at) VALUES (?,?)",
                (digest, now),
            )

    def auth_limit(request: Request) -> None:
        client = request.client.host if request.client else "local"
        client = client_address(client, request.headers.get("x-forwarded-for", ""))
        digest = hashlib.sha256(("auth-rate:" + client).encode()).hexdigest()
        rate_limit(digest, 30, "Too many authentication attempts")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        request.state.request_id = uuid4().hex
        origin = request.headers.get("origin")
        if (
            request.method in WRITE_METHODS
            and origin is not None
            and origin.lower()
            != (
                hosted_origin or f"{request.url.scheme}://{request.headers.get('host', '')}"
            ).lower()
        ):
            response = JSONResponse(
                {"title": "Cross-origin write rejected", "status": 403}, status_code=403
            )
        elif request.method == "POST" and request.url.path.rstrip("/") in {
            prefix + "/auth/login",
            prefix + "/auth/register",
            prefix + "/auth/accept",
        }:
            try:
                from starlette.concurrency import run_in_threadpool

                await run_in_threadpool(auth_limit, request)
            except DomainError as exc:
                logging.getLogger("agentkernel.security").warning(
                    "Authentication rate limit reached"
                )
                response = JSONResponse(
                    {"title": exc.message, "status": 429},
                    status_code=429,
                    headers={"Retry-After": "60"},
                )
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        if hosted_origin:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        if request.url.path != "/docs" and request.url.path != "/redoc":
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            )
        return response

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError):
        headers = {"Retry-After": "60"} if exc.status == 429 else None
        return JSONResponse(
            {
                "type": "about:blank",
                "title": exc.message,
                "status": exc.status,
                "instance": request.url.path,
                "request_id": request.state.request_id,
            },
            status_code=exc.status,
            media_type="application/problem+json",
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Locations under arbitrary dictionaries and unknown keys are untrusted.
        errors = [
            {
                "field": str(e["loc"][0])
                if e["loc"] and e["loc"][0] in {"body", "header", "path", "query"}
                else "request",
                "type": e["type"],
            }
            for e in exc.errors()[:30]
        ]
        return JSONResponse(
            {
                "type": "about:blank",
                "title": "Request validation failed",
                "status": 422,
                "request_id": request.state.request_id,
                "errors": errors,
            },
            status_code=422,
            media_type="application/problem+json",
        )

    def principal(request: Request, authorization: str | None = Header(default=None)) -> Principal:
        if not authorization and request.cookies.get("ak_session"):
            if request.method in WRITE_METHODS and not request.headers.get("origin"):
                raise DomainError(403, "Cookie writes require a same-origin browser")
            identity = resolve(s, request.cookies["ak_session"])
            if identity.api_key:
                raise DomainError(401, "Browser session required")
            return identity
        if not authorization or not authorization.startswith("Bearer "):
            raise DomainError(401, "Bearer token required")
        token = authorization[7:]
        p = resolve(s, token)
        if p.api_key:
            digest = hashlib.sha256(token.encode()).hexdigest()
            rate_limit(digest, 120, "API key rate limit")
            path = request.url.path.removeprefix(prefix)
            from .auth import key_permitted

            if not key_permitted(request.method, path, p.scopes):
                raise DomainError(403, "API key scope does not allow this operation")
        return p

    P = Depends(principal)
    if isinstance(s, PostgresStore):
        from .effectplane.api import create_effectplane_router
        from .effectplane.ledger import PostgresEffectLedger
        from .effectplane.runtime import (
            WorkflowEffectRuntime,
            configured_http_adapter_from_env,
        )

        effect_ledger = PostgresEffectLedger(s.dsn, schema=s.schema, testing=s.testing)
        effect_adapter = configured_http_adapter_from_env()
        effect_runtime = WorkflowEffectRuntime(effect_ledger, effect_adapter)
        from .refund_stripe import StripeTestMode
        from .refunds import RefundService
        from .stripe_webhooks import verify_event

        refund_service = RefundService.from_env(s.dsn, schema=s.schema)
        external_workers = os.getenv("AGENTKERNEL_EXTERNAL_WORKERS") == "true"

        def public_refund(item):
            return {name: value for name, value in item.items() if name != "provider_binding"}

        app.state.refund_service = refund_service

        @app.post(prefix + "/stripe/webhook")
        async def stripe_webhook(request: Request):
            raw = await request.body()
            try:
                tenant = json.loads(raw)["data"]["object"]["metadata"]["agentkernel_tenant"]
                secret = json.loads(os.getenv("STRIPE_WEBHOOK_SECRETS") or "{}")[tenant]
                event = verify_event(raw, request.headers.get("stripe-signature"), secret)
            except (KeyError, ValueError, TypeError, AttributeError) as exc:
                raise DomainError(401, "Invalid Stripe webhook authentication") from exc
            if event.get("livemode") is not False or event["type"] not in {
                "refund.created",
                "refund.updated",
                "refund.failed",
            }:
                raise DomainError(422, "Unsupported test event")
            status = event["data"]["object"].get("status")
            if status not in {
                "succeeded",
                "failed",
                "canceled",
                "pending",
                "requires_action",
            } or (event["type"] == "refund.failed" and status != "failed"):
                raise DomainError(422, "Invalid refund status")
            from starlette.concurrency import run_in_threadpool

            try:
                await run_in_threadpool(refund_service.apply_webhook, event, raw)
            except ValueError as exc:
                raise DomainError(422, "Stripe refund evidence does not match the request") from exc
            with s.tx() as db:
                inserted = db.execute(
                    "INSERT INTO stripe_webhook_events(event_id,event_type,received_at) VALUES(?,?,?) ON CONFLICT(event_id) DO NOTHING",
                    (json.dumps([tenant, event["id"]]), event["type"], time.time()),
                ).rowcount
            return {"received": True, "duplicate": inserted == 0}

        app.state.effectplane_ledger = effect_ledger
        app.state.effectplane_runtime = effect_runtime
        app.include_router(
            create_effectplane_router(
                effect_ledger,
                principal,
                webhook_secrets=json.loads(os.getenv("EFFECTPLANE_WEBHOOK_SECRETS") or "{}"),
                reconciler=effect_runtime.reconciler(),
            )
        )

        @app.post(prefix + "/refunds", status_code=201)
        def refund_create(data: RefundRequestBody, request: Request, p: Principal = P):
            if p.role != "owner":
                raise DomainError(403, "Owner role required")
            idempotency_key = request.headers.get("idempotency-key", "")
            if not idempotency_key or len(idempotency_key) > 200:
                raise DomainError(400, "Idempotency-Key header required (1 to 200 characters)")
            request_id = str(
                uuid5(
                    UUID("b716c5e0-4ed9-4c7a-8311-5f2596df1682"),
                    p.tenant_id + ":" + idempotency_key,
                )
            )
            try:
                item = refund_service.request(
                    p.tenant_id,
                    data.payment_id,
                    data.amount,
                    request_id,
                    data.reason,
                    requester=p.user_id,
                )
                return public_refund(item)
            except ValueError as exc:
                raise DomainError(422, str(exc)) from exc
            except httpx.HTTPError as exc:
                raise DomainError(
                    503,
                    "Test payment provider unavailable. Reuse the same idempotency key.",
                ) from exc

        @app.get(prefix + "/refunds")
        def refund_list(p: Principal = P):
            with refund_service._tx() as db:
                return [
                    public_refund(item)
                    for item in db.execute(
                        "SELECT * FROM refund_requests WHERE tenant_id=%s ORDER BY created_at DESC LIMIT 500",
                        (p.tenant_id,),
                    ).fetchall()
                ]

        @app.get(prefix + "/refunds/config")
        def refund_config(p: Principal = P):
            return {
                "provider": "stripe_test"
                if isinstance(refund_service.provider, StripeTestMode)
                else "local_fake",
                "mode": "test_only",
                "daily_limit_cents": refund_service.daily_limit,
            }

        @app.get(prefix + "/refunds/spending")
        def refund_spending(p: Principal = P):
            with refund_service._tx() as db:
                totals = db.execute(
                    """SELECT COALESCE(sum(amount) FILTER (WHERE status='REFUNDED'),0) AS refunded,
                    COALESCE(sum(amount) FILTER (WHERE status NOT IN ('REFUNDED','FAILED','REJECTED')),0) AS reserved
                    FROM refund_requests WHERE tenant_id=%s AND (created_at AT TIME ZONE 'UTC')::date=
                    (now() AT TIME ZONE 'UTC')::date""",
                    (p.tenant_id,),
                ).fetchone()
            return {
                **totals,
                "limit": refund_service.daily_limit,
                "currency": "USD",
                "basis": "UTC request date",
            }

        @app.get(prefix + "/refunds/{request_id}")
        def refund_status(request_id: UUID, p: Principal = P):
            with refund_service._tx() as db:
                item = db.execute(
                    "SELECT * FROM refund_requests WHERE tenant_id=%s AND request_id=%s",
                    (p.tenant_id, request_id),
                ).fetchone()
                if not item:
                    raise DomainError(404, "Refund request not found")
                return public_refund(item)

        @app.get(prefix + "/refunds/{request_id}/audit")
        def refund_audit(request_id: UUID, p: Principal = P):
            with refund_service._tx() as db:
                return [
                    dict(item)
                    for item in db.execute(
                        "SELECT seq,event,details,created_at FROM refund_audit WHERE tenant_id=%s AND request_id=%s ORDER BY seq",
                        (p.tenant_id, request_id),
                    ).fetchall()
                ]

        @app.post(prefix + "/refunds/{request_id}/decision")
        def refund_decision(request_id: UUID, data: RefundDecisionBody, p: Principal = P):
            if p.role != "approver":
                raise DomainError(403, "Approver role required")
            try:
                item = refund_service.approve_and_refund(
                    p.tenant_id,
                    str(request_id),
                    p.user_id,
                    approved=data.approved,
                    dispatch=not external_workers,
                )
                return public_refund(item)
            except PermissionError as exc:
                raise DomainError(403, "Independent approver required") from exc
            except KeyError as exc:
                raise DomainError(404, "Refund request not found") from exc

    @app.post(prefix + "/auth/register", status_code=201)
    def register_route(data: Credentials, request: Request):
        return register(s, data.organization, data.username, data.password)

    @app.post(prefix + "/auth/login")
    def login_route(data: Credentials, request: Request):
        try:
            account = json.dumps([data.organization.casefold(), data.username.casefold()])
            digest = hashlib.sha256(("account:" + account).encode()).hexdigest()
            rate_limit(digest, 30, "Too many authentication attempts")
            return login(s, data.organization, data.username, data.password)
        except DomainError as exc:
            if exc.status == 401:
                logging.getLogger("agentkernel.security").warning("Authentication failed")
            raise

    @app.get(prefix + "/auth/oidc/start")
    def oidc_start():
        issuer = os.getenv("OIDC_ISSUER", "").rstrip("/")
        client_id = os.getenv("OIDC_CLIENT_ID", "")
        redirect_uri = os.getenv("OIDC_REDIRECT_URI", "")
        if not issuer or not client_id or not redirect_uri:
            raise DomainError(503, "OIDC is not configured")
        try:
            from .oidc import discovery, start

            metadata = discovery(issuer, os.getenv("OIDC_DISCOVERY_URL") or None)
            url, state, private = start(issuer, client_id, redirect_uri, metadata)
        except Exception as exc:
            raise DomainError(503, "OIDC provider unavailable") from exc
        nonce, verifier = private.split(":", 1)
        with s.tx() as db:
            db.execute("DELETE FROM oidc_login_states WHERE expires_at<=?", (time.time(),))
            db.execute(
                "INSERT INTO oidc_login_states(state,nonce,verifier,issuer,metadata,expires_at) VALUES(?,?,?,?,?,?)",
                (
                    state,
                    nonce,
                    verifier,
                    issuer,
                    json.dumps(metadata),
                    time.time() + 300,
                ),
            )
        response = RedirectResponse(url, status_code=302)
        response.set_cookie(
            "ak_state",
            state,
            httponly=True,
            samesite="lax",
            max_age=300,
            secure=redirect_uri.startswith("https://"),
            path="/api/v1/auth/oidc",
        )
        return response

    @app.get(prefix + "/auth/oidc/callback")
    def oidc_callback(request: Request, code: str, state: str):
        from .oidc import browser_matches

        if not browser_matches(state, request.cookies.get("ak_state")):
            raise DomainError(401, "OIDC browser mismatch")
        with s.tx() as db:
            record = db.execute(
                "DELETE FROM oidc_login_states WHERE state=? AND expires_at>? RETURNING nonce,verifier,issuer,metadata",
                (state, time.time()),
            ).fetchone()
        if not record:
            raise DomainError(401, "OIDC state invalid or expired")
        try:
            nonce, verifier, issuer = (
                record["nonce"],
                record["verifier"],
                record["issuer"],
            )
            metadata = json.loads(record["metadata"])
            from .oidc import exchange

            claims = exchange(
                code,
                verifier,
                nonce,
                issuer,
                os.environ["OIDC_CLIENT_ID"],
                os.environ["OIDC_CLIENT_SECRET"],
                os.environ["OIDC_REDIRECT_URI"],
                metadata,
            )
            tenant_name = os.environ["OIDC_TENANT_NAME"].casefold()
            with s.read() as db:
                user = db.execute(
                    """SELECT u.* FROM users u JOIN tenants t ON t.id=u.tenant_id
                    JOIN oidc_identities i ON i.tenant_id=u.tenant_id AND i.user_id=u.id
                    WHERE t.name=? AND i.issuer=? AND i.subject=?""",
                    (tenant_name, issuer, claims["sub"]),
                ).fetchone()
            if not user:
                raise DomainError(403, "OIDC identity is not provisioned for this tenant")
            tenant_id = user["tenant_id"]
            with s.tx() as db:
                audit(db, tenant_id, "auth.oidc.login", actor=user["id"], issuer=issuer)
                result = session(db, Principal(tenant_id, user["id"], user["role"]))
            response = RedirectResponse("/", status_code=303)
            response.delete_cookie("ak_state", path="/api/v1/auth/oidc")
            response.set_cookie(
                "ak_session",
                result["token"],
                httponly=True,
                samesite="strict",
                secure=os.environ["OIDC_REDIRECT_URI"].startswith("https://"),
                max_age=43200,
            )
            return response
        except DomainError:
            raise
        except Exception as exc:
            logging.getLogger("agentkernel.oidc").warning(
                "OIDC callback failed (%s): %s", type(exc).__name__, str(exc)[:240]
            )
            raise DomainError(401, "OIDC login failed") from exc

    @app.post(prefix + "/auth/logout")
    def logout_route(
        request: Request,
        authorization: str | None = Header(default=None),
        p: Principal = P,
    ):
        token = authorization[7:] if authorization else request.cookies["ak_session"]
        response = JSONResponse(logout(s, token, p))
        if not authorization:
            response.delete_cookie("ak_session")
        return response

    @app.get(prefix + "/auth/session")
    def browser_session(p: Principal = P):
        return {"tenant_id": p.tenant_id, "user_id": p.user_id, "role": p.role}

    @app.post(prefix + "/members", status_code=201)
    def member_route(data: Member, p: Principal = P):
        return invite(s, p, data.username)

    @app.post(prefix + "/auth/accept", status_code=201)
    def accept_route(data: AcceptInvitation):
        return accept_invitation(s, data.invitation, data.password)

    @app.post(prefix + "/api-keys", status_code=201)
    def api_key_create(data: dict, p: Principal = P):
        if set(data) - {"name", "scopes", "ttl_seconds"}:
            raise DomainError(422, "Invalid API key fields")
        return create_api_key(
            s,
            p,
            str(data.get("name", "")),
            data.get("scopes", []),
            data.get("ttl_seconds", 86400),
        )

    @app.delete(prefix + "/api-keys/{key_id}")
    def api_key_revoke(key_id: str, p: Principal = P):
        return revoke_api_key(s, p, key_id)

    @app.get(prefix + "/agents")
    def agents(p: Principal = P):
        with s.read() as db:
            return [
                decoded(a, ("capabilities", "providers"))
                for a in rows(
                    db,
                    "SELECT id,name,version,capabilities,providers FROM agents WHERE tenant_id=? ORDER BY rowid DESC LIMIT 500",
                    (p.tenant_id,),
                )
            ]

    @app.post(prefix + "/agents", status_code=201)
    def agent_create(data: Agent, p: Principal = P):
        return create_agent(s, p, data)

    @app.get(prefix + "/workflows")
    def workflows(p: Principal = P):
        with s.read() as db:
            return [
                decoded(a, ("nodes",))
                for a in rows(
                    db,
                    "SELECT id,name,version,agent_id,nodes FROM workflows WHERE tenant_id=? ORDER BY rowid DESC LIMIT 500",
                    (p.tenant_id,),
                )
            ]

    @app.post(prefix + "/workflows", status_code=201)
    def workflow_create(data: Workflow, p: Principal = P):
        return create_workflow(s, p, data)

    @app.post(prefix + "/workflows/{wid}/runs", status_code=201)
    def create_run(
        wid: str,
        data: RunRequest,
        p: Principal = P,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ):
        return submit(s, p, wid, data, idempotency_key)

    @app.get(prefix + "/memory")
    def read_preference(p: Principal = P):
        with s.read() as db:
            return memory(db, p)

    @app.put(prefix + "/memory")
    def save_preference(data: Preference, p: Principal = P):
        return remember(s, p, data)

    @app.delete(prefix + "/memory")
    def forget_preference(p: Principal = P):
        return remember(s, p)

    @app.get(prefix + "/tools")
    def tool_registry(p: Principal = P):
        return registry()

    @app.post(prefix + "/agents/{agent_id}/runs", status_code=201)
    def start_agent(
        agent_id: str,
        data: LoopRequest,
        p: Principal = P,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ):
        return submit(s, p, agent_id, RunRequest(budget=data.budget), idempotency_key, data)

    @app.get(prefix + "/runs")
    def runs(p: Principal = P):
        with s.read() as db:
            return [
                public_run(r)
                for r in db.execute(
                    "SELECT * FROM runs WHERE tenant_id=? ORDER BY created_at DESC LIMIT 500",
                    (p.tenant_id,),
                )
            ]

    @app.get(prefix + "/runs/{rid}")
    def get_run(rid: str, p: Principal = P):
        with s.read() as db:
            db.execute("BEGIN")
            return detail(db, p.tenant_id, rid)

    @app.post(prefix + "/runs/{rid}/cancel")
    def cancel_run(rid: str, p: Principal = P):
        return cancel(s, p, rid)

    @app.get(prefix + "/runs/{rid}/replay")
    def replay(rid: str, p: Principal = P):
        with s.read() as db:
            db.execute("BEGIN")
            d = detail(db, p.tenant_id, rid)
            valid = verify_audit(db, p.tenant_id)
            if not valid:
                raise DomainError(409, "Audit chain does not verify; replay disabled")
            events = [
                decoded(a, ("details",))
                for a in rows(
                    db,
                    "SELECT seq,kind,time,run_id,details,prev_hash,hash FROM audit WHERE tenant_id=? AND run_id=? ORDER BY seq",
                    (p.tenant_id, rid),
                )
            ]
            return {
                "mode": "recorded-playback",
                "external_effects": False,
                "run": d,
                "events": events,
                "audit_chain_valid": valid,
            }

    @app.get(prefix + "/policies")
    def policies(p: Principal = P):
        with s.read() as db:
            return rows(
                db,
                "SELECT capability,effect,version FROM policies WHERE tenant_id=? ORDER BY capability",
                (p.tenant_id,),
            )

    @app.put(prefix + "/policies/{capability}")
    def policy_update(capability: str, data: Policy, p: Principal = P):
        return set_policy(s, p, capability, data.effect)

    @app.get(prefix + "/approvals")
    def approvals(p: Principal = P):
        with s.read() as db:
            return [
                decoded(x, ("args",))
                for x in rows(
                    db,
                    """SELECT a.id,a.run_id,a.step_key,a.status,a.expires_at,a.digest,a.policy_version,s.capability,s.args FROM approvals a JOIN steps s ON s.tenant_id=a.tenant_id AND s.run_id=a.run_id AND s.key=a.step_key WHERE a.tenant_id=? ORDER BY a.expires_at DESC LIMIT 500""",
                    (p.tenant_id,),
                )
            ]

    @app.post(prefix + "/approvals/{aid}/approve")
    def approve(aid: str, p: Principal = P):
        return decide(s, p, aid, True)

    @app.post(prefix + "/approvals/{aid}/reject")
    def reject(aid: str, p: Principal = P):
        return decide(s, p, aid, False)

    @app.get(prefix + "/budgets")
    def budgets(p: Principal = P):
        with s.read() as db:
            return dict(
                row(
                    db,
                    "SELECT budget AS 'limit',spent,reserved FROM tenants WHERE id=?",
                    (p.tenant_id,),
                )
            )

    @app.put(prefix + "/budgets")
    def budget_update(data: Budget, p: Principal = P):
        owner(p)
        with s.tx() as db:
            t = row(db, "SELECT spent,reserved FROM tenants WHERE id=?", (p.tenant_id,))
            if data.limit < t["spent"] + t["reserved"]:
                raise DomainError(409, "Limit is below spent and reserved credits")
            db.execute("UPDATE tenants SET budget=? WHERE id=?", (data.limit, p.tenant_id))
            audit(db, p.tenant_id, "budget.updated", limit=data.limit, actor=p.user_id)
            return {"limit": data.limit, "spent": t["spent"], "reserved": t["reserved"]}

    @app.get(prefix + "/audit-events")
    def audit_events(p: Principal = P):
        with s.read() as db:
            return [
                decoded(x, ("details",))
                for x in rows(
                    db,
                    "SELECT seq,kind,time,run_id,details,prev_hash,hash FROM audit WHERE tenant_id=? ORDER BY seq DESC LIMIT 500",
                    (p.tenant_id,),
                )
            ]

    @app.get(prefix + "/audit/verify")
    def audit_verify(p: Principal = P):
        with s.read() as db:
            return {"valid": verify_audit(db, p.tenant_id)}

    @app.get(prefix + "/workers")
    def workers(p: Principal = P):
        with s.read() as db:
            return [
                {
                    **x,
                    "status": "online" if time.time() - x["last_seen"] < 15 else "offline",
                }
                for x in rows(
                    db,
                    "SELECT id,last_seen FROM workers ORDER BY last_seen DESC LIMIT 100",
                )
            ]

    @app.get(prefix + "/dashboard")
    def dashboard(p: Principal = P):
        t = p.tenant_id
        with s.read() as db:
            db.execute("BEGIN")
            counts = {
                x["status"]: x["count"]
                for x in rows(
                    db,
                    "SELECT status,count(*) AS count FROM runs WHERE tenant_id=? GROUP BY status",
                    (t,),
                )
            }
            tenant = row(db, "SELECT budget,spent,reserved FROM tenants WHERE id=?", (t,))

            def count(query, params=(t,)):
                return db.execute(query, params).fetchone()[0]

            return {
                "agents": count("SELECT count(*) FROM agents WHERE tenant_id=?"),
                "running": counts.get("RUNNING", 0),
                "completed": counts.get("COMPLETED", 0),
                "failed": counts.get("FAILED", 0),
                "waiting": counts.get("WAITING_APPROVAL", 0),
                "workers": count(
                    "SELECT count(*) FROM workers WHERE last_seen>?",
                    (time.time() - 15,),
                ),
                "spent": tenant["spent"],
                "budget": tenant["budget"],
                "reserved": tenant["reserved"],
                "queued": counts.get("QUEUED", 0),
                "blocked": count(
                    "SELECT count(*) FROM audit WHERE tenant_id=? AND kind='policy.denied'"
                ),
            }

    @app.get(prefix + "/health/live")
    def live():
        return {"status": "ok"}

    @app.get(prefix + "/health/ready")
    def ready():
        with s.read() as db:
            db.execute("SELECT count(*) FROM tenants").fetchone()
        return {
            "status": "ready",
            "storage": "postgresql" if hosted_origin else "sqlite",
            "mode": "hosted-synthetic" if hosted_origin else "local-mock",
        }

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        return PlainTextResponse(
            "# HELP agentkernel_api_ready API process readiness.\n# TYPE agentkernel_api_ready gauge\nagentkernel_api_ready 1\n",
            media_type="text/plain; version=0.0.4",
        )

    @app.post("/internal/alerts", include_in_schema=False)
    async def alerts(request: Request):
        try:
            payload = await request.json()
        except Exception:
            raise DomainError(400, "Invalid alert payload")
        names = (
            [
                str(item.get("labels", {}).get("alertname", "unknown"))[:80]
                for item in payload.get("alerts", [])[:50]
                if isinstance(item, dict)
            ]
            if isinstance(payload, dict)
            else []
        )
        logging.getLogger("agentkernel.alerts").warning("Prometheus alert notification: %s", names)
        return {"received": len(names)}

    static = Path(__file__).with_name("static")
    app.mount("/static", StaticFiles(directory=static), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        if not hosted_origin:
            return FileResponse(static / "index.html")
        from fastapi.responses import HTMLResponse

        content = (static / "index.html").read_text(encoding="utf-8")
        content = (
            content.replace(
                "AgentKernel / Local reference implementation",
                "AgentKernel / Hosted synthetic demo",
            )
            .replace(
                "Connect to your organization's control plane.",
                "Use fictional data only. Never reuse a real password.",
            )
            .replace(
                "New here? Create a workspace to start configuring agent capabilities and workflows.",
                "Hosted portfolio demo: execution and finance effects are synthetic. Use fictional usernames and a unique demo password.",
            )
        )
        content = content.replace(
            'data-effectplane-enabled="false"', 'data-effectplane-enabled="true"'
        )
        content = content.replace('data-refunds-enabled="false"', 'data-refunds-enabled="true"')
        return HTMLResponse(content)

    return app


app = create_app()
