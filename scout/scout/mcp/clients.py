"""AI connections of the MCP server: the data of the Settings page "AI connections" (work package MCP-01).

Each person sees the AI apps (OAuth clients) that hold a token of the person, and can revoke them.
A revoke deletes each token and each unused code of that person and that client. The client must then
ask for a new approval (password and TOTP).

The admin also sees each client, makes a manual Gemini client, opens a new bind window, disables a
client, and opens or closes the /register window.

Rules:
- No function returns a token, a token hash, a code or a stored secret.
- A new Gemini client secret is returned one time only, to the admin who made it.
- The client kind comes from the CIMD client ID or the redirect URI (scout.auth.oauth_config).
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.auth import oauth_config as cfg
from scout.auth import oauth_register
from scout.auth.crypto import SecretBox, new_token
from scout.auth.oauth_store import secret_context

MAX_BIND_MINUTES = 60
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
                   CASE WHEN c.redirect_bind_until > now() THEN c.redirect_bind_until END AS bind_until,
                   coalesce((SELECT json_agg(json_build_object('user', u.display_name, 'tokens', n.n)
                                             ORDER BY u.display_name)
                               FROM (SELECT t.user_id, count(*) AS n FROM auth.oauth_token t
                                      WHERE t.client_id = c.id AND t.revoked_at IS NULL
                                        AND t.expires_at > now()
                                      GROUP BY t.user_id) n
                               JOIN auth.app_user u ON u.id = n.user_id), '[]'::json) AS users
              FROM auth.oauth_client c
             ORDER BY c.disabled_at IS NOT NULL, c.id
            """
        )
        rows = await cur.fetchall()
    for row in rows:
        row["registration"] = _registration(row)
        row["kind_label"] = KIND_LABELS.get(row["client_kind"], row["client_kind"])
        row["confidential"] = row.pop("token_auth_method") != "none"
    return rows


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


def _bind_window(minutes: int) -> timedelta:
    if not 1 <= minutes <= MAX_BIND_MINUTES:
        raise ValueError(f"The bind window must be 1 to {MAX_BIND_MINUTES} minutes.")
    return timedelta(minutes=minutes)


async def add_gemini(conn: AsyncConnection, box: SecretBox, label: str, minutes: int) -> dict[str, Any]:
    """Make a manual Gemini client with an open bind window. Return the client ID and the secret.

    The secret is stored encrypted with the secret store key. Scout shows the plain secret one time.
    """
    window = _bind_window(minutes)
    label = oauth_register.clean_name(label) or "Gemini"
    client_id = f"scout-gemini-{secrets.token_hex(6)}"
    secret = cfg.CLIENT_SECRET_PREFIX + new_token(32)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO auth.oauth_client
                   (client_id, client_kind, client_name, redirect_uris, token_auth_method, client_secret_enc,
                    rotate_refresh, redirect_bind_prefix, redirect_bind_until)
            VALUES (%s, 'gemini', %s, '{}', 'client_secret_post', %s, false, %s, now() + %s)
            RETURNING id, redirect_bind_until AS bind_until
            """,
            (
                client_id,
                f"Gemini ({label})"[: cfg.MAX_CLIENT_NAME_LENGTH],
                box.encrypt(secret.encode(), secret_context(client_id)),
                cfg.GOOGLE_REDIRECT_PREFIX,
                window,
            ),
        )
        row = await cur.fetchone()
    assert row is not None
    return {"id": row["id"], "client_id": client_id, "client_secret": secret, "bind_until": row["bind_until"]}


async def rebind(conn: AsyncConnection, client_row_id: int, minutes: int) -> bool:
    """Remove the redirect URI of a Gemini client and open a new bind window. Revoke its tokens."""
    window = _bind_window(minutes)
    cur = await conn.execute(
        """
        UPDATE auth.oauth_client
           SET redirect_uris = '{}', redirect_bind_prefix = %s, redirect_bind_until = now() + %s
         WHERE id = %s AND client_kind = 'gemini' AND metadata_url IS NULL AND disabled_at IS NULL
           AND client_secret_enc IS NOT NULL
        """,
        (cfg.GOOGLE_REDIRECT_PREFIX, window, client_row_id),
    )
    if cur.rowcount != 1:
        return False
    await conn.execute(
        "UPDATE auth.oauth_token SET revoked_at = now() WHERE client_id = %s AND revoked_at IS NULL",
        (client_row_id,),
    )
    return True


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
        "UPDATE auth.oauth_client SET disabled_at = NULL WHERE id = %s AND disabled_at IS NOT NULL",
        (client_row_id,),
    )
    return cur.rowcount == 1
