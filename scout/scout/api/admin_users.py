"""Admin user allowlist management and HTML welcome email queueing.

Admins add allowlisted emails for Google OIDC login, optionally queueing a branded HTML
welcome email via ops.outbox (sent by the worker through Cloudflare Email Sending).
"""

from __future__ import annotations

import logging
import re
import secrets
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from scout.auth.deps import check_change, get_pools, require_admin
from scout.auth.oauth_store import revoke_user_grants
from scout.auth.sessions import SessionInfo
from scout.notify import MAIL_SOURCE

log = logging.getLogger("scout.admin.users")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME_SAFE_RE = re.compile(r"^[a-z0-9_.+@-]{1,254}$")

router = APIRouter(
    prefix="/api/admin/users",
    tags=["admin-users"],
    dependencies=[Depends(require_admin), Depends(check_change)],
)


class InviteUserBody(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    display_name: str | None = Field(default=None, max_length=80)
    role: Literal["admin", "member"] = "member"
    send_welcome: bool = True


class UpdateUserBody(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    email: str | None = Field(default=None, min_length=3, max_length=254)
    role: Literal["admin", "member"] | None = None
    disabled: bool | None = None


def _normalize_email(raw: str) -> str:
    email = raw.strip().lower()
    if not _EMAIL_RE.fullmatch(email) or len(email) > 254:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Enter a valid email address.")
    return email


def _default_display_name(email: str) -> str:
    local = email.split("@", 1)[0].replace(".", " ").replace("_", " ").replace("-", " ").strip()
    return (local.title() if local else email)[:80]


def _safe_username(email: str) -> str:
    if _USERNAME_SAFE_RE.fullmatch(email):
        return email
    sanitized = re.sub(r"[^a-z0-9_.+@-]+", "_", email)[:240]
    return sanitized or f"user_{secrets.token_hex(4)}"


async def _queue_welcome_email(
    conn,
    *,
    user_id: int,
    email: str,
    display_name: str,
    invited_by: str,
) -> None:
    payload = {
        "source": MAIL_SOURCE,
        "kind": "welcome",
        "to_email": email,
        "display_name": display_name,
        "invited_by": invited_by,
    }
    dedupe_key = f"welcome:{user_id}:{secrets.token_hex(6)}"
    await conn.execute(
        """
        INSERT INTO ops.outbox (channel, user_id, payload, dedupe_key)
        VALUES ('mail', %s, %s, %s)
        """,
        (user_id, Jsonb(payload), dedupe_key),
    )
    await conn.execute(
        "UPDATE auth.app_user SET welcome_sent_at = now(), updated_at = now() WHERE id = %s",
        (user_id,),
    )


async def _fetch_user_row(conn, user_id: int) -> dict[str, Any] | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT u.id,
                   u.username,
                   u.email,
                   u.display_name,
                   u.role,
                   u.google_sub IS NOT NULL AS google_linked,
                   u.disabled_at IS NOT NULL AS disabled,
                   u.invited_at,
                   u.welcome_sent_at,
                   u.last_login_at,
                   u.created_at,
                   w.state AS welcome_status,
                   w.last_error AS welcome_error
              FROM auth.app_user u
              LEFT JOIN LATERAL (
                SELECT o.state, o.last_error
                  FROM ops.outbox o
                 WHERE o.channel = 'mail'
                   AND o.user_id = u.id
                   AND o.payload->>'kind' = 'welcome'
                 ORDER BY o.created_at DESC
                 LIMIT 1
              ) w ON true
             WHERE u.id = %s
               AND u.role IN ('admin', 'member')
            """,
            (user_id,),
        )
        return await cur.fetchone()


async def _active_admin_count(conn, exclude_user_id: int | None = None) -> int:
    cur = await conn.execute(
        """
        SELECT count(*)
          FROM auth.app_user
         WHERE role = 'admin'
           AND disabled_at IS NULL
           AND (%s::int IS NULL OR id <> %s::int)
        """,
        (exclude_user_id, exclude_user_id),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


@router.get("")
async def list_users(request: Request) -> dict[str, Any]:
    """List all allowlisted human users and welcome email delivery status."""
    async with get_pools(request).app.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT u.id,
                       u.username,
                       u.email,
                       u.display_name,
                       u.role,
                       u.google_sub IS NOT NULL AS google_linked,
                       u.disabled_at IS NOT NULL AS disabled,
                       u.invited_at,
                       u.welcome_sent_at,
                       u.last_login_at,
                       u.created_at,
                       w.state AS welcome_status,
                       w.last_error AS welcome_error
                  FROM auth.app_user u
                  LEFT JOIN LATERAL (
                    SELECT o.state, o.last_error
                      FROM ops.outbox o
                     WHERE o.channel = 'mail'
                       AND o.user_id = u.id
                       AND o.payload->>'kind' = 'welcome'
                     ORDER BY o.created_at DESC
                     LIMIT 1
                  ) w ON true
                 WHERE u.role IN ('admin', 'member')
                 ORDER BY (u.disabled_at IS NOT NULL) ASC, (u.role = 'admin') DESC, u.id ASC
                """
            )
            users = await cur.fetchall()
        cur_p = await conn.execute("SELECT enabled FROM jobs.provider WHERE key = 'cloudflare-email'")
        prow = await cur_p.fetchone()
    return {
        "users": users,
        "email_enabled": bool(prow and prow[0]),
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def invite_user(
    body: InviteUserBody,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict[str, Any]:
    """Add an email to the login allowlist and optionally queue an HTML welcome email."""
    email = _normalize_email(body.email)
    display_name = (body.display_name or "").strip()[:80] or _default_display_name(email)
    inviter = session.display_name or session.email or session.username

    async with get_pools(request).app.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, role, disabled_at IS NOT NULL AS disabled
                  FROM auth.app_user
                 WHERE email = %s OR lower(username) = %s
                 LIMIT 1
                """,
                (email, email),
            )
            existing = await cur.fetchone()

        if existing is not None:
            if existing["role"] not in ("admin", "member"):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "That address conflicts with a system account.",
                )
            if not existing["disabled"]:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "This email is already on the allowlist.",
                )
            # Re-enable a previously disabled account.
            user_id = int(existing["id"])
            await conn.execute(
                """
                UPDATE auth.app_user
                   SET email = %s,
                       display_name = %s,
                       role = %s,
                       disabled_at = NULL,
                       invited_by_user_id = %s,
                       invited_at = now(),
                       updated_at = now()
                 WHERE id = %s
                """,
                (email, display_name, body.role, session.user_id, user_id),
            )
        else:
            username = _safe_username(email)
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    """
                    INSERT INTO auth.app_user
                           (username, email, display_name, role, invited_by_user_id, invited_at)
                    VALUES (%s, %s, %s, %s, %s, now())
                    RETURNING id
                    """,
                    (username, email, display_name, body.role, session.user_id),
                )
                row = await cur.fetchone()
            assert row is not None
            user_id = int(row["id"])

        if body.send_welcome:
            await _queue_welcome_email(
                conn,
                user_id=user_id,
                email=email,
                display_name=display_name,
                invited_by=inviter,
            )

        user = await _fetch_user_row(conn, user_id)

    log.info(
        "Admin %s added user %s (role=%s, welcome=%s).",
        session.user_id,
        user_id,
        body.role,
        body.send_welcome,
    )
    return {"user": user, "welcome_queued": body.send_welcome}


@router.patch("/{user_id}")
async def update_user(
    user_id: int,
    body: UpdateUserBody,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict[str, Any]:
    """Update display name, email, role, or disabled state of an allowlisted user."""
    async with get_pools(request).app.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, email, display_name, role, disabled_at IS NOT NULL AS disabled
                  FROM auth.app_user
                 WHERE id = %s AND role IN ('admin', 'member')
                """,
                (user_id,),
            )
            target = await cur.fetchone()
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")

        new_disabled = target["disabled"] if body.disabled is None else body.disabled
        new_role = target["role"] if body.role is None else body.role

        if user_id == session.user_id and new_disabled:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "You cannot disable your own account.")
        if target["role"] == "admin" and (new_disabled or new_role != "admin"):
            if await _active_admin_count(conn, exclude_user_id=user_id) < 1:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "At least one active admin account is required.",
                )

        new_email = target["email"]
        if body.email is not None:
            new_email = _normalize_email(body.email)
            dup = await conn.execute(
                "SELECT id FROM auth.app_user WHERE email = %s AND id <> %s",
                (new_email, user_id),
            )
            if await dup.fetchone() is not None:
                raise HTTPException(status.HTTP_409_CONFLICT, "Another user already has that email.")

        new_name = target["display_name"] if body.display_name is None else body.display_name.strip()[:80]
        if not new_name:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Display name cannot be empty.")

        async with conn.transaction():
            await conn.execute(
                """
                UPDATE auth.app_user
                   SET email = %s,
                       display_name = %s,
                       role = %s,
                       disabled_at = CASE
                         WHEN %s THEN COALESCE(disabled_at, now())
                         ELSE NULL
                       END,
                       updated_at = now()
                 WHERE id = %s
                """,
                (new_email, new_name, new_role, new_disabled, user_id),
            )
            if new_disabled:
                await conn.execute(
                    "UPDATE auth.session SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL",
                    (user_id,),
                )
                await revoke_user_grants(conn, user_id)

        user = await _fetch_user_row(conn, user_id)

    log.info(
        "Admin %s updated user %s (role=%s, disabled=%s).",
        session.user_id,
        user_id,
        new_role,
        new_disabled,
    )
    return {"user": user}


@router.post("/{user_id}/resend-welcome")
async def resend_welcome(
    user_id: int,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict[str, Any]:
    """Queue a fresh HTML welcome email for an active allowlisted user."""
    inviter = session.display_name or session.email or session.username
    async with get_pools(request).app.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, email, display_name, disabled_at IS NOT NULL AS disabled
                  FROM auth.app_user
                 WHERE id = %s AND role IN ('admin', 'member')
                """,
                (user_id,),
            )
            target = await cur.fetchone()
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
        if target["disabled"]:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "Enable this user before sending a welcome email."
            )
        if not target["email"]:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Set an email address for this user first.")

        await _queue_welcome_email(
            conn,
            user_id=user_id,
            email=str(target["email"]),
            display_name=str(target["display_name"] or target["email"]),
            invited_by=inviter,
        )
        user = await _fetch_user_row(conn, user_id)

    return {"user": user, "welcome_queued": True}


@router.delete("/{user_id}")
async def delete_invited_user(
    user_id: int,
    request: Request,
    session: Annotated[SessionInfo, Depends(require_admin)],
) -> dict[str, str]:
    """Delete an invited user who has never signed in. Signed-in users must be disabled instead."""
    if user_id == session.user_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You cannot remove your own account.")
    async with get_pools(request).app.connection() as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, role, google_sub, last_login_at
                  FROM auth.app_user
                 WHERE id = %s AND role IN ('admin', 'member')
                """,
                (user_id,),
            )
            target = await cur.fetchone()
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found.")
        if target["google_sub"] is not None or target["last_login_at"] is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This user has already signed in. Disable the account instead to preserve history.",
            )
        if target["role"] == "admin" and await _active_admin_count(conn, exclude_user_id=user_id) < 1:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "At least one active admin account is required.",
            )
        await conn.execute("DELETE FROM auth.app_user WHERE id = %s", (user_id,))
    return {"status": "deleted"}
