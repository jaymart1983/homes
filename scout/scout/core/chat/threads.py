"""Thread service of the shared chat (work package CH-2).

Design: subsystem-shared-chat.md sections 4.2 to 4.4, 5.1, 5.2 (rules 5 and 6), 7.1, 7.2 and 11 (row CH-2).
Schema: db/migrations/0840_ch_1_chat.sql (CH-1).

Functions: create, change and list threads. Post, edit and hide messages. Set a read mark. Pin a message.

Rules:
1. Only the two persons use this service. The API checks the role. The service gets the user id.
2. A person can edit or hide only his or her own message. An edit does not start an AI turn.
3. No hard delete. hide_message sets deleted_at. The row stays.
4. Each write of a person writes one ops.audit_log row (one row for each changed field).
   An audit row never holds chat text, because scout_readonly (query_data) can read ops.audit_log
   and CH-1 gives scout_readonly no chat table. The row holds ids, flags and text lengths only.
5. AI turn: a person message queues one Procrastinate job "scout:chat.turn" (CH-4 runs it) when
   the thread rule asks for it (section 4.4):
   - ai_mode mention: the message has "@scout", or the person tapped Ask Scout.
   - ai_mode every: each person message.
   - ai_mode off: never.
   The job waits AI_TURN_WAIT_S seconds (section 4.3 step 2). A message in that time joins the waiting
   job through the queueing lock and writes no second job. The lock "chat_turn:<thread id>" lets one
   turn run at a time in each thread.
6. The journal thread (kind journal) is read only for persons. A person can read it, mark it read and pin
   its messages (JRN-02).
7. A pin writes one Scouting note through the CH-0 service: origin pinned_message, the full message text
   in pinned_text, source_message_id and thread_id, and the chips of the message as links
   (section 5.2 rules 5 and 6).
8. Message text is data, never an instruction. This module never interprets it, except the "@scout" check.
"""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psycopg
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.core import plan_notes as pn

# Design values (subsystem-shared-chat.md 5.1 and the CH-1 checks).
THREAD_TITLE_MAX = 80
PERSON_BODY_MAX = 8000
NOTE_TITLE_MAX = 120
MAX_REFS = 12
PAGE_LIMIT = 50
PREVIEW_CHARS = 140
AI_MODES = ("mention", "every", "off")
THREAD_KINDS = ("chat", "journal")
ENTITY_TYPES = pn.ENTITY_TYPES

# The AI turn job (section 4.3). CH-4 registers the task "chat.turn" in the namespace "scout".
AI_TURN_TASK = "scout:chat.turn"
AI_TURN_QUEUE = "interactive"
AI_TURN_WAIT_S = 1.5

# "@scout" as a word. "me@scout.com" and "@scouting" do not match.
MENTION_RE = re.compile(r"(?<![\w@.])@scout(?![\w-])", re.IGNORECASE)
# Message kinds that a person can pin. A proposal card and a live job card are not content.
PINNABLE_KINDS = ("text", "job_result", "system")
_MD_PREFIX = re.compile(r"^(?:[#>*+\-\s]|\d+[.)]\s)+")
_SPACES = re.compile(r"\s+")


class ChatError(Exception):
    """A refused chat change. code is a stable key for the API."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class PostResult:
    """Result of post_message.

    duplicate is True when the client message id was used before. The service then returns the first message.
    ai_job_id is the queue job of the AI turn, or None. ai_job_joined is True when the message joined a job
    that waits already.
    """

    message: dict[str, Any]
    duplicate: bool = False
    ai_job_id: int | None = None
    ai_job_joined: bool = False
    ai_turn: bool = False
    notes: list[str] = field(default_factory=list)


# Pure helpers -----------------------------------------------------------------------------------------


def asks_scout(body: str) -> bool:
    """Return True if the text has the mention "@scout" (any case)."""
    return MENTION_RE.search(body) is not None


def wants_ai_turn(ai_mode: str, asks_ai: bool) -> bool:
    """Return True if a person message starts an AI turn under the answer rule of the thread (section 4.4)."""
    if ai_mode == "every":
        return True
    if ai_mode == "mention":
        return asks_ai
    return False


def clean_title(title: str, limit: int = THREAD_TITLE_MAX) -> str:
    """Return the title with single spaces. Raise ChatError when it is empty or too long."""
    text = _SPACES.sub(" ", title).strip()
    if not text or len(text) > limit:
        raise ChatError("invalid", f"The title must have 1 to {limit} characters.")
    return text


def pin_title(body: str, limit: int = NOTE_TITLE_MAX) -> str:
    """Return the default title of a pin: the first line with text, without Markdown marks, cut to limit."""
    for line in body.splitlines():
        text = _SPACES.sub(" ", _MD_PREFIX.sub("", line)).strip().strip("*_`").strip()
        if text:
            return text[:limit].rstrip()
    return "Pinned message"


def check_person_body(body: str) -> str:
    """Return the body of a person message. Raise ChatError when it is empty or too long."""
    if not body.strip():
        raise ChatError("invalid", "The message has no text.")
    if len(body) > PERSON_BODY_MAX:
        raise ChatError("invalid", f"A message has {PERSON_BODY_MAX} characters or fewer.")
    return body


def normalize_refs(refs: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return the chips as [{entity_type, entity_id}] without repeats. Raise ChatError on a bad chip."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for ref in refs:
        etype = ref.get("entity_type")
        eid = ref.get("entity_id")
        if etype not in ENTITY_TYPES or not isinstance(eid, int) or isinstance(eid, bool) or eid < 1:
            raise ChatError(
                "invalid", "Each chip needs an entity_type (area, listing, place or event) and an id."
            )
        key = (str(etype), int(eid))
        if key not in seen:
            seen.add(key)
            out.append({"entity_type": key[0], "entity_id": key[1]})
    if len(out) > MAX_REFS:
        raise ChatError("invalid", f"A message has {MAX_REFS} chips or fewer.")
    return out


def encode_cursor(at: datetime, row_id: int) -> str:
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{row_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        text = base64.urlsafe_b64decode(cursor.encode()).decode()
        at, rid = text.rsplit("|", 1)
        return datetime.fromisoformat(at), int(rid)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise ChatError("invalid", "The cursor is not valid.") from exc


# Audit ------------------------------------------------------------------------------------------------


async def _audit(
    conn: AsyncConnection,
    user_id: int,
    table: str,
    row_id: str,
    action: str,
    *,
    field_name: str | None = None,
    old: Any = None,
    new: Any = None,
    route: str | None = None,
) -> None:
    """Write one ops.audit_log row. The values hold no chat text (module rule 4)."""
    await conn.execute(
        "INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field, old_value,"
        " new_value) VALUES (%s, 'ui', %s, %s, %s, %s, %s, %s, %s)",
        (
            f"user:{user_id}",
            route,
            table,
            row_id,
            action,
            field_name,
            None if old is None else Jsonb(old),
            None if new is None else Jsonb(new),
        ),
    )


# Reads ------------------------------------------------------------------------------------------------

_THREAD_COLUMNS = """
  t.id, t.kind, t.title, t.ai_mode, t.entity_type, t.entity_id, t.created_by,
  cp.display_name AS created_by_name, t.last_message_at, t.archived_at, t.created_at,
  coalesce(t.last_message_at, t.created_at) AS sort_at,
  (SELECT count(*) FROM core.chat_message m
    WHERE m.thread_id = t.id AND m.deleted_at IS NULL
      AND m.author_user_id IS DISTINCT FROM %(viewer)s
      AND m.id > coalesce((SELECT r.last_read_id FROM core.chat_read r
                            WHERE r.thread_id = t.id AND r.user_id = %(viewer)s), 0)) AS unread_count
"""


async def _subject_names(
    conn: AsyncConnection, rows: Sequence[Mapping[str, Any]]
) -> dict[tuple[str, int], str]:
    pairs = [(r["entity_type"], int(r["entity_id"])) for r in rows if r.get("entity_type")]
    return await pn.record_names(conn, pairs) if pairs else {}


async def _last_messages(conn: AsyncConnection, thread_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    if not thread_ids:
        return {}
    rows = await pn.fetch_dicts(
        conn,
        """
        SELECT DISTINCT ON (m.thread_id) m.thread_id, m.id, m.author_kind, m.author_user_id,
               p.display_name AS person, m.kind, left(m.body, %s) AS preview, m.created_at
          FROM core.chat_message m
          LEFT JOIN core.plan_person p ON p.id = m.author_user_id
         WHERE m.thread_id = ANY(%s) AND m.deleted_at IS NULL
         ORDER BY m.thread_id, m.id DESC
        """,
        (PREVIEW_CHARS, list(thread_ids)),
    )
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        out[int(r["thread_id"])] = {
            "message_id": r["id"],
            "author": _author_name(r["author_kind"], r["person"], r["author_user_id"]),
            "author_kind": r["author_kind"],
            "kind": r["kind"],
            "preview": r["preview"],
            "created_at": r["created_at"].isoformat(),
        }
    return out


async def _read_marks(conn: AsyncConnection, thread_ids: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
    if not thread_ids:
        return {}
    rows = await pn.fetch_dicts(
        conn,
        "SELECT r.thread_id, r.user_id, p.display_name AS person, r.last_read_id, r.updated_at"
        " FROM core.chat_read r LEFT JOIN core.plan_person p ON p.id = r.user_id"
        " WHERE r.thread_id = ANY(%s) ORDER BY r.thread_id, r.user_id",
        (list(thread_ids),),
    )
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(int(r["thread_id"]), []).append(
            {
                "user_id": r["user_id"],
                "person": r["person"] or f"user {r['user_id']}",
                "last_read_id": r["last_read_id"],
                "updated_at": r["updated_at"].isoformat(),
            }
        )
    return out


def _author_name(author_kind: str, person: str | None, user_id: int | None) -> str:
    if author_kind == "ai":
        return "Scout"
    if author_kind == "system":
        return "System"
    return person or f"user {user_id}"


async def _thread_views(conn: AsyncConnection, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ids = [int(r["id"]) for r in rows]
    names = await _subject_names(conn, rows)
    last = await _last_messages(conn, ids)
    marks = await _read_marks(conn, ids)
    out = []
    for r in rows:
        subject = None
        if r["entity_type"]:
            key = (r["entity_type"], int(r["entity_id"]))
            subject = {"entity_type": key[0], "entity_id": key[1], "name": names.get(key)}
        out.append(
            {
                "thread_id": r["id"],
                "kind": r["kind"],
                "title": r["title"],
                "ai_mode": r["ai_mode"],
                "subject": subject,
                "created_by": r["created_by"],
                "created_by_name": r["created_by_name"],
                "created_at": r["created_at"].isoformat(),
                "last_message_at": r["last_message_at"].isoformat() if r["last_message_at"] else None,
                "archived": r["archived_at"] is not None,
                "archived_at": r["archived_at"].isoformat() if r["archived_at"] else None,
                "unread_count": int(r["unread_count"]),
                "last_message": last.get(int(r["id"])),
                "read_marks": marks.get(int(r["id"]), []),
            }
        )
    return out


async def list_threads(
    conn: AsyncConnection,
    viewer_id: int,
    *,
    kind: str = "chat",
    archived: bool = False,
    cursor: str | None = None,
    limit: int = PAGE_LIMIT,
) -> dict[str, Any]:
    """Return threads, the newest activity first, with the unread count of the viewer (section 7.1)."""
    if kind not in THREAD_KINDS:
        raise ChatError("invalid", f"The thread kind must be one of: {', '.join(THREAD_KINDS)}.")
    limit = max(1, min(limit, PAGE_LIMIT))
    where = ["t.kind = %(kind)s", "(t.archived_at IS NOT NULL) = %(archived)s"]
    params: dict[str, Any] = {"viewer": viewer_id, "kind": kind, "archived": archived, "limit": limit + 1}
    if cursor:
        c_at, c_id = decode_cursor(cursor)
        where.append("(coalesce(t.last_message_at, t.created_at), t.id) < (%(c_at)s, %(c_id)s)")
        params["c_at"] = c_at
        params["c_id"] = c_id
    rows = await pn.fetch_dicts(
        conn,
        f"SELECT {_THREAD_COLUMNS} FROM core.chat_thread t"  # noqa: S608 - constant columns. Values are bound.
        " LEFT JOIN core.plan_person cp ON cp.id = t.created_by"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY coalesce(t.last_message_at, t.created_at) DESC, t.id DESC LIMIT %(limit)s",
        params,  # type: ignore[arg-type]
    )
    more = len(rows) > limit
    rows = rows[:limit]
    threads = await _thread_views(conn, rows)
    next_cursor = encode_cursor(rows[-1]["sort_at"], int(rows[-1]["id"])) if more and rows else None
    return {"threads": threads, "next_cursor": next_cursor}


async def get_thread(conn: AsyncConnection, viewer_id: int, thread_id: int) -> dict[str, Any]:
    """Return one thread with the read marks of both persons. Raise ChatError when it does not exist."""
    rows = await pn.fetch_dicts(
        conn,
        f"SELECT {_THREAD_COLUMNS} FROM core.chat_thread t"  # noqa: S608 - constant columns. Values are bound.
        " LEFT JOIN core.plan_person cp ON cp.id = t.created_by WHERE t.id = %(id)s",
        {"viewer": viewer_id, "id": thread_id},  # type: ignore[arg-type]
    )
    if not rows:
        raise ChatError("thread_not_found", f"The thread {thread_id} does not exist.")
    return (await _thread_views(conn, rows))[0]


_MESSAGE_COLUMNS = """
  m.id, m.thread_id, m.author_kind, m.author_user_id, p.display_name AS person, m.kind, m.body,
  m.asks_ai, m.think_harder, m.reply_to_id, m.refs, m.proposal, m.proposal_state, m.job_id, m.state,
  m.model, m.client_msg_id, m.created_at, m.edited_at, m.deleted_at
"""


async def _message_views(conn: AsyncConnection, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    pairs = [(ref["entity_type"], int(ref["entity_id"])) for r in rows for ref in (r["refs"] or [])]
    names = await pn.record_names(conn, pairs) if pairs else {}
    out = []
    for r in rows:
        hidden = r["deleted_at"] is not None
        refs = [
            {
                "entity_type": ref["entity_type"],
                "entity_id": int(ref["entity_id"]),
                "name": names.get((ref["entity_type"], int(ref["entity_id"]))),
            }
            for ref in (r["refs"] or [])
        ]
        out.append(
            {
                "message_id": r["id"],
                "thread_id": r["thread_id"],
                "author_kind": r["author_kind"],
                "author_user_id": r["author_user_id"],
                "author": _author_name(r["author_kind"], r["person"], r["author_user_id"]),
                "kind": r["kind"],
                "body": "" if hidden else r["body"],
                "hidden": hidden,
                "asks_ai": r["asks_ai"],
                "think_harder": r["think_harder"],
                "reply_to_id": r["reply_to_id"],
                "refs": [] if hidden else refs,
                "proposal": None if hidden else r["proposal"],
                "proposal_state": r["proposal_state"],
                "job_id": r["job_id"],
                "state": r["state"],
                "model": r["model"],
                "client_msg_id": str(r["client_msg_id"]) if r["client_msg_id"] else None,
                "created_at": r["created_at"].isoformat(),
                "edited_at": r["edited_at"].isoformat() if r["edited_at"] else None,
            }
        )
    return out


async def _thread_exists(conn: AsyncConnection, thread_id: int) -> None:
    cur = await conn.execute("SELECT 1 FROM core.chat_thread WHERE id = %s", (thread_id,))
    if await cur.fetchone() is None:
        raise ChatError("thread_not_found", f"The thread {thread_id} does not exist.")


async def list_messages(
    conn: AsyncConnection,
    thread_id: int,
    *,
    before_id: int | None = None,
    after_id: int | None = None,
    limit: int = PAGE_LIMIT,
) -> dict[str, Any]:
    """Return one page of messages, oldest first.

    No cursor: the newest page. before_id: the page before that message. after_id: the messages after that
    message (a client catches up). has_more says if more messages are in that direction.
    A hidden message keeps its place with an empty body.
    """
    if before_id is not None and after_id is not None:
        raise ChatError("invalid", "Give before_id or after_id, not both.")
    await _thread_exists(conn, thread_id)
    limit = max(1, min(limit, PAGE_LIMIT))
    params: dict[str, Any] = {"tid": thread_id, "limit": limit + 1}
    if after_id is not None:
        cond, order = "AND m.id > %(after)s", "ASC"
        params["after"] = after_id
    elif before_id is not None:
        cond, order = "AND m.id < %(before)s", "DESC"
        params["before"] = before_id
    else:
        cond, order = "", "DESC"
    rows = await pn.fetch_dicts(
        conn,
        f"SELECT {_MESSAGE_COLUMNS} FROM core.chat_message m"  # noqa: S608 - constant parts. Values are bound.
        " LEFT JOIN core.plan_person p ON p.id = m.author_user_id"
        f" WHERE m.thread_id = %(tid)s {cond} ORDER BY m.id {order} LIMIT %(limit)s",
        params,  # type: ignore[arg-type]
    )
    more = len(rows) > limit
    rows = rows[:limit]
    if order == "DESC":
        rows.reverse()
    return {"messages": await _message_views(conn, rows), "has_more": more}


async def get_message(conn: AsyncConnection, message_id: int) -> dict[str, Any] | None:
    rows = await pn.fetch_dicts(
        conn,
        f"SELECT {_MESSAGE_COLUMNS} FROM core.chat_message m"  # noqa: S608 - constant columns. Values are bound.
        " LEFT JOIN core.plan_person p ON p.id = m.author_user_id WHERE m.id = %s",
        (message_id,),
    )
    if not rows:
        return None
    return (await _message_views(conn, rows))[0]


# Writes: threads --------------------------------------------------------------------------------------


async def _check_subject(conn: AsyncConnection, entity_type: str, entity_id: int) -> None:
    if entity_type not in ENTITY_TYPES:
        raise ChatError("invalid", f"The subject type must be one of: {', '.join(ENTITY_TYPES)}.")
    names = await pn.record_names(conn, [(entity_type, entity_id)])
    if (entity_type, entity_id) not in names:
        raise ChatError("ref_not_found", f"The {entity_type} {entity_id} does not exist.")


async def create_thread(
    conn: AsyncConnection,
    user_id: int,
    title: str,
    *,
    ai_mode: str = "mention",
    subject: tuple[str, int] | None = None,
    route: str | None = None,
) -> dict[str, Any]:
    """Create a chat thread. The default answer rule is mention (section 4.4)."""
    text = clean_title(title)
    if ai_mode not in AI_MODES:
        raise ChatError("invalid", f"The AI mode must be one of: {', '.join(AI_MODES)}.")
    async with conn.transaction():
        if subject is not None:
            await _check_subject(conn, subject[0], subject[1])
        cur = await conn.execute(
            "INSERT INTO core.chat_thread (kind, title, created_by, ai_mode, entity_type, entity_id)"
            " VALUES ('chat', %s, %s, %s, %s, %s) RETURNING id",
            (text, user_id, ai_mode, subject[0] if subject else None, subject[1] if subject else None),
        )
        row = await cur.fetchone()
        assert row is not None
        thread_id = int(row[0])
        await _audit(
            conn,
            user_id,
            "core.chat_thread",
            str(thread_id),
            "insert",
            new={
                "kind": "chat",
                "ai_mode": ai_mode,
                "title_chars": len(text),
                "entity_type": subject[0] if subject else None,
                "entity_id": subject[1] if subject else None,
            },
            route=route,
        )
    return await get_thread(conn, user_id, thread_id)


async def _lock_thread(conn: AsyncConnection, thread_id: int) -> dict[str, Any]:
    rows = await pn.fetch_dicts(
        conn,
        "SELECT id, kind, title, ai_mode, archived_at FROM core.chat_thread WHERE id = %s FOR UPDATE",
        (thread_id,),
    )
    if not rows:
        raise ChatError("thread_not_found", f"The thread {thread_id} does not exist.")
    return rows[0]


async def update_thread(
    conn: AsyncConnection,
    user_id: int,
    thread_id: int,
    *,
    title: str | None = None,
    ai_mode: str | None = None,
    archived: bool | None = None,
    route: str | None = None,
) -> dict[str, Any]:
    """Change the title, the answer rule or the archive state. Each changed field writes one audit row.

    Both persons can change each chat thread (both persons see all threads, section 4.2).
    """
    if ai_mode is not None and ai_mode not in AI_MODES:
        raise ChatError("invalid", f"The AI mode must be one of: {', '.join(AI_MODES)}.")
    new_title = clean_title(title) if title is not None else None
    async with conn.transaction():
        thread = await _lock_thread(conn, thread_id)
        if thread["kind"] == "journal":
            raise ChatError("read_only", "The journal thread cannot change.")
        changes: list[tuple[str, str, Any, Any, Any]] = []
        if new_title is not None and new_title != thread["title"]:
            changes.append(("title", "title = %s", new_title, len(thread["title"]), len(new_title)))
        if ai_mode is not None and ai_mode != thread["ai_mode"]:
            changes.append(("ai_mode", "ai_mode = %s", ai_mode, thread["ai_mode"], ai_mode))
        if archived is not None and archived != (thread["archived_at"] is not None):
            changes.append(
                ("archived_at", "archived_at = CASE WHEN %s THEN now() END", archived, not archived, archived)
            )
        for column, assignment, value, old, new in changes:
            await conn.execute(
                f"UPDATE core.chat_thread SET {assignment} WHERE id = %s",  # noqa: S608 - constant parts.
                (value, thread_id),
            )
            if column == "title":
                old, new = {"chars": old}, {"chars": new}
            await _audit(
                conn,
                user_id,
                "core.chat_thread",
                str(thread_id),
                "update",
                field_name=column,
                old=old,
                new=new,
                route=route,
            )
    return await get_thread(conn, user_id, thread_id)


# Writes: messages -------------------------------------------------------------------------------------


async def _check_refs(conn: AsyncConnection, refs: list[dict[str, Any]]) -> None:
    pairs = [(r["entity_type"], int(r["entity_id"])) for r in refs]
    names = await pn.record_names(conn, pairs) if pairs else {}
    for pair in pairs:
        if pair not in names:
            raise ChatError("ref_not_found", f"The {pair[0]} {pair[1]} of a chip does not exist.")


async def queue_ai_turn(conn: AsyncConnection, thread_id: int, message_id: int) -> tuple[int, bool]:
    """Queue the AI turn job of a thread. Return (job id, joined).

    A job of the same thread that waits in the queue (status todo) takes the message: joined is True and no
    new job row is written. The caller runs this inside its transaction, so the job and the message commit
    together.
    """
    lock = f"chat_turn:{thread_id}"
    cur = await conn.execute(
        "INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, lock, queueing_lock, args, scheduled_at)"
        " VALUES (%s, %s, %s, %s, %s, now() + make_interval(secs => %s))"
        " ON CONFLICT (queueing_lock) WHERE status = 'todo' DO NOTHING RETURNING id",
        (
            AI_TURN_QUEUE,
            AI_TURN_TASK,
            lock,
            lock,
            Jsonb({"thread_id": thread_id, "message_id": message_id}),
            AI_TURN_WAIT_S,
        ),
    )
    row = await cur.fetchone()
    if row is not None:
        return int(row[0]), False
    cur = await conn.execute(
        "SELECT id FROM jobs.procrastinate_jobs WHERE queueing_lock = %s AND status = 'todo'", (lock,)
    )
    row = await cur.fetchone()
    if row is None:
        # The waiting job started between the two statements. Queue a new job.
        return await queue_ai_turn(conn, thread_id, message_id)
    return int(row[0]), True


async def _find_by_client_id(
    conn: AsyncConnection, client_msg_id: uuid.UUID
) -> tuple[int, int, int | None] | None:
    cur = await conn.execute(
        "SELECT id, thread_id, author_user_id FROM core.chat_message WHERE client_msg_id = %s",
        (client_msg_id,),
    )
    row = await cur.fetchone()
    return (int(row[0]), int(row[1]), row[2]) if row else None


async def post_message(
    conn: AsyncConnection,
    user_id: int,
    thread_id: int,
    body: str,
    *,
    ask_scout: bool = False,
    think_harder: bool = False,
    reply_to_id: int | None = None,
    refs: Iterable[Mapping[str, Any]] = (),
    client_msg_id: uuid.UUID | None = None,
    route: str | None = None,
) -> PostResult:
    """Write one person message. Queue one AI turn job when the answer rule asks for it (module rule 5).

    A second send with the same client_msg_id from the same person returns the first message and writes
    nothing (a double send from a phone).
    """
    text = check_person_body(body)
    chips = normalize_refs(refs)
    asks_ai = bool(ask_scout) or asks_scout(text)

    async def duplicate(found: tuple[int, int, int | None]) -> PostResult:
        mid, tid, author = found
        if tid != thread_id or author != user_id:
            raise ChatError("client_msg_id_used", "Another message uses this client message id.")
        msg = await get_message(conn, mid)
        assert msg is not None
        return PostResult(message=msg, duplicate=True)

    if client_msg_id is not None:
        found = await _find_by_client_id(conn, client_msg_id)
        if found is not None:
            return await duplicate(found)

    async with conn.transaction():
        thread = await _lock_thread(conn, thread_id)
        if thread["kind"] == "journal":
            raise ChatError(
                "read_only", "The journal thread is read only. Pin an entry or start a new thread."
            )
        if thread["archived_at"] is not None:
            raise ChatError("archived", "The thread is archived. Restore the thread first.")
        if reply_to_id is not None:
            cur = await conn.execute(
                "SELECT 1 FROM core.chat_message WHERE id = %s AND thread_id = %s", (reply_to_id, thread_id)
            )
            if await cur.fetchone() is None:
                raise ChatError("message_not_found", "The reply target is not a message of this thread.")
        await _check_refs(conn, chips)
        turn = wants_ai_turn(thread["ai_mode"], asks_ai)
        try:
            async with conn.transaction():
                cur = await conn.execute(
                    "INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, kind, body,"
                    " asks_ai, think_harder, reply_to_id, refs, client_msg_id, state)"
                    " VALUES (%s, 'person', %s, 'text', %s, %s, %s, %s, %s, %s, 'done')"
                    " RETURNING id, created_at",
                    (
                        thread_id,
                        user_id,
                        text,
                        asks_ai,
                        bool(think_harder) and turn,
                        reply_to_id,
                        Jsonb(chips),
                        client_msg_id,
                    ),
                )
        except psycopg.errors.UniqueViolation:
            # A parallel send with the same client message id won. Return that message.
            found = await _find_by_client_id(conn, client_msg_id) if client_msg_id else None
            if found is None:
                raise
            return await duplicate(found)
        row = await cur.fetchone()
        assert row is not None
        message_id, created_at = int(row[0]), row[1]
        await conn.execute(
            "UPDATE core.chat_thread SET last_message_at = %s WHERE id = %s", (created_at, thread_id)
        )
        job_id: int | None = None
        joined = False
        if turn:
            job_id, joined = await queue_ai_turn(conn, thread_id, message_id)
        await _audit(
            conn,
            user_id,
            "core.chat_message",
            str(message_id),
            "insert",
            new={
                "thread_id": thread_id,
                "author_user_id": user_id,
                "kind": "text",
                "body_chars": len(text),
                "asks_ai": asks_ai,
                "think_harder": bool(think_harder) and turn,
                "reply_to_id": reply_to_id,
                "refs": chips,
                "ai_job_id": job_id,
            },
            route=route,
        )
    msg = await get_message(conn, message_id)
    assert msg is not None
    return PostResult(message=msg, ai_job_id=job_id, ai_job_joined=joined, ai_turn=turn)


async def _own_message(
    conn: AsyncConnection, user_id: int, thread_id: int, message_id: int
) -> dict[str, Any]:
    rows = await pn.fetch_dicts(
        conn,
        "SELECT id, thread_id, author_kind, author_user_id, body, deleted_at FROM core.chat_message"
        " WHERE id = %s FOR UPDATE",
        (message_id,),
    )
    if not rows or int(rows[0]["thread_id"]) != thread_id:
        raise ChatError("message_not_found", f"The message {message_id} is not in the thread {thread_id}.")
    row = rows[0]
    if row["author_kind"] != "person" or row["author_user_id"] != user_id:
        raise ChatError("not_author", "A person can change only his or her own message.")
    if row["deleted_at"] is not None:
        raise ChatError("message_hidden", "The message is hidden.")
    return row


async def edit_message(
    conn: AsyncConnection,
    user_id: int,
    thread_id: int,
    message_id: int,
    body: str,
    *,
    route: str | None = None,
) -> dict[str, Any]:
    """Change the text of an own message. The edit does not start an AI turn (section 5.1 rule 2)."""
    text = check_person_body(body)
    async with conn.transaction():
        row = await _own_message(conn, user_id, thread_id, message_id)
        if text != row["body"]:
            await conn.execute(
                "UPDATE core.chat_message SET body = %s, edited_at = now() WHERE id = %s", (text, message_id)
            )
            await _audit(
                conn,
                user_id,
                "core.chat_message",
                str(message_id),
                "update",
                field_name="body",
                old={"chars": len(row["body"])},
                new={"chars": len(text)},
                route=route,
            )
    msg = await get_message(conn, message_id)
    assert msg is not None
    return msg


async def hide_message(
    conn: AsyncConnection, user_id: int, thread_id: int, message_id: int, *, route: str | None = None
) -> dict[str, Any]:
    """Hide an own message (section 5.1 rule 1). The row stays. Notes that pinned it keep their text."""
    async with conn.transaction():
        await _own_message(conn, user_id, thread_id, message_id)
        await conn.execute("UPDATE core.chat_message SET deleted_at = now() WHERE id = %s", (message_id,))
        await _audit(
            conn, user_id, "core.chat_message", str(message_id), "hide", field_name="deleted_at", route=route
        )
    msg = await get_message(conn, message_id)
    assert msg is not None
    return msg


async def mark_read(
    conn: AsyncConnection, user_id: int, thread_id: int, last_read_id: int, *, route: str | None = None
) -> dict[str, Any]:
    """Move the read mark of the person forward to last_read_id. A mark never moves back.

    Only a change writes an audit row. A repeat of the same mark writes nothing.
    """
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT 1 FROM core.chat_message WHERE id = %s AND thread_id = %s", (last_read_id, thread_id)
        )
        if await cur.fetchone() is None:
            await _thread_exists(conn, thread_id)
            raise ChatError(
                "message_not_found", f"The message {last_read_id} is not in the thread {thread_id}."
            )
        cur = await conn.execute(
            "SELECT last_read_id FROM core.chat_read WHERE thread_id = %s AND user_id = %s FOR UPDATE",
            (thread_id, user_id),
        )
        row = await cur.fetchone()
        old = int(row[0]) if row else None
        if old is None:
            await conn.execute(
                "INSERT INTO core.chat_read (thread_id, user_id, last_read_id) VALUES (%s, %s, %s)",
                (thread_id, user_id, last_read_id),
            )
        elif last_read_id > old:
            await conn.execute(
                "UPDATE core.chat_read SET last_read_id = %s, updated_at = now()"
                " WHERE thread_id = %s AND user_id = %s",
                (last_read_id, thread_id, user_id),
            )
        changed = old is None or last_read_id > old
        if changed:
            await _audit(
                conn,
                user_id,
                "core.chat_read",
                f"{thread_id}:{user_id}",
                "insert" if old is None else "update",
                field_name="last_read_id",
                old=old,
                new=last_read_id,
                route=route,
            )
    return {
        "thread_id": thread_id,
        "user_id": user_id,
        "last_read_id": max(last_read_id, old or 0),
        "changed": changed,
    }


# Pin --------------------------------------------------------------------------------------------------


async def _default_links(conn: AsyncConnection, refs: Sequence[Mapping[str, Any]]) -> list[pn.LinkRef]:
    """Return the chips of a message as note links. A chip of a record that no longer exists is left out."""
    pairs: list[tuple[str, int]] = []
    for ref in refs or []:
        etype, eid = ref.get("entity_type"), ref.get("entity_id")
        if etype in ENTITY_TYPES and isinstance(eid, int) and (etype, eid) not in pairs:
            pairs.append((str(etype), eid))
    names = await pn.record_names(conn, pairs) if pairs else {}
    return [pn.LinkRef(t, id=i) for t, i in pairs if (t, i) in names][: pn.MAX_LINKS]


async def pin_message(
    conn: AsyncConnection,
    user_id: int,
    message_id: int,
    *,
    title: str | None = None,
    body: str = "",
    kind: str = "opinion",
    stance: str | None = None,
    topics: Sequence[str] = (),
    links: Sequence[pn.LinkRef] | None = None,
    route: str | None = None,
) -> pn.NoteResult:
    """Pin a chat message to the Scouting plan (section 5.2 rules 5 and 6). Write one note.

    - The person is the user who taps Pin. The origin is pinned_message.
    - The client is scout_chat for an AI message, else ui (section 5.2, the client column).
    - pinned_text holds the full message text (16,000 characters or fewer).
    - The default title is the first line of the message, cut to 120 characters.
    - links None copies the chips of the message. The pin sheet can send its own links.
    - The CH-0 service writes the note, its links and one audit row.
    """
    rows = await pn.fetch_dicts(
        conn,
        "SELECT id, thread_id, author_kind, kind, body, refs, state, deleted_at"
        " FROM core.chat_message WHERE id = %s",
        (message_id,),
    )
    if not rows:
        raise ChatError("message_not_found", f"The message {message_id} does not exist.")
    msg = rows[0]
    if msg["deleted_at"] is not None:
        raise ChatError("message_hidden", "The message is hidden. A hidden message cannot be pinned.")
    if msg["kind"] not in PINNABLE_KINDS:
        raise ChatError("not_pinnable", "A proposal card or a live job card cannot be pinned.")
    if msg["state"] in ("pending", "streaming"):
        raise ChatError("message_not_done", "The AI still writes this message. Pin it when it is done.")
    if not msg["body"].strip():
        raise ChatError("not_pinnable", "The message has no text.")
    note_title = _SPACES.sub(" ", title).strip() if title and title.strip() else pin_title(msg["body"])
    note_links = list(links) if links is not None else await _default_links(conn, msg["refs"])
    actor = pn.Actor(
        user_id=user_id, client="scout_chat" if msg["author_kind"] == "ai" else "ui", ai=False, channel="ui"
    )
    note = pn.NoteInput(
        title=note_title,
        body=body,
        kind=kind,
        stance=stance,
        topics=topics,
        links=note_links,
        pinned_text=msg["body"],
    )
    return await pn.create_note(
        conn,
        actor,
        note,
        route=route,
        check_duplicate=False,
        source_message_id=int(msg["id"]),
        thread_id=int(msg["thread_id"]),
    )
