"""CH-8 tests of the Threads UI routes against a real database.

Set SCOUT_TEST_PG_URL (see tests/app/conftest.py). scout/ops/ci/app-db-tests.sh runs this module.
The module uses the fixtures and the helpers of the CH-2 tests (its own database copy).

Checks (PLAN.md section 13.7 row CH-8, subsystem-shared-chat.md 4.4, 7.2 and 11 row CH-8):
- Stop: a tap sets the state stopped on a reply in progress. The worker write then finds no streaming row.
  A stop writes one audit row. A finished reply does not change. A person message cannot be stopped.
- Streaming: the route gives the text and next_seq of a reply in progress, from one snapshot.
- Chips: each record of the thread comes one time, with the name and the point. A hidden message gives
  no chip. The subject of the thread is a chip.
- Each route needs a session. A change needs the CSRF token.
"""

# ruff: noqa: F811 - each test takes a fixture that this module imports from the CH-2 tests.
from __future__ import annotations

from typing import Any

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from scout.api.app import create_app
from scout.api.config import Settings
from tests.app.conftest import ORIGIN
from tests.app.test_ch2_threads_db import (  # noqa: F401 - fixtures of the CH-2 tests.
    Person,
    anna,
    audit_rows,
    ch2_db,
    ch2_settings,
    ids,
    jason,
    su,
)


def streaming_reply(su: psycopg.Connection, thread_id: int, body: str = "") -> int:
    """Insert an AI reply in progress, as the worker of CH-4 does. Return its id."""
    row = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, state, model)"
        " VALUES (%s, 'ai', 'text', %s, 'streaming', 'claude-sonnet-5-5') RETURNING id",
        (thread_id, body),
    ).fetchone()
    assert row is not None
    return int(row[0])


def flush(su: psycopg.Connection, thread_id: int, message_id: int, seq: int, piece: str) -> bool:
    """Write one piece as ReplyWriter.flush does. Return False when the reply is not streaming."""
    with su.transaction():
        row = su.execute(
            "UPDATE core.chat_message SET body = body || %s"
            " WHERE id = %s AND state = 'streaming' RETURNING id",
            (piece, message_id),
        ).fetchone()
        if row is None:
            return False
        su.execute(
            "INSERT INTO ops.chat_delta (thread_id, message_id, seq, body) VALUES (%s, %s, %s, %s)",
            (thread_id, message_id, seq, piece),
        )
    return True


def test_routes_need_a_session_and_the_csrf_token(ch2_settings: Settings, jason: Person) -> None:
    with TestClient(create_app(ch2_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.get("/api/threads/1/chips").status_code == 401
        assert c.get("/api/threads/1/streaming").status_code == 401
        assert c.post("/api/threads/1/messages/1/stop").status_code == 401
    tid = jason.thread("No token")
    assert jason.c.post(f"/api/threads/{tid}/messages/1/stop").status_code == 403


def test_stop_sets_stopped_and_the_worker_write_ends(
    jason: Person, anna: Person, su: psycopg.Connection
) -> None:
    tid = jason.thread("Stop")
    mid = streaming_reply(su, tid)
    assert flush(su, tid, mid, 0, "The first part. ")

    # The other person can stop the reply too.
    r = anna.post(f"/api/threads/{tid}/messages/{mid}/stop")
    assert r.status_code == 200, r.text
    msg = r.json()["message"]
    assert msg["state"] == "stopped"
    assert msg["body"] == "The first part. "
    assert msg["can_edit"] is False

    # The next write of the worker finds no streaming row. The text stays.
    assert flush(su, tid, mid, 1, "More text.") is False
    body = su.execute("SELECT body FROM core.chat_message WHERE id = %s", (mid,)).fetchone()
    assert body is not None and body[0] == "The first part. "

    rows = audit_rows(su, "core.chat_message", str(mid))
    assert [(actor, action, field, old, new) for actor, _, action, field, old, new in rows] == [
        (f"user:{anna.id}", "update", "state", "streaming", "stopped")
    ]
    # The trigger of CH-3 writes chat.done for the end of the reply.
    event = su.execute(
        "SELECT event FROM ops.chat_event WHERE message_id = %s ORDER BY id DESC LIMIT 1", (mid,)
    ).fetchone()
    assert event is not None and event[0] == "chat.done"

    # A second tap changes nothing and writes no audit row.
    r = jason.post(f"/api/threads/{tid}/messages/{mid}/stop")
    assert r.status_code == 200 and r.json()["message"]["state"] == "stopped"
    assert len(audit_rows(su, "core.chat_message", str(mid))) == 1


def test_stop_refuses_other_messages(jason: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Stop guards")
    own = jason.say(tid, "A person message")["message"]["message_id"]
    r = jason.post(f"/api/threads/{tid}/messages/{own}/stop")
    assert r.status_code == 409
    assert r.headers["X-Scout-Error"] == "not_a_reply"
    other = jason.thread("Other thread")
    mid = streaming_reply(su, other)
    assert jason.post(f"/api/threads/{tid}/messages/{mid}/stop").status_code == 404
    assert jason.post(f"/api/threads/{tid}/messages/999999/stop").status_code == 404
    state = su.execute("SELECT state FROM core.chat_message WHERE id = %s", (mid,)).fetchone()
    assert state is not None and state[0] == "streaming"


def test_streaming_gives_text_and_next_seq(jason: Person, su: psycopg.Connection) -> None:
    tid = jason.thread("Streaming")
    assert jason.get(f"/api/threads/{tid}/streaming").json() == {"thread_id": tid, "replies": []}
    mid = streaming_reply(su, tid)
    assert jason.get(f"/api/threads/{tid}/streaming").json()["replies"] == [
        {"message_id": mid, "body": "", "next_seq": 0}
    ]
    assert flush(su, tid, mid, 0, "One. ")
    assert flush(su, tid, mid, 1, "Two.")
    assert jason.get(f"/api/threads/{tid}/streaming").json()["replies"] == [
        {"message_id": mid, "body": "One. Two.", "next_seq": 2}
    ]
    assert jason.post(f"/api/threads/{tid}/messages/{mid}/stop").status_code == 200
    assert jason.get(f"/api/threads/{tid}/streaming").json()["replies"] == []
    assert jason.get("/api/threads/999999/streaming").status_code == 404


def test_chips_of_a_thread(jason: Person, su: psycopg.Connection, ids: dict[str, int]) -> None:
    r = jason.post(
        "/api/threads",
        {"title": "Chips map", "subject": {"entity_type": "area", "entity_id": ids["millcreek"]}},
    )
    tid = r.json()["thread"]["thread_id"]
    school = {"entity_type": "listing", "entity_id": ids["listing_school"]}
    plain = {"entity_type": "listing", "entity_id": ids["listing_plain"]}
    jason.say(tid, "First", refs=[school])
    hidden = jason.say(tid, "Hidden", refs=[plain])["message"]["message_id"]
    assert jason.post(f"/api/threads/{tid}/messages/{hidden}/hide").status_code == 200
    su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, refs, state, model)"
        " VALUES (%s, 'ai', 'text', 'Reply', %s, 'done', 'claude-sonnet-5-5')",
        (tid, Jsonb([school, {"entity_type": "area", "entity_id": ids["millcreek"]}])),
    )

    result: dict[str, Any] = jason.get(f"/api/threads/{tid}/chips").json()
    assert result["thread_id"] == tid and result["has_more"] is False
    chips = {(c["entity_type"], c["entity_id"]): c for c in result["chips"]}
    assert set(chips) == {("listing", ids["listing_school"]), ("area", ids["millcreek"])}
    listing = chips[("listing", ids["listing_school"])]
    assert listing["name"] == "1234 E Example Ave"
    assert listing["messages"] == 2
    assert listing["slug"] is None
    assert -112.5 < listing["point"]["lon"] < -111.0 and 40.0 < listing["point"]["lat"] < 41.5
    area = chips[("area", ids["millcreek"])]
    assert area["name"] == "Millcreek" and area["slug"] and area["point"] is not None
    assert area["messages"] == 1

    empty = jason.thread("No chips")
    assert jason.get(f"/api/threads/{empty}/chips").json()["chips"] == []
    assert jason.get("/api/threads/999999/chips").status_code == 404
