"""Dynamic Client Registration (RFC 7591) inside a short admin window (PLAN.md section 7.1).

Rules:
- /register is closed by default. It gives 403.
- The admin turns on "Client registration" in Admin > Settings or runs "oauth_admin open-register".
  This opens a window of 15 minutes or less that accepts one client by default. The last permitted
  registration closes the window. With no registration, the window ends by itself.
- A registration makes a pending client (OAUTH-UI). The answer to the app is a normal RFC 7591 answer.
  A pending client cannot get a code or a token. The admin approves or denies it in Admin > Settings,
  on the /authorize consent page (the approval of an admin also approves the client) or with a command.
- Only one pending client exists at a time. A second registration gets an error.
- Approve makes the client active. Deny deletes the pending client. Each of them closes the window.
- Each redirect URI must pass the redirect URI rules of oauth_config. Scout stores the exact URIs.
- The client kind comes from the redirect URIs, never from client_name.
- Google redirect URIs give a client with no refresh rotation. Other clients rotate.
- A client with a Google redirect URI must use a secret. Its refresh tokens do not rotate, so a public
  client of this kind has no protection against a leaked refresh token (OAuth 2.1 section 4.3.1).
- A confidential client gets a secret. Scout stores it encrypted with the secret store key.
"""

from __future__ import annotations

import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.auth import oauth_config as cfg
from scout.auth.crypto import SecretBox, new_token
from scout.auth.oauth_store import OAuthError, secret_context

AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")
GRANT_TYPES = ("authorization_code", "refresh_token")
MAX_BODY_BYTES = 16 * 1024


@dataclass(frozen=True)
class ClientMetadata:
    """Checked registration values."""

    redirect_uris: tuple[str, ...]
    token_auth_method: str
    grant_types: tuple[str, ...]
    client_name: str | None
    client_kind: str
    rotate_refresh: bool


@dataclass(frozen=True)
class RegisterWindow:
    """One open registration window."""

    id: int
    open_until: datetime
    max_clients: int
    registered: int


def _bad(error: str, text: str) -> OAuthError:
    return OAuthError(error, text, 400)


def clean_name(value: Any) -> str | None:
    """Return a display name with no control characters, or None. The name is display text only."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise _bad("invalid_client_metadata", "client_name must be a string.")
    text = "".join(ch for ch in value if unicodedata.category(ch)[0] != "C").strip()
    return text[: cfg.MAX_CLIENT_NAME_LENGTH] or None


def check_metadata(body: Any) -> ClientMetadata:
    """Check a registration request body. Raise OAuthError with an RFC 7591 error code."""
    if not isinstance(body, dict):
        raise _bad("invalid_client_metadata", "The body must be a JSON object.")
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) for u in uris):
        raise _bad("invalid_redirect_uri", "redirect_uris must be a list of 1 or more strings.")
    if len(uris) > cfg.MAX_REDIRECT_URIS:
        raise _bad("invalid_redirect_uri", f"Scout accepts {cfg.MAX_REDIRECT_URIS} redirect URIs or fewer.")
    unique: list[str] = []
    for uri in uris:
        problem = cfg.redirect_uri_problem(uri)
        if problem is not None:
            raise _bad("invalid_redirect_uri", problem)
        if uri not in unique:
            unique.append(uri)
    # RFC 7591 section 2: the default method is client_secret_basic.
    method = body.get("token_endpoint_auth_method", "client_secret_basic")
    if method not in AUTH_METHODS:
        raise _bad("invalid_client_metadata", "token_endpoint_auth_method is not supported.")
    if method == "none" and not cfg.rotates_refresh(unique):
        raise _bad(
            "invalid_client_metadata",
            "A client with a Google redirect URI must use a client secret. Use client_secret_basic or "
            "client_secret_post.",
        )
    grants = body.get("grant_types", ["authorization_code"])
    if not isinstance(grants, list) or not grants or any(g not in GRANT_TYPES for g in grants):
        raise _bad(
            "invalid_client_metadata", "Scout supports the grant types authorization_code and refresh_token."
        )
    if "authorization_code" not in grants:
        raise _bad("invalid_client_metadata", "The grant type authorization_code is necessary.")
    responses = body.get("response_types", ["code"])
    if responses != ["code"]:
        raise _bad("invalid_client_metadata", "Scout supports only the response type code.")
    scope = body.get("scope")
    if scope is not None:
        if not isinstance(scope, str):
            raise _bad("invalid_client_metadata", "scope must be a string.")
        unknown = [s for s in scope.split() if s not in cfg.ALL_SCOPES and s not in cfg.IGNORED_SCOPES]
        if unknown:
            raise _bad("invalid_client_metadata", "The scope has an unknown value.")
    # The client ID does not exist yet. Thus the kind comes only from the redirect URIs.
    return ClientMetadata(
        redirect_uris=tuple(unique),
        token_auth_method=method,
        grant_types=tuple(dict.fromkeys(grants)),
        client_name=clean_name(body.get("client_name")),
        client_kind=cfg.client_kind_for("", unique),
        rotate_refresh=cfg.rotates_refresh(unique),
    )


def new_dcr_client_id(kind: str) -> str:
    return f"scout-dcr-{kind.replace('_', '-')}-{secrets.token_hex(6)}"


async def open_window(
    conn: AsyncConnection, actor: str, minutes: int = cfg.REGISTER_DEFAULT_MINUTES, max_clients: int = 1
) -> RegisterWindow:
    """Close each open window, then open a new window. Raise ValueError for a bad value."""
    if not 1 <= minutes <= cfg.REGISTER_MAX_MINUTES:
        raise ValueError(f"The window must be 1 to {cfg.REGISTER_MAX_MINUTES} minutes.")
    if not 1 <= max_clients <= 3:
        raise ValueError("The window must accept 1 to 3 clients.")
    await conn.execute("UPDATE auth.oauth_register_window SET closed_at = now() WHERE closed_at IS NULL")
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO auth.oauth_register_window (opened_by, open_until, max_clients)
            VALUES (%s, now() + %s, %s)
            RETURNING id, open_until, max_clients, registered
            """,
            (actor, timedelta(minutes=minutes), max_clients),
        )
        row = await cur.fetchone()
    assert row is not None
    return RegisterWindow(**row)


async def close_windows(conn: AsyncConnection) -> int:
    """Close each open window. Return the count."""
    cur = await conn.execute(
        "UPDATE auth.oauth_register_window SET closed_at = now() WHERE closed_at IS NULL"
    )
    return cur.rowcount


async def open_window_now(conn: AsyncConnection, lock: bool = False) -> RegisterWindow | None:
    """Return the open window, or None. With lock=True, lock the row until the transaction ends."""
    sql = """
        SELECT id, open_until, max_clients, registered FROM auth.oauth_register_window
         WHERE closed_at IS NULL AND open_until > now() AND registered < max_clients
         ORDER BY id DESC LIMIT 1
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql + (" FOR UPDATE" if lock else ""))
        row = await cur.fetchone()
    return RegisterWindow(**row) if row else None


async def pending_clients(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return each client that waits for the approval of the admin (one row or none)."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, client_id, client_kind, client_name, redirect_uris, pending_at AS registered_at,
                   host(registered_ip) AS registered_ip
              FROM auth.oauth_client
             WHERE pending_at IS NOT NULL AND deleted_at IS NULL
             ORDER BY id
            """
        )
        return await cur.fetchall()


async def approve_pending(conn: AsyncConnection, client_row_id: int) -> bool:
    """Make a pending client active and close each window. Return False when no such pending client."""
    async with conn.transaction():
        cur = await conn.execute(
            "UPDATE auth.oauth_client SET pending_at = NULL"
            " WHERE id = %s AND pending_at IS NOT NULL AND deleted_at IS NULL",
            (client_row_id,),
        )
        if cur.rowcount != 1:
            return False
        await close_windows(conn)
    return True


async def deny_pending(conn: AsyncConnection, client_row_id: int) -> bool:
    """Delete a pending client and close each window. Return False when no such pending client.

    A pending client was never active. It has no code, no token and no audit row.
    """
    async with conn.transaction():
        cur = await conn.execute(
            "DELETE FROM auth.oauth_client WHERE id = %s AND pending_at IS NOT NULL AND deleted_at IS NULL",
            (client_row_id,),
        )
        if cur.rowcount != 1:
            return False
        await close_windows(conn)
    return True


async def notify_admins(conn: AsyncConnection, client_row_id: int, name: str | None) -> None:
    """Write one admin notification for a new pending client. The worker sends it as a push (L8)."""
    await conn.execute(
        """
        INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
        VALUES (NULL, 'oauth.registration', 'warning', 'An app asks to register', %s, '/admin/settings',
                jsonb_build_object('oauth_client_id', %s::int))
        """,
        (f"App name: {name or 'no name'}. Approve or deny it in Admin, Settings.", client_row_id),
    )


async def register_client(
    conn: AsyncConnection,
    box: SecretBox,
    window: RegisterWindow,
    meta: ClientMetadata,
    client_ip: str | None = None,
) -> dict[str, Any]:
    """Store a new pending client in the locked window. Return the RFC 7591 response body.

    The caller checks first that no other pending client exists.
    """
    client_id = new_dcr_client_id(meta.client_kind)
    secret = None if meta.token_auth_method == "none" else cfg.CLIENT_SECRET_PREFIX + new_token(32)  # noqa: S105
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO auth.oauth_client
                   (client_id, client_kind, client_name, redirect_uris, token_auth_method, client_secret_enc,
                    rotate_refresh, register_window_id, pending_at, registered_ip)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now(), %s)
            RETURNING id, extract(epoch FROM created_at)::bigint AS issued_at
            """,
            (
                client_id,
                meta.client_kind,
                meta.client_name,
                list(meta.redirect_uris),
                meta.token_auth_method,
                None if secret is None else box.encrypt(secret.encode(), secret_context(client_id)),
                meta.rotate_refresh,
                window.id,
                client_ip,
            ),
        )
        row = await cur.fetchone()
    await conn.execute(
        """
        UPDATE auth.oauth_register_window
           SET registered = registered + 1,
               closed_at = CASE WHEN registered + 1 >= max_clients THEN now() END
         WHERE id = %s
        """,
        (window.id,),
    )
    assert row is not None
    await notify_admins(conn, row["id"], meta.client_name)
    out: dict[str, Any] = {
        "client_id": client_id,
        "client_id_issued_at": row["issued_at"] if row else None,
        "redirect_uris": list(meta.redirect_uris),
        "token_endpoint_auth_method": meta.token_auth_method,
        "grant_types": list(meta.grant_types),
        "response_types": ["code"],
    }
    if meta.client_name:
        out["client_name"] = meta.client_name
    if secret is not None:
        out["client_secret"] = secret
        out["client_secret_expires_at"] = 0
    return out
