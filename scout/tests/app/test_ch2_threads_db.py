"""CH-2 tests of the thread service and the threads REST API against a real database.

Set SCOUT_TEST_PG_URL (see tests/app/conftest.py). scout/ops/ci/app-db-tests.sh runs this module.
The module makes its own database with the CH-0 fixture rows (tests/plan/conftest.py): the persons Jason
(admin) and Anna (member), the areas Millcreek, Sandy and Boise, four listings and one place.

Acceptance checks (PLAN.md section 13.7 row CH-2, subsystem-shared-chat.md 11 row CH-2):
- Create, list, post, edit own message, read mark, pin.
- Editing the other person's message gives 403.
- A pin writes one note with origin pinned_message, the copied chips and source_message_id.
- A pin of a 12,000-character AI reply writes one note with the full text in pinned_text and a title
  of 120 characters or fewer.
- Each write has one audit row.
- An @scout message writes one AI job. A message without @scout in mention mode writes none.
Also: session and role guards, the CSRF check, the journal thread, double send, the answer rules every
and off, the 1.5-second join, hide, unread counts, archive, and no chat text in an audit row.
"""

from __future__ import annotations

import base64
import os
import secrets
import time
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import totp
from scout.auth.passwords import hash_password
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from scout.core.chat import threads as th
from tests.app.conftest import ORIGIN, PASSWORD, ROLE_PASSWORD, apply_migrations, make_env
from tests.plan.conftest import NOTES_SQL, SEED_SQL, _fixture_ids

# A text that only a chat message holds. No audit row may contain it.
SECRET_TEXT = "ch2-private-text-" + secrets.token_hex(4)


@pytest.fixture(scope="module")
def ch2_db() -> Iterator[dict[str, Any]]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "ch2_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            with conn.transaction():
                conn.execute(SEED_SQL)  # type: ignore[arg-type]
                conn.execute(NOTES_SQL)  # type: ignore[arg-type]
                conn.execute(
                    "UPDATE auth.app_user SET pw_hash = %s WHERE username IN ('jason', 'anna', 'agent')",
                    (hash_password(PASSWORD),),
                )
            ids = _fixture_ids(conn)
        yield {
            "dsn": dsn,
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
            "ids": ids,
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def ch2_settings(ch2_db: dict) -> Settings:
    return load_settings(
        make_env(
            SCOUT_DB_HOST=ch2_db["host"], SCOUT_DB_PORT=str(ch2_db["port"]), SCOUT_DB_NAME=ch2_db["name"]
        )
    )


@pytest.fixture
def su(ch2_db: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(ch2_db["dsn"], autocommit=True) as conn:
        yield conn


@pytest.fixture
def ids(ch2_db: dict) -> dict[str, int]:
    return ch2_db["ids"]


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


def _login(c: TestClient, username: str) -> None:
    r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD, "device_label": "test"})
    assert r.status_code == 200, r.text
    r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    start = r.json()
    secret = base64.b32decode(start["secret"] + "=" * (-len(start["secret"]) % 8))
    code = totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))
    r = c.post(
        "/api/auth/totp/enroll/confirm",
        json={"enroll_token": start["enroll_token"], "code": code},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text


class Person:
    def __init__(self, client: TestClient, user_id: int) -> None:
        self.c = client
        self.id = user_id

    def post(self, path: str, body: Any = None) -> Any:
        return self.c.post(path, json=body, headers=_csrf(self.c))

    def patch(self, path: str, body: Any = None) -> Any:
        return self.c.patch(path, json=body, headers=_csrf(self.c))

    def get(self, path: str, **params: Any) -> Any:
        return self.c.get(path, params=params)

    def thread(self, title: str = "Millcreek homes", **extra: Any) -> int:
        r = self.post("/api/threads", {"title": title, **extra})
        assert r.status_code == 201, r.text
        return int(r.json()["thread"]["thread_id"])

    def say(self, thread_id: int, body: str, **extra: Any) -> dict[str, Any]:
        r = self.post(f"/api/threads/{thread_id}/messages", {"body": body, **extra})
        assert r.status_code == 201, r.text
        return r.json()


def _person(settings: Settings, ids: dict, username: str) -> Iterator[Person]:
    with TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        _login(c, username)
        yield Person(c, ids[username])


@pytest.fixture(scope="module")
def jason(ch2_settings: Settings, ch2_db: dict) -> Iterator[Person]:
    yield from _person(ch2_settings, ch2_db["ids"], "jason")


@pytest.fixture(scope="module")
def anna(ch2_settings: Settings, ch2_db: dict) -> Iterator[Person]:
    yield from _person(ch2_settings, ch2_db["ids"], "anna")


def audit_rows(su: psycopg.Connection, table: str, row_id: str) -> list[tuple]:
    return su.execute(
        "SELECT actor, channel, action, field, old_value, new_value FROM ops.audit_log"
        " WHERE table_name = %s AND row_id = %s ORDER BY id",
        (table, row_id),
    ).fetchall()


def turn_jobs(su: psycopg.Connection, thread_id: int) -> list[tuple]:
    return su.execute(
        "SELECT id, queue_name, status, lock, queueing_lock, args, scheduled_at > now()"
        " FROM jobs.procrastinate_jobs WHERE task_name = %s AND (args->>'thread_id')::bigint = %s"
        " ORDER BY id",
        (th.AI_TURN_TASK, thread_id),
    ).fetchall()


def ai_message(
    su: psycopg.Connection, thread_id: int, body: str, refs: list[dict[str, Any]] | None = None
) -> int:
    """Insert an AI reply as the worker of CH-4 does. Return its id."""
    row = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, refs, state, model)"
        " VALUES (%s, 'ai', 'text', %s, %s, 'done', 'claude-sonnet-5-5') RETURNING id",
        (thread_id, body, psycopg.types.json.Jsonb(refs or [])),
    ).fetchone()
    assert row is not None
    return int(row[0])


# Guards -----------------------------------------------------------------------------------------


def test_each_thread_route_needs_a_session(ch2_settings: Settings) -> None:
    with TestClient(create_app(ch2_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        for path in ("/api/threads", "/api/threads/1", "/api/threads/1/messages"):
            assert c.get(path).status_code == 401, path
        for path in ("/api/threads", "/api/threads/1/messages", "/api/threads/1/read", "/api/plan/pins"):
            assert c.post(path, json={}).status_code == 401, path
        assert c.patch("/api/threads/1/messages/1", json={"body": "x"}).status_code == 401


def test_change_without_csrf_token_is_refused(jason: Person) -> None:
    r = jason.c.post("/api/threads", json={"title": "No token"})
    assert r.status_code == 403


def test_agent_role_is_refused() -> None:
    # The routes use require_person of the Plan API. test_ch9_plan_api_db checks that it refuses an agent.
    from scout.api import plan, threads

    deps = [d.dependency for d in threads.router.dependencies]
    assert plan.require_person in deps


# Create, list, post (acceptance) ----------------------------------------------------------------


def test_create_list_and_post(
    jason: Person, anna: Person, su: psycopg.Connection, ids: dict[str, int]
) -> None:
    r = jason.post(
        "/api/threads",
        {"title": "  Millcreek   one ", "subject": {"entity_type": "area", "entity_id": ids["millcreek"]}},
    )
    assert r.status_code == 201, r.text
    thread = r.json()["thread"]
    tid = thread["thread_id"]
    assert thread["title"] == "Millcreek one"
    assert thread["ai_mode"] == "mention"
    assert thread["created_by"] == jason.id
    assert thread["subject"] == {"entity_type": "area", "entity_id": ids["millcreek"], "name": "Millcreek"}
    assert len(audit_rows(su, "core.chat_thread", str(tid))) == 1

    posted = jason.say(
        tid,
        "What about the Millcreek one?",
        refs=[{"entity_type": "listing", "entity_id": ids["listing_school"]}],
    )
    msg = posted["message"]
    assert msg["author"] == "Jason" and msg["author_kind"] == "person" and msg["can_edit"] is True
    assert msg["refs"] == [
        {"entity_type": "listing", "entity_id": ids["listing_school"], "name": "1234 E Example Ave"}
    ]
    assert posted["ai_turn"]["queued"] is False

    # Anna sees the thread with one unread message. Jason has 0 unread (his own message).
    listed = anna.get("/api/threads").json()["threads"]
    row = next(t for t in listed if t["thread_id"] == tid)
    assert row["unread_count"] == 1
    assert row["last_message"]["preview"] == "What about the Millcreek one?"
    assert row["last_message"]["author"] == "Jason"
    mine = next(t for t in jason.get("/api/threads").json()["threads"] if t["thread_id"] == tid)
    assert mine["unread_count"] == 0
    # The newest thread comes first.
    assert listed[0]["thread_id"] == tid

    page = anna.get(f"/api/threads/{tid}/messages").json()
    assert [m["message_id"] for m in page["messages"]] == [msg["message_id"]]
    assert page["messages"][0]["can_edit"] is False


def test_bad_subject_and_bad_chip_are_refused(jason: Person) -> None:
    r = jason.post("/api/threads", {"title": "x", "subject": {"entity_type": "listing", "entity_id": 999999}})
    assert r.status_code == 400
    assert r.headers["X-Scout-Error"] == "ref_not_found"
    tid = jason.thread("Chips")
    r = jason.post(
        f"/api/threads/{tid}/messages", {"body": "x", "refs": [{"entity_type": "place", "entity_id": 999999}]}
    )
    assert r.status_code == 400
    assert jason.get("/api/threads/999999").status_code == 404
    assert jason.post("/api/threads/999999/messages", {"body": "x"}).status_code == 404


def test_message_pages(jason: Person) -> None:
    tid = jason.thread("Pages")
    ids_ = [jason.say(tid, f"message {n}")["message"]["message_id"] for n in range(5)]
    first = jason.get(f"/api/threads/{tid}/messages", limit=2).json()
    assert [m["message_id"] for m in first["messages"]] == ids_[3:]
    assert first["has_more"] is True
    older = jason.get(f"/api/threads/{tid}/messages", limit=2, before_id=ids_[3]).json()
    assert [m["message_id"] for m in older["messages"]] == ids_[1:3]
    newer = jason.get(f"/api/threads/{tid}/messages", after_id=ids_[2]).json()
    assert [m["message_id"] for m in newer["messages"]] == ids_[3:]
    assert newer["has_more"] is False


# Edit, hide (acceptance) ------------------------------------------------------------------------


def test_edit_own_message_and_403_for_the_other_person(
    jason: Person, anna: Person, su: psycopg.Connection
) -> None:
    tid = jason.thread("Edits")
    mid = jason.say(tid, "Frist draft")["message"]["message_id"]
    r = jason.patch(f"/api/threads/{tid}/messages/{mid}", {"body": "First draft"})
    assert r.status_code == 200, r.text
    assert r.json()["message"]["body"] == "First draft"
    assert r.json()["message"]["edited_at"] is not None
    rows = audit_rows(su, "core.chat_message", str(mid))
    assert [(a, f) for _, _, a, f, _, _ in rows] == [("insert", None), ("update", "body")]

    r = anna.patch(f"/api/threads/{tid}/messages/{mid}", {"body": "Changed by Anna"})
    assert r.status_code == 403
    assert r.headers["X-Scout-Error"] == "not_author"
    assert anna.post(f"/api/threads/{tid}/messages/{mid}/hide").status_code == 403
    # An AI message has no person author. No person can edit it.
    aid = ai_message(su, tid, "Scout reply")
    assert jason.patch(f"/api/threads/{tid}/messages/{aid}", {"body": "x"}).status_code == 403
    # A message id of another thread gives 404.
    other = jason.thread("Other")
    assert jason.patch(f"/api/threads/{other}/messages/{mid}", {"body": "x"}).status_code == 404
    assert len(audit_rows(su, "core.chat_message", str(mid))) == 2


def test_edit_does_not_start_an_ai_turn(jason: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Edit no turn")
    mid = jason.say(tid, "plain text")["message"]["message_id"]
    r = jason.patch(f"/api/threads/{tid}/messages/{mid}", {"body": "now with @scout"})
    assert r.status_code == 200
    assert turn_jobs(su, tid) == []


def test_hide_own_message(jason: Person, anna: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Hide")
    mid = jason.say(tid, "oops")["message"]["message_id"]
    r = jason.post(f"/api/threads/{tid}/messages/{mid}/hide")
    assert r.status_code == 200
    seen = anna.get(f"/api/threads/{tid}/messages").json()["messages"][0]
    assert seen["hidden"] is True and seen["body"] == ""
    assert su.execute("SELECT body FROM core.chat_message WHERE id = %s", (mid,)).fetchone() == ("oops",)
    assert [r[2] for r in audit_rows(su, "core.chat_message", str(mid))] == ["insert", "hide"]
    assert jason.patch(f"/api/threads/{tid}/messages/{mid}", {"body": "x"}).status_code == 409
    assert jason.post("/api/plan/pins", {"message_id": mid}).status_code == 409


# Read marks (acceptance) ------------------------------------------------------------------------


def test_read_mark(jason: Person, anna: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Read marks")
    m1 = jason.say(tid, "one")["message"]["message_id"]
    m2 = jason.say(tid, "two")["message"]["message_id"]
    row = next(t for t in anna.get("/api/threads").json()["threads"] if t["thread_id"] == tid)
    assert row["unread_count"] == 2

    r = anna.post(f"/api/threads/{tid}/read", {"last_read_id": m1})
    assert r.status_code == 200, r.text
    assert r.json()["read"] == {"thread_id": tid, "user_id": anna.id, "last_read_id": m1, "changed": True}
    assert anna.get(f"/api/threads/{tid}").json()["thread"]["unread_count"] == 1
    anna.post(f"/api/threads/{tid}/read", {"last_read_id": m2})
    # A lower id and a repeat keep the mark and write no audit row.
    assert anna.post(f"/api/threads/{tid}/read", {"last_read_id": m1}).json()["read"]["last_read_id"] == m2
    assert anna.post(f"/api/threads/{tid}/read", {"last_read_id": m2}).json()["read"]["changed"] is False
    thread = jason.get(f"/api/threads/{tid}").json()["thread"]
    assert thread["read_marks"][0]["person"] == "Anna"
    assert thread["read_marks"][0]["last_read_id"] == m2
    assert anna.get(f"/api/threads/{tid}").json()["thread"]["unread_count"] == 0
    rows = audit_rows(su, "core.chat_read", f"{tid}:{anna.id}")
    assert [(a, o, n) for _, _, a, _, o, n in rows] == [("insert", None, m1), ("update", m1, m2)]
    # A message of another thread is refused.
    other = jason.thread("Other read")
    m3 = jason.say(other, "x")["message"]["message_id"]
    assert anna.post(f"/api/threads/{tid}/read", {"last_read_id": m3}).status_code == 404


# Pins (acceptance) ------------------------------------------------------------------------------


def test_pin_writes_one_note_with_chips_and_source(
    jason: Person, anna: Person, su: psycopg.Connection, ids: dict[str, int]
) -> None:
    tid = jason.thread("Pin")
    refs = [
        {"entity_type": "listing", "entity_id": ids["listing_school"]},
        {"entity_type": "area", "entity_id": ids["millcreek"]},
    ]
    aid = ai_message(su, tid, "## Oakwood serves this home\nThe school is a short walk.", refs)
    before = su.execute("SELECT count(*) FROM core.scouting_note").fetchone()
    r = anna.post("/api/plan/pins", {"message_id": aid, "topics": ["schools"]})
    assert r.status_code == 201, r.text
    note = r.json()["note"]
    after = su.execute("SELECT count(*) FROM core.scouting_note").fetchone()
    assert before is not None and after is not None and after[0] == before[0] + 1
    row = su.execute(
        "SELECT author_user_id, client, origin, source_message_id, thread_id, pinned_text, title"
        " FROM core.scouting_note WHERE id = %s",
        (note["note_id"],),
    ).fetchone()
    assert row == (
        anna.id,
        "scout_chat",
        "pinned_message",
        aid,
        tid,
        "## Oakwood serves this home\nThe school is a short walk.",
        "Oakwood serves this home",
    )
    links = su.execute(
        "SELECT entity_type, entity_id FROM core.scouting_note_link WHERE note_id = %s ORDER BY entity_type",
        (note["note_id"],),
    ).fetchall()
    assert links == [("area", ids["millcreek"]), ("listing", ids["listing_school"])]
    rows = audit_rows(su, "core.scouting_note", str(note["note_id"]))
    assert len(rows) == 1
    assert rows[0][0] == f"user:{anna.id}" and rows[0][2] == "insert"
    assert rows[0][5]["source_message_id"] == aid


def test_pin_of_a_12000_character_ai_reply(jason: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Long reply")
    body = ("Scout found a long list of facts about the area and the schools. " * 200)[:12000]
    assert len(body) == 12000
    aid = ai_message(su, tid, body)
    r = jason.post("/api/plan/pins", {"message_id": aid})
    assert r.status_code == 201, r.text
    nid = r.json()["note"]["note_id"]
    row = su.execute(
        "SELECT pinned_text, length(title), origin, source_message_id FROM core.scouting_note WHERE id = %s",
        (nid,),
    ).fetchone()
    assert row is not None
    assert row[0] == body
    assert 1 <= row[1] <= 120
    assert row[2] == "pinned_message" and row[3] == aid
    assert su.execute(
        "SELECT count(*) FROM core.scouting_note WHERE source_message_id = %s", (aid,)
    ).fetchone() == (1,)
    assert len(audit_rows(su, "core.scouting_note", str(nid))) == 1
    # The full note returns the full pinned text.
    full = jason.get(f"/api/plan/notes/{nid}").json()["note"]
    assert full["pinned_text"] == body


def test_pin_of_a_person_message_with_the_pin_sheet(
    jason: Person, anna: Person, su: psycopg.Connection, ids: dict[str, int]
) -> None:
    tid = anna.thread("Pin sheet")
    mid = anna.say(
        tid,
        "I like the yard of this one",
        refs=[{"entity_type": "listing", "entity_id": ids["listing_plain"]}],
    )["message"]["message_id"]
    r = jason.post(
        "/api/plan/pins",
        {
            "message_id": mid,
            "title": "Big yard",
            "body": "Anna likes it",
            "stance": "likes",
            "topics": ["yard"],
            "links": [{"type": "area", "id": ids["millcreek"]}],
        },
    )
    assert r.status_code == 201, r.text
    note = r.json()["note"]
    assert note["title"] == "Big yard" and note["client"] == "ui" and note["author_user_id"] == jason.id
    assert [(lk["type"], lk["id"]) for lk in note["links"]] == [("area", ids["millcreek"])]


def test_pin_refuses_cards_and_streaming_replies(jason: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("No pin")
    row = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, state)"
        " VALUES (%s, 'ai', 'text', 'partial', 'streaming') RETURNING id",
        (tid,),
    ).fetchone()
    assert row is not None
    r = jason.post("/api/plan/pins", {"message_id": row[0]})
    assert r.status_code == 409 and r.headers["X-Scout-Error"] == "message_not_done"
    row = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, proposal, proposal_state)"
        " VALUES (%s, 'ai', 'proposal', 'Save?', '{\"tool\": \"x\"}', 'open') RETURNING id",
        (tid,),
    ).fetchone()
    assert row is not None
    assert jason.post("/api/plan/pins", {"message_id": row[0]}).status_code == 409
    assert jason.post("/api/plan/pins", {"message_id": 99999999}).status_code == 404


# AI turn job (acceptance) -----------------------------------------------------------------------


def test_scout_mention_writes_one_ai_job(jason: Person, anna: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Ask Scout")
    first = anna.say(tid, "@scout is it near a train station?")
    assert first["message"]["asks_ai"] is True
    assert first["ai_turn"]["queued"] is True and first["ai_turn"]["joined"] is False
    jobs = turn_jobs(su, tid)
    assert len(jobs) == 1
    job_id, queue, status, lock, qlock, args, waits = jobs[0]
    assert job_id == first["ai_turn"]["job_id"]
    assert (queue, status, lock, qlock) == ("interactive", "todo", f"chat_turn:{tid}", f"chat_turn:{tid}")
    assert args == {"thread_id": tid, "message_id": first["message"]["message_id"]}
    # The job waits the join window (section 4.3 step 2).
    assert waits is True

    # A second @scout message in the window joins the waiting job. No second job row.
    second = jason.say(tid, "@Scout and the price trend?")
    assert second["ai_turn"] == {"queued": True, "job_id": job_id, "joined": True}
    assert len(turn_jobs(su, tid)) == 1
    # Each message write still has its own audit row.
    for m in (first, second):
        rows = audit_rows(su, "core.chat_message", str(m["message"]["message_id"]))
        assert len(rows) == 1
        assert rows[0][5]["ai_job_id"] == job_id


def test_ask_scout_button_writes_one_ai_job(jason: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Ask button")
    res = jason.say(tid, "Is it near a train station?", ask_scout=True, think_harder=True)
    assert res["message"]["asks_ai"] is True and res["message"]["think_harder"] is True
    assert len(turn_jobs(su, tid)) == 1


def test_no_mention_in_mention_mode_writes_no_job(
    jason: Person, anna: Person, su: psycopg.Connection
) -> None:
    tid = jason.thread("Just us")
    res = anna.say(tid, "Should we see it on Saturday? Mail scout@example.com", think_harder=True)
    assert res["ai_turn"] == {"queued": False, "job_id": None, "joined": False}
    assert res["message"]["asks_ai"] is False and res["message"]["think_harder"] is False
    jason.say(tid, "Yes, Saturday works.")
    assert turn_jobs(su, tid) == []


def test_answer_rules_every_and_off(jason: Person, su: psycopg.Connection) -> None:
    every = jason.thread("Every", ai_mode="every")
    assert jason.say(every, "No mention here")["ai_turn"]["queued"] is True
    assert len(turn_jobs(su, every)) == 1
    off = jason.thread("Off", ai_mode="off")
    assert jason.say(off, "@scout are you there?")["ai_turn"]["queued"] is False
    assert turn_jobs(su, off) == []


def test_a_new_job_after_the_waiting_job_started(jason: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Second turn")
    jason.say(tid, "@scout first")
    su.execute(
        "UPDATE jobs.procrastinate_jobs SET status = 'doing'"
        " WHERE task_name = %s AND (args->>'thread_id')::bigint = %s",
        (th.AI_TURN_TASK, tid),
    )
    res = jason.say(tid, "@scout second")
    assert res["ai_turn"]["joined"] is False
    assert len(turn_jobs(su, tid)) == 2


# Double send, journal, archive, thread changes --------------------------------------------------


def test_double_send_returns_the_first_message(jason: Person, anna: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Double")
    key = str(uuid.uuid4())
    first = jason.post(f"/api/threads/{tid}/messages", {"body": "@scout once", "client_msg_id": key})
    assert first.status_code == 201
    again = jason.post(f"/api/threads/{tid}/messages", {"body": "@scout once", "client_msg_id": key})
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["message"]["message_id"] == first.json()["message"]["message_id"]
    assert su.execute("SELECT count(*) FROM core.chat_message WHERE thread_id = %s", (tid,)).fetchone() == (
        1,
    )
    assert len(turn_jobs(su, tid)) == 1
    # Another person cannot reuse the key.
    assert anna.post(f"/api/threads/{tid}/messages", {"body": "x", "client_msg_id": key}).status_code == 409


def test_journal_thread_is_read_only_but_pinnable(jason: Person, su: psycopg.Connection) -> None:
    row = su.execute("SELECT id FROM core.chat_thread WHERE kind = 'journal'").fetchone()
    assert row is not None
    jid = int(row[0])
    listed = jason.get("/api/threads", kind="journal").json()["threads"]
    assert [t["thread_id"] for t in listed] == [jid]
    assert jid not in [t["thread_id"] for t in jason.get("/api/threads").json()["threads"]]
    r = jason.post(f"/api/threads/{jid}/messages", {"body": "@scout hello"})
    assert r.status_code == 409 and r.headers["X-Scout-Error"] == "read_only"
    assert jason.patch(f"/api/threads/{jid}", {"title": "Mine"}).status_code == 409
    entry = ai_message(su, jid, "This week you both liked Millcreek.")
    assert jason.post(f"/api/threads/{jid}/read", {"last_read_id": entry}).status_code == 200
    assert jason.post("/api/plan/pins", {"message_id": entry}).status_code == 201
    assert turn_jobs(su, jid) == []


def test_thread_changes_and_archive(jason: Person, anna: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Rename me")
    r = anna.patch(f"/api/threads/{tid}", {"title": "Renamed", "ai_mode": "off"})
    assert r.status_code == 200, r.text
    assert r.json()["thread"]["title"] == "Renamed" and r.json()["thread"]["ai_mode"] == "off"
    r = anna.patch(f"/api/threads/{tid}", {"archived": True})
    assert r.json()["thread"]["archived"] is True
    assert tid not in [t["thread_id"] for t in jason.get("/api/threads").json()["threads"]]
    assert tid in [t["thread_id"] for t in jason.get("/api/threads", archived=True).json()["threads"]]
    r = jason.post(f"/api/threads/{tid}/messages", {"body": "hello"})
    assert r.status_code == 409 and r.headers["X-Scout-Error"] == "archived"
    jason.patch(f"/api/threads/{tid}", {"archived": False})
    assert jason.post(f"/api/threads/{tid}/messages", {"body": "hello"}).status_code == 201
    fields = [(a, f) for _, _, a, f, _, _ in audit_rows(su, "core.chat_thread", str(tid))]
    assert fields == [
        ("insert", None),
        ("update", "title"),
        ("update", "ai_mode"),
        ("update", "archived_at"),
        ("update", "archived_at"),
    ]
    # A patch with no change writes no audit row.
    jason.patch(f"/api/threads/{tid}", {"title": "Renamed"})
    assert len(audit_rows(su, "core.chat_thread", str(tid))) == 5


def test_thread_list_cursor(jason: Person) -> None:
    for n in range(3):
        jason.thread(f"Cursor {n}")
    first = jason.get("/api/threads", limit=2).json()
    assert len(first["threads"]) == 2 and first["next_cursor"]
    second = jason.get("/api/threads", limit=2, cursor=first["next_cursor"]).json()
    seen = {t["thread_id"] for t in first["threads"]}
    assert not seen & {t["thread_id"] for t in second["threads"]}
    assert jason.get("/api/threads", cursor="bad").status_code == 400


# Audit rows hold no chat text -------------------------------------------------------------------


def test_audit_rows_hold_no_chat_text(jason: Person, su: psycopg.Connection) -> None:
    tid = jason.thread(SECRET_TEXT[:40])
    mid = jason.say(tid, f"first {SECRET_TEXT}")["message"]["message_id"]
    jason.patch(f"/api/threads/{tid}/messages/{mid}", {"body": f"second {SECRET_TEXT}"})
    jason.patch(f"/api/threads/{tid}", {"title": SECRET_TEXT[:30]})
    leaked = su.execute(
        "SELECT count(*) FROM ops.audit_log WHERE table_name LIKE 'core.chat_%%'"
        " AND (coalesce(old_value::text, '') LIKE %s OR coalesce(new_value::text, '') LIKE %s)",
        (f"%{SECRET_TEXT[:20]}%", f"%{SECRET_TEXT[:20]}%"),
    ).fetchone()
    assert leaked == (0,)
