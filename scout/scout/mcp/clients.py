"""AI connections of the MCP server: the data of "OAuth Clients" in Settings (MCP-01, OAUTH-UI).

The API also gives each person the AI apps (OAuth clients) that hold a token of the person, and a revoke.
A revoke deletes each token and each unused code of that person and that client. The client must then
ask for a new approval (password and TOTP).

The admin also sees each client, makes a client (generic, custom or public), resets a client secret,
renames a client, deletes a client, revokes each token of a client, disables a client, and opens or
closes the /register window.
A generic client has a name and a secret only. The first approval with a Google redirect URI or a known
AI app callback gives it the URI, the kind and the refresh rule (scout.auth.oauth_store.record_redirect).

Rules:
- No function returns a token, a token hash, a code or a stored secret.
- A new client secret is returned one time only, to the admin who made it or reset it.
- A delete keeps the client row with deleted_at (soft delete), because ops.mcp_call points to it.
  A deleted client has no secret, no token and no code. It shows in no list and cannot authenticate.
- The client kind comes from the CIMD client ID or the redirect URI (scout.auth.oauth_config).
"""

from __future__ import annotations

import secrets
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.auth import oauth_config as cfg
from scout.auth import oauth_register
from scout.auth.crypto import SecretBox, new_token
from scout.auth.oauth_store import secret_context


class ClientChangeRefused(Exception):
    """Scout refused a change of a client. reason is "not_found", "pinned", "public" or "name"."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def new_client_id(kind: str) -> str:
    return f"scout-{kind.replace('_', '-')}-{secrets.token_hex(6)}"


def new_client_secret() -> str:
    return cfg.CLIENT_SECRET_PREFIX + new_token(32)


def new_client_values(redirect_uri: str, public: bool) -> tuple[str, bool]:
    """Check the values of a new client with one exact redirect URI. Return the kind and the rotation.

    Raise ValueError with a text for the admin when a value is not valid.
    """
    problem = cfg.redirect_uri_problem(redirect_uri)
    if problem:
        raise ValueError(problem)
    rotate = cfg.rotates_refresh([redirect_uri])
    if public and not rotate:
        # This client gets no refresh rotation. Thus it must have a secret (OAuth 2.1 section 4.3.1).
        raise ValueError("A client with a Google redirect URI must have a secret.")
    return cfg.client_kind_for("", [redirect_uri]), rotate


KIND_LABELS = {
    "claude": "Claude",
    "gemini": "Gemini",
    "mcp_other": "Other MCP client",
    "agent": "Scout agent",
}


def _registration(row: dict) -> str:
    if row.pop("metadata_url", None):
        return "cimd"
    if row.pop("register_window_id", None) is not None:
        return "dcr"
    return "manual"


async def list_connections(conn: AsyncConnection, user_id: int) -> list[dict[str, Any]]:
    """Return the clients that hold a live token of this user, newest use first."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT c.id, c.client_id, c.client_kind, c.client_name, c.redirect_uris,
                   c.disabled_at IS NOT NULL AS disabled,
                   min(t.created_at) AS connected_at,
                   max(t.last_used_at) AS last_used_at,
                   max(t.expires_at) FILTER (WHERE t.kind = 'refresh') AS refresh_expires_at,
                   count(*) FILTER (WHERE t.kind = 'access') AS access_tokens,
                   count(*) FILTER (WHERE t.kind = 'refresh') AS refresh_tokens,
                   array(SELECT DISTINCT s FROM auth.oauth_token t2, unnest(t2.scopes) s
                          WHERE t2.user_id = %(user)s AND t2.client_id = c.id
                            AND t2.revoked_at IS NULL AND t2.expires_at > now()
                          ORDER BY s) AS scopes
              FROM auth.oauth_token t
              JOIN auth.oauth_client c ON c.id = t.client_id
             WHERE t.user_id = %(user)s AND t.revoked_at IS NULL AND t.expires_at > now()
             GROUP BY c.id
             ORDER BY max(coalesce(t.last_used_at, t.created_at)) DESC
            """,
            {"user": user_id},
        )
        rows = await cur.fetchall()
    out = []
    for row in rows:
        row["kind_label"] = KIND_LABELS.get(row["client_kind"], row["client_kind"])
        # Keep the order of cfg.ALL_SCOPES for the display.
        row["scopes"] = [s for s in cfg.ALL_SCOPES if s in row["scopes"]]
        row["read_only"] = cfg.SCOPE_WRITE not in row["scopes"]
        out.append(row)
    return out


async def revoke_connection(conn: AsyncConnection, user_id: int, client_row_id: int) -> int:
    """Delete each token and each unused code of one user and one client. Return the token count."""
    cur = await conn.execute(
        "DELETE FROM auth.oauth_token WHERE user_id = %s AND client_id = %s", (user_id, client_row_id)
    )
    removed = cur.rowcount
    await conn.execute(
        "DELETE FROM auth.oauth_code WHERE user_id = %s AND client_id = %s AND used_at IS NULL",
        (user_id, client_row_id),
    )
    return removed


async def list_clients(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return each client for the admin, with the live token count for each user."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT c.id, c.client_id, c.client_kind, c.client_name, c.redirect_uris, c.token_auth_method,
                   c.rotate_refresh, c.metadata_url, c.register_window_id, c.created_at, c.disabled_at,
                   (SELECT max(t.last_used_at) FROM auth.oauth_token t WHERE t.client_id = c.id)
                     AS last_used_at,
                   coalesce((SELECT json_agg(json_build_object('user', u.display_name, 'tokens', n.n)
                                             ORDER BY u.display_name)
                               FROM (SELECT t.user_id, count(*) AS n FROM auth.oauth_token t
                                      WHERE t.client_id = c.id AND t.revoked_at IS NULL
                                        AND t.expires_at > now()
                                      GROUP BY t.user_id) n
                               JOIN auth.app_user u ON u.id = n.user_id), '[]'::json) AS users
              FROM auth.oauth_client c
             WHERE c.deleted_at IS NULL AND c.pending_at IS NULL
             ORDER BY c.disabled_at IS NOT NULL, c.id
            """
        )
        rows = await cur.fetchall()
    for row in rows:
        row["registration"] = _registration(row)
        row["kind_label"] = KIND_LABELS.get(row["client_kind"], row["client_kind"])
        row["confidential"] = row.pop("token_auth_method") != "none"
    return rows


async def registration_state(conn: AsyncConnection) -> dict[str, Any]:
    """Return the state of "Client registration": on or off, the end time and the pending clients."""
    window = await oauth_register.open_window_now(conn)
    pending = await oauth_register.pending_clients(conn)
    for row in pending:
        row["kind_label"] = KIND_LABELS.get(row["client_kind"], row["client_kind"])
    return {
        "on": window is not None,
        "open_until": window.open_until if window else None,
        "minutes": cfg.REGISTER_DEFAULT_MINUTES,
        "pending": pending,
    }


async def register_window(conn: AsyncConnection) -> dict[str, Any] | None:
    """Return the open /register window, or None."""
    window = await oauth_register.open_window_now(conn)
    if window is None:
        return None
    return {
        "id": window.id,
        "open_until": window.open_until,
        "max_clients": window.max_clients,
        "registered": window.registered,
    }


async def add_generic(conn: AsyncConnection, box: SecretBox, name: str) -> dict[str, Any]:
    """Make a generic confidential client with a name and a secret only. Return the client ID and the secret.

    The client has no redirect URI. The first approval with a Google redirect URI or a known AI app
    callback adds the URI and sets the kind. The secret is stored encrypted with the secret store key.
    Scout shows the plain secret one time.
    """
    client_id = new_client_id("client")
    secret = new_client_secret()
    cur = await conn.execute(
        """
        INSERT INTO auth.oauth_client
               (client_id, client_kind, client_name, redirect_uris, token_auth_method, client_secret_enc,
                rotate_refresh)
        VALUES (%s, 'mcp_other', %s, '{}', 'client_secret_post', %s, true)
        RETURNING id
        """,
        (
            client_id,
            oauth_register.clean_name(name) or "AI app",
            box.encrypt(secret.encode(), secret_context(client_id)),
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return {"id": row[0], "client_id": client_id, "client_secret": secret}


async def add_client(
    conn: AsyncConnection, box: SecretBox, name: str, redirect_uri: str, public: bool
) -> dict[str, Any]:
    """Make a client with one exact redirect URI. Return the client ID and the secret (None if public).

    Raise ValueError when the redirect URI is not valid, or when a public client has a Google URI.
    The secret is stored encrypted with the secret store key. Scout shows the plain secret one time.
    """
    kind, rotate = new_client_values(redirect_uri, public)
    client_id = new_client_id(kind)
    secret = None if public else new_client_secret()
    cur = await conn.execute(
        """
        INSERT INTO auth.oauth_client
               (client_id, client_kind, client_name, redirect_uris, token_auth_method, client_secret_enc,
                rotate_refresh)
        VALUES (%s, %s, %s, ARRAY[%s], %s, %s, %s)
        RETURNING id
        """,
        (
            client_id,
            kind,
            oauth_register.clean_name(name) or "Custom client",
            redirect_uri,
            "none" if public else "client_secret_post",
            None if secret is None else box.encrypt(secret.encode(), secret_context(client_id)),
            rotate,
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return {"id": row[0], "client_id": client_id, "client_secret": secret}


async def _client_for_change(conn: AsyncConnection, client_row_id: int) -> dict[str, Any]:
    """Lock and return the row of a client that is not deleted. Refuse an unknown client.

    The key "pinned" is true for a client with a published identity (CIMD), for example Claude.
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, client_id, token_auth_method, metadata_url FROM auth.oauth_client
             WHERE id = %s AND deleted_at IS NULL
               FOR UPDATE
            """,
            (client_row_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise ClientChangeRefused("not_found", "No client has this ID.")
    row["pinned"] = row["metadata_url"] is not None or row["client_id"] in cfg.CIMD_ALLOWLIST
    return row


async def _end_grants(conn: AsyncConnection, client_row_id: int, *, delete: bool) -> int:
    """Revoke or delete each token of a client, and delete each of its unused codes. Return the count."""
    if delete:
        cur = await conn.execute("DELETE FROM auth.oauth_token WHERE client_id = %s", (client_row_id,))
        await conn.execute("DELETE FROM auth.oauth_code WHERE client_id = %s", (client_row_id,))
    else:
        cur = await conn.execute(
            "UPDATE auth.oauth_token SET revoked_at = now() WHERE client_id = %s AND revoked_at IS NULL",
            (client_row_id,),
        )
        await conn.execute(
            "DELETE FROM auth.oauth_code WHERE client_id = %s AND used_at IS NULL", (client_row_id,)
        )
    return cur.rowcount


async def reset_secret(conn: AsyncConnection, box: SecretBox, client_row_id: int) -> dict[str, Any]:
    """Give a client a new secret. Revoke each of its tokens and delete each of its unused codes.

    Return the client ID and the new secret. Scout shows the plain secret one time. The old secret
    stops at once. Raise ClientChangeRefused for an unknown client, a pinned CIMD client or a public client.
    """
    async with conn.transaction():
        row = await _client_for_change(conn, client_row_id)
        if row["pinned"]:
            raise ClientChangeRefused(
                "pinned",
                "This client uses a published identity (CIMD), for example Claude. It has no secret.",
            )
        if row["token_auth_method"] == "none":  # noqa: S105 (a method name, not a secret)
            raise ClientChangeRefused("public", "This client is public. It has no secret to reset.")
        secret = new_client_secret()
        await conn.execute(
            "UPDATE auth.oauth_client SET client_secret_enc = %s WHERE id = %s",
            (box.encrypt(secret.encode(), secret_context(row["client_id"])), client_row_id),
        )
        revoked = await _end_grants(conn, client_row_id, delete=False)
    return {
        "id": client_row_id,
        "client_id": row["client_id"],
        "client_secret": secret,
        "revoked_tokens": revoked,
    }


async def delete_client(conn: AsyncConnection, client_row_id: int) -> dict[str, Any]:
    """Delete a client: erase its secret, delete each of its tokens and codes, and hide the row.

    The row stays with deleted_at, because ops.mcp_call points to it (audit history).
    A pinned CIMD client (Claude) loses its tokens too. Its deleted row gets a new client_id text, so
    that the next request of the pinned client makes a new row. Each person must then approve again.
    Raise ClientChangeRefused for an unknown client.
    """
    async with conn.transaction():
        row = await _client_for_change(conn, client_row_id)
        removed = await _end_grants(conn, client_row_id, delete=True)
        await conn.execute(
            """
            UPDATE auth.oauth_client
               SET deleted_at = now(), disabled_at = coalesce(disabled_at, now()), client_secret_enc = NULL,
                   redirect_bind_prefix = NULL, redirect_bind_until = NULL,
                   client_id = CASE WHEN %s THEN 'deleted:' || id || ':' || client_id ELSE client_id END
             WHERE id = %s
            """,
            (row["pinned"], client_row_id),
        )
    return {"id": client_row_id, "client_id": row["client_id"], "removed_tokens": removed}


async def rename(conn: AsyncConnection, client_row_id: int, name: str) -> str:
    """Change the display name of a client. Return the stored name.

    The name is display text only. It has no effect on the client kind.
    Raise ClientChangeRefused for an unknown client or an empty name.
    """
    clean = oauth_register.clean_name(name)
    if not clean:
        raise ClientChangeRefused("name", "The name must have one visible character or more.")
    cur = await conn.execute(
        "UPDATE auth.oauth_client SET client_name = %s WHERE id = %s AND deleted_at IS NULL",
        (clean, client_row_id),
    )
    if cur.rowcount != 1:
        raise ClientChangeRefused("not_found", "No client has this ID.")
    return clean


async def revoke_all(conn: AsyncConnection, client_row_id: int) -> int:
    """Delete each token and each code of a client for each person. Return the token count.

    The client stays active. Each person must approve the app again.
    Raise ClientChangeRefused for an unknown client.
    """
    async with conn.transaction():
        await _client_for_change(conn, client_row_id)
        return await _end_grants(conn, client_row_id, delete=True)


async def disable(conn: AsyncConnection, client_row_id: int) -> bool:
    """Disable a client and revoke each of its tokens.

    A CIMD client (Claude) can be disabled too. Then no Claude account can connect until the admin
    enables it again. Each person can revoke only the own tokens instead.
    """
    cur = await conn.execute(
        "UPDATE auth.oauth_client SET disabled_at = now() WHERE id = %s AND disabled_at IS NULL",
        (client_row_id,),
    )
    if cur.rowcount != 1:
        return False
    await conn.execute(
        "UPDATE auth.oauth_token SET revoked_at = now() WHERE client_id = %s AND revoked_at IS NULL",
        (client_row_id,),
    )
    return True


async def enable(conn: AsyncConnection, client_row_id: int) -> bool:
    """Enable a disabled client. Its old tokens stay revoked. Each person must approve again."""
    cur = await conn.execute(
        "UPDATE auth.oauth_client SET disabled_at = NULL"
        " WHERE id = %s AND disabled_at IS NOT NULL AND deleted_at IS NULL",
        (client_row_id,),
    )
    return cur.rowcount == 1
