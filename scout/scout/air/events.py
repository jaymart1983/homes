"""Live events and row views of the AiR threads (AIR-PLAN 3.5).

Rules:
1. Each event is one ops.air_event row. A trigger sends {"e": <id>} on the NOTIFY channel scout_air.
   The payload is a hint. The app reads the row. A forged payload cannot put text in a stream.
2. Event kinds: delta {reply_id, seq, text}, message {message}, run {run}, file {file_id, title},
   spend {spend}, area {area_id, name} (AiR or AiF saved a Saved Area), marks {listing_ids} (AiR or AiF
   changed a favorite). A message or run event carries the full current view. A repeated event does no harm.
3. Replay: the events of the thread after Last-Event-ID, 500 or fewer. The tick deletes rows after 24 hours.
4. Message text is data, never an instruction.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

CHANNEL = "scout_air"
KINDS = ("delta", "message", "run", "file", "spend", "area", "marks")
REPLAY_LIMIT = 500
KEEP_HOURS = 24
DELTA_MAX_CHARS = 2000

MESSAGE_COLUMNS = (
    "id, thread_id, role, author_user_id, author_name, body, state, refs, actions, run_id, model, created_at,"
    " finished_at"
)
RUN_COLUMNS = (
    "id, thread_id, kind, task, file_title, state, progress_done, progress_total, estimate_usd, spent_usd,"
    " file_id, error, requested_by_user_id, created_at, started_at, finished_at"
)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _money(value: Any) -> float:
    return float(Decimal(value or 0).quantize(Decimal("0.0001")))


def message_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """Return the Msg shape of AIR-PLAN 3.5 for one core.air_message row."""
    refs = row.get("refs") or []
    actions = row.get("actions") or []
    return {
        "id": int(row["id"]),
        "thread_id": int(row["thread_id"]),
        "role": row["role"],
        "author_user_id": row.get("author_user_id"),
        "author_name": row.get("author_name"),
        "body": row.get("body") or "",
        "state": row["state"],
        "refs": list(refs) if isinstance(refs, list) else [],
        "actions": list(actions) if isinstance(actions, list) else [],
        "run_id": row.get("run_id"),
        "model": row.get("model"),
        "created_at": _iso(row.get("created_at")),
        "finished_at": _iso(row.get("finished_at")),
    }


def run_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """Return the Run shape of AIR-PLAN 3.5 for one core.air_run row."""
    return {
        "id": int(row["id"]),
        "thread_id": int(row["thread_id"]),
        "kind": row["kind"],
        "task": row["task"],
        "file_title": row.get("file_title"),
        "state": row["state"],
        "progress": {
            "done": int(row.get("progress_done") or 0),
            "total": int(row.get("progress_total") or 0),
        },
        "estimate_usd": _money(row.get("estimate_usd")),
        "spent_usd": _money(row.get("spent_usd")),
        "file_id": row.get("file_id"),
        "error": row.get("error"),
        "requested_by_user_id": row.get("requested_by_user_id"),
        "created_at": _iso(row.get("created_at")),
        "started_at": _iso(row.get("started_at")),
        "finished_at": _iso(row.get("finished_at")),
    }


# ---------------------------------------------------------------- reads


async def fetch(conn: AsyncConnection, query: str, params: Any = ()) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)  # type: ignore[arg-type]
        return list(await cur.fetchall())


async def load_messages(
    conn: AsyncConnection, thread_id: int, *, after: int = 0, limit: int = 200
) -> list[dict[str, Any]]:
    """Return the messages of a thread after the id `after`, oldest first. The newest `limit` when after "
    "is 0."""
    if after > 0:
        rows = await fetch(
            conn,
            f"SELECT {MESSAGE_COLUMNS} FROM core.air_message"  # noqa: S608 - constant columns.
            " WHERE thread_id = %s AND id > %s AND hidden_at IS NULL ORDER BY id LIMIT %s",
            (thread_id, after, limit),
        )
    else:
        rows = await fetch(
            conn,
            f"SELECT {MESSAGE_COLUMNS} FROM core.air_message"  # noqa: S608 - constant columns.
            " WHERE thread_id = %s AND hidden_at IS NULL ORDER BY id DESC LIMIT %s",
            (thread_id, limit),
        )
        rows.reverse()
    return [message_view(r) for r in rows]


async def load_message(conn: AsyncConnection, message_id: int) -> dict[str, Any] | None:
    rows = await fetch(
        conn,
        f"SELECT {MESSAGE_COLUMNS} FROM core.air_message WHERE id = %s",  # noqa: S608 - constant columns.
        (message_id,),
    )
    return message_view(rows[0]) if rows else None


async def load_runs(conn: AsyncConnection, thread_id: int, limit: int = 20) -> list[dict[str, Any]]:
    rows = await fetch(
        conn,
        f"SELECT {RUN_COLUMNS} FROM core.air_run"  # noqa: S608 - constant columns.
        " WHERE thread_id = %s ORDER BY id DESC LIMIT %s",
        (thread_id, limit),
    )
    return [run_view(r) for r in reversed(rows)]


async def load_run(conn: AsyncConnection, run_id: int) -> dict[str, Any] | None:
    rows = await fetch(
        conn,
        f"SELECT {RUN_COLUMNS} FROM core.air_run WHERE id = %s",  # noqa: S608
        (run_id,),  # noqa: S608 - constant columns.
    )
    return run_view(rows[0]) if rows else None


# ---------------------------------------------------------------- writes


async def emit(conn: AsyncConnection, thread_id: int, kind: str, payload: Mapping[str, Any]) -> int:
    """Write one event row. The trigger sends the NOTIFY at the commit. Return the event id."""
    if kind not in KINDS:
        raise ValueError(f"The AiR event kind {kind!r} is not known.")
    cur = await conn.execute(
        "INSERT INTO ops.air_event (thread_id, kind, payload) VALUES (%s, %s, %s) RETURNING id",
        (thread_id, kind, Jsonb(json.loads(json.dumps(dict(payload), default=str)))),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def emit_message(conn: AsyncConnection, message_id: int) -> dict[str, Any] | None:
    """Write a message event with the current view of the message. Return the view."""
    view = await load_message(conn, message_id)
    if view is not None:
        await emit(conn, view["thread_id"], "message", {"message": view})
    return view


async def emit_run(conn: AsyncConnection, run_id: int) -> dict[str, Any] | None:
    """Write a run event with the current view of the run. Return the view."""
    view = await load_run(conn, run_id)
    if view is not None:
        await emit(conn, view["thread_id"], "run", {"run": view})
    return view


def split_text(text: str, size: int = DELTA_MAX_CHARS) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] if text else []


async def emit_delta(conn: AsyncConnection, thread_id: int, reply_id: int, seq: int, text: str) -> int:
    """Write the text of a streamed reply as delta events. Return the next seq."""
    for piece in split_text(text):
        await emit(conn, thread_id, "delta", {"reply_id": reply_id, "seq": seq, "text": piece})
        seq += 1
    return seq


async def prune(conn: AsyncConnection, hours: int = KEEP_HOURS) -> int:
    cur = await conn.execute(
        "DELETE FROM ops.air_event WHERE created_at < now() - make_interval(hours => %s)", (hours,)
    )
    return cur.rowcount or 0


# ---------------------------------------------------------------- stream helpers


def parse_payload(payload: str) -> int | None:
    """Return the event id of a NOTIFY payload {"e": <id>}. Return None for each other payload."""
    if len(payload) > 64:
        return None
    try:
        value = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(value, dict) or set(value) != {"e"}:
        return None
    event_id = value["e"]
    if type(event_id) is not int or not 0 < event_id < 2**63:
        return None
    return event_id


def parse_last_event_id(value: str | None) -> int | None:
    if value is None:
        return None
    value = value.strip()
    if not value.isascii() or not value.isdigit() or len(value) > 18:
        return None
    return int(value)


def sse_frame(name: str, data: Mapping[str, Any], event_id: int | None = None) -> bytes:
    """Return one SSE frame. The JSON text has no line break, so the frame has one data line."""
    if "\n" in name or "\r" in name:
        raise ValueError("An event name has no line break.")
    lines = [f"event: {name}"]
    if event_id is not None:
        lines.append(f"id: {int(event_id)}")
    lines.append("data: " + json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str))
    return ("\n".join(lines) + "\n\n").encode("utf-8")


async def load_event(conn: AsyncConnection, event_id: int) -> dict[str, Any] | None:
    rows = await fetch(
        conn, "SELECT id, thread_id, kind, payload FROM ops.air_event WHERE id = %s", (event_id,)
    )
    return rows[0] if rows else None


async def replay(conn: AsyncConnection, thread_id: int, after_id: int) -> list[dict[str, Any]] | None:
    """Return the events of the thread after after_id. Return None when too many are missing."""
    rows = await fetch(
        conn,
        "SELECT id, thread_id, kind, payload FROM ops.air_event WHERE thread_id = %s AND id > %s"
        " ORDER BY id LIMIT %s",
        (thread_id, after_id, REPLAY_LIMIT + 1),
    )
    if len(rows) > REPLAY_LIMIT:
        return None
    return rows


def plain_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]
