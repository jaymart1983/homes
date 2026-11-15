"""Presence of the two persons in the shared chat (work package CH-3).

Design: subsystem-shared-chat.md section 6.
Schema: ops.chat_presence (db/migrations/0960_ch_3_chat_events.sql).

Rules:
1. Each open event stream has one row: the connection id, the person and the thread that the client shows.
2. The app writes the heartbeat of the row every 30 seconds. It deletes the row at the end of the stream.
3. A row counts only while its heartbeat is PRESENCE_TTL_S seconds old or newer. An app that stops without
   a clean end thus leaves no false presence.
4. The worker reads the rows before a push (CH-10). A person with a fresh row for the thread gets no push.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from psycopg import AsyncConnection

# Two and a half heartbeats (design value).
PRESENCE_TTL_S = 75
PRESENCE_KEEP_S = 86400


async def open_presence(
    conn: AsyncConnection, conn_id: uuid.UUID, user_id: int, thread_id: int | None
) -> None:
    """Write the row of a new event stream. A repeat sets the heartbeat."""
    await conn.execute(
        "INSERT INTO ops.chat_presence (conn_id, user_id, thread_id) VALUES (%s, %s, %s)"
        " ON CONFLICT (conn_id) DO UPDATE SET last_seen_at = now()",
        (conn_id, user_id, thread_id),
    )


async def touch(conn: AsyncConnection, conn_id: uuid.UUID) -> bool:
    """Set the heartbeat of one connection. Return False when the row does not exist."""
    cur = await conn.execute(
        "UPDATE ops.chat_presence SET last_seen_at = now() WHERE conn_id = %s", (conn_id,)
    )
    return cur.rowcount == 1


async def close_presence(conn: AsyncConnection, conn_ids: Sequence[uuid.UUID]) -> None:
    """Delete the rows of the closed connections."""
    if conn_ids:
        await conn.execute("DELETE FROM ops.chat_presence WHERE conn_id = ANY(%s)", (list(conn_ids),))


async def present_users(conn: AsyncConnection, thread_id: int, *, ttl_s: int = PRESENCE_TTL_S) -> set[int]:
    """Return the persons that have an open connection to the thread."""
    cur = await conn.execute(
        "SELECT DISTINCT user_id FROM ops.chat_presence"
        " WHERE thread_id = %s AND last_seen_at >= now() - make_interval(secs => %s)",
        (thread_id, ttl_s),
    )
    return {int(r[0]) for r in await cur.fetchall()}


async def is_present(
    conn: AsyncConnection, user_id: int, thread_id: int, *, ttl_s: int = PRESENCE_TTL_S
) -> bool:
    """Return True if the person has an open connection to the thread."""
    return user_id in await present_users(conn, thread_id, ttl_s=ttl_s)


async def prune(conn: AsyncConnection) -> None:
    """Delete the rows that had no heartbeat for one day."""
    await conn.execute(
        "DELETE FROM ops.chat_presence WHERE last_seen_at < now() - make_interval(secs => %s)",
        (PRESENCE_KEEP_S,),
    )
