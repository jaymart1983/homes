"""Outbound Google OIDC HTTP calls (token exchange and JWKS fetch).

Only modules inside scout/scout/egress/ may open outbound network connections (CI check E-2).
This module restricts outbound requests to the two exact Google OIDC endpoints and always
enforces the listing portal deny list first.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import httpx
import jwt

from scout.egress.allowlist import EgressDenied
from scout.egress.deny import is_denied_host

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_OIDC_HOSTS = frozenset({"oauth2.googleapis.com", "www.googleapis.com"})

_MAX_AGE_RE = re.compile(r"max-age\s*=\s*(\d+)", re.IGNORECASE)
_DEFAULT_JWKS_TTL = 3600
_MIN_JWKS_TTL = 60
_MAX_JWKS_TTL = 86400


class GoogleOidcHttpError(RuntimeError):
    """Raised when an outbound Google OIDC HTTP request fails."""


def check_oidc_host(host: str) -> None:
    """Permit only Google OIDC hosts; the portal deny list always wins."""
    clean = host.strip().lower().rstrip(".")
    if is_denied_host(clean):
        raise EgressDenied(f"The host {host!r} is on the portal deny list.")
    if clean not in GOOGLE_OIDC_HOSTS:
        raise EgressDenied(f"The host {host!r} is not a Google OIDC host.")


async def exchange_google_code(
    *,
    code: str,
    code_verifier: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    """Exchange a Google OIDC authorization code + PKCE verifier for tokens."""
    check_oidc_host("oauth2.googleapis.com")
    payload = {
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "code_verifier": code_verifier,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.post(GOOGLE_TOKEN_URL, data=payload)
    except httpx.HTTPError as exc:
        raise GoogleOidcHttpError(f"Google token exchange network error: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise GoogleOidcHttpError(f"Google token exchange failed with HTTP {resp.status_code}.")
    try:
        data = resp.json()
    except ValueError:
        raise GoogleOidcHttpError("Google token endpoint returned invalid JSON.") from None
    if not isinstance(data, dict):
        raise GoogleOidcHttpError("Google token endpoint returned unexpected payload.")
    return data


class GoogleJwksCache:
    """In-memory Google JWKS cache honoring Cache-Control max-age and unknown-kid refresh."""

    def __init__(self, jwks_url: str = GOOGLE_JWKS_URL, timeout_s: float = 10.0) -> None:
        self._jwks_url = jwks_url
        self._timeout_s = timeout_s
        self._keys: dict[str, Any] = {}
        self._expires_at: float = 0.0
        self._lock = asyncio.Lock()

    @staticmethod
    def _parse_ttl(cache_control: str) -> int:
        match = _MAX_AGE_RE.search(cache_control or "")
        if not match:
            return _DEFAULT_JWKS_TTL
        val = int(match.group(1))
        return max(_MIN_JWKS_TTL, min(_MAX_JWKS_TTL, val))

    async def _refresh(self) -> None:
        check_oidc_host("www.googleapis.com")
        async with httpx.AsyncClient(timeout=self._timeout_s) as client:
            resp = await client.get(self._jwks_url)
            resp.raise_for_status()
            payload = resp.json()
            ttl = self._parse_ttl(resp.headers.get("cache-control", ""))

        keys_list = payload.get("keys") if isinstance(payload, dict) else None
        if not isinstance(keys_list, list):
            raise GoogleOidcHttpError("Invalid JWKS payload from Google.")

        parsed: dict[str, Any] = {}
        for item in keys_list:
            if not isinstance(item, dict) or not item.get("kid"):
                continue
            parsed[str(item["kid"])] = jwt.PyJWK.from_dict(item).key

        self._keys = parsed
        self._expires_at = time.monotonic() + ttl

    async def get_signing_key(self, kid: str, *, force_refresh: bool = False) -> Any:
        now = time.monotonic()
        if not force_refresh and now < self._expires_at and kid in self._keys:
            return self._keys[kid]

        async with self._lock:
            now = time.monotonic()
            if not force_refresh and now < self._expires_at and kid in self._keys:
                return self._keys[kid]
            try:
                await self._refresh()
            except (httpx.HTTPError, ValueError, jwt.PyJWTError) as exc:
                raise GoogleOidcHttpError(f"Failed to fetch Google JWKS: {type(exc).__name__}") from None

            if kid in self._keys:
                return self._keys[kid]
            raise GoogleOidcHttpError(f"Signing key id {kid!r} not found in Google JWKS.")


DEFAULT_JWKS_CACHE = GoogleJwksCache()
