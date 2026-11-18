"""Notifications for one person: in-app inbox, phone push and email (AIR-PLAN sections 3.4 and 4 "S4 Files").

send() writes these rows in the transaction of the caller:
- "inbox": one ops.notification row. GET /api/notifications shows it. The web app shows the unread badge.
- "push": one ops.outbox push row for each enabled push target of the person (scout.jobs.push.queue_messages).
  The push tick of the worker sends them.
- "email": one ops.outbox mail row, when ops.user_contact has an address and notify_email is on.
  The row holds the user id, not the address. The tick in scout.notify.jobs reads the address when it sends.

The dedupe key stops a second copy of the same notification on each channel.
Kinds: file.review_requested, file.review_done, file.comment. Stream S3 adds air.run_done.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.api.output_filter import scrub_text
from scout.jobs import push

CHANNELS = ("inbox", "push", "email")
#: The marker of an outbox mail row that this module wrote. The email tick sends only such rows.
MAIL_SOURCE = "notify"
MAX_TITLE = 200
MAX_BODY = 4000
_KIND_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_.")


class NotifyError(ValueError):
    """A notification value is not valid."""


def safe_link(link: str | None) -> str:
    """Return an app path. Each other value gives "/"."""
    if not link or not link.startswith("/") or link.startswith("//") or "\\" in link:
        return "/"
    return link[:500]


def _check_kind(kind: str) -> str:
    if not kind or not kind[0].isalpha() or len(kind) > 64 or any(ch not in _KIND_CHARS for ch in kind):
        raise NotifyError(f"The notification kind {kind!r} is not valid.")
    return kind


async def contact(conn: AsyncConnection, user_id: int) -> tuple[str | None, bool, bool]:
    """Return the email address, notify_email and notify_push of the person. No row: (None, True, True)."""
    cur = await conn.execute(
        "SELECT email, notify_email, notify_push FROM ops.user_contact WHERE user_id = %s", (user_id,)
    )
    row = await cur.fetchone()
    if row is None:
        return None, True, True
    return row[0], bool(row[1]), bool(row[2])


async def send(
    conn: AsyncConnection,
    *,
    user_id: int,
    kind: str,
    title: str,
    body: str,
    link: str,
    dedupe_key: str,
    channels: Iterable[str] = CHANNELS,
) -> None:
    """Notify one person on each channel. The rows go in the transaction of conn."""
    kind = _check_kind(kind)
    wanted = set(channels)
    unknown = wanted - set(CHANNELS)
    if unknown:
        raise NotifyError(f"The notification channels {sorted(unknown)} are not known.")
    if not dedupe_key or len(dedupe_key) > 200:
        raise NotifyError("The dedupe key must have 1 to 200 characters.")
    title = scrub_text(" ".join(title.split()))[:MAX_TITLE] or "Scout Guide"
    body = scrub_text(body.strip())[:MAX_BODY]
    link = safe_link(link)
    email, notify_email, notify_push = await contact(conn, user_id)

    if "inbox" in wanted:
        await conn.execute(
            """
            INSERT INTO ops.notification (user_id, kind, title, body, link, refs)
            SELECT %(user)s, %(kind)s, %(title)s, %(body)s, %(link)s, %(refs)s
             WHERE NOT EXISTS (SELECT 1 FROM ops.notification
                                WHERE user_id = %(user)s AND refs->>'dedupe_key' = %(key)s)
            """,
            {
                "user": user_id,
                "kind": kind,
                "title": title,
                "body": body,
                "link": link,
                "refs": Jsonb({"dedupe_key": dedupe_key}),
                "key": dedupe_key,
            },
        )
    if "push" in wanted and notify_push:
        payload = push.make_payload(title, body, link, kind)
        await push.queue_messages(conn, payload, f"notify:{dedupe_key}", user_id=user_id)
    if "email" in wanted and notify_email and email:
        message: dict[str, Any] = {
            "source": MAIL_SOURCE,
            "kind": kind,
            "subject": title,
            "body": body,
            "link": link,
        }
        await conn.execute(
            """
            INSERT INTO ops.outbox (channel, user_id, payload, dedupe_key)
            VALUES ('mail', %s, %s, %s)
            ON CONFLICT (dedupe_key) DO NOTHING
            """,
            (user_id, Jsonb(message), f"notify:{dedupe_key}:mail:{user_id}"),
        )
