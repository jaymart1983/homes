"""Read and stop functions for the Threads UI of the shared chat (work package CH-8).

Design: subsystem-shared-chat.md sections 4.4 ("Stop"), 6 and 7.2.

Functions:
- stop_reply: a person taps Stop while the AI writes. The message gets the state stopped.
- streaming_replies: the text and the next delta number of each reply that the AI writes now.
- thread_chips: each record chip of the thread, one time, with its name and its map point.

Rules:
1. Stop changes only the state. The worker sees the state at its next write and ends the request
   (scout.jobs.chat_turn). The partial text stays. The event trigger of CH-3 sends chat.done.
2. A stop writes one ops.audit_log row with ids and states only. No audit row holds chat text.
3. The worker writes the message text and the chat.delta rows of one flush in one transaction. One SQL
   statement reads both in streaming_replies. The text thus holds exactly the deltas below next_seq.
   The client drops each delta below next_seq and appends each later delta in order.
4. A chip is a record that a message of the thread names, or the subject of the thread. A hidden message
   gives no chip. Each name is data. The web app shows it as text.
5. A chip point is the point of the listing, the place or the event, or the label point of the area.
   A record with no point gives a chip with no point.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from scout.core import plan_notes as pn
from scout.core.chat import threads as th
from scout.core.chat.threads import ChatError

# A safe upper limit for one thread map. One message has 12 chips or fewer.
MAX_CHIPS = 300

_CHIPS_SQL = """
WITH refs AS (
  SELECT r.value ->> 'entity_type' AS entity_type, (r.value ->> 'entity_id')::bigint AS entity_id,
         m.id AS message_id
    FROM core.chat_message m
   CROSS JOIN LATERAL jsonb_array_elements(m.refs) AS r(value)
   WHERE m.thread_id = %(tid)s AND m.deleted_at IS NULL AND jsonb_typeof(m.refs) = 'array'
  UNION ALL
  SELECT t.entity_type, t.entity_id, 0
    FROM core.chat_thread t
   WHERE t.id = %(tid)s AND t.entity_type IS NOT NULL
), chips AS (
  SELECT entity_type, entity_id, count(*) FILTER (WHERE message_id > 0) AS messages,
         max(message_id) AS last_message_id
    FROM refs
   GROUP BY entity_type, entity_id
)
SELECT c.entity_type, c.entity_id, c.messages, c.last_message_id, a.slug,
       ST_X(pt.geom::geometry) AS lon, ST_Y(pt.geom::geometry) AS lat
  FROM chips c
  LEFT JOIN core.listing x ON c.entity_type = 'listing' AND x.id = c.entity_id
  LEFT JOIN core.place pl ON c.entity_type = 'place' AND pl.id = c.entity_id
  LEFT JOIN core.event ev ON c.entity_type = 'event' AND ev.id = c.entity_id
  LEFT JOIN core.area a ON c.entity_type = 'area' AND a.id = c.entity_id
 CROSS JOIN LATERAL (SELECT coalesce(x.geom, pl.geom, ev.geom, a.label_point) AS geom) pt
 ORDER BY c.last_message_id DESC, c.entity_type, c.entity_id
 LIMIT %(limit)s
"""


async def stop_reply(
    conn: AsyncConnection, user_id: int, thread_id: int, message_id: int, *, route: str | None = None
) -> dict[str, Any]:
    """Stop the AI reply that the worker writes now. Return the message.

    Each person can stop a reply. A reply that is done already stays as it is, and no audit row is written.
    """
    async with conn.transaction():
        rows = await pn.fetch_dicts(
            conn,
            "SELECT thread_id, author_kind, kind, state FROM core.chat_message WHERE id = %s FOR UPDATE",
            (message_id,),
        )
        if not rows or int(rows[0]["thread_id"]) != thread_id:
            raise ChatError(
                "message_not_found", f"The message {message_id} is not in the thread {thread_id}."
            )
        row = rows[0]
        if row["author_kind"] != "ai" or row["kind"] != "text":
            raise ChatError("not_a_reply", "Only a reply of Scout can be stopped.")
        if row["state"] in ("pending", "streaming"):
            await conn.execute("UPDATE core.chat_message SET state = 'stopped' WHERE id = %s", (message_id,))
            await th._audit(
                conn,
                user_id,
                "core.chat_message",
                str(message_id),
                "update",
                field_name="state",
                old=row["state"],
                new="stopped",
                route=route,
            )
    msg = await th.get_message(conn, message_id)
    assert msg is not None
    return msg


async def streaming_replies(conn: AsyncConnection, thread_id: int) -> list[dict[str, Any]]:
    """Return each AI reply of the thread in the state streaming, with its text and next_seq (rule 3)."""
    await th._thread_exists(conn, thread_id)
    rows = await pn.fetch_dicts(
        conn,
        "SELECT m.id, m.body,"
        " (SELECT coalesce(max(d.seq) + 1, 0) FROM ops.chat_delta d WHERE d.message_id = m.id) AS next_seq"
        " FROM core.chat_message m"
        " WHERE m.thread_id = %s AND m.state = 'streaming' AND m.author_kind = 'ai' AND m.deleted_at IS NULL"
        " ORDER BY m.id",
        (thread_id,),
    )
    return [{"message_id": int(r["id"]), "body": r["body"], "next_seq": int(r["next_seq"])} for r in rows]


async def thread_chips(conn: AsyncConnection, thread_id: int) -> dict[str, Any]:
    """Return the chips of the thread, the chip of the newest message first (rules 4 and 5)."""
    await th._thread_exists(conn, thread_id)
    rows = await pn.fetch_dicts(conn, _CHIPS_SQL, {"tid": thread_id, "limit": MAX_CHIPS + 1})  # type: ignore[arg-type]
    more = len(rows) > MAX_CHIPS
    rows = [r for r in rows[:MAX_CHIPS] if r["entity_type"] in th.ENTITY_TYPES]
    names = await pn.record_names(conn, [(r["entity_type"], int(r["entity_id"])) for r in rows])
    chips = []
    for r in rows:
        key = (r["entity_type"], int(r["entity_id"]))
        has_point = r["lat"] is not None and r["lon"] is not None
        chips.append(
            {
                "entity_type": key[0],
                "entity_id": key[1],
                "name": names.get(key),
                "slug": r["slug"],
                "messages": int(r["messages"]),
                "point": {"lat": float(r["lat"]), "lon": float(r["lon"])} if has_point else None,
            }
        )
    return {"thread_id": thread_id, "chips": chips, "has_more": more}
