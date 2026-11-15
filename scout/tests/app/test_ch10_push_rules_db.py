"""Database tests of the push rules of the shared chat (work package CH-10).

Acceptance checks (subsystem-shared-chat.md section 11 row CH-10, rules of section 6):
- Each rule of section 6 sends to the right person:
  1. A person posts a message: the other person, if that person has no open connection to the thread.
  2. The AI posts a reply: each person with no open connection to the thread.
  3. A cloud job from the chat or from /mcp is done or failed: both persons.
  4. A note from the other person: the other person, at most one push each hour, with the count.
  5. More than one event in 2 minutes for one thread: one push only, with the count.
- An open connection stops the push.
- Two events in 2 minutes give one push.
- A push body contains no message text.

Rules of these tests:
- The rule step runs as scout_worker, so the tests also prove the grants of the worker role.
- The triggers of CH-3 write each ops.chat_event row. No test writes an event row by hand.
- No test sends a push. The tests read the ops.outbox rows that the push sender of MOB-01 sends.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.jobs import push
from scout.jobs import push_rules as pr
from tests.app.conftest import ROLE_PASSWORD, apply_migrations
from tests.plan.conftest import SEED_SQL, _fixture_ids

SECRET = "PRIVATE-TEXT-ch10-7f3a"
THREAD_TITLE = "Secret title ch10-9c1d"
ZERO = timedelta(0)

CLEAN_SQL = """
DELETE FROM ops.outbox;
DELETE FROM ops.chat_push_window;
DELETE FROM ops.chat_push_held;
DELETE FROM ops.chat_presence;
DELETE FROM ops.push_subscription;
DELETE FROM core.chat_read;
DELETE FROM jobs.agent_job_watch;
DELETE FROM core.research_report;
DELETE FROM jobs.agent_run;
DELETE FROM jobs.agent_job;
UPDATE ops.chat_push_cursor
   SET last_event_id = (SELECT coalesce(max(id), 0) FROM ops.chat_event), jobs_seen_until = now();
"""


@pytest.fixture(scope="module")
def db() -> Iterator[dict[str, Any]]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "ch10_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_worker", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            conn.execute(SEED_SQL)  # type: ignore[arg-type]
            ids = _fixture_ids_small(conn)
        yield {
            "dsn": dsn,
            "ids": ids,
            "worker": make_conninfo(**dict(params, user="scout_worker", password=ROLE_PASSWORD)),
            "params": params,
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _fixture_ids_small(conn: psycopg.Connection) -> dict[str, int]:
    out: dict[str, int] = {}
    for key, query in (
        ("jason", "SELECT id FROM auth.app_user WHERE username = 'jason'"),
        ("anna", "SELECT id FROM auth.app_user WHERE username = 'anna'"),
        ("agent", "SELECT id FROM auth.app_user WHERE username = 'agent'"),
        ("listing", "SELECT id FROM core.listing WHERE address_line = '1234 E Example Ave'"),
    ):
        row = conn.execute(query).fetchone()  # type: ignore[arg-type]
        assert row is not None
        out[key] = int(row[0])
    return out


assert _fixture_ids  # The plan fixtures stay imported for their seed rows.


@pytest.fixture
def su(db: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        # Jason has one phone. Anna has two phones.
        for user, label in (("jason", "j1"), ("anna", "a1"), ("anna", "a2")):
            conn.execute(
                "INSERT INTO ops.push_subscription"
                " (user_id, platform, endpoint, p256dh, auth_secret, device_label)"
                " VALUES (%s, 'web', %s, 'k', 'a', %s)",
                (db["ids"][user], f"https://web.push.apple.com/ch10-{label}-{secrets.token_hex(4)}", label),
            )
        yield conn


@pytest.fixture
def ids(db: dict) -> dict[str, int]:
    return db["ids"]


# Helpers ------------------------------------------------------------------------------------------


def tick(db: dict, *, hold: timedelta = ZERO) -> pr.RulesResult:
    async def main() -> pr.RulesResult:
        async with AsyncConnectionPool(db["worker"], min_size=1, max_size=2, open=False) as pool:
            return await pr.rules_tick(pool, hold=hold)

    return asyncio.run(main())


def new_thread(su: psycopg.Connection, ids: dict) -> int:
    row = su.execute(
        "INSERT INTO core.chat_thread (title, created_by) VALUES (%s, %s) RETURNING id",
        (THREAD_TITLE, ids["jason"]),
    ).fetchone()
    assert row
    return int(row[0])


def post(su: psycopg.Connection, thread_id: int, user_id: int, body: str = SECRET) -> int:
    row = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body)"
        " VALUES (%s, 'person', %s, %s) RETURNING id",
        (thread_id, user_id, body),
    ).fetchone()
    assert row
    return int(row[0])


def ai_post(su: psycopg.Connection, thread_id: int, *, kind: str = "text", state: str = "done") -> int:
    proposal = '{"tool": "write_note", "args": {}}' if kind == "proposal" else None
    row = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, state, proposal, proposal_state)"
        " VALUES (%s, 'ai', %s, %s, %s, %s::jsonb, %s) RETURNING id",
        (thread_id, kind, SECRET, state, proposal, "open" if proposal else None),
    ).fetchone()
    assert row
    return int(row[0])


def present(su: psycopg.Connection, user_id: int, thread_id: int | None, *, age_s: int = 0) -> None:
    su.execute(
        "INSERT INTO ops.chat_presence (conn_id, user_id, thread_id, last_seen_at)"
        " VALUES (%s, %s, %s, now() - make_interval(secs => %s))",
        (uuid.uuid4(), user_id, thread_id, age_s),
    )


def pushes(su: psycopg.Connection) -> list[dict[str, Any]]:
    """Return the push rows that the sender can send: one row for each phone."""
    cur = su.cursor(row_factory=dict_row)
    cur.execute(
        "SELECT o.id, o.user_id, o.payload, o.dedupe_key, o.state, s.device_label"
        "  FROM ops.outbox o JOIN ops.push_subscription s ON s.id = (o.payload->>'subscription_id')::bigint"
        " WHERE o.channel = 'push' ORDER BY o.id"
    )
    return cur.fetchall()


def devices(su: psycopg.Connection) -> list[str]:
    return sorted(str(r["device_label"]) for r in pushes(su))


def note(su: psycopg.Connection, user_id: int, title: str = "A note", **extra: Any) -> int:
    cols = {
        "author_user_id": user_id,
        "client": "scout_ui",
        "origin": "typed",
        "title": title,
        "body": SECRET,
    }
    cols.update(extra)
    names = sql.SQL(", ").join(sql.Identifier(k) for k in cols)
    marks = sql.SQL(", ").join(sql.Placeholder() for _ in cols)
    row = su.execute(
        sql.SQL("INSERT INTO core.scouting_note ({}) VALUES ({}) RETURNING id").format(names, marks),
        list(cols.values()),
    ).fetchone()
    assert row
    return int(row[0])


def job(
    su: psycopg.Connection,
    kind: str,
    origin: str,
    state: str,
    *,
    listing_id: int | None = None,
) -> int:
    row = su.execute(
        "INSERT INTO jobs.agent_job (kind, listing_id, origin, requested_by) VALUES (%s, %s, %s, 'user:1')"
        " RETURNING id",
        (kind, listing_id, origin),
    ).fetchone()
    assert row
    job_id = int(row[0])
    if state == "queued":
        return job_id
    su.execute(
        "UPDATE jobs.agent_job SET state = %s, finished_at = now(), error = %s WHERE id = %s",
        (state, "The run failed." if state == "failed" else None, job_id),
    )
    return job_id


def no_private_text(su: psycopg.Connection) -> None:
    rows = su.execute("SELECT payload::text FROM ops.outbox").fetchall()
    assert rows
    for (text,) in rows:
        assert SECRET not in text
        assert THREAD_TITLE not in text


# Rule 1: a person posts a message -----------------------------------------------------------------


def test_a_person_message_goes_to_each_phone_of_the_other_person(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    post(su, thread, ids["jason"])
    result = tick(db)
    assert result.thread_pushes == 2
    assert devices(su) == ["a1", "a2"]
    row = pushes(su)[0]
    assert row["user_id"] == ids["anna"]
    assert row["payload"]["url"] == f"/plan/threads/{thread}"
    assert row["payload"]["body"] == "Jason sent a message."
    assert row["payload"]["tag"] == f"th-{thread}"
    no_private_text(su)


def test_an_open_connection_to_the_thread_stops_the_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    present(su, ids["anna"], thread)
    post(su, thread, ids["jason"])
    assert tick(db).thread_pushes == 0
    assert pushes(su) == []


def held(su: psycopg.Connection) -> list[tuple[int, int]]:
    return [
        (int(u), int(m))
        for u, m in su.execute(
            "SELECT user_id, message_id FROM ops.chat_push_held ORDER BY user_id, message_id"
        ).fetchall()
    ]


def age_held(su: psycopg.Connection, seconds: int) -> None:
    su.execute("UPDATE ops.chat_push_held SET event_at = event_at - make_interval(secs => %s)", (seconds,))


def test_a_present_person_who_does_not_read_gets_the_push_after_two_minutes(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    # Review fix: a hidden browser tab can keep the stream open. The open stream holds the push only.
    thread = new_thread(su, ids)
    present(su, ids["anna"], thread)
    message = post(su, thread, ids["jason"])
    assert tick(db).thread_pushes == 0
    assert held(su) == [(ids["anna"], message)]
    # A later step in the 2 minutes still holds the event.
    assert tick(db).thread_pushes == 0
    age_held(su, 121)
    result = tick(db)
    assert result.events == 0 and result.thread_pushes == 2
    assert devices(su) == ["a1", "a2"]
    assert pushes(su)[0]["payload"]["body"] == "Jason sent a message."
    assert held(su) == []
    assert tick(db).thread_pushes == 0
    no_private_text(su)


def test_a_held_message_goes_out_when_the_connection_ends(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    present(su, ids["anna"], thread)
    post(su, thread, ids["jason"])
    tick(db)
    su.execute("DELETE FROM ops.chat_presence")
    assert tick(db).thread_pushes == 2
    assert devices(su) == ["a1", "a2"]
    assert held(su) == []


def test_held_messages_give_one_push_with_the_count(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    present(su, ids["anna"], thread)
    post(su, thread, ids["jason"])
    tick(db)
    post(su, thread, ids["jason"])
    tick(db)
    assert len(held(su)) == 2
    age_held(su, 121)
    tick(db)
    assert devices(su) == ["a1", "a2"]
    assert {r["payload"]["body"] for r in pushes(su)} == {"2 new messages."}


def test_a_held_message_that_the_person_reads_gives_no_push(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    present(su, ids["anna"], thread)
    message = post(su, thread, ids["jason"])
    tick(db)
    su.execute(
        "INSERT INTO core.chat_read (thread_id, user_id, last_read_id) VALUES (%s, %s, %s)",
        (thread, ids["anna"], message),
    )
    age_held(su, 121)
    su.execute("DELETE FROM ops.chat_presence")
    tick(db)
    assert pushes(su) == []
    assert held(su) == []


def test_a_held_message_that_is_deleted_gives_no_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    present(su, ids["anna"], thread)
    message = post(su, thread, ids["jason"])
    tick(db)
    su.execute("UPDATE core.chat_message SET deleted_at = now() WHERE id = %s", (message,))
    su.execute("DELETE FROM ops.chat_presence")
    tick(db)
    assert pushes(su) == []
    assert held(su) == []


def test_a_connection_to_an_other_thread_does_not_stop_the_push(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread, other = new_thread(su, ids), new_thread(su, ids)
    present(su, ids["anna"], other)
    present(su, ids["anna"], None)
    post(su, thread, ids["jason"])
    tick(db)
    assert devices(su) == ["a1", "a2"]


def test_a_connection_with_an_old_heartbeat_does_not_stop_the_push(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    present(su, ids["anna"], thread, age_s=300)
    post(su, thread, ids["jason"])
    tick(db)
    assert devices(su) == ["a1", "a2"]


def test_a_message_that_the_person_read_gives_no_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    message = post(su, thread, ids["jason"])
    su.execute(
        "INSERT INTO core.chat_read (thread_id, user_id, last_read_id) VALUES (%s, %s, %s)",
        (thread, ids["anna"], message),
    )
    tick(db)
    assert pushes(su) == []


def test_an_edit_and_a_deleted_message_give_no_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    first = post(su, thread, ids["jason"])
    tick(db)
    su.execute("DELETE FROM ops.outbox")
    su.execute("DELETE FROM ops.chat_push_window")
    su.execute("UPDATE core.chat_message SET body = 'edit', edited_at = now() WHERE id = %s", (first,))
    second = post(su, thread, ids["jason"])
    su.execute("UPDATE core.chat_message SET deleted_at = now() WHERE id = %s", (second,))
    tick(db)
    assert pushes(su) == []


# Rule 2: the AI posts a reply ---------------------------------------------------------------------


def test_an_ai_reply_goes_to_each_person_with_no_open_connection(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    present(su, ids["jason"], thread)
    message = ai_post(su, thread, state="streaming")
    # The reply is not complete. No push.
    assert tick(db).thread_pushes == 0
    su.execute("UPDATE core.chat_message SET state = 'done' WHERE id = %s", (message,))
    tick(db)
    assert devices(su) == ["a1", "a2"]
    assert pushes(su)[0]["payload"]["body"] == "Scout replied."
    no_private_text(su)


def test_an_ai_reply_goes_to_both_persons_and_counts_one_time(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    message = ai_post(su, thread, state="streaming")
    su.execute("UPDATE core.chat_message SET state = 'done' WHERE id = %s", (message,))
    # The insert event and the chat.done event are in one step. The reply counts one time.
    tick(db)
    assert devices(su) == ["a1", "a2", "j1"]
    assert {r["payload"]["body"] for r in pushes(su)} == {"Scout replied."}


def test_a_failed_ai_reply_gives_no_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    message = ai_post(su, thread, state="streaming")
    su.execute("UPDATE core.chat_message SET state = 'failed' WHERE id = %s", (message,))
    tick(db)
    assert pushes(su) == []


def test_a_proposal_card_gives_a_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    ai_post(su, thread, kind="proposal")
    tick(db)
    assert devices(su) == ["a1", "a2", "j1"]


def test_job_cards_system_messages_and_the_journal_give_no_thread_push(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    ai_post(su, thread, kind="job_status")
    ai_post(su, thread, kind="job_result")
    su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, kind, body)"
        " VALUES (%s, 'system', 'system', 'x')",
        (thread,),
    )
    su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, body)"
        " SELECT id, 'ai', 'journal text' FROM core.chat_thread WHERE kind = 'journal'"
    )
    result = tick(db)
    assert result.events >= 4
    assert pushes(su) == []


# Rule 5: one push for more than one event in 2 minutes --------------------------------------------


def test_two_events_in_one_step_give_one_push_with_the_count(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    post(su, thread, ids["jason"])
    post(su, thread, ids["jason"])
    tick(db)
    assert devices(su) == ["a1", "a2"]
    assert {r["payload"]["body"] for r in pushes(su)} == {"2 new messages."}
    no_private_text(su)


def test_a_second_event_in_two_minutes_gives_no_second_push(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    post(su, thread, ids["jason"])
    tick(db)
    post(su, thread, ids["jason"])
    result = tick(db)
    assert result.thread_pushes == 0 and result.suppressed == 1
    assert devices(su) == ["a1", "a2"]
    # The push did not leave yet. It now carries the count.
    assert {r["payload"]["body"] for r in pushes(su)} == {"2 new messages."}


def test_a_sent_push_keeps_its_text_when_a_second_event_comes(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    post(su, thread, ids["jason"])
    tick(db)
    su.execute("UPDATE ops.outbox SET state = 'sent', sent_at = now(), attempts = 1")
    post(su, thread, ids["jason"])
    tick(db)
    assert devices(su) == ["a1", "a2"]
    assert {r["payload"]["body"] for r in pushes(su)} == {"Jason sent a message."}


def test_an_event_after_two_minutes_gives_a_new_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    post(su, thread, ids["jason"])
    tick(db)
    su.execute("UPDATE ops.chat_push_window SET window_start = window_start - interval '121 seconds'")
    post(su, thread, ids["jason"])
    assert tick(db).thread_pushes == 2
    assert devices(su) == ["a1", "a1", "a2", "a2"]


def test_a_read_mark_ends_the_window(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    first = post(su, thread, ids["jason"])
    tick(db)
    su.execute(
        "INSERT INTO core.chat_read (thread_id, user_id, last_read_id) VALUES (%s, %s, %s)",
        (thread, ids["anna"], first),
    )
    post(su, thread, ids["jason"])
    tick(db)
    assert devices(su) == ["a1", "a1", "a2", "a2"]


def test_the_window_is_for_one_thread_and_one_person(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread, other = new_thread(su, ids), new_thread(su, ids)
    post(su, thread, ids["jason"])
    tick(db)
    post(su, other, ids["jason"])
    post(su, thread, ids["anna"])
    tick(db)
    assert devices(su) == ["a1", "a1", "a2", "a2", "j1"]


# The cursor ---------------------------------------------------------------------------------------


def test_each_event_counts_one_time(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    post(su, thread, ids["jason"])
    first = tick(db)
    second = tick(db)
    assert first.events >= 1 and second.events == 0
    assert devices(su) == ["a1", "a2"]


def test_a_new_event_waits_for_the_hold_time(db: dict, su: psycopg.Connection, ids: dict) -> None:
    # A transaction that started before can still commit an event with a lower id.
    thread = new_thread(su, ids)
    post(su, thread, ids["jason"])
    assert tick(db, hold=timedelta(hours=1)).events == 0
    assert pushes(su) == []
    assert tick(db).events >= 1
    assert devices(su) == ["a1", "a2"]


def test_an_old_event_gives_no_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    thread = new_thread(su, ids)
    post(su, thread, ids["jason"])
    su.execute(
        "UPDATE ops.chat_event SET created_at = now() - interval '25 hours'"
        " WHERE id > (SELECT last_event_id FROM ops.chat_push_cursor)"
    )
    assert tick(db).events >= 1
    assert pushes(su) == []


# Rule 4: notes ------------------------------------------------------------------------------------


def test_a_note_goes_to_the_other_person_one_time_each_hour_with_the_count(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    first = note(su, ids["anna"])
    assert tick(db).note_pushes == 1
    assert devices(su) == ["j1"]
    row = pushes(su)[0]
    assert row["payload"]["body"] == "1 new note." and row["payload"]["url"] == f"/n/{first}"
    # Two more notes in the same hour: no push.
    note(su, ids["anna"])
    note(su, ids["anna"], client="gemini", origin="ai_saved")
    assert tick(db).note_pushes == 0
    assert tick(db).note_pushes == 0
    assert devices(su) == ["j1"]
    # After the hour: one push with the count 2.
    su.execute("UPDATE ops.chat_push_window SET window_start = window_start - interval '61 minutes'")
    assert tick(db).note_pushes == 1
    assert devices(su) == ["j1", "j1"]
    last = pushes(su)[-1]
    assert last["payload"]["body"] == "2 new notes." and last["payload"]["url"] == "/plan"
    assert tick(db).note_pushes == 0
    no_private_text(su)


def test_notes_that_give_no_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    # A note of a user that is not one of the two persons.
    note(su, ids["agent"])
    # A note that replaces an other note is a change, not a new note.
    old = note(su, ids["anna"], created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z")
    tick(db)
    su.execute("DELETE FROM ops.outbox")
    su.execute("DELETE FROM ops.chat_push_window")
    note(su, ids["anna"], replaces_note_id=old)
    su.execute("UPDATE core.scouting_note SET title = 'Changed title' WHERE id = %s", (old,))
    assert tick(db).note_pushes == 0
    assert pushes(su) == []


def test_each_person_gets_the_notes_of_the_other_person(db: dict, su: psycopg.Connection, ids: dict) -> None:
    note(su, ids["anna"])
    note(su, ids["jason"])
    tick(db)
    assert devices(su) == ["a1", "a2", "j1"]


# Rule 3: cloud jobs -------------------------------------------------------------------------------


def test_a_done_scan_from_mcp_goes_to_both_persons(db: dict, su: psycopg.Connection, ids: dict) -> None:
    job_id = job(su, "candidate_screen", "mcp", "done")
    assert tick(db).job_pushes == 3
    assert devices(su) == ["a1", "a2", "j1"]
    row = pushes(su)[0]
    assert row["payload"]["body"] == "The listing scan is done." and row["payload"]["url"] == "/feed"
    assert row["payload"]["tag"] == f"job-{job_id}"
    # A second step writes nothing new.
    assert tick(db).job_pushes == 0
    assert len(pushes(su)) == 3


def test_a_failed_research_job_from_the_chat_goes_to_both_persons(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    thread = new_thread(su, ids)
    card = ai_post(su, thread, kind="job_status")
    tick(db)
    job_id = job(su, "favorite_research", "chat", "queued", listing_id=ids["listing"])
    su.execute(
        "INSERT INTO jobs.agent_job_watch (job_id, thread_id, message_id, created_by)"
        " VALUES (%s, %s, %s, %s)",
        (job_id, thread, card, ids["jason"]),
    )
    su.execute(
        "UPDATE jobs.agent_job SET state = 'failed', finished_at = now(), error = %s WHERE id = %s",
        (SECRET, job_id),
    )
    tick(db)
    assert devices(su) == ["a1", "a2", "j1"]
    row = pushes(su)[0]
    assert row["payload"]["body"] == "The house research failed."
    assert row["payload"]["url"] == f"/plan/threads/{thread}"
    no_private_text(su)


def test_a_done_research_job_gives_one_push_to_each_phone(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    # The AG-12 trigger writes one "Research ready" row for each person. The row names no phone.
    # The rule step writes one row for each phone of the person. The job rule adds no second push.
    job_id = job(su, "favorite_research", "mcp", "queued", listing_id=ids["listing"])
    su.execute("UPDATE jobs.agent_job SET state = 'done', finished_at = now() WHERE id = %s", (job_id,))
    result = tick(db)
    assert result.expanded == 2
    assert devices(su) == ["a1", "a2", "j1"]
    for row in pushes(su):
        assert row["payload"]["title"] == "Research ready"
        assert row["payload"]["url"] == f"/l/{ids['listing']}?tab=research"
    parents = su.execute(
        "SELECT state FROM ops.outbox"
        " WHERE dedupe_key LIKE %s AND NOT jsonb_exists(payload, 'subscription_id')",
        (f"research_ready:{job_id}:%",),
    ).fetchall()
    assert [r[0] for r in parents] == ["sent", "sent"]
    tick(db)
    assert len(pushes(su)) == 3


def test_jobs_that_give_no_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    job(su, "candidate_screen", "schedule", "done")
    job(su, "candidate_screen", "button", "failed")
    job(su, "candidate_screen", "chat", "cancelled")
    job(su, "candidate_screen", "mcp", "queued")
    assert tick(db).job_pushes == 0
    assert pushes(su) == []


def test_a_user_row_with_no_phone_ends_dead(db: dict, su: psycopg.Connection, ids: dict) -> None:
    su.execute("DELETE FROM ops.push_subscription")
    su.execute(
        "INSERT INTO ops.outbox (channel, user_id, payload, dedupe_key)"
        ' VALUES (\'push\', %s, \'{"title": "t", "body": "b", "link": "/feed"}\', \'ch10:test:1\')',
        (ids["anna"],),
    )
    assert tick(db).expanded == 1
    row = su.execute("SELECT state, last_error FROM ops.outbox WHERE dedupe_key = 'ch10:test:1'").fetchone()
    assert row == ("dead", "The person has no push target.")


def test_the_push_sender_does_not_take_a_row_with_no_phone(
    db: dict, su: psycopg.Connection, ids: dict
) -> None:
    # The sender would end such a row as dead before the rule step can give it a phone.
    su.execute(
        "INSERT INTO ops.outbox (channel, user_id, payload, dedupe_key)"
        ' VALUES (\'push\', %s, \'{"title": "t", "body": "b", "link": "/feed"}\', \'ch10:test:2\')',
        (ids["anna"],),
    )
    thread = new_thread(su, ids)
    post(su, thread, ids["jason"])
    tick(db)
    su.execute("DELETE FROM ops.outbox WHERE dedupe_key LIKE 'ch10:test:2:s:%'")
    su.execute("UPDATE ops.outbox SET state = 'pending' WHERE dedupe_key = 'ch10:test:2'")

    async def claim() -> list[dict[str, Any]]:
        async with await psycopg.AsyncConnection.connect(db["worker"]) as conn:
            rows = await push._claim(conn, 50)
            await conn.rollback()
            return rows

    rows = asyncio.run(claim())
    assert len(rows) == 2
    assert all("subscription_id" in r["payload"] for r in rows)


# No push target, grants ---------------------------------------------------------------------------


def test_a_person_with_no_phone_gets_no_row(db: dict, su: psycopg.Connection, ids: dict) -> None:
    su.execute("DELETE FROM ops.push_subscription WHERE user_id = %s", (ids["anna"],))
    thread = new_thread(su, ids)
    post(su, thread, ids["jason"])
    result = tick(db)
    assert result.thread_pushes == 0
    assert pushes(su) == []


def test_a_disabled_person_gets_no_push(db: dict, su: psycopg.Connection, ids: dict) -> None:
    su.execute("UPDATE auth.app_user SET disabled_at = now() WHERE id = %s", (ids["anna"],))
    try:
        thread = new_thread(su, ids)
        post(su, thread, ids["jason"])
        job(su, "candidate_screen", "mcp", "done")
        tick(db)
        assert devices(su) == ["j1"]
    finally:
        su.execute("UPDATE auth.app_user SET disabled_at = NULL WHERE id = %s", (ids["anna"],))


def test_grants_of_the_rule_tables(db: dict) -> None:
    def refused(role: str, statement: str) -> None:
        dsn = make_conninfo(**dict(db["params"], user=role, password=ROLE_PASSWORD))
        with psycopg.connect(dsn) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(statement)  # type: ignore[arg-type]

    refused("scout_app", "UPDATE ops.chat_push_cursor SET last_event_id = 0")
    refused("scout_app", "DELETE FROM ops.chat_push_window")
    refused("scout_explorer", "UPDATE ops.chat_push_cursor SET last_event_id = 0")
    refused("scout_readonly", "SELECT 1 FROM ops.chat_push_cursor")
    refused("scout_readonly", "SELECT 1 FROM ops.chat_push_window")
    refused("scout_app", "DELETE FROM ops.chat_push_held")
    refused("scout_explorer", "DELETE FROM ops.chat_push_held")
    refused("scout_readonly", "SELECT 1 FROM ops.chat_push_held")
    refused("scout_worker", "DELETE FROM ops.chat_push_cursor")
