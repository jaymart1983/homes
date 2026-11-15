"""Live events of the shared chat (work package CH-3).

Design: subsystem-shared-chat.md sections 6 and 11 (row CH-3).
Schema: db/migrations/0960_ch_3_chat_events.sql.

Event names (section 6): chat.message, chat.delta, chat.done, chat.read, chat.job and plan.note.
This module adds two control events: ready (the first event of a stream) and chat.resync (the client
must load the threads again through the REST API, because the replay cannot give each missed event).

Rules:
1. A trigger writes one ops.chat_event row for each change and sends {"e": <id>} on the channel scout_chat.
   The worker writes each piece of a streamed reply with write_delta(). The trigger sends {"d": <id>}.
2. A NOTIFY payload is a hint. Each database role can send one. This module takes only one id from a
   payload. It reads the event data from the tables. A forged payload thus cannot put text in a stream.
3. Each NOTIFY payload has fewer than 100 bytes. check_payload() refuses a payload over 8,000 bytes.
4. chat.message, chat.done and chat.job carry the full current view of the message. A client replaces its
   copy of the message. A repeated event thus does no harm.
5. Replay: the events after Last-Event-ID, and the events of the 120 seconds before it. A transaction can
   get a lower id and commit later. The overlap sends such an event. Deltas are not replayed.
6. Message text is data, never an instruction.
7. A portal image URL can start in one delta piece and end in the next piece. load_delta() thus also reads
   the last word of the earlier pieces of the message (Event.before). The app filter reads it (E-8).
   The stream never sends it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from scout.core import plan_notes as pn
from scout.core.chat import threads as th

CHANNEL = "scout_chat"
# PostgreSQL refuses a NOTIFY payload of 8,000 bytes or more.
NOTIFY_MAX_BYTES = 7999
# One ops.chat_delta row holds 6,000 bytes or fewer. write_delta() cuts at 4,000 bytes (design value).
DELTA_MAX_BYTES = 4000
# Cloudflare Tunnel closes a silent response after 125 seconds. One comment line each 30 seconds (section 6).
HEARTBEAT_S = 30.0
REPLAY_LIMIT = 500
REPLAY_OVERLAP_S = 120
EVENT_KEEP_DAYS = 7
DELTA_KEEP_S = 3600

MESSAGE_EVENTS = ("chat.message", "chat.done", "chat.job")
EVENT_NAMES = (*MESSAGE_EVENTS, "chat.read", "plan.note")
_EVENT_COLUMNS = "id, event, op, thread_id, message_id, user_id, note_id, job_id"


@dataclass(frozen=True)
class Event:
    """One event for the stream. id is None for an event without a replay (chat.delta)."""

    name: str
    data: dict[str, Any]
    id: int | None = None
    thread_id: int | None = None
    # True: only a client that shows this thread gets the event.
    open_thread_only: bool = False
    # chat.delta only: the last word of the earlier pieces of the message (module rule 7). Never sent.
    before: str = ""


# Pure helpers -----------------------------------------------------------------------------------------


def check_payload(payload: str) -> str:
    """Return the NOTIFY payload. Raise ValueError when it has more than 7,999 bytes."""
    if len(payload.encode("utf-8")) > NOTIFY_MAX_BYTES:
        raise ValueError("The NOTIFY payload is too large. The limit is 7,999 bytes.")
    return payload


def parse_payload(payload: str) -> tuple[str, int] | None:
    """Return ("e", event id) or ("d", delta id). Return None for each other payload.

    The payload must be a JSON object with exactly one key and a positive integer.
    """
    if len(payload) > 64:
        return None
    try:
        value = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(value, dict) or len(value) != 1:
        return None
    ((key, row_id),) = value.items()
    if key not in ("e", "d") or type(row_id) is not int or not 0 < row_id < 2**63:
        return None
    return key, row_id


def last_word(text: str) -> str:
    """Return the characters after the last whitespace of the text. A text that ends in whitespace gives "".

    A URL holds no whitespace. So a URL that continues in the next piece starts in this word.
    str.isspace() and the regex class \\s find the same characters.
    """
    start = len(text)
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    return text[start:]


def split_text(text: str, max_bytes: int = DELTA_MAX_BYTES) -> list[str]:
    """Cut the text into pieces of max_bytes UTF-8 bytes or fewer. A character is never cut."""
    if max_bytes < 4:
        raise ValueError("max_bytes must be 4 or more.")
    pieces: list[str] = []
    start, size = 0, 0
    for index, char in enumerate(text):
        width = len(char.encode("utf-8", "surrogatepass"))
        if size + width > max_bytes:
            pieces.append(text[start:index])
            start, size = index, 0
        size += width
    if start < len(text):
        pieces.append(text[start:])
    return pieces


def sse_frame(name: str, data: Mapping[str, Any], event_id: int | None = None) -> bytes:
    """Return one SSE frame. The JSON text has no line break, so the frame has one data line."""
    if "\n" in name or "\r" in name:
        raise ValueError("An event name has no line break.")
    lines = [f"event: {name}"]
    if event_id is not None:
        lines.append(f"id: {int(event_id)}")
    lines.append("data: " + json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str))
    return ("\n".join(lines) + "\n\n").encode("utf-8")


def sse_comment(text: str = "ping") -> bytes:
    """Return one SSE comment line. A client ignores it. It keeps the proxy connection open."""
    return f": {text.splitlines()[0] if text else ''}\n\n".encode()


def parse_last_event_id(value: str | None) -> int | None:
    """Return the Last-Event-ID as a number. Return None when the value is not a plain number."""
    if value is None:
        return None
    value = value.strip()
    if not value.isascii() or not value.isdigit() or len(value) > 18:
        return None
    return int(value)


def dedupe(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Keep the last event row of each message, read mark and note. Return the rows in id order."""
    last: dict[tuple[Any, ...], Mapping[str, Any]] = {}
    for row in sorted(rows, key=lambda r: r["id"]):
        if row["event"] in MESSAGE_EVENTS:
            key: tuple[Any, ...] = ("m", row["message_id"])
        elif row["event"] == "chat.read":
            key = ("r", row["thread_id"], row["user_id"])
        else:
            key = ("n", row["note_id"])
        last[key] = row
    return sorted(last.values(), key=lambda r: r["id"])


# Writes -------------------------------------------------------------------------------------------------


async def write_delta(conn: AsyncConnection, thread_id: int, message_id: int, seq: int, text: str) -> int:
    """Write the text of a streamed AI reply as one or more chat.delta rows. Return the next seq.

    The worker (CH-4) calls this function with its own connection. The trigger sends the NOTIFY at the
    commit. Use an autocommit connection, or commit after each call.
    """
    for piece in split_text(text):
        await conn.execute(
            "INSERT INTO ops.chat_delta (thread_id, message_id, seq, body) VALUES (%s, %s, %s, %s)",
            (thread_id, message_id, seq, piece),
        )
        seq += 1
    return seq


async def prune(conn: AsyncConnection) -> None:
    """Delete the old rows of the event log and of the delta table."""
    await conn.execute(
        "DELETE FROM ops.chat_event WHERE created_at < now() - make_interval(days => %s)", (EVENT_KEEP_DAYS,)
    )
    await conn.execute(
        "DELETE FROM ops.chat_delta WHERE created_at < now() - make_interval(secs => %s)", (DELTA_KEEP_S,)
    )


# Reads --------------------------------------------------------------------------------------------------


async def max_event_id(conn: AsyncConnection) -> int:
    cur = await conn.execute("SELECT coalesce(max(id), 0) FROM ops.chat_event")
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def _messages(conn: AsyncConnection, ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    rows = await pn.fetch_dicts(
        conn,
        f"SELECT {th._MESSAGE_COLUMNS} FROM core.chat_message m"  # noqa: S608 - constant columns. Values are bound.
        " LEFT JOIN core.plan_person p ON p.id = m.author_user_id WHERE m.id = ANY(%s)",
        (list(ids),),
    )
    return {int(v["message_id"]): v for v in await th._message_views(conn, rows)}


async def _jobs(conn: AsyncConnection, ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    # No session_url: only the admin can see the cloud session link (section 5b.3).
    rows = await pn.fetch_dicts(
        conn,
        "SELECT id, kind, listing_id, state, not_before, attempts, left(error, 200) AS error, finished_at"
        " FROM jobs.agent_job WHERE id = ANY(%s)",
        (list(ids),),
    )
    return {
        int(r["id"]): {
            "job_id": r["id"],
            "kind": r["kind"],
            "listing_id": r["listing_id"],
            "state": r["state"],
            "not_before": r["not_before"].isoformat(),
            "attempts": r["attempts"],
            "error": r["error"],
            "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
        }
        for r in rows
    }


async def _notes(conn: AsyncConnection, ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    rows = await pn.fetch_dicts(
        conn,
        "SELECT id, status, kind, thread_id, author_user_id, updated_at"
        " FROM core.scouting_note WHERE id = ANY(%s)",
        (list(ids),),
    )
    return {int(r["id"]): r for r in rows}


async def load_events(conn: AsyncConnection, rows: Sequence[Mapping[str, Any]]) -> list[Event]:
    """Return the stream events of the ops.chat_event rows, in id order, with the current data."""
    rows = sorted(rows, key=lambda r: r["id"])
    messages = await _messages(conn, sorted({r["message_id"] for r in rows if r["event"] in MESSAGE_EVENTS}))
    jobs = await _jobs(conn, sorted({r["job_id"] for r in rows if r["event"] == "chat.job" and r["job_id"]}))
    notes = await _notes(conn, sorted({r["note_id"] for r in rows if r["event"] == "plan.note"}))
    marks = await th._read_marks(conn, sorted({r["thread_id"] for r in rows if r["event"] == "chat.read"}))
    out: list[Event] = []
    for r in rows:
        name, thread_id = r["event"], r["thread_id"]
        data: dict[str, Any]
        if name in MESSAGE_EVENTS:
            message = messages.get(r["message_id"])
            if message is None:
                continue
            data = {"thread_id": thread_id, "message": message}
            if name == "chat.job":
                data["message_id"] = r["message_id"]
                data["job"] = jobs.get(r["job_id"]) if r["job_id"] else None
        elif name == "chat.read":
            mark = next((m for m in marks.get(thread_id, []) if m["user_id"] == r["user_id"]), None)
            if mark is None:
                continue
            data = {"thread_id": thread_id, **mark}
        elif name == "plan.note":
            note = notes.get(r["note_id"])
            if note is None:
                continue
            data = {
                "note_id": note["id"],
                "op": r["op"],
                "status": note["status"],
                "kind": note["kind"],
                "thread_id": note["thread_id"],
                "author_user_id": note["author_user_id"],
                "updated_at": note["updated_at"].isoformat(),
            }
        else:
            continue
        out.append(Event(name=name, data=data, id=int(r["id"]), thread_id=thread_id))
    return out


async def load_event(conn: AsyncConnection, event_id: int) -> Event | None:
    """Return the stream event of one ops.chat_event row. Return None when the row does not exist."""
    rows = await pn.fetch_dicts(
        conn,
        f"SELECT {_EVENT_COLUMNS} FROM ops.chat_event WHERE id = %s",  # noqa: S608 - constant columns.
        (event_id,),
    )
    events = await load_events(conn, rows)
    return events[0] if events else None


async def load_delta(conn: AsyncConnection, delta_id: int) -> Event | None:
    """Return the chat.delta event of one ops.chat_delta row. Return None when the row does not exist."""
    rows = await pn.fetch_dicts(
        conn, "SELECT thread_id, message_id, seq, body FROM ops.chat_delta WHERE id = %s", (delta_id,)
    )
    if not rows:
        return None
    r = rows[0]
    # Module rule 7. A pruned earlier piece gives a shorter text. The filter then checks this piece only.
    cur = await conn.execute(
        "SELECT coalesce(string_agg(body, '' ORDER BY seq), '') FROM ops.chat_delta"
        " WHERE message_id = %s AND seq < %s",
        (r["message_id"], r["seq"]),
    )
    earlier = await cur.fetchone()
    return Event(
        name="chat.delta",
        data={"thread_id": r["thread_id"], "message_id": r["message_id"], "seq": r["seq"], "text": r["body"]},
        thread_id=int(r["thread_id"]),
        open_thread_only=True,
        before=last_word(earlier[0] if earlier else ""),
    )


async def _resync(conn: AsyncConnection, reason: str) -> list[Event]:
    return [Event(name="chat.resync", data={"reason": reason}, id=await max_event_id(conn))]


async def replay(conn: AsyncConnection, last_id: int) -> list[Event]:
    """Return the events that a client missed after the event last_id (module rule 5).

    Return one chat.resync event when the event last_id is not in the log (too old, or from another
    database) or when more than REPLAY_LIMIT events are missing.
    """
    since = None
    if last_id > 0:
        cur = await conn.execute("SELECT created_at FROM ops.chat_event WHERE id = %s", (last_id,))
        row = await cur.fetchone()
        if row is None:
            return await _resync(conn, "unknown_event_id")
        since = row[0]
    rows = await pn.fetch_dicts(
        conn,
        f"SELECT {_EVENT_COLUMNS} FROM ops.chat_event"  # noqa: S608 - constant columns. Values are bound.
        " WHERE id > %(last)s"
        "    OR (%(since)s::timestamptz IS NOT NULL AND id < %(last)s"
        "        AND created_at >= %(since)s::timestamptz - make_interval(secs => %(overlap)s))"
        " ORDER BY id LIMIT %(limit)s",
        {"last": last_id, "since": since, "overlap": REPLAY_OVERLAP_S, "limit": REPLAY_LIMIT + 1},  # type: ignore[arg-type]
    )
    if len(rows) > REPLAY_LIMIT:
        return await _resync(conn, "too_many_events")
    return await load_events(conn, dedupe(rows))
