"""Admin commands for OAuth clients of the MCP server. The owner runs them in the app container.

Usage:
  python -m scout.auth.oauth_admin add-gemini LABEL [--bind-minutes 10]
  python -m scout.auth.oauth_admin add-client NAME --redirect-uri URI [--public]
  python -m scout.auth.oauth_admin rebind CLIENT_ID [--bind-minutes 10]
  python -m scout.auth.oauth_admin list
  python -m scout.auth.oauth_admin disable CLIENT_ID

add-gemini makes a manual client for one Gemini account. The command prints the client ID and the client
secret one time. Type them in the Gemini form "Advanced features". The secret is stored encrypted.
The client accepts the first Google redirect URI inside the bind window. After that, only that exact URI.

add-client makes a client with one exact redirect URI, for example for the MCP Inspector on a laptop.
Claude needs no command. Claude uses its Client ID Metadata Document from the allowlist.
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
    kind = cfg.client_kind_for_redirect(redirect_uri)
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
            not cfg.is_google_redirect(redirect_uri),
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
         WHERE client_id = %s AND client_kind = 'gemini' AND disabled_at IS NULL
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


def list_clients(conn: psycopg.Connection) -> list[tuple]:
    cur = conn.execute(
        """
        SELECT c.client_id, c.client_kind, coalesce(c.client_name, ''), c.redirect_uris,
               c.token_auth_method, c.rotate_refresh, c.redirect_bind_until, c.disabled_at,
               (SELECT count(*) FROM auth.oauth_token t
                 WHERE t.client_id = c.id AND t.revoked_at IS NULL AND t.expires_at > now())
          FROM auth.oauth_client c ORDER BY c.id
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
        for row in list_clients(conn):
            client_id, kind, name, uris, method, rotate, bind_until, disabled, tokens = row
            state = "disabled" if disabled else "active"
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
