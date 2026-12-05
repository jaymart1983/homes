"""AI-10: the place status API ("Mark closed", "Mark open") and the status reason.

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py). The app connects as scout_app, so the tests
also prove the grants of the app role.

Checks:
- Each route needs a session. A change needs the CSRF token.
- status_reason() gives the same status as the generated column core.place.status for each
  combination of the four votes.
- "Mark closed" and "Mark open" write status_user, one change set and one audit row for each changed
  column. The vote columns go into locked_fields. A repeated vote writes nothing. A clear removes the vote.
- A vote wins over the source votes. The source votes decide again after a clear.
"""

from __future__ import annotations

import base64
import itertools
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from scout.core.place_status import VOTE_COLUMNS, status_reason
from tests.app.conftest import ORIGIN, PASSWORD, make_user

TAG = "test:ai10"


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


def _code(secret_b32: str) -> str:
    secret = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    return totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))


def _login(c: TestClient, username: str) -> None:
    r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD, "device_label": "t"})
    assert r.status_code == 200, r.text
    r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    start = r.json()
    r = c.post(
        "/api/auth/totp/enroll/confirm",
        json={"enroll_token": start["enroll_token"], "code": _code(start["secret"])},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text


def _insert_place(conn: psycopg.Connection, name: str, **votes: Any) -> int:
    cols = ", ".join(votes)
    marks = ", ".join("%s" for _ in votes)
    sep = ", " if votes else ""
    row = conn.execute(
        f"""
        INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by{sep}{cols})
        SELECT 'restaurant', %s, ST_SetSRID(ST_MakePoint(-111.89, 40.76), 4326)::geography, s.id, %s, %s
               {sep}{marks}
          FROM core.source s WHERE s.slug = 'legacy-redfin'
        RETURNING id
        """,  # noqa: S608 - the column names are test constants.
        (name, TAG, TAG, *votes.values()),
    ).fetchone()
    assert row is not None
    return int(row[0])


@pytest.fixture(scope="module")
def clean(database: dict) -> Iterator[None]:
    try:
        yield
    finally:
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            conn.execute(
                "DELETE FROM ops.audit_log WHERE table_name = 'core.place' AND row_id IN "
                "(SELECT id::text FROM core.place WHERE created_by = %s)",
                (TAG,),
            )
            conn.execute("DELETE FROM core.place WHERE created_by = %s", (TAG,))


def _user_client(db_settings: Settings, database: dict) -> tuple[TestClient, int]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        username = make_user(conn, "member")
        row = conn.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()
    assert row is not None
    c = TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN})
    c.__enter__()
    _login(c, username)
    return c, int(row[0])


@pytest.fixture(scope="module")
def people(db_settings: Settings, database: dict, clean: None) -> Iterator[list[tuple[TestClient, int]]]:
    pair = [_user_client(db_settings, database), _user_client(db_settings, database)]
    try:
        yield pair
    finally:
        for c, _ in pair:
            c.__exit__(None, None, None)


def test_each_route_needs_a_session(db_settings: Settings, clean: None) -> None:
    with TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.get("/api/places/1/status").status_code == 401
        assert c.post("/api/places/1/status", json={"status": "closed"}).status_code == 401


def test_a_vote_needs_the_csrf_token(
    people: list[tuple[TestClient, int]], superuser: psycopg.Connection
) -> None:
    c, _ = people[0]
    pid = _insert_place(superuser, "AI-10 csrf", status_overture="open")
    r = c.post(f"/api/places/{pid}/status", json={"status": "closed"})
    assert r.status_code == 403
    assert superuser.execute("SELECT status_user FROM core.place WHERE id = %s", (pid,)).fetchone() == (None,)


def test_reason_matches_the_generated_column(superuser: psycopg.Connection, clean: None) -> None:
    """Each combination of the four votes (3 x 3 x 2 x 5 = 90 rows)."""
    combos = list(
        itertools.product(
            (None, "open", "closed"),
            (None, "open", "closed"),
            (None, "2026-01-02"),
            (None, "open", "permanently_closed", "temporarily_closed", "gone"),
        )
    )
    ids = []
    for i, (user, osm, fsq, overture) in enumerate(combos):
        ids.append(
            _insert_place(
                superuser,
                f"AI-10 combo {i}",
                status_user=user,
                status_user_by=None if user is None else "user:1",
                status_osm=osm,
                fsq_date_closed=fsq,
                status_overture=overture,
            )
        )
    cur = superuser.cursor(row_factory=dict_row)
    rows = cur.execute(
        "SELECT id, status, status_user, status_osm, fsq_date_closed, status_overture FROM core.place "
        "WHERE id = ANY(%s)",
        (ids,),
    ).fetchall()
    assert len(rows) == 90
    wrong = [r for r in rows if status_reason(r).status != r["status"]]
    assert wrong == []
    # Each reason code occurs.
    assert {status_reason(r).reason for r in rows} == {
        "person",
        "osm_closed",
        "foursquare_closed",
        "overture_closed",
        "overture_open",
        "overture_temporarily_closed",
        "osm_open",
        "overture_gone",
        "no_vote",
    }


def _audit(conn: psycopg.Connection, pid: int) -> list[dict[str, Any]]:
    cur = conn.cursor(row_factory=dict_row)
    return cur.execute(
        "SELECT a.actor, a.channel, a.route, a.action, a.field, a.old_value, a.new_value, a.change_set_id "
        "FROM ops.audit_log a WHERE a.table_name = 'core.place' AND a.row_id = %s ORDER BY a.id",
        (str(pid),),
    ).fetchall()


def test_mark_open_mark_closed_and_clear(
    people: list[tuple[TestClient, int]], superuser: psycopg.Connection
) -> None:
    (me, my_id), (other, other_id) = people
    # The Current Fish & Oyster case: Overture says open, OSM has a lifecycle tag.
    pid = _insert_place(
        superuser,
        "AI-10 fish",
        status_overture="open",
        status_overture_src="Overture-signals",
        status_osm="closed",
        locked_fields=["name"],
    )
    r = me.get(f"/api/places/{pid}/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["status"], body["reason"]) == ("closed", "osm_closed")
    assert body["votes"]["person"] is None and body["votes"]["overture"]["status"] == "open"

    # "Mark open": the person vote wins over OSM.
    r = me.post(f"/api/places/{pid}/status", json={"status": "open"}, headers=_csrf(me))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["status"], body["reason"], body["changed"]) == ("open", "person", True)
    person = body["votes"]["person"]
    assert person["by"] == f"user:{my_id}" and person["by_me"] is True and person["by_name"]
    cs = body["change_set_id"]
    assert superuser.execute("SELECT actor, origin FROM ops.change_set WHERE id = %s", (cs,)).fetchone() == (
        f"user:{my_id}",
        "ui",
    )
    row = superuser.execute(
        "SELECT status, status_user, status_user_by, locked_fields, field_source "
        "FROM core.place WHERE id = %s",
        (pid,),
    ).fetchone()
    assert row is not None
    user_src = superuser.execute("SELECT id FROM core.source WHERE slug = 'user'").fetchone()
    assert user_src is not None
    assert row[:3] == ("open", "open", f"user:{my_id}")
    assert set(row[3]) == {"name", *VOTE_COLUMNS}
    assert {c: row[4][c] for c in VOTE_COLUMNS} == dict.fromkeys(VOTE_COLUMNS, user_src[0])

    audit = _audit(superuser, pid)
    assert [a["field"] for a in audit] == [*VOTE_COLUMNS, "locked_fields", "field_source"]
    assert {(a["actor"], a["channel"], a["route"], a["action"], a["change_set_id"]) for a in audit} == {
        (f"user:{my_id}", "ui", f"/api/places/{pid}/status", "update", cs)
    }
    assert (audit[0]["old_value"], audit[0]["new_value"]) == (None, "open")
    assert audit[3]["old_value"] == ["name"]

    # The same vote again changes nothing and writes no row.
    r = me.post(f"/api/places/{pid}/status", json={"status": "open"}, headers=_csrf(me))
    assert r.status_code == 200 and r.json()["changed"] is False and r.json()["change_set_id"] is None
    assert len(_audit(superuser, pid)) == 5

    # "Mark closed" by the other person: the vote and the actor change. The locks stay.
    r = other.post(f"/api/places/{pid}/status", json={"status": "closed"}, headers=_csrf(other))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["status"], body["votes"]["person"]["by"]) == ("closed", f"user:{other_id}")
    assert body["votes"]["person"]["by_me"] is True
    assert me.get(f"/api/places/{pid}/status").json()["votes"]["person"]["by_me"] is False
    new_rows = _audit(superuser, pid)[5:]
    assert [a["field"] for a in new_rows] == list(VOTE_COLUMNS)

    # Clear: the source votes decide again. The vote columns leave locked_fields.
    r = me.post(f"/api/places/{pid}/status", json={"status": None}, headers=_csrf(me))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["status"], body["reason"], body["votes"]["person"]) == ("closed", "osm_closed", None)
    row = superuser.execute(
        "SELECT status_user, status_user_by, status_user_at, locked_fields, field_source ? 'status_user' "
        "FROM core.place WHERE id = %s",
        (pid,),
    ).fetchone()
    assert row == (None, None, None, ["name"], False)
    last = _audit(superuser, pid)[8:]
    assert [a["field"] for a in last] == [*VOTE_COLUMNS, "locked_fields", "field_source"]
    # A second clear changes nothing.
    r = me.post(f"/api/places/{pid}/status", json={"status": None}, headers=_csrf(me))
    assert r.json()["changed"] is False


def test_bad_requests(people: list[tuple[TestClient, int]], superuser: psycopg.Connection) -> None:
    c, _ = people[0]
    pid = _insert_place(superuser, "AI-10 bad", status_overture="open")
    h = _csrf(c)
    assert c.post(f"/api/places/{pid}/status", json={"status": "gone"}, headers=h).status_code == 422
    assert c.post(f"/api/places/{pid}/status", json={}, headers=h).status_code == 422
    assert (
        c.post(f"/api/places/{pid}/status", json={"status": "closed", "x": 1}, headers=h).status_code == 422
    )
    assert c.post("/api/places/0/status", json={"status": "closed"}, headers=h).status_code == 422
    assert c.post("/api/places/999999999/status", json={"status": "closed"}, headers=h).status_code == 404
    assert c.get("/api/places/999999999/status").status_code == 404
    assert superuser.execute("SELECT status_user FROM core.place WHERE id = %s", (pid,)).fetchone() == (None,)
    assert _audit(superuser, pid) == []


def test_a_vote_on_a_duplicate_goes_to_the_kept_place(
    people: list[tuple[TestClient, int]], superuser: psycopg.Connection
) -> None:
    c, my_id = people[0]
    kept = _insert_place(superuser, "AI-10 kept", status_overture="open")
    dup = _insert_place(superuser, "AI-10 duplicate", status_overture="open", duplicate_of=kept)
    r = c.post(f"/api/places/{dup}/status", json={"status": "closed"}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["place_id"], body["status"], body["changed"]) == (kept, "closed", True)
    assert superuser.execute("SELECT status_user FROM core.place WHERE id = %s", (dup,)).fetchone() == (None,)
    assert superuser.execute(
        "SELECT status_user, status_user_by FROM core.place WHERE id = %s", (kept,)
    ).fetchone() == ("closed", f"user:{my_id}")
    assert _audit(superuser, dup) == []
    assert len(_audit(superuser, kept)) == 5


NOT_A_USER = ["ai:1:claude", "mcp:claude", "user:abc", "user:0", "Jason", "user:99999999999"]


@pytest.mark.parametrize("by", NOT_A_USER)
def test_a_vote_actor_that_is_not_a_user_does_not_break_the_place_card(
    people: list[tuple[TestClient, int]], superuser: psycopg.Connection, by: str
) -> None:
    """status_user_by is free actor text. A generic change set or a legacy import can write each value."""
    c, my_id = people[0]
    pid = _insert_place(superuser, f"AI-10 actor {by}", status_user="closed", status_user_by=by)
    r = c.get(f"/api/places/{pid}/status")
    assert r.status_code == 200, r.text
    person = r.json()["votes"]["person"]
    assert (person["status"], person["by"], person["by_name"], person["by_me"]) == ("closed", by, None, False)
    # A person can vote on the place. The response reads the payload after the write.
    r = c.post(f"/api/places/{pid}/status", json={"status": "open"}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    person = r.json()["votes"]["person"]
    assert (person["status"], person["by"], person["by_me"]) == ("open", f"user:{my_id}", True)


def _vote_state(conn: psycopg.Connection, pid: int) -> tuple[Any, ...]:
    row = conn.execute(
        "SELECT status, status_user, status_user_by, status_user_at, locked_fields, field_source "
        "FROM core.place WHERE id = %s",
        (pid,),
    ).fetchone()
    assert row is not None
    return row


def test_the_undo_of_a_vote_removes_the_vote(
    people: list[tuple[TestClient, int]], superuser: psycopg.Connection
) -> None:
    """The check (status_user IS NULL) = (status_user_by IS NULL) needs one UPDATE for the row."""
    c, my_id = people[0]
    pid = _insert_place(superuser, "AI-10 undo vote", status_overture="open", locked_fields=["name"])
    before = _vote_state(superuser, pid)
    r = c.post(f"/api/places/{pid}/status", json={"status": "closed"}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    cs = r.json()["change_set_id"]
    assert _vote_state(superuser, pid)[:3] == ("closed", "closed", f"user:{my_id}")

    r = c.post(f"/api/changes/{cs}/undo", headers=_csrf(c))
    assert r.status_code == 200, r.text
    after = _vote_state(superuser, pid)
    assert after == before
    assert after[:4] == ("open", None, None, None)
    assert after[4] == ["name"] and not set(after[5] or {}) & set(VOTE_COLUMNS)
    undo_rows = [a for a in _audit(superuser, pid) if a["action"] == "undo"]
    assert sorted(a["field"] for a in undo_rows) == sorted([*VOTE_COLUMNS, "locked_fields", "field_source"])
    assert {a["change_set_id"] for a in undo_rows} == {cs}
    # A second undo is refused.
    assert c.post(f"/api/changes/{cs}/undo", headers=_csrf(c)).status_code == 409


def test_the_undo_of_a_clear_restores_the_vote(
    people: list[tuple[TestClient, int]], superuser: psycopg.Connection
) -> None:
    c, my_id = people[0]
    pid = _insert_place(superuser, "AI-10 undo clear", status_overture="open", locked_fields=["name"])
    r = c.post(f"/api/places/{pid}/status", json={"status": "closed"}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    voted = _vote_state(superuser, pid)
    r = c.post(f"/api/places/{pid}/status", json={"status": None}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    clear_cs = r.json()["change_set_id"]
    assert _vote_state(superuser, pid)[:4] == ("open", None, None, None)

    r = c.post(f"/api/changes/{clear_cs}/undo", headers=_csrf(c))
    assert r.status_code == 200, r.text
    after = _vote_state(superuser, pid)
    assert after == voted
    assert after[:3] == ("closed", "closed", f"user:{my_id}") and after[3] is not None
    assert set(after[4]) == {"name", *VOTE_COLUMNS}
    body = c.get(f"/api/places/{pid}/status").json()
    assert (body["status"], body["reason"], body["votes"]["person"]["by_me"]) == ("closed", "person", True)
