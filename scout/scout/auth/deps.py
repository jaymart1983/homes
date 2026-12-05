"""Route guards as FastAPI dependencies (proposal-data-first.md section 12.1).

Each router gets these dependencies. The app has no HTTP middleware gate and no switch that turns
authentication off.

- require_user: a full session (password and TOTP passed). Else 401.
- require_any_session: a full session or a pending session (password passed, TOTP not yet). Else 401.
  When the lookup slides a full session, the guard sets the two session cookies again (new Max-Age).
  A route that returns its own Response object drops these headers. The next day's use sets them again.
- require_admin: a full session of an admin. Else 403.
- check_change: for each method that can change data, the Origin header must be the app origin and the
  CSRF header must match the session. The check runs after the session check, so a request with no
  session gets 401 first.
"""

from __future__ import annotations

import hmac
import ipaddress
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response, status

from scout.api.config import Settings
from scout.api.db import Pools
from scout.auth.sessions import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    SessionInfo,
    csrf_hash,
    lookup_session,
    refresh_session_cookies,
)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_NO_SESSION = "Log in first. The request has no valid session."


def get_settings(request: Request) -> Settings:
    """Return the settings that the app loaded at start."""
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        # The app did not start. Refuse each request.
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The app did not start.")
    return settings


def get_pools(request: Request) -> Pools:
    """Return the database pools of the app."""
    pools = getattr(request.app.state, "pools", None)
    if pools is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The app did not start.")
    return pools


def client_ip(request: Request, settings: Settings) -> str | None:
    """Return the visitor address.

    The Cloudflare header is used only when the request comes from a trusted proxy address.
    """
    peer = request.client.host if request.client else None
    if peer is None:
        return None
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return None
    if any(peer_ip in net for net in settings.trusted_proxies):
        header = request.headers.get("cf-connecting-ip", "").strip()
        try:
            return str(ipaddress.ip_address(header))
        except ValueError:
            return str(peer_ip)
    return str(peer_ip)


async def _session_from_cookie(request: Request) -> SessionInfo | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token or len(token) > 200:
        return None
    settings = get_settings(request)
    pools = get_pools(request)
    async with pools.app.connection() as conn:
        return await lookup_session(conn, settings.session_key, token)


async def require_any_session(request: Request, response: Response) -> SessionInfo:
    """Return the session, full or pending. Raise 401 when there is no valid session.

    When the lookup extended a full session, set its cookies again with the new Max-Age.
    """
    session = await _session_from_cookie(request)
    if session is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, _NO_SESSION)
    if session.extended:
        csrf = request.cookies.get(CSRF_COOKIE)
        settings = get_settings(request)
        # Set the CSRF cookie again only when it is the cookie of this session.
        if (
            not csrf
            or len(csrf) > 200
            or session.csrf_token_hash is None
            or not hmac.compare_digest(csrf_hash(settings.session_key, csrf), session.csrf_token_hash)
        ):
            csrf = None
        refresh_session_cookies(response, request.cookies[SESSION_COOKIE], csrf)
    request.state.session = session
    return session


async def require_user(session: Annotated[SessionInfo, Depends(require_any_session)]) -> SessionInfo:
    """Return the full session. Raise 401 when the TOTP step is not done."""
    if not session.mfa_passed:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Complete the TOTP step first.")
    return session


async def require_admin(session: Annotated[SessionInfo, Depends(require_user)]) -> SessionInfo:
    """Return the full session of an admin. Raise 403 for another role."""
    if session.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the admin can use this function.")
    return session


def check_origin(request: Request) -> None:
    """Refuse a change request when the Origin header is not the app origin."""
    if request.method in SAFE_METHODS:
        return
    settings = get_settings(request)
    origin = request.headers.get("origin")
    if origin is None or origin.rstrip("/") != settings.public_origin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "The Origin header is missing or not the app origin.")


async def check_change(
    request: Request, session: Annotated[SessionInfo, Depends(require_any_session)]
) -> None:
    """Check the Origin header and the CSRF token on each request that can change data."""
    if request.method in SAFE_METHODS:
        return
    check_origin(request)
    sent = request.headers.get(CSRF_HEADER, "")
    settings = get_settings(request)
    if (
        not sent
        or session.csrf_token_hash is None
        or not hmac.compare_digest(csrf_hash(settings.session_key, sent), session.csrf_token_hash)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "The CSRF token is missing or not correct.")
