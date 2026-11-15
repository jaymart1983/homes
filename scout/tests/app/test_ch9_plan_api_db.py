"""CH-9 tests of the Plan API against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The module makes its own database with the CH-0 fixture rows (tests/plan/conftest.py): the areas Millcreek,
Sandy and Boise, four listings, one place and the notes A to F of the owner example.

Covered checks (PLAN.md section 13.4 row CH-9, subsystem-shared-chat.md 11 row CH-9):
- Filters by area, topic, person, client and stance return the right fixture notes.
- Each card shows the person, the client and the date.
- Archive and undo work.
- The map layer shows a pin for each linked note.
- The listing panel shows the notes of the context function.
Also: typed notes, replace of an own note only, disagreements, agent role refused, output filter (E-8).
"""

from __future__ import annotations

import asyncio
import base64
import os
import secrets
import time
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.api.plan import require_person
from scout.auth import totp
from scout.auth.passwords import hash_password
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER, SessionInfo
from tests.app.conftest import ORIGIN, PASSWORD, ROLE_PASSWORD, apply_migrations, make_env
from tests.plan.conftest import NOTES_SQL, SEED_SQL, _fixture_ids

PORTAL_PHOTO = "https://photos.zillowstatic.com/fp/ch9-test-p_e.jpg"


@pytest.fixture(scope="module")
def ch9_db() -> Iterator[dict[str, Any]]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "ch9_" + secrets.token_hex(4)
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
def ch9_settings(ch9_db: dict) -> Settings:
    return load_settings(
        make_env(
            SCOUT_DB_HOST=ch9_db["host"], SCOUT_DB_PORT=str(ch9_db["port"]), SCOUT_DB_NAME=ch9_db["name"]
        )
    )


@pytest.fixture
def su(ch9_db: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(ch9_db["dsn"], autocommit=True) as conn:
        yield conn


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

    def get(self, path: str, **params: Any) -> Any:
        return self.c.get(path, params=params)


def _person(settings: Settings, ids: dict, username: str) -> Iterator[Person]:
    with TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        _login(c, username)
        yield Person(c, ids.get(username, 0))


@pytest.fixture(scope="module")
def jason(ch9_settings: Settings, ch9_db: dict) -> Iterator[Person]:
    yield from _person(ch9_settings, ch9_db["ids"], "jason")


@pytest.fixture(scope="module")
def anna(ch9_settings: Settings, ch9_db: dict) -> Iterator[Person]:
    yield from _person(ch9_settings, ch9_db["ids"], "anna")


@pytest.fixture
def ids(ch9_db: dict) -> dict[str, int]:
    return ch9_db["ids"]


FIXTURE_NOTES = (
    "note_oakwood",
    "note_boise",
    "note_traffic",
    "note_question",
    "note_criterion",
    "note_parks",
)


def _fixture_set(ids: dict[str, int]) -> set[int]:
    return {ids[k] for k in FIXTURE_NOTES}


def _got(p: Person, ids: dict[str, int], **params: Any) -> set[int]:
    """Return the fixture note ids in the result of one filter. Notes of other tests are left out."""
    r = p.get("/api/plan/notes", **params)
    assert r.status_code == 200, r.text
    return {n["note_id"] for n in r.json()["notes"]} & _fixture_set(ids)


def _names(ids: dict[str, int], *keys: str) -> set[int]:
    return {ids[f"note_{k}"] for k in keys}


# Access -----------------------------------------------------------------------------------------


def test_each_plan_route_needs_a_session(ch9_settings: Settings) -> None:
    with TestClient(create_app(ch9_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        for path in (
            "/api/plan/meta",
            "/api/plan/notes",
            "/api/plan/notes/1",
            "/api/plan/notes.geojson",
            "/api/plan/disagreements",
            "/api/plan/context?listing=1",
        ):
            assert c.get(path).status_code == 401, path
        for path in ("/api/plan/notes", "/api/plan/notes/1/archive", "/api/plan/notes/1/restore"):
            assert c.post(path, json={"title": "x"}).status_code == 401, path


def test_agent_user_cannot_use_the_plan(ch9_settings: Settings) -> None:
    # The login refuses an agent user. The Plan routes also refuse each role other than admin and member.
    with TestClient(create_app(ch9_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        r = c.post("/api/auth/login", json={"username": "agent", "password": PASSWORD, "device_label": "t"})
        assert r.status_code == 401
    agent = SessionInfo(
        id=1,
        user_id=3,
        username="agent",
        display_name="Agent",
        role="agent",
        mfa_passed=True,
        totp_enrolled=True,
        csrf_token_hash=None,
    )
    with pytest.raises(HTTPException) as err:
        asyncio.run(require_person(agent))
    assert err.value.status_code == 403


def test_change_without_csrf_token_is_refused(jason: Person, ids: dict[str, int]) -> None:
    r = jason.c.post(f"/api/plan/notes/{ids['note_parks']}/archive")
    assert r.status_code == 403


# Filters (acceptance: area, topic, person, client and stance) -----------------------------------


def test_filter_by_area(jason: Person, ids: dict[str, int]) -> None:
    assert _got(jason, ids, area=ids["millcreek"]) == _names(ids, "oakwood", "traffic", "parks")
    assert _got(jason, ids, area=ids["boise"]) == _names(ids, "boise")
    assert _got(jason, ids, area=ids["sandy"]) == set()


def test_filter_by_topic(jason: Person, ids: dict[str, int]) -> None:
    assert _got(jason, ids, topic="schools") == _names(ids, "oakwood", "boise", "question")
    assert _got(jason, ids, topic="commute") == set()
    assert jason.get("/api/plan/notes", topic="nope").status_code == 400


def test_filter_by_person(jason: Person, anna: Person, ids: dict[str, int]) -> None:
    by_anna = _names(ids, "oakwood", "boise", "parks")
    by_jason = _names(ids, "traffic", "question", "criterion")
    assert _got(jason, ids, author=str(ids["anna"])) == by_anna
    assert _got(jason, ids, author=str(ids["jason"])) == by_jason
    assert _got(jason, ids, author="me") == by_jason
    assert _got(jason, ids, author="other") == by_anna
    assert _got(anna, ids, author="me") == by_anna


def test_filter_by_client(jason: Person, ids: dict[str, int]) -> None:
    assert _got(jason, ids, client="gemini") == _names(ids, "oakwood")
    assert _got(jason, ids, client="claude") == _names(ids, "boise", "question")
    assert _got(jason, ids, client="ui") == _names(ids, "traffic", "parks")
    assert _got(jason, ids, client="scout_chat") == _names(ids, "criterion")


def test_filter_by_stance_and_kind(jason: Person, ids: dict[str, int]) -> None:
    assert _got(jason, ids, stance="likes") == _names(ids, "oakwood", "boise", "parks")
    assert _got(jason, ids, stance="dislikes") == _names(ids, "traffic")
    assert _got(jason, ids, kind="criterion") == _names(ids, "criterion")
    assert _got(jason, ids, kind="question") == _names(ids, "question")


def test_filters_combine(jason: Person, ids: dict[str, int]) -> None:
    assert _got(jason, ids, area=ids["millcreek"], stance="likes") == _names(ids, "oakwood", "parks")
    assert _got(jason, ids, area=ids["millcreek"], author="other", topic="schools") == _names(ids, "oakwood")
    assert _got(jason, ids, text="traffic") == _names(ids, "traffic")


def test_list_is_newest_first(jason: Person, ids: dict[str, int]) -> None:
    r = jason.get("/api/plan/notes")
    order = [n["note_id"] for n in r.json()["notes"] if n["note_id"] in _fixture_set(ids)]
    assert order == [
        ids["note_question"],
        ids["note_boise"],
        ids["note_traffic"],
        ids["note_oakwood"],
        ids["note_criterion"],
        ids["note_parks"],
    ]


# Card fields (acceptance: person, client, date) -------------------------------------------------


def test_card_has_person_client_and_date(jason: Person, ids: dict[str, int], su: psycopg.Connection) -> None:
    r = jason.get("/api/plan/notes", client="gemini")
    note = next(n for n in r.json()["notes"] if n["note_id"] == ids["note_oakwood"])
    row = su.execute(
        "SELECT created_at FROM core.scouting_note WHERE id = %s", (ids["note_oakwood"],)
    ).fetchone()
    assert row
    day = row[0].astimezone(ZoneInfo("America/Denver")).date().isoformat()
    assert note["person"] == "Anna"
    assert note["client"] == "gemini"
    assert note["client_label"] == "Gemini"
    assert note["date"] == day
    assert datetime.fromisoformat(note["created_at"]) == row[0]
    assert note["ai_saved"] is True
    assert note["title"] == "Oakwood Elementary is very good"
    assert note["note_text"] == "We read the school pages together."
    assert note["links"] == [{"type": "area", "id": ids["millcreek"], "name": "Millcreek"}]
    assert note["summary_line"] == f"Anna (Gemini, {day}) likes Millcreek: Oakwood Elementary is very good"
    assert note["can_replace"] is False
    assert note["map_point"]["source"] == "area"
    for n in r.json()["notes"]:
        assert n["person"] and n["client_label"] and n["date"]


def test_meta_lists_topics_persons_and_clients(jason: Person, ids: dict[str, int]) -> None:
    r = jason.get("/api/plan/meta")
    assert r.status_code == 200
    m = r.json()
    assert m["viewer_id"] == ids["jason"]
    assert len(m["topics"]) == 20
    assert m["topics"][0] == {"key": "schools", "label": "Schools"}
    assert [p["display_name"] for p in m["persons"]] == ["Jason", "Anna"]
    keys = {c["key"] for c in m["clients"]}
    assert {"ui", "claude", "gemini", "scout_chat", "mcp_other"} <= keys
    assert "criterion" in m["kinds"] and "likes" in m["stances"]


# Archive and undo (acceptance) ------------------------------------------------------------------


def _audit(su: psycopg.Connection, note_id: int) -> list[tuple]:
    return su.execute(
        "SELECT actor, channel, field, old_value, new_value FROM ops.audit_log"
        " WHERE table_name = 'core.scouting_note' AND row_id = %s ORDER BY id",
        (str(note_id),),
    ).fetchall()


def test_archive_and_undo(jason: Person, anna: Person, ids: dict[str, int], su: psycopg.Connection) -> None:
    nid = ids["note_parks"]  # Anna's note. Jason can archive any note.
    before = len(_audit(su, nid))
    r = jason.post(f"/api/plan/notes/{nid}/archive")
    assert r.status_code == 200, r.text
    assert r.json()["note"]["status"] == "archived"
    assert nid not in _got(anna, ids)
    assert nid in _got(anna, ids, state="archived")
    assert nid not in {f["id"] for f in jason.get("/api/plan/notes.geojson").json()["features"]}
    row = su.execute("SELECT status, archived_by FROM core.scouting_note WHERE id = %s", (nid,)).fetchone()
    assert row == ("archived", f"user:{ids['jason']}")

    assert jason.post(f"/api/plan/notes/{nid}/archive").status_code == 409

    r = anna.post(f"/api/plan/notes/{nid}/restore")
    assert r.status_code == 200, r.text
    assert r.json()["note"]["status"] == "active"
    assert nid in _got(jason, ids)
    assert nid in {f["id"] for f in jason.get("/api/plan/notes.geojson").json()["features"]}
    row = su.execute("SELECT status, archived_at FROM core.scouting_note WHERE id = %s", (nid,)).fetchone()
    assert row == ("active", None)

    rows = _audit(su, nid)[before:]
    assert rows == [
        (f"user:{ids['jason']}", "ui", "status", "active", "archived"),
        (f"user:{ids['anna']}", "ui", "status", "archived", "active"),
    ]
    assert jason.post(f"/api/plan/notes/{nid}/restore").status_code == 409
    assert jason.post("/api/plan/notes/999999/archive").status_code == 404


# Typed notes and replace ------------------------------------------------------------------------


def test_add_typed_note_sets_person_client_and_origin(
    jason: Person, ids: dict[str, int], su: psycopg.Connection
) -> None:
    r = jason.post(
        "/api/plan/notes",
        {
            "title": "Sandy has a short commute",
            "body": "About 20 minutes to downtown.",
            "kind": "fact",
            "topics": ["commute"],
            "links": [{"type": "area", "id": ids["sandy"]}],
            # The server ignores fields that only the server can set.
            "client": "gemini",
            "origin": "ai_saved",
            "author_user_id": ids["anna"],
        },
    )
    assert r.status_code == 201, r.text
    note = r.json()["note"]
    row = su.execute(
        "SELECT author_user_id, client, origin FROM core.scouting_note WHERE id = %s", (note["note_id"],)
    ).fetchone()
    assert row == (ids["jason"], "ui", "typed")
    assert note["client_label"] == "Scout app"
    assert note["ai_saved"] is False
    assert note["can_replace"] is True
    audit = _audit(su, note["note_id"])
    assert len(audit) == 1 and audit[0][0] == f"user:{ids['jason']}"
    assert note["note_id"] in {
        n["note_id"] for n in jason.get("/api/plan/notes", area=ids["sandy"]).json()["notes"]
    }


def test_add_note_refuses_bad_values(jason: Person, ids: dict[str, int]) -> None:
    r = jason.post("/api/plan/notes", {"title": "Bad topic", "topics": ["nope"]})
    assert r.status_code == 400
    assert r.headers["X-Scout-Error"] == "unknown_topic"
    r = jason.post("/api/plan/notes", {"title": "Bad link", "links": [{"type": "listing", "id": 999999}]})
    assert r.status_code == 400
    assert jason.post("/api/plan/notes", {"title": ""}).status_code == 422
    assert jason.post("/api/plan/notes", {"title": "x", "kind": "session_summary"}).status_code == 422


def test_replace_own_note_only(
    jason: Person, anna: Person, ids: dict[str, int], su: psycopg.Connection
) -> None:
    r = jason.post(
        "/api/plan/notes",
        {"title": "Sandy is too far", "stance": "dislikes", "links": [{"type": "area", "id": ids["sandy"]}]},
    )
    old = r.json()["note"]["note_id"]

    r = anna.post(f"/api/plan/notes/{old}/replace", {"title": "Sandy is fine"})
    assert r.status_code == 403
    assert r.headers["X-Scout-Error"] == "not_author"

    r = jason.post(f"/api/plan/notes/{old}/replace", {"title": "Sandy is fine after all", "stance": "likes"})
    assert r.status_code == 201, r.text
    new = r.json()["note"]
    assert new["replaces_note_id"] == old
    # A replace with no links keeps the links of the old note.
    assert new["links"] == [{"type": "area", "id": ids["sandy"], "name": "Sandy"}]
    row = su.execute("SELECT status FROM core.scouting_note WHERE id = %s", (old,)).fetchone()
    assert row == ("superseded",)
    listed = {n["note_id"] for n in jason.get("/api/plan/notes").json()["notes"]}
    assert new["note_id"] in listed and old not in listed
    assert jason.post(f"/api/plan/notes/{old}/replace", {"title": "Again"}).status_code == 409
    one = jason.get(f"/api/plan/notes/{old}").json()["note"]
    assert one["status"] == "superseded" and one["can_replace"] is False


# Map layer (acceptance: a pin for each linked note) ---------------------------------------------


def test_map_layer_has_a_pin_for_each_linked_note(
    jason: Person, ids: dict[str, int], su: psycopg.Connection
) -> None:
    r = jason.post(
        "/api/plan/notes",
        {"title": "Nice coffee near the house", "links": [{"type": "listing", "id": ids["listing_school"]}]},
    )
    on_listing = r.json()["note"]["note_id"]
    r = jason.post(
        "/api/plan/notes",
        {
            "title": "Oakwood pickup is easy",
            "subject_kind": "school",
            "subject_name": "Oakwood Elementary",
            "point": {"lat": 40.695, "lon": -111.845},
        },
    )
    on_point = r.json()["note"]["note_id"]

    r = jason.get("/api/plan/notes.geojson")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/geo+json")
    assert r.headers.get("etag")
    assert (
        jason.c.get("/api/plan/notes.geojson", headers={"If-None-Match": r.headers["etag"]}).status_code
        == 304
    )
    features = {f["id"]: f for f in r.json()["features"]}

    linked_or_point = {
        int(x[0])
        for x in su.execute(
            "SELECT n.id FROM core.scouting_note n WHERE n.status = 'active' AND (n.geom IS NOT NULL"
            " OR EXISTS (SELECT 1 FROM core.scouting_note_link l WHERE l.note_id = n.id))"
        ).fetchall()
    }
    assert set(features) == linked_or_point
    # Notes D and E have no link and no point. They have no pin.
    assert ids["note_question"] not in features and ids["note_criterion"] not in features

    label = su.execute(
        "SELECT ST_X(label_point::geometry), ST_Y(label_point::geometry) FROM core.area WHERE id = %s",
        (ids["millcreek"],),
    ).fetchone()
    oak = features[ids["note_oakwood"]]
    assert oak["geometry"]["coordinates"] == pytest.approx(list(label))
    assert oak["properties"]["pin_source"] == "area"
    assert oak["properties"]["person"] == "Anna" and oak["properties"]["client_label"] == "Gemini"

    assert features[on_listing]["geometry"]["coordinates"] == pytest.approx([-111.85, 40.69])
    assert features[on_listing]["properties"]["pin_source"] == "listing"
    assert features[on_point]["geometry"]["coordinates"] == pytest.approx([-111.845, 40.695])
    assert features[on_point]["properties"]["pin_source"] == "point"


# Panel (acceptance: the listing panel shows the notes of the context function) ------------------


def test_listing_panel_shows_context_notes(jason: Person, ids: dict[str, int]) -> None:
    r = jason.get("/api/plan/context", listing=ids["listing_school"])
    assert r.status_code == 200, r.text
    ctx = r.json()
    assert ctx["subject"]["type"] == "listing"
    first = ctx["notes_from_other_person"][0]
    assert first["note_id"] == ids["note_oakwood"]
    assert first["score"] == 85
    assert first["client_label"] == "Gemini"
    assert "Oakwood Elementary serves this listing." in first["why_matched"]
    assert first["summary_line"].startswith("Anna (Gemini, ")
    mine = {n["note_id"] for n in ctx["notes_from_you"]}
    assert ids["note_traffic"] in mine
    # Boise notes never show for a Millcreek listing.
    every = {n["note_id"] for n in ctx["notes_from_other_person"]} | mine
    assert ids["note_boise"] not in every
    assert [c["note_id"] for c in ctx["household_criteria"]] == [ids["note_criterion"]]
    assert ctx["disagreements"]


def test_panel_context_for_place_and_area(jason: Person, ids: dict[str, int]) -> None:
    r = jason.get("/api/plan/context", place=ids["place"])
    assert r.status_code == 200
    assert ids["note_oakwood"] in {n["note_id"] for n in r.json()["notes_from_other_person"]}
    r = jason.get("/api/plan/context", area=ids["boise"])
    assert {n["note_id"] for n in r.json()["notes_from_other_person"]} == {ids["note_boise"]}
    assert jason.get("/api/plan/context").status_code == 400
    assert jason.get("/api/plan/context", listing=1, area=1).status_code == 400


# Disagreements filter ---------------------------------------------------------------------------


def test_disagreements_pair_opposite_stances(jason: Person, ids: dict[str, int]) -> None:
    r = jason.get("/api/plan/disagreements")
    assert r.status_code == 200
    body = r.json()
    mill = next(d for d in body["disagreements"] if d["link"]["id"] == ids["millcreek"])
    assert set(mill["likes_note_ids"]) == _names(ids, "oakwood", "parks")
    assert mill["dislikes_note_ids"] == [ids["note_traffic"]]
    assert mill["summary"] == "Anna likes Millcreek. Jason dislikes Millcreek."
    shown = {n["note_id"] for n in body["notes"]}
    assert _names(ids, "oakwood", "parks", "traffic") <= shown
    assert not any(d["link"]["id"] == ids["boise"] for d in body["disagreements"])


# Output filter (E-8) ----------------------------------------------------------------------------


def test_note_text_with_a_portal_image_url_is_filtered(jason: Person) -> None:
    r = jason.post("/api/plan/notes", {"title": "Photo note", "body": f"See {PORTAL_PHOTO} for the kitchen."})
    assert r.status_code == 201
    assert PORTAL_PHOTO not in r.text
    assert "zillowstatic" not in jason.get("/api/plan/notes", text="kitchen").text


# Review fixes -----------------------------------------------------------------------------------


def test_replace_keeps_the_point_and_the_sources_of_the_old_note(
    jason: Person, ids: dict[str, int], su: psycopg.Connection
) -> None:
    # An AI-saved note of Jason with a school point, one source and no link.
    sources = '[{"url": "https://schools.example.org/oakwood", "title": "Oakwood", "accessed": "2026-11-10"}]'
    row = su.execute(
        "INSERT INTO core.scouting_note (author_user_id, client, origin, kind, title, sources, subject_kind,"
        " subject_name, geom) VALUES (%s, 'claude', 'ai_saved', 'fact', 'Oakwood pickup is at 3 pm',"
        " %s::jsonb, 'school', 'Oakwood Elementary',"
        " ST_SetSRID(ST_MakePoint(-111.845, 40.695), 4326)::geography) RETURNING id",
        (ids["jason"], sources),
    ).fetchone()
    assert row is not None
    old = int(row[0])

    # The owner fixes a typo with Replace. The form sends no point and no link.
    r = jason.post(
        f"/api/plan/notes/{old}/replace", {"title": "Oakwood pickup is at 3:15 pm", "kind": "fact"}
    )
    assert r.status_code == 201, r.text
    new = r.json()["note"]
    assert new["point"] == pytest.approx({"lat": 40.695, "lon": -111.845})
    assert new["sources"] == [
        {"url": "https://schools.example.org/oakwood", "title": "Oakwood", "accessed": "2026-11-10"}
    ]
    assert new["map_point"]["source"] == "point"
    features = {f["id"]: f for f in jason.get("/api/plan/notes.geojson").json()["features"]}
    assert old not in features
    assert features[new["note_id"]]["geometry"]["coordinates"] == pytest.approx([-111.845, 40.695])
    assert features[new["note_id"]]["properties"]["pin_source"] == "point"

    # A replace that sends a point uses the new point.
    r = jason.post(
        f"/api/plan/notes/{new['note_id']}/replace",
        {"title": "Oakwood pickup moved", "point": {"lat": 40.7, "lon": -111.85}},
    )
    assert r.status_code == 201, r.text
    assert r.json()["note"]["point"] == pytest.approx({"lat": 40.7, "lon": -111.85})


def test_archived_page_is_full_when_many_active_notes_are_newer(
    jason: Person, ids: dict[str, int], su: psycopg.Connection
) -> None:
    r = jason.post("/api/plan/notes", {"title": "An old idea to archive"})
    archived = r.json()["note"]["note_id"]
    assert jason.post(f"/api/plan/notes/{archived}/archive").status_code == 200
    # More than one page (50) of active notes, all newer than the archived note.
    su.execute(
        "INSERT INTO core.scouting_note (author_user_id, client, origin, title, created_at, updated_at)"
        " SELECT %s, 'ui', 'typed', 'Filler note ' || g, now() + g * interval '1 second',"
        " now() + g * interval '1 second' FROM generate_series(1, 60) AS g",
        (ids["jason"],),
    )

    r = jason.get("/api/plan/notes", state="archived")
    assert r.status_code == 200, r.text
    notes = r.json()["notes"]
    assert archived in {n["note_id"] for n in notes}
    assert all(n["status"] == "archived" for n in notes)

    # Paging with a small limit gives full pages and reaches the same archived notes.
    seen: list[int] = []
    cursor = None
    for _ in range(20):
        params: dict[str, Any] = {"state": "archived", "limit": 1}
        if cursor:
            params["cursor"] = cursor
        page = jason.get("/api/plan/notes", **params).json()
        assert len(page["notes"]) == 1 or page["next_cursor"] is None
        seen += [n["note_id"] for n in page["notes"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [n["note_id"] for n in notes]
