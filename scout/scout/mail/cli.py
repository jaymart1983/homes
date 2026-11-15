"""Owner commands for the mail accounts (work package M5a). The owner runs them in the app container.

Usage:
  python -m scout.mail.cli import-keys --user owner=USERNAME --user wife=USERNAME < mail_jmap_app
  python -m scout.mail.cli status

import-keys reads the key file of the app container from standard input. apply-config.sh writes this
file (scout/ops/mail/stalwart/README.md, "JMAP API keys"). Each line has the form
MAIL_JMAP_KEY_<SLOT>=<key> or MAIL_JMAP_ACCOUNT_<SLOT>=<account ID>, with the slots OWNER, WIFE, ALERTS
and SCOUT.

The command does these steps:
1. It reads and checks the file. It needs the key and the account ID of each slot.
2. It calls the mail server one time with each key (JMAP session). It refuses a key that does not work.
   The session gives the mail address of the account.
3. In one transaction, it writes each key into auth.secret (encrypted with the secret store key) and
   writes one row for each slot into ops.mail_accounts.

The command never prints a key. Run it again after apply-config.sh makes new keys.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from scout.api.config import ConfigError, load_settings
from scout.api.db import conninfo
from scout.auth.crypto import SecretBox
from scout.egress.mail_jmap import DEFAULT_API_URL, JmapTransport, MailJmapError
from scout.mail.accounts import KIND_OF_SLOT, SLOTS, secret_context, secret_name
from scout.mail.jmap import ID_RE, JmapAccount, JmapClient, JmapMethodError

_LINE_RE = re.compile(r"^MAIL_JMAP_(KEY|ACCOUNT)_([A-Z]+)=(.*)$")


class KeyFileError(ValueError):
    """The key file is not complete or has a line that is not valid. The text never holds a key."""


@dataclass
class SlotKeys:
    slot: str
    account_id: str
    key: str = field(repr=False)
    address: str | None = None


def parse_key_file(text: str) -> dict[str, SlotKeys]:
    """Return the keys and account IDs of the four slots. Raise KeyFileError when one is missing."""
    keys: dict[str, str] = {}
    accounts: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LINE_RE.fullmatch(line)
        if m is None:
            raise KeyFileError(f"Line {number} of the key file has an unknown form.")
        kind, slot, value = m.group(1), m.group(2).lower(), m.group(3).strip()
        if slot not in SLOTS:
            raise KeyFileError(f"Line {number} of the key file names an unknown account {slot}.")
        (keys if kind == "KEY" else accounts)[slot] = value
    result = {}
    for slot in SLOTS:
        key, account = keys.get(slot), accounts.get(slot)
        if not key or not account:
            raise KeyFileError(f"The key file has no key or no account ID for the account {slot}.")
        if not ID_RE.fullmatch(account):
            raise KeyFileError(f"The account ID of {slot} is not valid.")
        result[slot] = SlotKeys(slot=slot, account_id=account, key=key)
    return result


def parse_user_map(values: list[str]) -> dict[str, str]:
    """Return {slot: username} from the --user values. Only owner and wife take a user."""
    result: dict[str, str] = {}
    for value in values:
        slot, sep, username = value.partition("=")
        slot, username = slot.strip().lower(), username.strip().lower()
        if not sep or slot not in ("owner", "wife") or not username:
            raise KeyFileError("Each --user value must have the form owner=USERNAME or wife=USERNAME.")
        result[slot] = username
    if set(result) != {"owner", "wife"}:
        raise KeyFileError("Give --user owner=USERNAME and --user wife=USERNAME.")
    if result["owner"] == result["wife"]:
        raise KeyFileError("The owner and the wife must be two different users.")
    return result


def _session_address(session: dict[str, Any], account_id: str) -> str | None:
    accounts = session.get("accounts")
    if isinstance(accounts, dict):
        entry = accounts.get(account_id)
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) and "@" in entry["name"]:
            return entry["name"].strip().lower()
    return None


async def verify_keys(client: JmapClient, slots: dict[str, SlotKeys]) -> list[str]:
    """Call the mail server with each key. Fill the address. Return one problem text for each bad key."""
    problems = []
    for item in slots.values():
        try:
            session = await client.session(item.key)
            await client.call(
                JmapAccount(account_id=item.account_id, key=item.key, slot=item.slot),
                [("Mailbox/get", {"ids": None, "properties": ["id", "role"]})],
            )
        except (MailJmapError, JmapMethodError) as exc:
            problems.append(f"The key of {item.slot} does not work: {exc}")
            continue
        item.address = _session_address(session, item.account_id)
    return problems


def store(
    conn: psycopg.Connection, box: SecretBox, slots: dict[str, SlotKeys], users: dict[str, int]
) -> None:
    """Write the encrypted keys and the account rows in one transaction."""
    with conn.transaction():
        for item in slots.values():
            name = secret_name(item.slot)
            conn.execute(
                """
                INSERT INTO auth.secret (key, value_enc, updated_by) VALUES (%s, %s, 'cli:mail-import-keys')
                ON CONFLICT (key) DO UPDATE
                  SET value_enc = EXCLUDED.value_enc, updated_at = now(), updated_by = EXCLUDED.updated_by
                """,
                (name, box.encrypt(item.key.encode("utf-8"), secret_context(name))),
            )
        # Keep the JMAP state of the push listener (M8a) when the account ID does not change.
        old_states = {
            (slot, account_id): state
            for slot, account_id, state in conn.execute(
                "SELECT account_slot, jmap_account_id, jmap_state FROM ops.mail_accounts"
                " WHERE account_slot = ANY(%s)",
                (list(slots),),
            ).fetchall()
        }
        # Remove the old rows first, so that a changed account ID or user cannot hit a unique key.
        conn.execute("DELETE FROM ops.mail_accounts WHERE account_slot = ANY(%s)", (list(slots),))
        for item in slots.values():
            conn.execute(
                """
                INSERT INTO ops.mail_accounts
                  (account_slot, kind, user_id, address, jmap_account_id, app_secret_key, jmap_state)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    item.slot,
                    KIND_OF_SLOT[item.slot],
                    users.get(item.slot),
                    item.address,
                    item.account_id,
                    secret_name(item.slot),
                    Jsonb(old_states.get((item.slot, item.account_id)) or {}),
                ),
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scout.mail.cli", description="Scout mail account commands.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_import = sub.add_parser("import-keys", help="Import the JMAP keys of the app from standard input.")
    p_import.add_argument("--user", action="append", default=[], help="owner=USERNAME or wife=USERNAME")
    p_import.add_argument(
        "--no-verify", action="store_true", help="Do not call the mail server (tests only)."
    )
    sub.add_parser("status", help="Show the mail accounts. The command shows no key.")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    dsn = conninfo(settings, settings.db_app_user, settings.db_app_password, "scout-cli")

    if args.cmd == "status":
        with psycopg.connect(dsn) as conn:
            rows = conn.execute(
                """
                SELECT a.account_slot, a.kind, u.username, a.address, a.jmap_account_id,
                       s.key IS NOT NULL AS has_key, a.auth_failed_at
                  FROM ops.mail_accounts a
                  LEFT JOIN auth.app_user u ON u.id = a.user_id
                  LEFT JOIN auth.secret s ON s.key = a.app_secret_key
                 ORDER BY a.id
                """
            ).fetchall()
        if not rows:
            print("No mail account is set up. Run import-keys.")
            return 1
        for slot, kind, username, address, account_id, has_key, failed in rows:
            print(
                f"{slot}: kind={kind} user={username or '-'} address={address or '-'} account={account_id}"
                f" key={'stored' if has_key else 'MISSING'} auth_failed_at={failed or '-'}"
            )
        return 0

    try:
        users_by_slot = parse_user_map(args.user)
        if sys.stdin.isatty():
            raise KeyFileError(
                "Give the key file on standard input, for example: ... import-keys ... < mail_jmap_app"
            )
        slots = parse_key_file(sys.stdin.read())
    except KeyFileError as exc:
        print(f"Error: {exc} Nothing changed.", file=sys.stderr)
        return 2

    if not args.no_verify:
        transport = JmapTransport(os.environ.get("SCOUT_MAIL_JMAP_URL") or DEFAULT_API_URL)
        problems = asyncio.run(verify_keys(JmapClient(transport), slots))
        if problems:
            for line in problems:
                print(f"Error: {line}", file=sys.stderr)
            print("Nothing changed.", file=sys.stderr)
            return 1

    with psycopg.connect(dsn) as conn:
        users: dict[str, int] = {}
        for slot, username in users_by_slot.items():
            row = conn.execute(
                "SELECT id FROM auth.app_user WHERE username = %s AND role IN ('admin', 'member')",
                (username,),
            ).fetchone()
            if row is None:
                print(
                    f"Error: the user {username} does not exist or is not a person. Nothing changed.",
                    file=sys.stderr,
                )
                return 1
            users[slot] = row[0]
        store(conn, SecretBox(settings.secret_store_key), slots, users)
    for item in slots.values():
        print(f"{item.slot}: account={item.account_id} address={item.address or '-'} key=stored")
    print("Done. The mail API uses the new keys at the next request.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
