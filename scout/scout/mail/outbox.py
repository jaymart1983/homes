"""Send ledger in PostgreSQL (table ops.mail_send, work package M7a).

scout.mail.compose.ComposeService uses this ledger. The rules are in the Claim class of that module.
Each claim runs in one transaction with an advisory lock for the user. So two requests of one user
never decide at the same time, and the daily count is exact. The retire step of a save or a delete
uses the same lock. So a claim and a retire of one key never decide at the same time.
"""

from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row

from scout.mail.compose import Claim

# First key of the advisory lock pair. The second key is the user ID.
LOCK_CLASS = 7310


class PgSendLedger:
    """The send ledger on the connection pool of the role scout_app."""

    def __init__(self, pool: Any) -> None:
        self.pool = pool

    async def state(self, slot: str, key: str | None) -> str | None:
        """Return the status of the message key in the ledger, or None when it has no row."""
        if key is None:
            return None
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT status FROM ops.mail_send WHERE account_slot = %s AND message_key = %s",
                (slot, key),
            )
            row = await cur.fetchone()
        return row[0] if row else None

    async def claim(
        self,
        user_id: int,
        slot: str,
        key: str,
        draft_id: str,
        recipients: int,
        size: int,
        *,
        daily_limit: int,
        stale_s: float,
    ) -> Claim:
        """Decide if the caller can send the draft now. Read the Claim class for each outcome."""
        async with (
            self.pool.connection() as conn,
            conn.transaction(),
            conn.cursor(row_factory=dict_row) as cur,
        ):
            await cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_CLASS, user_id))
            await cur.execute(
                """
                SELECT id, user_id, status, claimed_at < now() - make_interval(secs => %s) AS stale
                  FROM ops.mail_send
                 WHERE account_slot = %s AND message_key = %s
                   FOR UPDATE
                """,
                (stale_s, slot, key),
            )
            row = await cur.fetchone()
            if row is not None and row["user_id"] != user_id:
                # One slot belongs to one user. A row of another user is a data fault. Do not send.
                return Claim("busy", row["id"])
            if row is not None and row["status"] == "sent":
                return Claim("sent", row["id"])
            if row is not None and row["status"] == "retired":
                # A save or a delete has the draft. It never sends.
                return Claim("retired", row["id"])
            if row is not None and row["status"] == "sending":
                if not row["stale"]:
                    return Claim("busy", row["id"])
                await cur.execute(
                    "UPDATE ops.mail_send SET claimed_at = now(), attempts = attempts + 1,"
                    " recipient_count = %s, message_bytes = %s WHERE id = %s",
                    (recipients, size, row["id"]),
                )
                return Claim("takeover", row["id"])
            await cur.execute(
                """
                SELECT count(*) AS n FROM ops.mail_send
                 WHERE user_id = %s AND status IN ('sending', 'sent')
                   AND claimed_at > now() - interval '24 hours'
                """,
                (user_id,),
            )
            if (await cur.fetchone())["n"] >= daily_limit:
                return Claim("limit", None)
            if row is not None:
                # The earlier attempt failed. The same row starts a new attempt.
                await cur.execute(
                    "UPDATE ops.mail_send SET status = 'sending', claimed_at = now(), finished_at = NULL,"
                    " attempts = attempts + 1, error_type = NULL, recipient_count = %s, message_bytes = %s"
                    " WHERE id = %s",
                    (recipients, size, row["id"]),
                )
                return Claim("new", row["id"])
            await cur.execute(
                "INSERT INTO ops.mail_send (user_id, account_slot, message_key, draft_email_id, status,"
                " recipient_count, message_bytes) VALUES (%s, %s, %s, %s, 'sending', %s, %s) RETURNING id",
                (user_id, slot, key, draft_id, recipients, size),
            )
            return Claim("new", (await cur.fetchone())["id"])

    async def retire(self, user_id: int, slot: str, key: str | None, draft_id: str) -> bool:
        """Give the draft to a save or a delete. Return False when a send request has or had the key.

        After True, the row has the status "retired" and each claim of the key gives "retired".
        """
        if key is None:
            # A draft with no valid key cannot be sent. It needs no row.
            return True
        async with (
            self.pool.connection() as conn,
            conn.transaction(),
            conn.cursor(row_factory=dict_row) as cur,
        ):
            await cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_CLASS, user_id))
            await cur.execute(
                "SELECT id, user_id, status FROM ops.mail_send"
                " WHERE account_slot = %s AND message_key = %s FOR UPDATE",
                (slot, key),
            )
            row = await cur.fetchone()
            if row is None:
                await cur.execute(
                    "INSERT INTO ops.mail_send (user_id, account_slot, message_key, draft_email_id, status,"
                    " attempts, recipient_count, message_bytes, finished_at)"
                    " VALUES (%s, %s, %s, %s, 'retired', 0, 0, 0, now())",
                    (user_id, slot, key, draft_id),
                )
                return True
            if row["user_id"] != user_id or row["status"] in ("sending", "sent"):
                # A row of another user is a data fault. Do not remove the draft.
                return False
            if row["status"] != "retired":
                await cur.execute(
                    "UPDATE ops.mail_send SET status = 'retired', finished_at = now() WHERE id = %s",
                    (row["id"],),
                )
            return True

    async def finish(self, claim_id: int, submission_id: str | None) -> None:
        """Record that the mail server accepted the submission."""
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE ops.mail_send SET status = 'sent', submission_id = %s, finished_at = now(),"
                " error_type = NULL WHERE id = %s",
                (submission_id, claim_id),
            )

    async def fail(self, claim_id: int, error_type: str) -> None:
        """Record that the mail server refused the attempt. A new attempt is permitted."""
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE ops.mail_send SET status = 'failed', error_type = %s, finished_at = now()"
                " WHERE id = %s AND status = 'sending'",
                (error_type, claim_id),
            )

    async def confirm(self, slot: str, key: str | None) -> None:
        """Set a claim with an unknown result to sent. The caller found proof on the mail server."""
        if key is None:
            return
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE ops.mail_send SET status = 'sent', finished_at = now()"
                " WHERE account_slot = %s AND message_key = %s AND status = 'sending'",
                (slot, key),
            )
