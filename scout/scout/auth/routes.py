"""Auth routes: login, TOTP, recovery codes, TOTP enroll, sessions, password change.

Flow:
1. POST /api/auth/login with the password. The answer starts a pending session.
2. POST /api/auth/totp with a TOTP code, or POST /api/auth/recovery with a recovery code.
   A user with no TOTP enrolls first with /api/auth/totp/enroll/start and /confirm.
3. The session becomes a full session with a new token.
"""

from __future__ import annotations

import base64
import binascii
import logging
import struct
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from scout.auth import passwords, ratelimit, totp
from scout.auth.crypto import DecryptError, SecretBox, keyed_hash
from scout.auth.deps import (
    check_change,
    check_origin,
    client_ip,
    get_pools,
    get_settings,
    require_any_session,
    require_user,
)
from scout.auth.oauth_store import revoke_user_grants
from scout.auth.sessions import (
    SESSION_COOKIE,
    SessionInfo,
    clear_session_cookies,
    create_session,
    lookup_session,
    revoke_other_sessions,
    revoke_session,
    set_session_cookies,
    upgrade_session,
)

log = logging.getLogger("scout.auth")

ENROLL_TOKEN_SECONDS = 600
_ONE_TOTP = "An authenticator app is set up. Delete it first. Then set up the new app."
_BAD_LOGIN = "The user name or the password is not correct."
_TOO_MANY = "Too many failed attempts. Wait 15 minutes and try again."


def totp_context(user_id: int) -> str:
    """Return the encryption context of the TOTP secret of one user."""
    return f"auth.app_user.totp_secret_enc:{user_id}"


def _too_many() -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        _TOO_MANY,
        headers={"Retry-After": str(ratelimit.RETRY_AFTER_SECONDS)},
    )


class LoginBody(BaseModel):
    # AIR-PLAN S4: the login name can be an email address (254 characters at most).
    # The trigger app_user_contact_sync copies an address to ops.user_contact (migration 1241).
    username: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=passwords.MAX_PASSWORD_LENGTH)
    device_label: str | None = Field(default=None, max_length=120)


class CodeBody(BaseModel):
    code: str = Field(min_length=1, max_length=32)


class PasswordBody(BaseModel):
    password: str = Field(min_length=1, max_length=passwords.MAX_PASSWORD_LENGTH)


class TotpDeleteBody(BaseModel):
    password: str = Field(min_length=1, max_length=passwords.MAX_PASSWORD_LENGTH)
    code: str = Field(min_length=1, max_length=32)


class EnrollConfirmBody(BaseModel):
    enroll_token: str = Field(min_length=1, max_length=400)
    code: str = Field(min_length=1, max_length=32)


class PasswordChangeBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=passwords.MAX_PASSWORD_LENGTH)
    new_password: str = Field(min_length=1, max_length=passwords.MAX_PASSWORD_LENGTH)


def _me(session: SessionInfo) -> dict:
    return {
        "id": session.user_id,
        "username": session.username,
        "email": session.email,
        "display_name": session.display_name,
        "avatar_url": session.avatar_url,
        "role": session.role,
        "totp_enrolled": session.totp_enrolled,
    }


# Public router: only the login route. It checks the Origin header and the rate limit.
public_router = APIRouter(prefix="/api/auth", tags=["auth"])

# Routes for a pending session or a full session.
step_router = APIRouter(
    prefix="/api/auth", tags=["auth"], dependencies=[Depends(require_any_session), Depends(check_change)]
)

# Routes for a full session only.
user_router = APIRouter(
    prefix="/api/auth", tags=["auth"], dependencies=[Depends(require_user), Depends(check_change)]
)


@public_router.post("/login")
async def login(body: LoginBody, request: Request, response: Response) -> dict:
    """Check the password and start a pending session (only when Google OIDC is not configured)."""
    check_origin(request)
    settings = get_settings(request)
    if settings.google_enabled:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Sign in with Google is required on this server.",
        )
    pools = get_pools(request)
    username = body.username.strip().lower()
    name_hash = keyed_hash(settings.session_key, "login-name", username)
    ip = client_ip(request, settings)

    outcome: str
    async with pools.app.connection() as conn:
        if await ratelimit.is_blocked(conn, "password", name_hash=name_hash, client_ip=ip):
            outcome = "blocked"
        else:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    """
                    SELECT id, pw_hash, role, disabled_at IS NOT NULL AS disabled,
                           totp_enrolled_at IS NOT NULL AS totp_enrolled
                      FROM auth.app_user WHERE username = %s
                    """,
                    (username,),
                )
                user = await cur.fetchone()
            ok = passwords.verify_password(user["pw_hash"] if user else None, body.password)
            if not user or not ok or user["disabled"] or user["role"] not in ("admin", "member"):
                await ratelimit.record_attempt(
                    conn,
                    "password",
                    False,
                    user_id=user["id"] if user else None,
                    name_hash=name_hash,
                    client_ip=ip,
                )
                outcome = "bad"
            else:
                await ratelimit.record_attempt(
                    conn, "password", True, user_id=user["id"], name_hash=name_hash, client_ip=ip
                )
                if passwords.needs_rehash(user["pw_hash"]):
                    await conn.execute(
                        "UPDATE auth.app_user SET pw_hash = %s, updated_at = now() WHERE id = %s",
                        (passwords.hash_password(body.password), user["id"]),
                    )
                old = request.cookies.get(SESSION_COOKIE)
                if old:
                    previous = await lookup_session(conn, settings.session_key, old)
                    if previous is not None:
                        await revoke_session(conn, previous.id)
                token, csrf, lifetime = await create_session(
                    conn, settings.session_key, user["id"], body.device_label, mfa_passed=False
                )
                outcome = "enroll" if not user["totp_enrolled"] else "totp"
    # Raise after the block, so that the failed attempt is committed.
    if outcome == "blocked":
        raise _too_many()
    if outcome == "bad":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, _BAD_LOGIN)
    set_session_cookies(response, token, csrf, lifetime)
    return {"next": outcome, "csrf_token": csrf}


async def _finish_second_step(request: Request, response: Response, session: SessionInfo, conn) -> dict:
    settings = get_settings(request)
    token, csrf, lifetime = await upgrade_session(conn, settings.session_key, session.id)
    await conn.execute("UPDATE auth.app_user SET last_login_at = now() WHERE id = %s", (session.user_id,))
    set_session_cookies(response, token, csrf, lifetime)
    return {"next": "done", "csrf_token": csrf, "user": _me(session)}


@step_router.post("/totp")
async def totp_step(
    body: CodeBody,
    request: Request,
    response: Response,
    session: Annotated[SessionInfo, Depends(require_any_session)],
) -> dict:
    """Check a TOTP code and make the session a full session."""
    if session.mfa_passed:
        return {"next": "done", "user": _me(session)}
    if not session.totp_enrolled:
        raise HTTPException(status.HTTP_409_CONFLICT, "Enroll TOTP first.")
    settings = get_settings(request)
    pools = get_pools(request)
    ip = client_ip(request, settings)
    box = SecretBox(settings.secret_store_key)
    result: dict | None = None
    blocked = False
    async with pools.app.connection() as conn:
        if await ratelimit.is_blocked(conn, "totp", user_id=session.user_id, client_ip=ip):
            blocked = True
        else:
            cur = await conn.execute(
                "SELECT totp_secret_enc FROM auth.app_user WHERE id = %s", (session.user_id,)
            )
            row = await cur.fetchone()
            secret = box.decrypt(bytes(row[0]), totp_context(session.user_id)) if row and row[0] else None
            ok = secret is not None and totp.verify_code(secret, body.code)
            await ratelimit.record_attempt(conn, "totp", ok, user_id=session.user_id, client_ip=ip)
            if ok:
                result = await _finish_second_step(request, response, session, conn)
    if blocked:
        raise _too_many()
    if result is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The TOTP code is not correct.")
    return result


@step_router.post("/recovery")
async def recovery_step(
    body: CodeBody,
    request: Request,
    response: Response,
    session: Annotated[SessionInfo, Depends(require_any_session)],
) -> dict:
    """Use one recovery code in place of a TOTP code. Each code works one time."""
    if session.mfa_passed:
        return {"next": "done", "user": _me(session)}
    settings = get_settings(request)
    pools = get_pools(request)
    ip = client_ip(request, settings)
    code = totp.normalize_recovery_code(body.code)
    result: dict | None = None
    blocked = False
    async with pools.app.connection() as conn:
        if await ratelimit.is_blocked(conn, "recovery", user_id=session.user_id, client_ip=ip):
            blocked = True
        else:
            cur = await conn.execute(
                "SELECT id, code_hash FROM auth.recovery_code"
                " WHERE user_id = %s AND used_at IS NULL FOR UPDATE",
                (session.user_id,),
            )
            match = None
            for row_id, code_hash in await cur.fetchall():
                if passwords.verify_password(code_hash, code):
                    match = row_id
                    break
            await ratelimit.record_attempt(
                conn, "recovery", match is not None, user_id=session.user_id, client_ip=ip
            )
            if match is not None:
                await conn.execute("UPDATE auth.recovery_code SET used_at = now() WHERE id = %s", (match,))
                result = await _finish_second_step(request, response, session, conn)
                cur = await conn.execute(
                    "SELECT count(*) FROM auth.recovery_code WHERE user_id = %s AND used_at IS NULL",
                    (session.user_id,),
                )
                left = await cur.fetchone()
                result["recovery_codes_left"] = left[0] if left else 0
    if blocked:
        raise _too_many()
    if result is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "The recovery code is not correct or was used before."
        )
    return result


def _may_enroll(session: SessionInfo) -> None:
    # A pending session can enroll only a user with no TOTP. Else the password alone could replace TOTP.
    if not session.mfa_passed and session.totp_enrolled:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Complete the TOTP step first.")


async def _check_password(request: Request, session: SessionInfo, password: str) -> None:
    """Check the password of the session user with the rate limit. Raise 401 or 429 on failure."""
    settings = get_settings(request)
    pools = get_pools(request)
    ip = client_ip(request, settings)
    name_hash = keyed_hash(settings.session_key, "login-name", session.username)
    outcome = "ok"
    async with pools.app.connection() as conn:
        if await ratelimit.is_blocked(conn, "password", name_hash=name_hash, client_ip=ip):
            outcome = "blocked"
        else:
            cur = await conn.execute("SELECT pw_hash FROM auth.app_user WHERE id = %s", (session.user_id,))
            row = await cur.fetchone()
            ok = passwords.verify_password(row[0] if row else None, password)
            await ratelimit.record_attempt(
                conn, "password", ok, user_id=session.user_id, name_hash=name_hash, client_ip=ip
            )
            outcome = "ok" if ok else "bad"
    if outcome == "blocked":
        raise _too_many()
    if outcome == "bad":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The password is not correct.")


def _enroll_context(session: SessionInfo) -> str:
    return f"totp-enroll:{session.user_id}:{session.id}"


@step_router.post("/totp/enroll/start")
async def enroll_start(
    body: PasswordBody, request: Request, session: Annotated[SessionInfo, Depends(require_any_session)]
) -> dict:
    """Start a TOTP enroll. A new enroll needs the password."""
    _may_enroll(session)
    await _check_password(request, session, body.password)
    if session.totp_enrolled:
        # One authenticator app at a time. The user deletes the old one first (POST /totp/delete).
        raise HTTPException(status.HTTP_409_CONFLICT, _ONE_TOTP)
    settings = get_settings(request)
    secret = totp.new_secret()
    expires = int(time.time()) + ENROLL_TOKEN_SECONDS
    blob = SecretBox(settings.secret_store_key).encrypt(
        struct.pack(">Q", expires) + secret, _enroll_context(session)
    )
    return {
        "secret": totp.secret_base32(secret),
        "otpauth_uri": totp.provisioning_uri(secret, session.username),
        "enroll_token": base64.urlsafe_b64encode(blob).decode().rstrip("="),
        "expires_in": ENROLL_TOKEN_SECONDS,
    }


@step_router.post("/totp/enroll/confirm")
async def enroll_confirm(
    body: EnrollConfirmBody,
    request: Request,
    response: Response,
    session: Annotated[SessionInfo, Depends(require_any_session)],
) -> dict:
    """Finish the TOTP enroll with one code. Return new recovery codes one time.

    The other sessions and the OAuth tokens of the user end.
    """
    _may_enroll(session)
    if session.totp_enrolled:
        raise HTTPException(status.HTTP_409_CONFLICT, _ONE_TOTP)
    settings = get_settings(request)
    pools = get_pools(request)
    box = SecretBox(settings.secret_store_key)
    try:
        raw = base64.urlsafe_b64decode(body.enroll_token + "=" * (-len(body.enroll_token) % 4))
        plain = box.decrypt(raw, _enroll_context(session))
    except (binascii.Error, ValueError, DecryptError):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "The enroll token is not valid. Start again."
        ) from None
    expires, secret = struct.unpack(">Q", plain[:8])[0], plain[8:]
    if expires < time.time():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The enroll token expired. Start again.")
    ip = client_ip(request, settings)
    codes = totp.new_recovery_codes()
    result: dict | None = None
    blocked = False
    async with pools.app.connection() as conn:
        if await ratelimit.is_blocked(conn, "totp", user_id=session.user_id, client_ip=ip):
            blocked = True
        else:
            ok = totp.verify_code(secret, body.code)
            await ratelimit.record_attempt(conn, "totp", ok, user_id=session.user_id, client_ip=ip)
            if ok:
                await conn.execute(
                    """
                    UPDATE auth.app_user
                       SET totp_secret_enc = %s, totp_enrolled_at = now(), updated_at = now()
                     WHERE id = %s
                    """,
                    (box.encrypt(secret, totp_context(session.user_id)), session.user_id),
                )
                await conn.execute("DELETE FROM auth.recovery_code WHERE user_id = %s", (session.user_id,))
                async with conn.cursor() as cur:
                    await cur.executemany(
                        "INSERT INTO auth.recovery_code (user_id, code_hash) VALUES (%s, %s)",
                        [(session.user_id, passwords.hash_password(c)) for c in codes],
                    )
                await revoke_other_sessions(conn, session.user_id, session.id)
                # A new TOTP secret also ends the OAuth access. The user approves each AI client again.
                await revoke_user_grants(conn, session.user_id)
                result = await _finish_second_step(request, response, session, conn)
                result["user"]["totp_enrolled"] = True
                result["recovery_codes"] = codes
    if blocked:
        raise _too_many()
    if result is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The TOTP code is not correct.")
    return result


@step_router.post("/logout")
async def logout(
    request: Request, response: Response, session: Annotated[SessionInfo, Depends(require_any_session)]
) -> dict:
    """End the current session."""
    async with get_pools(request).app.connection() as conn:
        await revoke_session(conn, session.id)
    clear_session_cookies(response)
    return {"status": "logged_out"}


@user_router.get("/me")
async def me(session: Annotated[SessionInfo, Depends(require_user)]) -> dict:
    """Return the user of the session."""
    return _me(session)


@user_router.get("/sessions")
async def list_sessions(request: Request, session: Annotated[SessionInfo, Depends(require_user)]) -> dict:
    """List the open sessions of the user."""
    async with get_pools(request).app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, device_label, created_at, last_seen_at, expires_at
              FROM auth.session
             WHERE user_id = %s AND revoked_at IS NULL AND expires_at > now() AND mfa_passed_at IS NOT NULL
             ORDER BY last_seen_at DESC
            """,
            (session.user_id,),
        )
        rows = await cur.fetchall()
    for row in rows:
        row["current"] = row["id"] == session.id
    return {"sessions": rows}


@user_router.post("/sessions/{session_id}/revoke")
async def revoke(
    session_id: int,
    request: Request,
    response: Response,
    session: Annotated[SessionInfo, Depends(require_user)],
) -> dict:
    """Revoke one session of the user."""
    async with get_pools(request).app.connection() as conn:
        done = await revoke_session(conn, session_id, user_id=session.user_id)
    if not done:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The session does not exist.")
    if session_id == session.id:
        clear_session_cookies(response)
    return {"status": "revoked"}


@user_router.post("/totp/delete")
async def totp_delete(
    body: TotpDeleteBody, request: Request, session: Annotated[SessionInfo, Depends(require_user)]
) -> dict:
    """Delete the TOTP secret and the recovery codes of the session user.

    The request needs the password and a current TOTP code. The other sessions and the OAuth tokens of
    the user end. The present session stays. The user then sets up a new authenticator app. Until then,
    the user cannot approve an AI app on the OAuth consent page, and the next login starts with the setup.
    """
    if not session.totp_enrolled:
        raise HTTPException(status.HTTP_409_CONFLICT, "No authenticator app is set up.")
    await _check_password(request, session, body.password)
    settings = get_settings(request)
    ip = client_ip(request, settings)
    box = SecretBox(settings.secret_store_key)
    outcome = "bad"
    async with get_pools(request).app.connection() as conn:
        if await ratelimit.is_blocked(conn, "totp", user_id=session.user_id, client_ip=ip):
            outcome = "blocked"
        else:
            cur = await conn.execute(
                "SELECT totp_secret_enc FROM auth.app_user WHERE id = %s", (session.user_id,)
            )
            row = await cur.fetchone()
            try:
                secret = box.decrypt(bytes(row[0]), totp_context(session.user_id)) if row and row[0] else None
            except DecryptError:
                secret = None
            ok = secret is not None and totp.verify_code(secret, body.code.strip())
            await ratelimit.record_attempt(conn, "totp", ok, user_id=session.user_id, client_ip=ip)
            if ok:
                async with conn.transaction():
                    await conn.execute(
                        """
                        UPDATE auth.app_user
                           SET totp_secret_enc = NULL, totp_enrolled_at = NULL, authorize_totp_step = NULL,
                               updated_at = now()
                         WHERE id = %s
                        """,
                        (session.user_id,),
                    )
                    await conn.execute(
                        "DELETE FROM auth.recovery_code WHERE user_id = %s", (session.user_id,)
                    )
                    await revoke_other_sessions(conn, session.user_id, session.id)
                    # A TOTP change ends each AI connection, as the command reset-totp does.
                    await revoke_user_grants(conn, session.user_id)
                outcome = "ok"
    if outcome == "blocked":
        raise _too_many()
    if outcome == "bad":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The TOTP code is not correct.")
    log.info("Auth audit: user %s deleted the TOTP secret and the recovery codes.", session.user_id)
    user = _me(session)
    user["totp_enrolled"] = False
    return {"status": "deleted", "user": user}


@user_router.post("/password")
async def change_password(
    body: PasswordChangeBody, request: Request, session: Annotated[SessionInfo, Depends(require_user)]
) -> dict:
    """Change the password. The other sessions and the OAuth tokens of the user end."""
    problem = passwords.password_problem(body.new_password)
    if problem:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, problem)
    await _check_password(request, session, body.current_password)
    async with get_pools(request).app.connection() as conn:
        await conn.execute(
            "UPDATE auth.app_user SET pw_hash = %s, pw_changed_at = now(), updated_at = now() WHERE id = %s",
            (passwords.hash_password(body.new_password), session.user_id),
        )
        await revoke_other_sessions(conn, session.user_id, session.id)
        await revoke_user_grants(conn, session.user_id)
    return {"status": "changed"}
