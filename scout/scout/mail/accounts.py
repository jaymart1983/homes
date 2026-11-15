"""Map a Scout user to the JMAP accounts and keys (design subsystem-mail.md section 9.2).

- The personal row of the session user gives the "own" account.
- The shared_alerts row gives the "alerts" account. Each personal user can read it. Nobody can change it.
- The app_sender row (scout@) is never given to a user.

The JMAP key of each row is in auth.secret, encrypted with the secret store key. The context text
"secret:<name>" binds each ciphertext to its row name, so a ciphertext cannot move to another row.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.auth.crypto import DecryptError, SecretBox
from scout.mail.jmap import JmapAccount

log = logging.getLogger("scout.mail")

SLOTS = ("owner", "wife", "alerts", "scout")
KIND_OF_SLOT = {"owner": "personal", "wife": "personal", "alerts": "shared_alerts", "scout": "app_sender"}


def secret_name(slot: str) -> str:
    """Return the auth.secret row name of the app key of one account slot."""
    return f"mail.jmap.app.{slot}"


def secret_context(name: str) -> str:
    """Return the encryption context of one auth.secret row."""
    return f"secret:{name}"


class MailNotSetUp(RuntimeError):
    """The user has no personal mail account in ops.mail_accounts."""


class MailKeyUnreadable(RuntimeError):
    """The stored key is missing or cannot be decrypted with the secret store key."""


@dataclass(frozen=True)
class MailAccess:
    """The JMAP accounts that one Scout user can use."""

    user_id: int
    own: JmapAccount
    own_address: str | None
    alerts: JmapAccount | None
    alerts_address: str | None


async def load_access(conn: AsyncConnection, box: SecretBox, user_id: int) -> MailAccess:
    """Return the accounts of the user. Raise MailNotSetUp when the user has no personal account."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT a.account_slot, a.kind, a.address, a.jmap_account_id, a.app_secret_key, s.value_enc
              FROM ops.mail_accounts a
              LEFT JOIN auth.secret s ON s.key = a.app_secret_key
             WHERE (a.kind = 'personal' AND a.user_id = %(uid)s)
                OR (a.kind = 'shared_alerts'
                    AND EXISTS (SELECT 1 FROM ops.mail_accounts p
                                 WHERE p.kind = 'personal' AND p.user_id = %(uid)s))
            """,
            {"uid": user_id},
        )
        rows = await cur.fetchall()
    own_row = next((r for r in rows if r["kind"] == "personal"), None)
    if own_row is None:
        raise MailNotSetUp("No mail account is linked to this user.")
    alerts_row = next((r for r in rows if r["kind"] == "shared_alerts"), None)
    own = _account(box, own_row)
    alerts = None
    if alerts_row is not None:
        try:
            alerts = _account(box, alerts_row)
        except MailKeyUnreadable:
            # The own mailbox still works. The log names the slot only.
            log.warning("The key of the alerts mail account cannot be read. The alerts mailbox is off.")
    return MailAccess(
        user_id=user_id,
        own=own,
        own_address=own_row["address"],
        alerts=alerts,
        alerts_address=alerts_row["address"] if alerts_row else None,
    )


def _account(box: SecretBox, row: dict) -> JmapAccount:
    name = row["app_secret_key"]
    if row["value_enc"] is None:
        raise MailKeyUnreadable(f"The secret store has no key for the mail account {row['account_slot']}.")
    try:
        key = box.decrypt(bytes(row["value_enc"]), secret_context(name)).decode("utf-8")
    except (DecryptError, UnicodeDecodeError):
        raise MailKeyUnreadable(
            f"The key of the mail account {row['account_slot']} cannot be decrypted."
        ) from None
    return JmapAccount(account_id=row["jmap_account_id"], key=key, slot=row["account_slot"])


async def mark_auth_failed(conn: AsyncConnection, slot: str) -> None:
    """Record that the mail server refused the key of one account."""
    await conn.execute(
        "UPDATE ops.mail_accounts SET auth_failed_at = now(), updated_at = now() WHERE account_slot = %s",
        (slot,),
    )


async def clear_auth_failed(conn: AsyncConnection, slot: str) -> None:
    """Clear the refusal mark after a successful call. The update writes only when a mark exists."""
    await conn.execute(
        "UPDATE ops.mail_accounts SET auth_failed_at = NULL, updated_at = now()"
        " WHERE account_slot = %s AND auth_failed_at IS NOT NULL",
        (slot,),
    )
