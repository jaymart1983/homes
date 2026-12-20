"""Admin commands for users. The owner runs them in the app container.

Usage:
  python -m scout.auth.cli create-user USERNAME "Display name" admin|member|agent
  python -m scout.auth.cli set-password USERNAME
  python -m scout.auth.cli reset-totp USERNAME
  python -m scout.auth.cli agent-totp USERNAME

The command asks for the password two times. It does not echo the password and never prints it.
A TOTP reset removes the TOTP secret, the recovery codes and the sessions. The user enrolls again
at the next login.
A password change and a TOTP reset also revoke each OAuth token of the user and remove the unused
authorization codes. The user approves each AI connection again.

The agent user (AG-4a, owner action 5.2) cannot sign in to the web app, so it cannot enroll TOTP there.
create-user with the role agent and agent-totp enroll a TOTP secret at once. They show the otpauth URI
one time in the terminal. Add it to an authenticator app. agent-totp also ends each OAuth grant of the
agent user.
"""

from __future__ import annotations

import argparse
import getpass
import sys

import psycopg

from scout.api.config import ConfigError, load_settings
from scout.api.db import conninfo
from scout.auth import passwords, totp
from scout.auth.crypto import SecretBox
from scout.auth.oauth_store import DELETE_USER_UNUSED_CODES_SQL, REVOKE_USER_TOKENS_SQL
from scout.auth.routes import totp_context


def _ask_password() -> str:
    first = getpass.getpass("New password: ")
    second = getpass.getpass("New password again: ")
    if first != second:
        raise SystemExit("The two passwords are not the same. Nothing changed.")
    problem = passwords.password_problem(first)
    if problem:
        raise SystemExit(problem + " Nothing changed.")
    return first


def _enroll_agent_totp(conn: psycopg.Connection, settings, user_id: int, username: str) -> None:
    """Store a new TOTP secret for the agent user and show its otpauth URI one time."""
    secret = totp.new_secret()
    enc = SecretBox(settings.secret_store_key).encrypt(secret, totp_context(user_id))
    conn.execute(
        "UPDATE auth.app_user SET totp_secret_enc = %s, totp_enrolled_at = now(), updated_at = now()"
        " WHERE id = %s",
        (enc, user_id),
    )
    print("Add this TOTP key to an authenticator app now. Homes does not show it again:")
    print(totp.provisioning_uri(secret, username, issuer="Homes Agent"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scout.auth.cli", description="Scout user commands.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_create = sub.add_parser("create-user", help="Make a user with a password.")
    p_create.add_argument("username")
    p_create.add_argument("display_name")
    p_create.add_argument("role", choices=["admin", "member", "agent"])
    p_set = sub.add_parser(
        "set-password", help="Set a new password. Each session and each AI connection of the user ends."
    )
    p_set.add_argument("username")
    p_reset = sub.add_parser("reset-totp", help="Remove TOTP. The user enrolls again at the next login.")
    p_reset.add_argument("username")
    p_agent = sub.add_parser("agent-totp", help="Give the agent user a new TOTP key. Its OAuth grants end.")
    p_agent.add_argument("username")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    username = args.username.strip().lower()
    dsn = conninfo(settings, settings.db_app_user, settings.db_app_password, "scout-cli")
    with psycopg.connect(dsn) as conn:
        if args.cmd == "create-user":
            pw_hash = passwords.hash_password(_ask_password())
            cur = conn.execute(
                "INSERT INTO auth.app_user (username, display_name, role, pw_hash, pw_changed_at)"
                " VALUES (%s, %s, %s, %s, now()) RETURNING id",
                (username, args.display_name, args.role, pw_hash),
            )
            new_row = cur.fetchone()
            if args.role == "agent" and new_row is not None:
                _enroll_agent_totp(conn, settings, new_row[0], username)
                print(f"The agent user {username} exists now. It can sign in only on /mcp/agent.")
                return 0
            print(f"The user {username} exists now. The user enrolls TOTP at the first login.")
            return 0
        cur = conn.execute("SELECT id, role FROM auth.app_user WHERE username = %s", (username,))
        row = cur.fetchone()
        if row is None:
            print(f"Error: the user {username} does not exist.", file=sys.stderr)
            return 1
        user_id = row[0]
        if args.cmd == "agent-totp":
            if row[1] != "agent":
                print(f"Error: the user {username} does not have the role agent.", file=sys.stderr)
                return 1
            _enroll_agent_totp(conn, settings, user_id, username)
            conn.execute(REVOKE_USER_TOKENS_SQL, (user_id,))
            conn.execute(DELETE_USER_UNUSED_CODES_SQL, (user_id,))
            print(f"Done. Each OAuth grant of {username} ended. Reconnect Homes Agent in your AI client.")
            return 0
        if args.cmd == "set-password":
            pw_hash = passwords.hash_password(_ask_password())
            conn.execute(
                "UPDATE auth.app_user SET pw_hash = %s, pw_changed_at = now(), updated_at = now()"
                " WHERE id = %s",
                (pw_hash, user_id),
            )
        else:
            conn.execute(
                "UPDATE auth.app_user SET totp_secret_enc = NULL, totp_enrolled_at = NULL, updated_at = now()"
                " WHERE id = %s",
                (user_id,),
            )
            conn.execute("DELETE FROM auth.recovery_code WHERE user_id = %s", (user_id,))
        conn.execute(
            "UPDATE auth.session SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL", (user_id,)
        )
        tokens = conn.execute(REVOKE_USER_TOKENS_SQL, (user_id,)).rowcount
        conn.execute(DELETE_USER_UNUSED_CODES_SQL, (user_id,))
    print(f"Done. Each session of {username} ended.")
    print(f"Each AI connection of {username} ended ({tokens} OAuth tokens revoked).")
    print("Approve each AI client again on its connect page.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
