"""Push rules of the shared chat (work package CH-10, subsystem-shared-chat.md section 6).

The worker runs rules_tick() in its maintenance loop, before the push sender of MOB-01 (scout.jobs.push).
The step sends no request. It writes ops.outbox rows (channel push), one row for each phone of a person.
The push sender sends these rows through scout.egress.

Rules (section 6):
1. A person posts a message: the other person gets a push, if that person has no open connection to the
   thread (ops.chat_presence with a fresh heartbeat) and did not read the message. See "An open connection".
2. The AI posts a reply: each person with no open connection to the thread gets a push. A reply counts
   when it is complete (state done or stopped). A proposal card counts as a reply.
3. A cloud job from the chat or from /mcp is done or failed: both persons get a push.
   A done research job already has the "Research ready" rows of AG-12 (one row for each person).
   This step gives each such row to the phones of the person. It writes no second push for that job.
4. A note from the other person: the other person gets at most one push each hour. The push after the hour
   carries the count of the notes that came in the hour.
5. More than one event in 2 minutes for one thread: one push only, with the count.

A push holds a count, the display name of a person and an app path. It never holds message text, note text
or a thread title. The lock screen thus shows no private text.

How the step reads the events:
- The triggers of CH-3 write one ops.chat_event row for each change. The step reads the rows after the
  cursor (ops.chat_push_cursor) in id order. It locks the cursor row, so two workers cannot run the step
  at the same time. The cursor and the outbox rows change in one transaction. Each event thus counts one time.
- An event waits EVENT_HOLD before the step reads it. A transaction that started earlier can then still
  commit an event with a lower id.
- Agent jobs have no event row when no thread watches them. The step reads the jobs by their finish time.
  The outbox dedupe key "push:job:<job id>:<state>:s:<target id>" stops a second copy.

An open connection (review fix, 2026-11-15):
- An open event stream does not prove that the person sees the thread. A hidden browser tab can keep it open.
- Thus the step does not drop an event for a present person. It writes the event to ops.chat_push_held.
- Each later step checks the held events again. A read mark at or after the message deletes the row.
- The step sends the push when the connection ends, or when the oldest held event is PRESENT_HOLD old.

Design decisions (the design does not state them):
- A read mark at the pushed message ends the 2-minute window. The person saw the thread, so the old
  notification is used. A new message then gives a new push.
- A second event in an open window changes the text of the push if the push did not leave yet.
- The journal thread gives no push. An edit of a message or of a note gives no push.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.core import links
from scout.core.chat.presence import present_users
from scout.jobs.push import make_payload, queue_messages

log = logging.getLogger("scout.push_rules")

# More than one event in this time for one thread gives one push (section 6).
THREAD_WINDOW = timedelta(minutes=2)
# The step holds the push of a present person for this time. Then it sends the push if the message is unread.
PRESENT_HOLD = timedelta(minutes=2)
# A person gets at most one note push in this time (section 6, design value).
NOTE_WINDOW = timedelta(hours=1)
# An event waits this long before the step reads it.
EVENT_HOLD = timedelta(seconds=5)
# An event older than this gives no push. Its news is old (the worker was off).
EVENT_MAX_AGE = timedelta(hours=24)
# The job scan reads again the jobs of this time before the cursor. The dedupe key stops a second push.
JOB_OVERLAP = timedelta(minutes=1)
MAX_EVENTS_PER_TICK = 500
MAX_USER_ROWS_PER_TICK = 100
# Window rows older than this are deleted.
WINDOW_KEEP = timedelta(days=7)
NOTES_SCOPE = "notes"

JOB_NAMES = {"favorite_research": "house research", "candidate_screen": "listing scan"}


# ---------------------------------------------------------------- pure rules


@dataclass(frozen=True)
class Event:
    """One event that can give a push. ref_id is a chat message id or a Scouting note id."""

    ref_id: int
    at: datetime
    author_user_id: int | None = None


@dataclass(frozen=True)
class Window:
    """One row of ops.chat_push_window."""

    start: datetime
    count: int
    carried: int
    last_ref_id: int
    dedupe_prefix: str


@dataclass(frozen=True)
class Decision:
    """Result of one rule for one person and one scope.

    push_count: count that the new push shows. 0 means no new push.
    first_ref_id: id of the first record of the new push. It makes the dedupe key.
    added: count of events that went into the open window. They give no new push.
    window: the window row to save. None means no change.
    """

    push_count: int = 0
    first_ref_id: int | None = None
    added: int = 0
    window: Window | None = None


def decide_thread(
    window: Window | None,
    events: Sequence[Event],
    *,
    last_read_id: int,
    length: timedelta = THREAD_WINDOW,
) -> Decision:
    """Apply the 2-minute rule to the unread events of one person in one thread.

    The events are in time order. An event in the open window gives no push. The window is open while the
    event is in its time and the person did not read the newest message of the window.
    All other events of one step give one push with their count.
    """
    if not events:
        return Decision()
    current = window
    fresh: list[Event] = []
    added = 0
    for event in events:
        covered = (
            current is not None and event.at < current.start + length and last_read_id < current.last_ref_id
        )
        if covered and current is not None:
            current = replace(
                current, count=current.count + 1, last_ref_id=max(current.last_ref_id, event.ref_id)
            )
            if fresh:
                fresh.append(event)
            else:
                added += 1
        else:
            current = Window(start=event.at, count=1, carried=0, last_ref_id=event.ref_id, dedupe_prefix="")
            fresh.append(event)
    assert current is not None
    if fresh:
        current = replace(current, count=len(fresh), last_ref_id=max(e.ref_id for e in fresh))
        return Decision(push_count=len(fresh), first_ref_id=fresh[0].ref_id, added=added, window=current)
    return Decision(added=added, window=current)


def send_now(
    events: Sequence[Event], *, present: bool, now: datetime, hold: timedelta = PRESENT_HOLD
) -> bool:
    """Return True if the unread events of one person in one thread go to the push decision now.

    A person with no open connection to the thread gets the decision at once.
    An open connection does not prove that the person sees the thread. A hidden browser tab can keep it open.
    Thus the step holds the events of a present person until the oldest event is PRESENT_HOLD old.
    """
    if not events:
        return False
    if not present:
        return True
    return any(now - event.at >= hold for event in events)


def decide_notes(
    window: Window | None,
    events: Sequence[Event],
    *,
    now: datetime,
    length: timedelta = NOTE_WINDOW,
) -> Decision:
    """Apply the 1-hour rule to the new notes for one person.

    A note in the open window gives no push. The window keeps its count. The first step after the window
    gives one push with the count of the kept notes and the new notes.
    """
    newest = max((e.ref_id for e in events), default=0)
    if window is not None and now < window.start + length:
        if not events:
            return Decision()
        return Decision(
            added=len(events),
            window=replace(
                window, carried=window.carried + len(events), last_ref_id=max(window.last_ref_id, newest)
            ),
        )
    total = (window.carried if window is not None else 0) + len(events)
    if total == 0:
        return Decision()
    last_ref = max(window.last_ref_id if window is not None else 0, newest)
    return Decision(
        push_count=total,
        first_ref_id=last_ref,
        window=Window(start=now, count=total, carried=0, last_ref_id=last_ref, dedupe_prefix=""),
    )


def counts_as_message(row: Mapping[str, Any]) -> bool:
    """Return True if the event row is a person message or a complete AI reply that can give a push.

    The row holds: event, op, author_kind, kind, state, thread_kind, deleted, has_done.
    has_done says that the message has a chat.done event. That event counts then, not the insert event.
    """
    if row["deleted"] or row["thread_kind"] != "chat":
        return False
    is_insert = row["event"] == "chat.message" and row["op"] == "insert"
    is_done = row["event"] == "chat.done"
    if row["author_kind"] == "person":
        return is_insert
    if row["author_kind"] != "ai" or row["kind"] not in ("text", "proposal"):
        return False
    if row["state"] not in ("done", "stopped"):
        return False
    return is_done or (is_insert and not row["has_done"])


# ---------------------------------------------------------------- payloads


def thread_payload(thread_id: int, count: int, person_name: str | None) -> dict[str, str]:
    """Return the push for new messages of one thread. person_name is None for an AI reply."""
    if count > 1:
        body = f"{count} new messages."
    elif person_name:
        body = f"{person_name} sent a message."
    else:
        body = "Scout replied."
    return make_payload("Scout chat", body, links.app_path(links.thread_url(thread_id)), f"th-{thread_id}")


def note_payload(count: int, last_note_id: int) -> dict[str, str]:
    """Return the push for new Scouting notes. One note opens the note. More notes open the plan."""
    if count == 1:
        return make_payload(
            "Scouting plan", "1 new note.", links.app_path(links.note_url(last_note_id)), NOTES_SCOPE
        )
    return make_payload("Scouting plan", f"{count} new notes.", links.app_path(links.plan_url()), NOTES_SCOPE)


def job_payload(
    job_id: int, kind: str, state: str, *, thread_id: int | None, listing_id: int | None
) -> dict[str, str]:
    """Return the push for a cloud job that is done or failed. The text holds no result and no error text."""
    name = JOB_NAMES.get(kind, "cloud job")
    body = f"The {name} is done." if state == "done" else f"The {name} failed."
    if thread_id is not None:
        url = links.thread_url(thread_id)
    elif listing_id is not None:
        url = links.listing_url(listing_id)
    else:
        url = links.feed_url()
    return make_payload("Scout", body, links.app_path(url), f"job-{job_id}")


def user_row_payload(payload: Mapping[str, Any], row_id: int) -> dict[str, str]:
    """Return the push of an outbox row that names a person and no phone (for example "Research ready").

    The row holds title, body and link (or url). make_payload keeps only an app path.
    """
    kind = str(payload.get("kind") or "scout")
    return make_payload(
        str(payload.get("title") or "Scout Guide"),
        str(payload.get("body") or ""),
        str(payload.get("link") or payload.get("url") or "/"),
        str(payload.get("tag") or f"{kind}-{row_id}"),
    )


# ---------------------------------------------------------------- database step


@dataclass
class RulesResult:
    """Result of rules_tick(). The push counts are counts of new ops.outbox rows."""

    events: int = 0
    thread_pushes: int = 0
    note_pushes: int = 0
    job_pushes: int = 0
    expanded: int = 0
    held: int = 0
    suppressed: int = 0
    skipped: bool = False


def _thread_scope(thread_id: int) -> str:
    return f"thread:{thread_id}"


async def _load_window(conn: AsyncConnection, user_id: int, scope: str) -> Window | None:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT window_start, event_count, carried_count, last_ref_id, dedupe_prefix
          FROM ops.chat_push_window WHERE user_id = %s AND scope = %s
        """,
        (user_id, scope),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return Window(
        start=row["window_start"],
        count=int(row["event_count"]),
        carried=int(row["carried_count"]),
        last_ref_id=int(row["last_ref_id"]),
        dedupe_prefix=str(row["dedupe_prefix"]),
    )


async def _save_window(conn: AsyncConnection, user_id: int, scope: str, window: Window) -> None:
    await conn.execute(
        """
        INSERT INTO ops.chat_push_window
               (user_id, scope, window_start, event_count, carried_count, last_ref_id, dedupe_prefix)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (user_id, scope) DO UPDATE
           SET window_start = EXCLUDED.window_start, event_count = EXCLUDED.event_count,
               carried_count = EXCLUDED.carried_count, last_ref_id = EXCLUDED.last_ref_id,
               dedupe_prefix = EXCLUDED.dedupe_prefix, updated_at = now()
        """,
        (
            user_id,
            scope,
            window.start,
            window.count,
            window.carried,
            window.last_ref_id,
            window.dedupe_prefix,
        ),
    )


async def _retext_pending(conn: AsyncConnection, prefix: str, body: str) -> None:
    """Change the text of the push rows of one window that did not leave yet."""
    await conn.execute(
        """
        UPDATE ops.outbox
           SET payload = payload || jsonb_build_object('body', %s::text)
         WHERE channel = 'push' AND state = 'pending' AND attempts = 0
           AND starts_with(dedupe_key, %s)
        """,
        (body, prefix + ":s:"),
    )


async def _load_held(
    conn: AsyncConnection, persons: Mapping[int, str]
) -> dict[int, dict[int, dict[int, Event]]]:
    """Return the held events as {thread id: {person id: {message id: event}}}.

    The step first deletes the rows of a person that is not active and the rows that are too old.
    A held event of a deleted message is not returned. The caller then deletes its row.
    """
    await conn.execute(
        "DELETE FROM ops.chat_push_held WHERE event_at < now() - %s OR NOT (user_id = ANY(%s))",
        (EVENT_MAX_AGE, sorted(persons)),
    )
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT h.user_id, h.thread_id, h.message_id, h.event_at, m.author_user_id,
               m.deleted_at IS NOT NULL AS deleted
          FROM ops.chat_push_held h JOIN core.chat_message m ON m.id = h.message_id
        """
    )
    out: dict[int, dict[int, dict[int, Event]]] = {}
    for row in await cur.fetchall():
        users = out.setdefault(int(row["thread_id"]), {})
        mine = users.setdefault(int(row["user_id"]), {})
        if not row["deleted"]:
            mine[int(row["message_id"])] = Event(
                int(row["message_id"]), row["event_at"], row["author_user_id"]
            )
    return out


async def _keep_held(
    conn: AsyncConnection, user_id: int, thread_id: int, events: Sequence[Event], *, had_rows: bool
) -> None:
    """Make the held rows of one person in one thread equal to the events. An empty list deletes all rows."""
    keep = [event.ref_id for event in events]
    if had_rows:
        await conn.execute(
            "DELETE FROM ops.chat_push_held"
            " WHERE user_id = %s AND thread_id = %s AND NOT (message_id = ANY(%s))",
            (user_id, thread_id, keep),
        )
    for event in events:
        await conn.execute(
            "INSERT INTO ops.chat_push_held (user_id, message_id, thread_id, event_at)"
            " VALUES (%s, %s, %s, %s) ON CONFLICT (user_id, message_id) DO NOTHING",
            (user_id, event.ref_id, thread_id, event.at),
        )


async def _apply_threads(
    conn: AsyncConnection,
    rows: Sequence[Mapping[str, Any]],
    persons: Mapping[int, str],
    now: datetime,
    result: RulesResult,
) -> None:
    """Apply rules 1, 2 and 5 to the message events of one step and to the held events of earlier steps."""
    by_thread: dict[int, dict[int, Mapping[str, Any]]] = {}
    for row in rows:
        if counts_as_message(row):
            # One message counts one time in one step.
            by_thread.setdefault(int(row["thread_id"]), {}).setdefault(int(row["message_id"]), row)
    held = await _load_held(conn, persons)
    for thread_id in sorted(set(by_thread) | set(held)):
        messages = by_thread.get(thread_id, {})
        held_here = held.get(thread_id, {})
        present = await present_users(conn, thread_id)
        cur = await conn.execute(
            "SELECT user_id, last_read_id FROM core.chat_read WHERE thread_id = %s", (thread_id,)
        )
        read = {int(u): int(m) for u, m in await cur.fetchall()}
        for user_id in sorted(persons):
            last_read = read.get(user_id, 0)
            had_rows = user_id in held_here
            candidates = dict(held_here.get(user_id, {}))
            for m in messages.values():
                if m["author_user_id"] != user_id:
                    candidates.setdefault(
                        int(m["message_id"]), Event(int(m["message_id"]), m["at"], m["author_user_id"])
                    )
            # A read message gives no push. Its held row goes away.
            events = sorted(
                (e for e in candidates.values() if e.ref_id > last_read), key=lambda e: (e.at, e.ref_id)
            )
            if not send_now(events, present=user_id in present, now=now):
                # The person has an open connection to the thread. Check the events again in a later step.
                await _keep_held(conn, user_id, thread_id, events, had_rows=had_rows)
                result.held += len(events)
                continue
            if had_rows:
                await _keep_held(conn, user_id, thread_id, [], had_rows=True)
            scope = _thread_scope(thread_id)
            decision = decide_thread(await _load_window(conn, user_id, scope), events, last_read_id=last_read)
            if decision.window is None:
                continue
            window = decision.window
            if decision.push_count:
                prefix = f"push:th:{thread_id}:u:{user_id}:m:{decision.first_ref_id}"
                window = replace(window, dedupe_prefix=prefix)
                # The name shows only for one message of a person.
                first = next(e for e in events if e.ref_id == decision.first_ref_id)
                author = first.author_user_id if decision.push_count == 1 else None
                payload = thread_payload(
                    thread_id, decision.push_count, persons.get(author) if author else None
                )
                result.thread_pushes += await queue_messages(conn, payload, prefix, user_id=user_id)
            elif decision.added:
                result.suppressed += decision.added
                await _retext_pending(
                    conn, window.dedupe_prefix, thread_payload(thread_id, window.count, None)["body"]
                )
            await _save_window(conn, user_id, scope, window)


async def _apply_notes(
    conn: AsyncConnection,
    rows: Sequence[Mapping[str, Any]],
    persons: Mapping[int, str],
    now: datetime,
    result: RulesResult,
) -> None:
    """Apply rule 4. The step runs for each person in each tick, because a closed window can hold notes."""
    for user_id in sorted(persons):
        events = [
            Event(int(r["note_id"]), r["at"], int(r["author_user_id"]))
            for r in rows
            if r["author_user_id"] != user_id and r["author_user_id"] in persons
        ]
        decision = decide_notes(await _load_window(conn, user_id, NOTES_SCOPE), events, now=now)
        if decision.window is None:
            continue
        window = decision.window
        if decision.push_count:
            prefix = f"push:notes:u:{user_id}:n:{window.last_ref_id}"
            window = replace(window, dedupe_prefix=prefix)
            payload = note_payload(decision.push_count, window.last_ref_id)
            result.note_pushes += await queue_messages(conn, payload, prefix, user_id=user_id)
        else:
            result.suppressed += decision.added
        await _save_window(conn, user_id, NOTES_SCOPE, window)


async def _apply_jobs(
    conn: AsyncConnection, since: datetime, until: datetime, persons: Mapping[int, str], result: RulesResult
) -> None:
    """Apply rule 3 to the jobs that finished in the time range."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT j.id, j.kind, j.state, j.listing_id,
               (SELECT min(w.thread_id) FROM jobs.agent_job_watch w WHERE w.job_id = j.id) AS thread_id
          FROM jobs.agent_job j
         WHERE j.origin IN ('chat', 'mcp') AND j.state IN ('done', 'failed')
           AND j.finished_at > %s AND j.finished_at <= %s
           -- A done research job has the "Research ready" rows of the AG-12 trigger.
           AND NOT (j.kind = 'favorite_research' AND j.state = 'done')
         ORDER BY j.id
        """,
        (since, until),
    )
    for row in await cur.fetchall():
        payload = job_payload(
            int(row["id"]),
            str(row["kind"]),
            str(row["state"]),
            thread_id=row["thread_id"],
            listing_id=row["listing_id"],
        )
        for user_id in sorted(persons):
            result.job_pushes += await queue_messages(
                conn, payload, f"push:job:{row['id']}:{row['state']}:u:{user_id}", user_id=user_id
            )


async def expand_user_rows(conn: AsyncConnection, *, limit: int = MAX_USER_ROWS_PER_TICK) -> int:
    """Give each push row that names a person and no phone to the phones of that person.

    Database triggers write such rows, for example "Research ready" of AG-12. A trigger cannot read the
    push targets. The step writes one row for each phone and ends the first row: "sent" when a phone got
    a row, "dead" when the person has no phone. Return the count of rows that the step ended.
    """
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT id, user_id, payload, dedupe_key, now() - created_at > %s AS old
          FROM ops.outbox
         WHERE channel = 'push' AND state = 'pending' AND NOT jsonb_exists(payload, 'subscription_id')
         ORDER BY id
         LIMIT %s
           FOR UPDATE SKIP LOCKED
        """,
        (EVENT_MAX_AGE, limit),
    )
    rows = await cur.fetchall()
    for row in rows:
        payload = row["payload"] if isinstance(row["payload"], dict) else {}
        count = 0
        if row["user_id"] is None:
            error: str | None = "The push row names no person."
        elif row["old"]:
            error = "The push is older than 24 hours."
        else:
            prefix = str(row["dedupe_key"] or f"push:o:{row['id']}")
            count = await queue_messages(
                conn, user_row_payload(payload, int(row["id"])), prefix, user_id=int(row["user_id"])
            )
            error = None if count else "The person has no push target."
        await conn.execute(
            """
            UPDATE ops.outbox
               SET state = %s, last_error = %s, sent_at = CASE WHEN %s THEN now() ELSE sent_at END,
                   payload = payload || %s
             WHERE id = %s
            """,
            ("sent" if count else "dead", error, bool(count), Jsonb({"targets": count}), row["id"]),
        )
    return len(rows)


async def rules_tick(pool: AsyncConnectionPool, *, hold: timedelta = EVENT_HOLD) -> RulesResult:
    """Run one step of the push rules. Write the ops.outbox rows. Send nothing."""
    result = RulesResult()
    async with pool.connection() as conn, conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            """
            SELECT last_event_id, jobs_seen_until, now() AS now, clock_timestamp() - %s AS cutoff
              FROM ops.chat_push_cursor WHERE id FOR UPDATE SKIP LOCKED
            """,
            (hold,),
        )
        state = await cur.fetchone()
        if state is None:
            # An other worker runs the step now, or the row is missing.
            result.skipped = True
            return result
        now, cutoff = state["now"], state["cutoff"]
        await cur.execute("SELECT id, display_name FROM core.plan_person WHERE active ORDER BY id")
        persons = {int(r["id"]): str(r["display_name"] or "") for r in await cur.fetchall()}

        result.expanded = await expand_user_rows(conn)

        # The events after the cursor, in id order, up to the first event that is newer than the cutoff.
        await cur.execute(
            """
            SELECT e.id, e.event, e.op, e.created_at AS at, e.message_id, e.note_id
              FROM ops.chat_event e
             WHERE e.id > %(last)s
               AND e.id < coalesce((SELECT min(n.id) FROM ops.chat_event n
                                     WHERE n.id > %(last)s AND n.created_at > %(cutoff)s),
                                   9223372036854775807)
             ORDER BY e.id
             LIMIT %(limit)s
            """,
            {"last": state["last_event_id"], "cutoff": cutoff, "limit": MAX_EVENTS_PER_TICK},
        )
        events = await cur.fetchall()
        result.events = len(events)
        last_event_id = int(events[-1]["id"]) if events else int(state["last_event_id"])
        live = [e for e in events if now - e["at"] <= EVENT_MAX_AGE]

        message_ids = sorted(
            {
                int(e["message_id"])
                for e in live
                if e["message_id"] is not None and e["event"] in ("chat.message", "chat.done")
            }
        )
        message_rows: list[dict[str, Any]] = []
        if message_ids and persons:
            await cur.execute(
                """
                SELECT m.id AS message_id, m.thread_id, m.author_kind, m.author_user_id, m.kind, m.state,
                       m.deleted_at IS NOT NULL AS deleted, t.kind AS thread_kind,
                       EXISTS (SELECT 1 FROM ops.chat_event d
                                WHERE d.event = 'chat.done' AND d.message_id = m.id) AS has_done
                  FROM core.chat_message m JOIN core.chat_thread t ON t.id = m.thread_id
                 WHERE m.id = ANY(%s)
                """,
                (message_ids,),
            )
            by_id = {int(r["message_id"]): r for r in await cur.fetchall()}
            for e in live:
                if e["event"] not in ("chat.message", "chat.done") or e["message_id"] is None:
                    continue
                message = by_id.get(int(e["message_id"]))
                if message is not None:
                    message_rows.append({**message, "event": e["event"], "op": e["op"], "at": e["at"]})
        await _apply_threads(conn, message_rows, persons, now, result)

        note_ids = sorted(
            {int(e["note_id"]) for e in live if e["event"] == "plan.note" and e["op"] == "insert"}
        )
        note_rows: list[dict[str, Any]] = []
        if note_ids:
            # A new note only. A note that replaces an other note is a change.
            await cur.execute(
                """
                SELECT n.id AS note_id, n.author_user_id, n.created_at AS at
                  FROM core.scouting_note n
                 WHERE n.id = ANY(%s) AND n.status = 'active' AND n.replaces_note_id IS NULL
                 ORDER BY n.id
                """,
                (note_ids,),
            )
            note_rows = await cur.fetchall()
        if persons:
            await _apply_notes(conn, note_rows, persons, now, result)
            await _apply_jobs(conn, state["jobs_seen_until"] - JOB_OVERLAP, cutoff, persons, result)

        await conn.execute(
            """
            UPDATE ops.chat_push_cursor
               SET last_event_id = %s, jobs_seen_until = greatest(jobs_seen_until, %s), updated_at = now()
             WHERE id
            """,
            (last_event_id, cutoff),
        )
        await conn.execute("DELETE FROM ops.chat_push_window WHERE updated_at < now() - %s", (WINDOW_KEEP,))
    queued = result.thread_pushes + result.note_pushes + result.job_pushes
    if queued or result.expanded:
        log.info(
            "The push rules queued %s push messages for %s events. They ended %s rows with no phone.",
            queued,
            result.events,
            result.expanded,
        )
    return result
