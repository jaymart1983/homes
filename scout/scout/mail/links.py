"""Links between mail threads and Scout rows (work package M9, design subsystem-mail.md section 10.1).

One core.mail_link row connects one thread to one listing, place or event. The listing panel and the
place panel show the linked threads in a "Mail" section.

Rules:
- A link of a personal mailbox (scope "own") belongs to the user of that mailbox. Only that user sees it.
- A link of the shared alerts mailbox (scope "alerts") shows for each user that has a mail account.
- The link names the JMAP thread ID. A new reply stays in the same thread, so the link stays valid.
- This module does not read the mail server. The caller proves first that the user can read the thread.
- The alert parser (scout.connectors.alert_mail) writes the links of kind "auto".
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.mail.jmap import is_id

SCOPES = ("own", "alerts")
ENTITY_TYPES = ("listing", "place", "event")
USER_KINDS = ("manual", "sent_from")
MAX_SUBJECT_CHARS = 200
MAX_MESSAGE_ID_CHARS = 998
MAX_LINKS = 100

# The label of each linked row. The table names are fixed text, never a value of a request.
_LABEL_SQL = """
CASE l.entity_type
  WHEN 'listing' THEN (SELECT concat_ws(', ', x.address_line, x.city)
                         FROM core.listing x WHERE x.id = l.entity_id)
  WHEN 'place'   THEN (SELECT x.name  FROM core.place x WHERE x.id = l.entity_id)
  WHEN 'event'   THEN (SELECT x.title FROM core.event x WHERE x.id = l.entity_id)
END
"""
_COLUMNS = f"""
l.id, l.scope AS account, l.thread_id, l.entity_type, l.entity_id, l.kind, l.subject, l.created_at,
{_LABEL_SQL} AS label
"""
# A user sees the own links, and the links of the alerts mailbox when the user has a mail account.
_VISIBLE = """
((l.scope = 'own' AND l.user_id = %(user)s)
 OR (l.scope = 'alerts' AND EXISTS (SELECT 1 FROM ops.mail_accounts a
                                     WHERE a.kind = 'personal' AND a.user_id = %(user)s)))
"""
_EXISTS_SQL = {
    "listing": "SELECT 1 FROM core.listing WHERE id = %s",
    "place": "SELECT 1 FROM core.place WHERE id = %s",
    "event": "SELECT 1 FROM core.event WHERE id = %s",
}


class LinkError(ValueError):
    """A value of a link is not valid."""


class LinkNotFound(LookupError):
    """The link or the row to link does not exist for this user."""


def _out(row: dict[str, Any]) -> dict[str, Any]:
    row["created_at"] = row["created_at"].isoformat()
    return row


def _clip(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    text = "".join(ch for ch in value if ch.isprintable()).strip()[:limit]
    return text or None


async def entity_exists(conn: AsyncConnection, entity_type: str, entity_id: int) -> bool:
    """Return True when the listing, place or event exists."""
    query = _EXISTS_SQL.get(entity_type)
    if query is None:
        raise LinkError("The type must be listing, place or event.")
    cur = await conn.execute(query, (entity_id,))  # type: ignore[arg-type]
    return await cur.fetchone() is not None


async def add_link(
    conn: AsyncConnection,
    *,
    scope: str,
    user_id: int,
    thread_id: str,
    entity_type: str,
    entity_id: int,
    kind: str = "manual",
    message_id: str | None = None,
    subject: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Add a link that a person made. Return (link, created). An equal link is returned as it is.

    The caller must prove first that the user can read the thread in the mailbox of the scope.
    """
    if scope not in SCOPES:
        raise LinkError("The account must be own or alerts.")
    if kind not in USER_KINDS:
        raise LinkError("The kind must be manual or sent_from.")
    if not is_id(thread_id):
        raise LinkError("The thread ID is not valid.")
    if not await entity_exists(conn, entity_type, entity_id):
        raise LinkNotFound(f"The {entity_type} does not exist.")
    owner = user_id if scope == "own" else None
    cur = await conn.execute(
        """
        INSERT INTO core.mail_link
          (scope, user_id, thread_id, message_id, entity_type, entity_id, kind, subject, created_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT DO NOTHING
        RETURNING id
        """,
        (
            scope,
            owner,
            thread_id,
            _clip(message_id, MAX_MESSAGE_ID_CHARS),
            entity_type,
            entity_id,
            kind,
            _clip(subject, MAX_SUBJECT_CHARS),
            f"user:{user_id}",
        ),
    )
    created = await cur.fetchone() is not None
    async with conn.cursor(row_factory=dict_row) as dcur:
        await dcur.execute(
            f"""
            SELECT {_COLUMNS} FROM core.mail_link l
             WHERE l.thread_id = %s AND l.entity_type = %s AND l.entity_id = %s AND l.scope = %s
               AND COALESCE(l.user_id, 0) = COALESCE(%s, 0)
            """,  # noqa: S608 - fixed SQL text, each value is a parameter.
            (thread_id, entity_type, entity_id, scope, owner),
        )
        row = await dcur.fetchone()
    if row is None:
        raise LinkNotFound("The link does not exist.")
    return _out(row), created


async def remove_link(conn: AsyncConnection, link_id: int, user_id: int) -> bool:
    """Remove one link that the user can see. Return False when no such link exists."""
    cur = await conn.execute(
        f"DELETE FROM core.mail_link l WHERE l.id = %(id)s AND {_VISIBLE}",  # noqa: S608 - fixed SQL text.
        {"id": link_id, "user": user_id},
    )
    return cur.rowcount == 1


async def links_for_entity(
    conn: AsyncConnection, entity_type: str, entity_id: int, user_id: int
) -> list[dict[str, Any]]:
    """Return the links of one listing, place or event that the user can see, newest first."""
    if entity_type not in ENTITY_TYPES:
        raise LinkError("The type must be listing, place or event.")
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT {_COLUMNS} FROM core.mail_link l
             WHERE l.entity_type = %(type)s AND l.entity_id = %(id)s AND {_VISIBLE}
             ORDER BY l.created_at DESC, l.id DESC
             LIMIT {MAX_LINKS}
            """,  # noqa: S608 - fixed SQL text, each value is a parameter.
            {"type": entity_type, "id": entity_id, "user": user_id},
        )
        return [_out(row) for row in await cur.fetchall()]


async def links_for_thread(
    conn: AsyncConnection, scope: str, thread_id: str, user_id: int
) -> list[dict[str, Any]]:
    """Return the links of one thread that the user can see, newest first."""
    if scope not in SCOPES:
        raise LinkError("The account must be own or alerts.")
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT {_COLUMNS} FROM core.mail_link l
             WHERE l.thread_id = %(thread)s AND l.scope = %(scope)s AND {_VISIBLE}
             ORDER BY l.created_at DESC, l.id DESC
             LIMIT {MAX_LINKS}
            """,  # noqa: S608 - fixed SQL text, each value is a parameter.
            {"thread": thread_id, "scope": scope, "user": user_id},
        )
        return [_out(row) for row in await cur.fetchall()]
