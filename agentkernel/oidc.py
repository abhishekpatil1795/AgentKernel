"""Optional OIDC authorization-code login with PKCE and verified ID tokens."""

from __future__ import annotations

import hashlib
import os
import secrets

import httpx
import jwt


def discovery(issuer: str, discovery_url: str | None = None) -> dict:
    response = httpx.get(
        discovery_url or issuer.rstrip("/") + "/.well-known/openid-configuration",
        timeout=5,
        follow_redirects=False,
    )
    response.raise_for_status()
    data = response.json()
    if data.get("issuer") != issuer.rstrip("/"):
        raise ValueError("OIDC issuer mismatch")
    return data


def start(issuer: str, client_id: str, redirect_uri: str, metadata: dict) -> tuple[str, str, str]:
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = (
        __import__("base64")
        .urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    from urllib.parse import urlencode

    url = (
        metadata["authorization_endpoint"]
        + "?"
        + urlencode(
            {
                "client_id": client_id,
                "response_type": "code",
                "scope": "openid profile",
                "redirect_uri": redirect_uri,
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
    )
    return url, state, nonce + ":" + verifier


def exchange(
    code: str,
    verifier: str,
    nonce: str,
    issuer: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    metadata: dict,
) -> dict:
    endpoint = metadata["token_endpoint"]
    if os.getenv("OIDC_BACKCHANNEL_ORIGIN"):
        endpoint = (
            os.environ["OIDC_BACKCHANNEL_ORIGIN"].rstrip("/")
            + endpoint.split(issuer.rstrip("/"), 1)[-1]
        )
    response = httpx.post(
        endpoint,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
        timeout=10,
        follow_redirects=False,
    )
    response.raise_for_status()
    token = response.json()["id_token"]
    jwks_uri = metadata["jwks_uri"]
    if os.getenv("OIDC_BACKCHANNEL_ORIGIN"):
        jwks_uri = (
            os.environ["OIDC_BACKCHANNEL_ORIGIN"].rstrip("/")
            + jwks_uri.split(issuer.rstrip("/"), 1)[-1]
        )
    key = jwt.PyJWKClient(jwks_uri, timeout=5).get_signing_key_from_jwt(token).key
    claims = jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        audience=client_id,
        issuer=issuer,
        options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]},
    )
    if not secrets.compare_digest(claims["nonce"], nonce):
        raise ValueError("OIDC nonce mismatch")
    return claims


def browser_matches(state: str, cookie: str | None) -> bool:
    return bool(cookie and secrets.compare_digest(state.encode(), cookie.encode()))
