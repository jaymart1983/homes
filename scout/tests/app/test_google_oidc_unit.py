"""Unit tests for Google OIDC PKCE/JWT verification, host guard, config endpoints, and HTML welcome email."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import load_settings
from scout.auth import google_oidc
from scout.egress import EgressDenied, cf_email
from scout.egress.google_oidc import check_oidc_host
from scout.notify.welcome import render_welcome_email
from tests.app.conftest import ORIGIN, make_env


def _rsa_pair() -> tuple[Any, Any]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return priv, priv.public_key()


class _FakeJwksCache:
    def __init__(self, keys: dict[str, Any], rotated: dict[str, Any] | None = None) -> None:
        self._keys = keys
        self._rotated = rotated
        self.refreshes = 0

    async def get_signing_key(self, kid: str, *, force_refresh: bool = False) -> Any:
        if force_refresh and self._rotated is not None:
            self.refreshes += 1
            return self._rotated[kid]
        return self._keys[kid]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, "/"),
        ("", "/"),
        ("/map?listing=42", "/map?listing=42"),
        ("/authorize?client_id=abc", "/authorize?client_id=abc"),
        ("https://evil.example/phish", "/"),
        ("//evil.example/phish", "/"),
        ("/foo\\bar", "/"),
        ("/bad\nheader", "/"),
    ],
)
def test_sanitize_next_path(raw: str | None, expected: str) -> None:
    assert google_oidc.sanitize_next_path(raw) == expected


def test_pkce_s256_rfc7636_vector() -> None:
    # RFC 7636 Appendix B test vector.
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert google_oidc.pkce_s256(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_oidc_host_guard_allows_only_google_and_blocks_portals() -> None:
    check_oidc_host("oauth2.googleapis.com")
    check_oidc_host("www.googleapis.com")
    for blocked in (
        "redfin.com",
        "www.zillow.com",
        "ssl.cdn-redfin.com",
        "example.com",
        "accounts.google.com",
    ):
        with pytest.raises(EgressDenied):
            check_oidc_host(blocked)


def test_verify_google_id_token_valid_and_errors() -> None:
    priv, pub = _rsa_pair()
    cache = _FakeJwksCache({"kid-1": pub})
    now = int(time.time())
    valid = jwt.encode(
        {
            "iss": "https://accounts.google.com",
            "aud": "client-123",
            "sub": "google-sub-1",
            "email": "alice@example.com",
            "email_verified": True,
            "nonce": "nonce-1",
            "exp": now + 300,
        },
        priv,
        algorithm="RS256",
        headers={"kid": "kid-1"},
    )
    claims = asyncio.run(
        google_oidc.verify_google_id_token(valid, client_id="client-123", jwks_cache=cache)  # type: ignore[arg-type]
    )
    assert claims["sub"] == "google-sub-1"
    assert claims["email"] == "alice@example.com"

    # Wrong audience fails.
    with pytest.raises(google_oidc.OidcError):
        asyncio.run(
            google_oidc.verify_google_id_token(valid, client_id="wrong-client", jwks_cache=cache)  # type: ignore[arg-type]
        )

    # Wrong issuer fails.
    bad_iss = jwt.encode(
        {
            "iss": "https://evil.example",
            "aud": "client-123",
            "sub": "google-sub-1",
            "email": "alice@example.com",
            "exp": now + 300,
        },
        priv,
        algorithm="RS256",
        headers={"kid": "kid-1"},
    )
    with pytest.raises(google_oidc.OidcError, match="issuer"):
        asyncio.run(
            google_oidc.verify_google_id_token(bad_iss, client_id="client-123", jwks_cache=cache)  # type: ignore[arg-type]
        )


def test_verify_google_id_token_rotates_jwks_on_signature_mismatch() -> None:
    old_priv, old_pub = _rsa_pair()
    new_priv, new_pub = _rsa_pair()
    cache = _FakeJwksCache({"kid-rot": old_pub}, rotated={"kid-rot": new_pub})
    token = jwt.encode(
        {
            "iss": "https://accounts.google.com",
            "aud": "client-123",
            "sub": "sub-rot",
            "email": "bob@example.com",
            "exp": int(time.time()) + 300,
        },
        new_priv,
        algorithm="RS256",
        headers={"kid": "kid-rot"},
    )
    claims = asyncio.run(
        google_oidc.verify_google_id_token(token, client_id="client-123", jwks_cache=cache)  # type: ignore[arg-type]
    )
    assert claims["sub"] == "sub-rot"
    assert cache.refreshes == 1


def test_welcome_email_escapes_html_and_builds_cf_email_payload() -> None:
    subject, text, html_body = render_welcome_email(
        origin="https://app.example.org/",
        email="friend@example.org",
        display_name='<script>alert("x")</script>',
        invited_by="Alex & Sam",
        app_name="Scout Guide",
    )
    assert "Scout Guide" in subject
    assert "https://app.example.org/" in text
    assert "https://app.example.org/" in html_body
    assert "<script>" not in html_body
    assert "&lt;script&gt;" in html_body
    assert "Alex &amp; Sam" in html_body

    payload = cf_email.request_body(
        sender="alerts@example.org",
        to="friend@example.org",
        subject=subject,
        text=text,
        html=html_body,
    )
    assert payload["html"] == html_body
    assert payload["text"] == text


def test_auth_config_and_google_disables_password_login() -> None:
    google_env = make_env(
        SCOUT_GOOGLE_CLIENT_ID="gid.apps.googleusercontent.com",
        SCOUT_GOOGLE_CLIENT_SECRET="gsecret",
    )
    app = create_app(load_settings(google_env))
    app.state.settings = load_settings(google_env)
    client = TestClient(app, base_url=ORIGIN)
    cfg = client.get("/api/auth/config")
    assert cfg.status_code == 200
    assert cfg.json() == {
        "google_enabled": True,
        "password_enabled": False,
        "dev_login_enabled": False,
    }
    resp = client.post(
        "/api/auth/login",
        headers={"Origin": ORIGIN},
        json={"username": "admin", "password": "correct horse battery staple"},
    )
    assert resp.status_code == 403
    assert "Google" in resp.json()["detail"]

    dev = client.post("/api/auth/dev-login", headers={"Origin": ORIGIN}, json={})
    assert dev.status_code == 404
