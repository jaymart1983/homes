"""Threads, messages and queue writes of AiR (AIR-PLAN 3.5 and 3.6).

Rules:
- A main thread belongs to one user. Only that user sees it (decision D6).
- A File thread belongs to its File. Both users see it.
- The app makes a thread on the first read (lazy create).
- A user message with a client_id that the thread has already is not written again (idempotent send).
- Each user message gets an empty AiR reply (state streaming) and one job scout:air.turn.
  The job lock air-thread:<id> runs the turns of a thread one after the other.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.air import events, scope

TURN_TASK = "scout:air.turn"
TURN_QUEUE = "interactive"
RESEARCH_TASK = "scout:air.research"
RESEARCH_QUEUE = "default"
MAX_TEXT = 4000


class AirError(Exception):
    """A refused AiR request. code is a constant. status is the HTTP status."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def thread_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {"id": int(row["id"]), "kind": row["kind"], "file_id": row.get("file_id")}


async def file_exists(conn: AsyncConnection, file_id: int) -> bool:
    """Return True when the File exists and is not deleted (core.file of stream S4)."""
    cur = await conn.execute("SELECT to_regclass('core.file') IS NOT NULL")
    row = await cur.fetchone()
    if not row or not row[0]:
        return False
    cur = await conn.execute("SELECT 1 FROM core.file WHERE id = %s AND deleted_at IS NULL", (file_id,))
    return await cur.fetchone() is not None


async def get_thread(conn: AsyncConnection, thread_id: int) -> dict[str, Any] | None:
    rows = await events.fetch(
        conn,
        "SELECT id, kind, owner_user_id, file_id, summary, summary_upto_id, context_from_message_id"
        " FROM core.air_thread WHERE id = %s",
        (thread_id,),
    )
    return rows[0] if rows else None


def can_view(thread: Mapping[str, Any], user_id: int) -> bool:
    """A main thread: only its owner. A File thread: each person."""
    if thread["kind"] == "main":
        return thread["owner_user_id"] == user_id
    return True


async def thread_for(conn: AsyncConnection, *, user_id: int, file_id: int | None = None) -> dict[str, Any]:
    """Return the main thread of the user, or the thread of the File. Make it when it does not exist."""
    if file_id is not None:
        if not await file_exists(conn, file_id):
            raise AirError("file_not_found", f"The File {file_id} does not exist.", 404)
        await conn.execute(
            "INSERT INTO core.air_thread (kind, file_id) VALUES ('file', %s)"
            " ON CONFLICT (file_id) WHERE kind = 'file' DO NOTHING",
            (file_id,),
        )
        where, params = "kind = 'file' AND file_id = %s", (file_id,)
    else:
        await conn.execute(
            "INSERT INTO core.air_thread (kind, owner_user_id) VALUES ('main', %s)"
            " ON CONFLICT (owner_user_id) WHERE kind = 'main' DO NOTHING",
            (user_id,),
        )
        where, params = "kind = 'main' AND owner_user_id = %s", (user_id,)
    rows = await events.fetch(
        conn,
        "SELECT id, kind, owner_user_id, file_id, summary, summary_upto_id, context_from_message_id"  # noqa: S608
        f" FROM core.air_thread WHERE {where}",  # noqa: S608 - two constant conditions. Values are bound.
        params,
    )
    return rows[0]


async def find_by_client_id(
    conn: AsyncConnection, thread_id: int, client_id: uuid.UUID
) -> dict[str, Any] | None:
    rows = await events.fetch(
        conn,
        "SELECT id FROM core.air_message WHERE thread_id = %s AND client_id = %s",
        (thread_id, client_id),
    )
    if not rows:
        return None
    message = await events.load_message(conn, int(rows[0]["id"]))
    reply = await events.fetch(
        conn,
        "SELECT id FROM core.air_message WHERE thread_id = %s AND role = 'air' AND id > %s ORDER BY id "
        "LIMIT 1",
        (thread_id, int(rows[0]["id"])),
    )
    return {"message": message, "reply_id": int(reply[0]["id"]) if reply else None}


async def insert_message(
    conn: AsyncConnection,
    thread_id: int,
    *,
    role: str,
    body: str,
    state: str = "done",
    author_user_id: int | None = None,
    author_name: str | None = None,
    scope_json: Mapping[str, Any] | None = None,
    refs: list[dict[str, Any]] | None = None,
    run_id: int | None = None,
    client_id: uuid.UUID | None = None,
    finished: bool = True,
) -> int:
    cur = await conn.execute(
        "INSERT INTO core.air_message (thread_id, role, author_user_id, author_name, body, state, scope, "
        "refs,"
        " run_id, client_id, finished_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END) RETURNING id",
        (
            thread_id,
            role,
            author_user_id,
            (author_name or "")[:80] or None,
            body,
            state,
            Jsonb(dict(scope_json)) if scope_json is not None else None,
            Jsonb(list(refs or [])),
            run_id,
            client_id,
            finished,
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def post_message(
    conn: AsyncConnection,
    thread: Mapping[str, Any],
    *,
    user_id: int,
    author_name: str,
    text: str,
    scope_raw: Any,
    client_id: uuid.UUID,
    cap_body: str | None = None,
) -> dict[str, Any]:
    """Write a user message and its AiR reply. Queue the turn. Return {message, reply_id, created}.

    cap_body: the cap is reached. The reply gets the state cap_reached with this text and no job.
    Run this in a transaction. A repeated client_id returns the first message.
    """
    text = text.strip()
    if not 1 <= len(text) <= MAX_TEXT:
        raise AirError("bad_text", f"The message must have 1 to {MAX_TEXT} characters.", 422)
    thread_id = int(thread["id"])
    found = await find_by_client_id(conn, thread_id, client_id)
    if found is not None:
        return {**found, "created": False}
    snapshot = scope.clean_snapshot(scope_raw)
    message_id = await insert_message(
        conn,
        thread_id,
        role="user",
        body=text,
        author_user_id=user_id,
        author_name=author_name,
        scope_json=snapshot,
        client_id=client_id,
    )
    if cap_body is not None:
        reply_id = await insert_message(conn, thread_id, role="air", body=cap_body, state="cap_reached")
    else:
        reply_id = await insert_message(
            conn, thread_id, role="air", body="", state="streaming", finished=False
        )
        await queue_turn(conn, thread_id, reply_id)
    await conn.execute("UPDATE core.air_thread SET updated_at = now() WHERE id = %s", (thread_id,))
    message = await events.emit_message(conn, message_id)
    await events.emit_message(conn, reply_id)
    return {"message": message, "reply_id": reply_id, "created": True}


async def stop(conn: AsyncConnection, thread_id: int) -> list[dict[str, Any]]:
    """Stop each streaming AiR reply of the thread. Return the stopped replies.

    The worker sees the state stopped at its next write and ends the turn. A queued turn skips the reply.
    Run this in a transaction.
    """
    rows = await events.fetch(
        conn,
        "UPDATE core.air_message SET state = 'stopped', finished_at = now()"
        " WHERE thread_id = %s AND role = 'air' AND state = 'streaming' RETURNING id",
        (thread_id,),
    )
    out = []
    for row in sorted(rows, key=lambda r: int(r["id"])):
        view = await events.emit_message(conn, int(row["id"]))
        if view is not None:
            out.append(view)
    return out


async def revert(conn: AsyncConnection, thread_id: int) -> dict[str, Any]:
    """Undo the last exchange: hide the last user message and each message after it.

    A hidden message leaves the view and the model context. A streaming reply stops first.
    Return {hidden: [ids], text: the text of the hidden user message or None}. Run this in a transaction.
    """
    await stop(conn, thread_id)
    rows = await events.fetch(
        conn,
        "SELECT id, body FROM core.air_message"
        " WHERE thread_id = %s AND role = 'user' AND hidden_at IS NULL ORDER BY id DESC LIMIT 1",
        (thread_id,),
    )
    if not rows:
        return {"hidden": [], "text": None}
    first = int(rows[0]["id"])
    hidden = await events.fetch(
        conn,
        "UPDATE core.air_message SET hidden_at = now()"
        " WHERE thread_id = %s AND id >= %s AND hidden_at IS NULL RETURNING id",
        (thread_id, first),
    )
    await conn.execute("UPDATE core.air_thread SET updated_at = now() WHERE id = %s", (thread_id,))
    return {"hidden": sorted(int(r["id"]) for r in hidden), "text": rows[0]["body"]}


async def clear(conn: AsyncConnection, thread_id: int) -> None:
    """Start a new model context. The history stays visible."""
    await conn.execute(
        "UPDATE core.air_thread SET context_from_message_id = coalesce("
        " (SELECT max(id) FROM core.air_message WHERE thread_id = %s), 0), updated_at = now() WHERE id = %s",
        (thread_id, thread_id),
    )


async def _queue(
    conn: AsyncConnection, queue: str, task: str, lock: str, args: Mapping[str, Any], qlock: str | None
) -> int:
    cur = await conn.execute(
        "INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, lock, queueing_lock, args)"
        " VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (queue, task, lock, qlock, Jsonb(dict(args))),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def queue_turn(conn: AsyncConnection, thread_id: int, reply_id: int) -> int:
    """Queue one AiR turn. The lock runs the turns of one thread one after the other."""
    return await _queue(
        conn,
        TURN_QUEUE,
        TURN_TASK,
        f"air-thread:{thread_id}",
        {"thread_id": thread_id, "reply_id": reply_id},
        None,
    )


async def queue_research(conn: AsyncConnection, run_id: int) -> int:
    """Queue one researcher run. The lock is also the queueing lock: one waiting job for each run."""
    lock = f"air-run:{run_id}"
    return await _queue(conn, RESEARCH_QUEUE, RESEARCH_TASK, lock, {"run_id": run_id}, lock)
