"""Admin commands for OAuth clients of the MCP server. The owner runs them in the app container.

Usage:
  python -m scout.auth.oauth_admin add-gemini LABEL [--bind-minutes 10]
  python -m scout.auth.oauth_admin add-client NAME --redirect-uri URI [--public]
  python -m scout.auth.oauth_admin rebind CLIENT_ID [--bind-minutes 10]
  python -m scout.auth.oauth_admin list
  python -m scout.auth.oauth_admin disable CLIENT_ID
  python -m scout.auth.oauth_admin reset-secret CLIENT_ID
  python -m scout.auth.oauth_admin delete CLIENT_ID
  python -m scout.auth.oauth_admin open-register [--minutes 15] [--clients 1]
  python -m scout.auth.oauth_admin close-register
  python -m scout.auth.oauth_admin approve
  python -m scout.auth.oauth_admin deny

add-gemini makes a manual client for one Gemini account. The command prints the client ID and the client
secret one time. Type them in the Gemini form "Advanced features". The secret is stored encrypted.
The client accepts the first Google redirect URI inside the bind window. After that, only that exact URI.

add-client makes a client with one exact redirect URI, for example for the MCP Inspector on a laptop.
Claude needs no command. Claude uses its Client ID Metadata Document from the allowlist.

reset-secret gives a client a new secret and prints it one time. The old secret stops. Each token of the
client is revoked. Each app must connect again. A public client and Claude (CIMD) have no secret.

delete removes a client, its tokens and its codes. The row stays hidden for the audit history.
After a delete of Claude (CIMD), the next Claude connection makes a new client row.

open-register opens /register for 15 minutes or less, for one client by default (PLAN.md section 7.1).
Use it only when a client cannot use CIMD or a manual client. A registration makes a pending client.
approve makes the pending client active. deny deletes it. Each of them closes /register at once.
The admin can do the same steps in the web app: Admin page, Settings tab, "Client registration".
The admin can add, rename and delete a client and reset a secret on the Admin page, Profile tab,
"OAuth Clients".
"""

from __future__ import annotations

import argparse
import secrets
import sys
from datetime import timedelta

import psycopg

from scout.api.config import ConfigError, load_settings
from scout.api.db import conninfo
from scout.auth import oauth_config as cfg
from scout.auth.crypto import SecretBox, new_token
from scout.auth.oauth_store import secret_context

MAX_BIND_MINUTES = 60


def new_client_id(kind: str) -> str:
    return f"scout-{kind.replace('_', '-')}-{secrets.token_hex(6)}"


def new_client_secret() -> str:
    return cfg.CLIENT_SECRET_PREFIX + new_token(32)


def _bind_minutes(value: int) -> timedelta:
    if not 1 <= value <= MAX_BIND_MINUTES:
        raise SystemExit(f"The bind window must be 1 to {MAX_BIND_MINUTES} minutes. Nothing changed.")
    return timedelta(minutes=value)


def add_gemini(conn: psycopg.Connection, box: SecretBox, label: str, minutes: int) -> tuple[str, str]:
    """Make a manual Gemini client with an open bind window. Return the client ID and the secret."""
    window = _bind_minutes(minutes)
    client_id = new_client_id("gemini")
    secret = new_client_secret()
    conn.execute(
        """
        INSERT INTO auth.oauth_client
               (client_id, client_kind, client_name, redirect_uris, token_auth_method, client_secret_enc,
                rotate_refresh, redirect_bind_prefix, redirect_bind_until)
        VALUES (%s, 'gemini', %s, '{}', 'client_secret_post', %s, false, %s, now() + %s)
        """,
        (
            client_id,
            f"Gemini ({label})"[:80],
            box.encrypt(secret.encode(), secret_context(client_id)),
            cfg.GOOGLE_REDIRECT_PREFIX,
            window,
        ),
    )
    return client_id, secret


def add_client(
    conn: psycopg.Connection, box: SecretBox, name: str, redirect_uri: str, public: bool
) -> tuple[str, str | None]:
    """Make a client with one exact redirect URI. Return the client ID and the secret (None if public)."""
    problem = cfg.redirect_uri_problem(redirect_uri)
    if problem:
        raise SystemExit(problem + " Nothing changed.")
    if public and not cfg.rotates_refresh([redirect_uri]):
        # This client gets no refresh rotation. Thus it must have a secret (OAuth 2.1 section 4.3.1).
        raise SystemExit(
            "A client with a Google redirect URI must have a secret. Remove --public. Nothing changed."
        )
    kind = cfg.client_kind_for("", [redirect_uri])
    client_id = new_client_id(kind)
    secret = None if public else new_client_secret()
    conn.execute(
        """
        INSERT INTO auth.oauth_client
               (client_id, client_kind, client_name, redirect_uris, token_auth_method, client_secret_enc,
                rotate_refresh)
        VALUES (%s, %s, %s, ARRAY[%s], %s, %s, %s)
        """,
        (
            client_id,
            kind,
            name[:80],
            redirect_uri,
            "none" if public else "client_secret_post",
            None if secret is None else box.encrypt(secret.encode(), secret_context(client_id)),
            # Google asks for no refresh rotation. Other clients rotate.
            cfg.rotates_refresh([redirect_uri]),
        ),
    )
    return client_id, secret


def rebind(conn: psycopg.Connection, client_id: str, minutes: int) -> bool:
    """Remove the redirect URI of a Gemini client and open a new bind window. End its tokens."""
    window = _bind_minutes(minutes)
    cur = conn.execute(
        """
        UPDATE auth.oauth_client
           SET redirect_uris = '{}', redirect_bind_prefix = %s, redirect_bind_until = now() + %s
         WHERE client_id = %s AND client_kind = 'gemini' AND disabled_at IS NULL AND deleted_at IS NULL
        RETURNING id
        """,
        (cfg.GOOGLE_REDIRECT_PREFIX, window, client_id),
    )
    row = cur.fetchone()
    if row is None:
        return False
    conn.execute(
        "UPDATE auth.oauth_token SET revoked_at = now() WHERE client_id = %s AND revoked_at IS NULL", row
    )
    return True


def disable(conn: psycopg.Connection, client_id: str) -> bool:
    """Disable a client and revoke each of its tokens."""
    cur = conn.execute(
        "UPDATE auth.oauth_client SET disabled_at = now()"
        " WHERE client_id = %s AND disabled_at IS NULL RETURNING id",
        (client_id,),
    )
    row = cur.fetchone()
    if row is None:
        return False
    conn.execute(
        "UPDATE auth.oauth_token SET revoked_at = now() WHERE client_id = %s AND revoked_at IS NULL", row
    )
    return True


def _client_for_change(conn: psycopg.Connection, client_id: str) -> tuple[int, str, bool]:
    """Lock a client that is not deleted. Return its row ID, its token method and the pinned flag."""
    row = conn.execute(
        """
        SELECT id, token_auth_method, metadata_url FROM auth.oauth_client
         WHERE client_id = %s AND deleted_at IS NULL
           FOR UPDATE
        """,
        (client_id,),
    ).fetchone()
    if row is None:
        raise SystemExit("No client has this client ID. Nothing changed.")
    return row[0], row[1], row[2] is not None or client_id in cfg.CIMD_ALLOWLIST


def reset_secret(conn: psycopg.Connection, box: SecretBox, client_id: str) -> str:
    """Give a client a new secret. Revoke its tokens and delete its unused codes. Return the secret."""
    with conn.transaction():
        row_id, method, pinned = _client_for_change(conn, client_id)
        if pinned:
            raise SystemExit(
                "This client uses a published identity (CIMD), for example Claude. It has no secret."
                " Nothing changed."
            )
        if method == "none":
            raise SystemExit("This client is public. It has no secret to reset. Nothing changed.")
        secret = new_client_secret()
        conn.execute(
            "UPDATE auth.oauth_client SET client_secret_enc = %s WHERE id = %s",
            (box.encrypt(secret.encode(), secret_context(client_id)), row_id),
        )
        conn.execute(
            "UPDATE auth.oauth_token SET revoked_at = now() WHERE client_id = %s AND revoked_at IS NULL",
            (row_id,),
        )
        conn.execute("DELETE FROM auth.oauth_code WHERE client_id = %s AND used_at IS NULL", (row_id,))
    return secret


def delete_client(conn: psycopg.Connection, client_id: str) -> int:
    """Delete a client, its tokens and its codes. Return the token count.

    The row stays with deleted_at, because ops.mcp_call points to it (audit history).
    The deleted row of a pinned CIMD client gets a new client_id text. The next request of the pinned
    client makes a new row.
    """
    with conn.transaction():
        row_id, _, pinned = _client_for_change(conn, client_id)
        removed = conn.execute("DELETE FROM auth.oauth_token WHERE client_id = %s", (row_id,)).rowcount
        conn.execute("DELETE FROM auth.oauth_code WHERE client_id = %s", (row_id,))
        conn.execute(
            """
            UPDATE auth.oauth_client
               SET deleted_at = now(), disabled_at = coalesce(disabled_at, now()), client_secret_enc = NULL,
                   redirect_bind_until = CASE WHEN redirect_bind_until IS NOT NULL
                                              THEN least(redirect_bind_until, now()) END,
                   client_id = CASE WHEN %s THEN 'deleted:' || id || ':' || client_id ELSE client_id END
             WHERE id = %s
            """,
            (pinned, row_id),
        )
    return removed


def open_register(conn: psycopg.Connection, minutes: int, clients: int) -> None:
    """Close each open registration window and open a new window."""
    if not 1 <= minutes <= cfg.REGISTER_MAX_MINUTES:
        raise SystemExit(f"The window must be 1 to {cfg.REGISTER_MAX_MINUTES} minutes. Nothing changed.")
    if not 1 <= clients <= 3:
        raise SystemExit("The window must accept 1 to 3 clients. Nothing changed.")
    conn.execute("UPDATE auth.oauth_register_window SET closed_at = now() WHERE closed_at IS NULL")
    conn.execute(
        "INSERT INTO auth.oauth_register_window (opened_by, open_until, max_clients)"
        " VALUES ('cli', now() + %s, %s)",
        (timedelta(minutes=minutes), clients),
    )


def pending_client(conn: psycopg.Connection) -> tuple[int, str, str] | None:
    """Return the row ID, the client ID and the name of the pending client, or None."""
    return conn.execute(
        "SELECT id, client_id, coalesce(client_name, '') FROM auth.oauth_client"
        " WHERE pending_at IS NOT NULL AND deleted_at IS NULL ORDER BY id LIMIT 1"
    ).fetchone()


def approve_pending(conn: psycopg.Connection) -> str:
    """Make the pending client active and close /register. Return the client ID."""
    with conn.transaction():
        row = pending_client(conn)
        if row is None:
            raise SystemExit("No client waits for an approval. Nothing changed.")
        conn.execute("UPDATE auth.oauth_client SET pending_at = NULL WHERE id = %s", (row[0],))
        close_register(conn)
    return row[1]


def deny_pending(conn: psycopg.Connection) -> str:
    """Delete the pending client and close /register. Return the client ID."""
    with conn.transaction():
        row = pending_client(conn)
        if row is None:
            raise SystemExit("No client waits for an approval. Nothing changed.")
        conn.execute("DELETE FROM auth.oauth_client WHERE id = %s AND pending_at IS NOT NULL", (row[0],))
        close_register(conn)
    return row[1]


def close_register(conn: psycopg.Connection) -> int:
    """Close each open registration window. Return the count."""
    cur = conn.execute("UPDATE auth.oauth_register_window SET closed_at = now() WHERE closed_at IS NULL")
    return cur.rowcount


def list_clients(conn: psycopg.Connection) -> list[tuple]:
    cur = conn.execute(
        """
        SELECT c.client_id, c.client_kind, coalesce(c.client_name, ''), c.redirect_uris,
               c.token_auth_method, c.rotate_refresh, c.redirect_bind_until,
               CASE WHEN c.pending_at IS NOT NULL THEN 'pending' ELSE c.disabled_at::text END,
               (SELECT count(*) FROM auth.oauth_token t
                 WHERE t.client_id = c.id AND t.revoked_at IS NULL AND t.expires_at > now())
          FROM auth.oauth_client c WHERE c.deleted_at IS NULL ORDER BY c.id
        """
    )
    return cur.fetchall()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scout.auth.oauth_admin", description="Scout OAuth client commands."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_gem = sub.add_parser("add-gemini", help="Make a manual client for one Gemini account.")
    p_gem.add_argument("label", help="Short label, for example the person name.")
    p_gem.add_argument("--bind-minutes", type=int, default=10)
    p_add = sub.add_parser("add-client", help="Make a client with one exact redirect URI.")
    p_add.add_argument("name")
    p_add.add_argument("--redirect-uri", required=True)
    p_add.add_argument("--public", action="store_true", help="No client secret (token method none).")
    p_re = sub.add_parser("rebind", help="Open a new bind window for a Gemini client.")
    p_re.add_argument("client_id")
    p_re.add_argument("--bind-minutes", type=int, default=10)
    sub.add_parser("list", help="List the clients. The list shows no secret.")
    p_dis = sub.add_parser("disable", help="Disable a client and revoke its tokens.")
    p_dis.add_argument("client_id")
    p_rs = sub.add_parser("reset-secret", help="Give a client a new secret and revoke its tokens.")
    p_rs.add_argument("client_id")
    p_del = sub.add_parser("delete", help="Delete a client, its tokens and its codes.")
    p_del.add_argument("client_id")
    p_reg = sub.add_parser("open-register", help="Open /register for a short time.")
    p_reg.add_argument("--minutes", type=int, default=cfg.REGISTER_DEFAULT_MINUTES)
    p_reg.add_argument("--clients", type=int, default=1)
    sub.add_parser("close-register", help="Close /register now.")
    sub.add_parser("approve", help="Make the pending client active and close /register.")
    sub.add_parser("deny", help="Delete the pending client and close /register.")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    box = SecretBox(settings.secret_store_key)
    dsn = conninfo(settings, settings.db_app_user, settings.db_app_password, "scout-oauth-admin")
    with psycopg.connect(dsn) as conn:
        if args.cmd == "add-gemini":
            client_id, secret = add_gemini(conn, box, args.label, args.bind_minutes)
            print(
                "The Gemini client exists now. Type these two values in the Gemini form 'Advanced features'."
            )
            print(f"Client ID:     {client_id}")
            print(f"Client secret: {secret}")
            print("Scout shows the secret only now. Scout stores it encrypted.")
            print(f"Connect Gemini in the next {args.bind_minutes} minutes. Then the redirect URI is fixed.")
            return 0
        if args.cmd == "add-client":
            client_id, secret = add_client(conn, box, args.name, args.redirect_uri, args.public)
            print(f"Client ID:     {client_id}")
            if secret is not None:
                print(f"Client secret: {secret}")
                print("Scout shows the secret only now. Scout stores it encrypted.")
            return 0
        if args.cmd == "rebind":
            if not rebind(conn, args.client_id, args.bind_minutes):
                print("Error: no active Gemini client has this client ID.", file=sys.stderr)
                return 1
            print(f"The bind window is open for {args.bind_minutes} minutes. The old tokens are revoked.")
            return 0
        if args.cmd == "disable":
            if not disable(conn, args.client_id):
                print("Error: no active client has this client ID.", file=sys.stderr)
                return 1
            print("The client is disabled. Its tokens are revoked.")
            return 0
        if args.cmd == "reset-secret":
            secret = reset_secret(conn, box, args.client_id)
            print(f"Client ID:     {args.client_id}")
            print(f"Client secret: {secret}")
            print("Scout shows the secret only now. Scout stores it encrypted.")
            print("The old secret stopped. The tokens are revoked. Each app must connect again.")
            return 0
        if args.cmd == "delete":
            removed = delete_client(conn, args.client_id)
            print(f"The client is deleted. {removed} token(s) removed.")
            return 0
        if args.cmd == "open-register":
            open_register(conn, args.minutes, args.clients)
            print(f"/register is open for {args.minutes} minutes for {args.clients} client(s).")
            return 0
        if args.cmd == "approve":
            print(f"The client {approve_pending(conn)} is active now. /register is closed.")
            return 0
        if args.cmd == "deny":
            print(f"The pending client {deny_pending(conn)} is deleted. /register is closed.")
            return 0
        if args.cmd == "close-register":
            print(f"Closed {close_register(conn)} registration window(s).")
            return 0
        for row in list_clients(conn):
            client_id, kind, name, uris, method, rotate, bind_until, disabled, tokens = row
            state = "pending" if disabled == "pending" else "disabled" if disabled else "active"
            bind = f" bind-until={bind_until:%Y-%m-%d %H:%M}" if bind_until else ""
            print(
                f"{client_id}  kind={kind}  name={name!r}  method={method}  rotate={rotate}  "
                f"tokens={tokens}  {state}{bind}"
            )
            for uri in uris:
                print(f"    redirect: {uri}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
