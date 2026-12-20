"""Google OpenID Connect (OIDC) login, PKCE transactions, and PWA device login codes.

Flow:
1. GET /auth/google/start creates a 10-minute PKCE + state + nonce row in auth.oidc_tx and
   redirects the browser to accounts.google.com.
2. GET /auth/google/callback validates state, exchanges the code via scout.egress.google_oidc,
   verifies the ID token signature against Google JWKS (RS256/ES256) and nonce, checks the
   allowlist (DB auth.app_user or env SCOUT_ALLOWED_EMAILS / SCOUT_ADMIN_EMAILS), binds the
   immutable google_sub on first login, creates a full session (mfa_passed=True), and redirects
   to the validated in-app path.
3. For standalone iOS Home Screen PWAs (which isolate cookies from Safari), an already signed-in
   browser can generate a 2-minute one-time 6-digit code (POST /api/auth/device-code) and redeem
   it inside the PWA (POST /api/auth/device-code/redeem).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import urlencode

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from scout.api.config import Settings
from scout.auth import ratelimit
from scout.auth.crypto import keyed_hash
from scout.auth.deps import check_change, check_origin, client_ip, get_pools, get_settings, require_user
from scout.auth.sessions import (
    SESSION_COOKIE,
    SessionInfo,
    create_session,
    lookup_session,
    revoke_session,
    set_session_cookies,
)
from scout.egress.google_oidc import (
    DEFAULT_JWKS_CACHE,
    GoogleJwksCache,
    GoogleOidcHttpError,
    exchange_google_code,
)

log = logging.getLogger("scout.auth.google")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})
ALLOWED_JWT_ALGS = ("RS256", "ES256")

OIDC_STATE_CTX = "scout.oidc.state.v1"
OIDC_NONCE_CTX = "scout.oidc.nonce.v1"
DEVICE_CODE_CTX = "scout.device.code.v1"

OIDC_TX_TTL = timedelta(minutes=10)
DEVICE_CODE_TTL = timedelta(minutes=2)
DEVICE_CODE_TTL_SECONDS = int(DEVICE_CODE_TTL.total_seconds())

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


@dataclass(frozen=True)
class GoogleIdentity:
    """Verified Google identity claims from an ID token."""

    sub: str
    email: str
    display_name: str
    avatar_url: str


class OidcError(Exception):
    """Raised when Google OIDC authentication or authorization fails."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def sanitize_next_path(raw: str | None) -> str:
    """Allow only safe relative in-app paths (preventing open redirects)."""
    if not raw:
        return "/"
    candidate = raw.strip()
    if (
        not candidate.startswith("/")
        or candidate.startswith("//")
        or "\\" in candidate
        or any(ord(ch) < 32 for ch in candidate)
    ):
        return "/"
    return candidate[:1000]


def pkce_s256(verifier: str) -> str:
    """Return the RFC 7636 S256 PKCE code challenge for verifier."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _state_hash(key: bytes, state: str) -> bytes:
    return keyed_hash(key, OIDC_STATE_CTX, state)


def _nonce_hash(key: bytes, nonce: str) -> bytes:
    return keyed_hash(key, OIDC_NONCE_CTX, nonce)


def _device_code_hash(key: bytes, code: str) -> bytes:
    return keyed_hash(key, DEVICE_CODE_CTX, code)


async def start_authorization(
    conn: AsyncConnection, settings: Settings, *, next_path: str | None = None
) -> str:
    """Create a short-lived PKCE/state/nonce row and return the Google OAuth URL."""
    if not settings.google_enabled:
        raise OidcError("Google sign-in is not configured on this server.", status_code=503)

    safe_next = sanitize_next_path(next_path)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(48)
    code_challenge = pkce_s256(code_verifier)
    now = datetime.now(UTC)

    await conn.execute("DELETE FROM auth.oidc_tx WHERE expires_at <= %s", (now,))
    await conn.execute(
        """
        INSERT INTO auth.oidc_tx (state_hash, nonce_hash, code_verifier, next_path, expires_at)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (
            _state_hash(settings.session_key, state),
            _nonce_hash(settings.session_key, nonce),
            code_verifier,
            safe_next,
            now + OIDC_TX_TTL,
        ),
    )

    params = urlencode(
        {
            "client_id": settings.google_client_id,
            "redirect_uri": settings.google_redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
    )
    return f"{GOOGLE_AUTH_URL}?{params}"


async def verify_google_id_token(
    id_token: str,
    *,
    client_id: str,
    jwks_cache: GoogleJwksCache = DEFAULT_JWKS_CACHE,
) -> dict[str, Any]:
    """Verify a Google OIDC ID token signature, issuer, audience, and expiry."""
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError:
        raise OidcError("Invalid Google ID token header.", status_code=401) from None

    alg = str(header.get("alg") or "")
    kid = str(header.get("kid") or "")
    if alg not in ALLOWED_JWT_ALGS or not kid:
        raise OidcError("Unsupported Google ID token algorithm or missing key id.", status_code=401)

    for force_refresh in (False, True):
        try:
            key = await jwks_cache.get_signing_key(kid, force_refresh=force_refresh)
        except GoogleOidcHttpError as exc:
            log.warning("Google JWKS error: %s", exc)
            raise OidcError(
                "Could not verify Google sign-in key. Please try again.", status_code=503
            ) from None
        try:
            claims = jwt.decode(
                id_token,
                key,
                algorithms=list(ALLOWED_JWT_ALGS),
                audience=client_id,
                leeway=60,
                options={"require": ["exp", "iss", "aud", "sub", "email"]},
            )
            break
        except jwt.InvalidSignatureError:
            if force_refresh:
                raise OidcError("Invalid Google ID token signature.", status_code=401) from None
            continue
        except jwt.PyJWTError as exc:
            log.warning("Google ID token validation failed: %s", type(exc).__name__)
            raise OidcError("Invalid Google ID token.", status_code=401) from None

    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise OidcError("Unexpected Google ID token issuer.", status_code=401)
    return claims


async def complete_callback(
    conn: AsyncConnection,
    settings: Settings,
    *,
    code: str,
    state: str,
    jwks_cache: GoogleJwksCache = DEFAULT_JWKS_CACHE,
) -> tuple[GoogleIdentity, str]:
    """Validate callback state, exchange the code, verify the ID token, and return (identity, next_path)."""
    if not settings.google_enabled:
        raise OidcError("Google sign-in is not configured on this server.", status_code=503)

    s_hash = _state_hash(settings.session_key, state)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            DELETE FROM auth.oidc_tx
             WHERE state_hash = %s
            RETURNING nonce_hash, code_verifier, next_path, expires_at
            """,
            (s_hash,),
        )
        tx = await cur.fetchone()
    if tx is None:
        raise OidcError("Sign-in session expired or already used. Please try again.", status_code=400)
    if tx["expires_at"] <= datetime.now(UTC):
        raise OidcError("Sign-in session expired. Please try again.", status_code=400)

    try:
        token_data = await exchange_google_code(
            code=code,
            code_verifier=str(tx["code_verifier"]),
            client_id=settings.google_client_id,
            client_secret=settings.google_client_secret,
            redirect_uri=settings.google_redirect_uri,
        )
    except GoogleOidcHttpError as exc:
        log.warning("Google code exchange failed: %s", exc)
        raise OidcError(
            "Google sign-in failed during token exchange. Please try again.", status_code=400
        ) from None

    raw_id_token = token_data.get("id_token")
    if not isinstance(raw_id_token, str) or not raw_id_token:
        raise OidcError("Google did not return an ID token.", status_code=400)

    claims = await verify_google_id_token(
        raw_id_token, client_id=settings.google_client_id, jwks_cache=jwks_cache
    )

    raw_nonce = str(claims.get("nonce") or "")
    expected_nonce = bytes(tx["nonce_hash"])
    actual_nonce = _nonce_hash(settings.session_key, raw_nonce)
    if not raw_nonce or not hmac.compare_digest(actual_nonce, expected_nonce):
        raise OidcError("Sign-in verification mismatch (nonce). Please try again.", status_code=401)

    if claims.get("email_verified") is not True:
        raise OidcError("Your Google email address is not verified.", status_code=403)

    sub = str(claims.get("sub") or "").strip()
    email = str(claims.get("email") or "").strip().lower()
    if not sub or not email or not _EMAIL_RE.fullmatch(email):
        raise OidcError("Missing valid identity claims from Google.", status_code=401)

    display_name = str(claims.get("name") or email.split("@", 1)[0]).strip()[:80]
    if not display_name:
        display_name = email.split("@", 1)[0][:80]
    avatar_url = str(claims.get("picture") or "").strip()[:2048]

    identity = GoogleIdentity(sub=sub, email=email, display_name=display_name, avatar_url=avatar_url)
    return identity, sanitize_next_path(str(tx["next_path"]))


def _safe_username_for_email(email: str) -> str:
    """Return a username compliant with app_user_username_check (lowercase email or sanitized fallback)."""
    clean = email.strip().lower()[:254]
    if re.fullmatch(r"^[a-z0-9_.+@-]{1,254}$", clean):
        return clean
    sanitized = re.sub(r"[^a-z0-9_.+@-]+", "_", clean)[:240]
    return sanitized or f"user_{secrets.token_hex(4)}"


async def resolve_or_provision_user(
    conn: AsyncConnection,
    settings: Settings,
    identity: GoogleIdentity,
) -> dict[str, Any]:
    """Bind immutable Google sub on first allowlisted login; deny uninvited/disabled accounts."""
    is_env_admin = identity.email in settings.admin_emails
    is_env_allowed = is_env_admin or identity.email in settings.allowed_emails

    # 1. Lookup by immutable Google sub.
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, username, email, display_name, avatar_url, role, google_sub,
                   disabled_at IS NOT NULL AS disabled
              FROM auth.app_user
             WHERE google_sub = %s
            """,
            (identity.sub,),
        )
        user = await cur.fetchone()

    if user is not None:
        if user["disabled"] or user["role"] not in ("admin", "member"):
            raise OidcError("This account is disabled.", status_code=403)
        role = "admin" if is_env_admin else user["role"]
        display_name = user["display_name"] or identity.display_name
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                UPDATE auth.app_user
                   SET email = %s,
                       display_name = %s,
                       avatar_url = %s,
                       role = %s,
                       last_login_at = now(),
                       updated_at = now()
                 WHERE id = %s
                RETURNING id, username, email, display_name, avatar_url, role
                """,
                (identity.email, display_name, identity.avatar_url, role, user["id"]),
            )
            updated = await cur.fetchone()
        assert updated is not None
        return updated

    # 2. Lookup by invited email (or email-shaped username) in auth.app_user.
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, username, email, display_name, avatar_url, role, google_sub,
                   disabled_at IS NOT NULL AS disabled
              FROM auth.app_user
             WHERE email = %s OR lower(username) = %s
             ORDER BY (email = %s) DESC, id ASC
             LIMIT 1
            """,
            (identity.email, identity.email, identity.email),
        )
        existing = await cur.fetchone()

    if existing is not None:
        if existing["disabled"] or existing["role"] not in ("admin", "member"):
            raise OidcError("This account is disabled.", status_code=403)
        if existing["google_sub"] and existing["google_sub"] != identity.sub:
            raise OidcError("This email is already linked to a different Google account.", status_code=403)
        role = "admin" if is_env_admin else existing["role"]
        # Replace generic email-prefix placeholder with the Google profile display name when available.
        default_prefix = identity.email.split("@", 1)[0]
        cur_name = str(existing["display_name"] or "").strip()
        display_name = (
            identity.display_name
            if (not cur_name or cur_name.lower() == default_prefix.lower())
            else cur_name
        )
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                UPDATE auth.app_user
                   SET email = %s,
                       google_sub = %s,
                       display_name = %s,
                       avatar_url = %s,
                       role = %s,
                       last_login_at = now(),
                       updated_at = now()
                 WHERE id = %s
                RETURNING id, username, email, display_name, avatar_url, role
                """,
                (identity.email, identity.sub, display_name, identity.avatar_url, role, existing["id"]),
            )
            updated = await cur.fetchone()
        assert updated is not None
        return updated

    # 3. Bootstrap allowlisted email from environment variables.
    if not is_env_allowed:
        raise OidcError(
            "Your Google account is not on the allowlist for this server. Ask the admin to invite you.",
            status_code=403,
        )

    role = "admin" if is_env_admin else "member"
    username = _safe_username_for_email(identity.email)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO auth.app_user
                   (username, email, google_sub, display_name, avatar_url, role, invited_at, last_login_at)
            VALUES (%s, %s, %s, %s, %s, %s, now(), now())
            RETURNING id, username, email, display_name, avatar_url, role
            """,
            (username, identity.email, identity.sub, identity.display_name, identity.avatar_url, role),
        )
        created = await cur.fetchone()
    assert created is not None
    log.info("Provisioned allowlisted Google user %s (role=%s).", created["id"], role)
    return created


async def create_device_code(conn: AsyncConnection, settings: Settings, user_id: int) -> tuple[str, int]:
    """Generate a 6-digit one-time code valid for 2 minutes for standalone iOS PWA sign-in."""
    now = datetime.now(UTC)
    await conn.execute(
        "DELETE FROM auth.device_login_code WHERE expires_at <= %s OR (user_id = %s AND consumed_at IS NULL)",
        (now, user_id),
    )
    code = f"{secrets.randbelow(1_000_000):06d}"
    await conn.execute(
        """
        INSERT INTO auth.device_login_code (code_hash, user_id, expires_at)
        VALUES (%s, %s, %s)
        """,
        (_device_code_hash(settings.session_key, code), user_id, now + DEVICE_CODE_TTL),
    )
    return code, DEVICE_CODE_TTL_SECONDS


async def redeem_device_code(
    conn: AsyncConnection, settings: Settings, raw_code: str
) -> dict[str, Any] | None:
    """Atomically consume a valid 6-digit device code and return the active user row, or None."""
    digits = re.sub(r"[\s-]+", "", raw_code.strip())
    if not re.fullmatch(r"\d{6}", digits):
        return None
    now = datetime.now(UTC)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            UPDATE auth.device_login_code c
               SET consumed_at = %s
              FROM auth.app_user u
             WHERE c.code_hash = %s
               AND c.consumed_at IS NULL
               AND c.expires_at > %s
               AND u.id = c.user_id
               AND u.disabled_at IS NULL
               AND u.role IN ('admin', 'member')
            RETURNING u.id, u.username, u.email, u.display_name, u.avatar_url, u.role,
                      u.totp_enrolled_at IS NOT NULL AS totp_enrolled
            """,
            (now, _device_code_hash(settings.session_key, digits), now),
        )
        row = await cur.fetchone()
    if row is not None:
        await conn.execute("UPDATE auth.app_user SET last_login_at = now() WHERE id = %s", (row["id"],))
    return row


# FastAPI Routers ------------------------------------------------------------------------------------------

public_router = APIRouter(tags=["auth-oidc"])
user_router = APIRouter(
    prefix="/api/auth",
    tags=["auth-oidc"],
    dependencies=[Depends(require_user), Depends(check_change)],
)


class DeviceCodeRedeemBody(BaseModel):
    code: str = Field(min_length=6, max_length=16)
    device_label: str | None = Field(default="Home Screen PWA", max_length=120)


class DevLoginBody(BaseModel):
    email: str | None = Field(default=None, max_length=254)


def _error_redirect(message: str) -> RedirectResponse:
    return RedirectResponse(f"/?{urlencode({'auth_error': message})}", status_code=302, headers=_NO_STORE)


@public_router.get("/api/auth/config")
async def auth_config(request: Request) -> dict[str, bool]:
    """Return public authentication capabilities (no secrets)."""
    settings = get_settings(request)
    return {
        "google_enabled": settings.google_enabled,
        "password_enabled": not settings.google_enabled,
        "dev_login_enabled": bool(settings.dev_login_enabled and settings.is_local_origin),
    }


@public_router.get("/auth/google/start", include_in_schema=False)
async def google_start(request: Request, next: str | None = None) -> RedirectResponse:  # noqa: A002
    """Start the Google OIDC authorization code + PKCE login flow."""
    settings = get_settings(request)
    pools = get_pools(request)
    try:
        async with pools.app.connection() as conn:
            url = await start_authorization(conn, settings, next_path=next)
    except OidcError as exc:
        return _error_redirect(str(exc))
    return RedirectResponse(url, status_code=302, headers=_NO_STORE)


@public_router.get("/auth/google/callback", include_in_schema=False)
async def google_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Handle the Google OIDC callback, verify the ID token, and issue a session cookie."""
    if error:
        return _error_redirect("Google sign-in was cancelled or denied.")
    if not code or not state:
        return _error_redirect("Missing Google sign-in parameters. Please try again.")

    settings = get_settings(request)
    pools = get_pools(request)
    try:
        async with pools.app.connection() as conn:
            identity, next_path = await complete_callback(conn, settings, code=code, state=state)
            user = await resolve_or_provision_user(conn, settings, identity)
            old = request.cookies.get(SESSION_COOKIE)
            if old:
                previous = await lookup_session(conn, settings.session_key, old)
                if previous is not None:
                    await revoke_session(conn, previous.id)
            label = (request.headers.get("user-agent") or "Google sign-in")[:120]
            token, csrf, lifetime = await create_session(
                conn, settings.session_key, user["id"], label, mfa_passed=True
            )
    except OidcError as exc:
        log.info("Google sign-in rejected (%s): %s", exc.status_code, exc)
        return _error_redirect(str(exc))

    resp = RedirectResponse(next_path, status_code=302, headers=_NO_STORE)
    set_session_cookies(resp, token, csrf, lifetime)
    return resp


@user_router.post("/device-code")
async def issue_device_code(
    request: Request,
    session: Annotated[SessionInfo, Depends(require_user)],
) -> dict[str, Any]:
    """Create a 2-minute 6-digit one-time sign-in code for standalone iOS PWAs."""
    settings = get_settings(request)
    pools = get_pools(request)
    async with pools.app.connection() as conn:
        code, expires_in = await create_device_code(conn, settings, session.user_id)
    return {"code": code, "expires_in": expires_in}


@public_router.post("/api/auth/device-code/redeem")
async def redeem_device_code_route(
    body: DeviceCodeRedeemBody, request: Request, response: Response
) -> dict[str, Any]:
    """Redeem a 6-digit one-time sign-in code to establish a full session."""
    check_origin(request)
    settings = get_settings(request)
    pools = get_pools(request)
    ip = client_ip(request, settings)
    blocked = False
    user: dict[str, Any] | None = None
    token = csrf = ""
    lifetime = timedelta(0)

    async with pools.app.connection() as conn:
        if await ratelimit.is_blocked(conn, "recovery", client_ip=ip):
            blocked = True
        else:
            user = await redeem_device_code(conn, settings, body.code)
            await ratelimit.record_attempt(
                conn,
                "recovery",
                user is not None,
                user_id=user["id"] if user else None,
                client_ip=ip,
            )
            if user is not None:
                old = request.cookies.get(SESSION_COOKIE)
                if old:
                    previous = await lookup_session(conn, settings.session_key, old)
                    if previous is not None:
                        await revoke_session(conn, previous.id)
                token, csrf, lifetime = await create_session(
                    conn,
                    settings.session_key,
                    user["id"],
                    body.device_label or "Home Screen PWA",
                    mfa_passed=True,
                )

    if blocked:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many failed attempts. Wait 15 minutes and try again.",
            headers={"Retry-After": str(ratelimit.RETRY_AFTER_SECONDS)},
        )
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The sign-in code is invalid or expired.")

    set_session_cookies(response, token, csrf, lifetime)
    return {
        "csrf_token": csrf,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "email": user["email"],
            "display_name": user["display_name"],
            "avatar_url": user["avatar_url"],
            "role": user["role"],
            "totp_enrolled": user["totp_enrolled"],
        },
    }


@public_router.post("/api/auth/dev-login")
async def dev_login_route(body: DevLoginBody, request: Request, response: Response) -> dict[str, Any]:
    """Localhost-only developer login when SCOUT_DEV_LOGIN=1 and SCOUT_PUBLIC_ORIGIN is loopback."""
    check_origin(request)
    settings = get_settings(request)
    if not (settings.dev_login_enabled and settings.is_local_origin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found.")

    pools = get_pools(request)
    raw_email = (body.email or "").strip().lower()
    async with pools.app.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            if raw_email:
                await cur.execute(
                    """
                    SELECT id, username, email, display_name, avatar_url, role,
                           totp_enrolled_at IS NOT NULL AS totp_enrolled
                      FROM auth.app_user
                     WHERE (email = %s OR lower(username) = %s)
                       AND disabled_at IS NULL
                       AND role IN ('admin', 'member')
                     LIMIT 1
                    """,
                    (raw_email, raw_email),
                )
            else:
                await cur.execute(
                    """
                    SELECT id, username, email, display_name, avatar_url, role,
                           totp_enrolled_at IS NOT NULL AS totp_enrolled
                      FROM auth.app_user
                     WHERE disabled_at IS NULL AND role IN ('admin', 'member')
                     ORDER BY (role = 'admin') DESC, id ASC
                     LIMIT 1
                    """
                )
            user = await cur.fetchone()
        if user is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No matching active user found.")
        await conn.execute("UPDATE auth.app_user SET last_login_at = now() WHERE id = %s", (user["id"],))
        token, csrf, lifetime = await create_session(
            conn, settings.session_key, user["id"], "Local dev login", mfa_passed=True
        )

    set_session_cookies(response, token, csrf, lifetime)
    return {"csrf_token": csrf, "user": user}
