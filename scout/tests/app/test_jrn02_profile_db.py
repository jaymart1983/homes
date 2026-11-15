"""JRN-02 tests of the Journal and Profile API, the profile MCP tools and the profile users.

Set SCOUT_TEST_PG_URL (see tests/app/conftest.py). scout/ops/ci/app-db-tests.sh runs this module.
The module makes its own database with the CH-0 fixture rows (tests/plan/conftest.py): the persons Jason
(admin) and Anna (member), the areas, four listings, one place and six notes.

Acceptance checks (PLAN.md section 13.7 row JRN-02):
- The Journal tab shows entries with evidence links.
- "Pin" on a journal item uses the pin service of CH-2.
- Edit, lock, reject and undo work on profile items.
- get_preference_profile and get_journal return the same values as the UI.
- get_scout_context returns 8 or fewer preferences.
- The candidate manifest carries household_preferences.
- A criterion_suggestion never changes core.photo_criterion.
Also: session and role guards, the CSRF check, the audit rows, a locked item and the journal job role.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import secrets
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from scout.api import agent_manifest
from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import totp
from scout.auth.passwords import hash_password
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from scout.core import preferences as pref_store
from scout.core import profile
from scout.mcp.tools import plan as plan_tools
from scout.mcp.tools import preferences as pref_tools
from tests.app.conftest import ORIGIN, PASSWORD, ROLE_PASSWORD, apply_migrations, make_env
from tests.plan.conftest import NOTES_SQL, SEED_SQL, _fixture_ids

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "agent" / "manifest.schema.json"

CLEAN_SQL = """
DELETE FROM ops.review_item;
DELETE FROM core.preference_item;
DELETE FROM core.journal_entry;
DELETE FROM core.scouting_note WHERE origin = 'pinned_message';
DELETE FROM core.chat_message WHERE thread_id = (SELECT id FROM core.chat_thread WHERE kind = 'journal');
DELETE FROM ops.ai_usage;
DELETE FROM core.note;
"""


@pytest.fixture(scope="module")
def jdb() -> Iterator[dict[str, Any]]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "jrn02_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_explorer", "scout_readonly", "scout_worker"):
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
            ids["thread"] = conn.execute("SELECT id FROM core.chat_thread WHERE kind = 'journal'").fetchone()[
                0
            ]
            ids["listing"] = conn.execute(
                "SELECT id FROM core.listing WHERE address_line = '1234 E Example Ave'"
            ).fetchone()[0]
            ids["note_a"] = conn.execute(
                "SELECT id FROM core.scouting_note WHERE title = 'Oakwood Elementary is very good'"
            ).fetchone()[0]
        yield {
            "dsn": dsn,
            "app": make_conninfo(**dict(params, user="scout_app", password=ROLE_PASSWORD)),
            "worker": make_conninfo(**dict(params, user="scout_worker", password=ROLE_PASSWORD)),
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
            "ids": ids,
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def jsettings(jdb: dict) -> Settings:
    return load_settings(
        make_env(SCOUT_DB_HOST=jdb["host"], SCOUT_DB_PORT=str(jdb["port"]), SCOUT_DB_NAME=jdb["name"])
    )


@pytest.fixture
def su(jdb: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(jdb["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        yield conn


@pytest.fixture
def ids(jdb: dict) -> dict[str, int]:
    return jdb["ids"]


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

    def items(self, state: str = "active") -> list[dict[str, Any]]:
        r = self.get("/api/profile", state=state)
        assert r.status_code == 200, r.text
        return r.json()["items"]


def _person(settings: Settings, ids: dict, username: str) -> Iterator[Person]:
    with TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        _login(c, username)
        yield Person(c, ids[username])


@pytest.fixture(scope="module")
def jason(jsettings: Settings, jdb: dict) -> Iterator[Person]:
    yield from _person(jsettings, jdb["ids"], "jason")


@pytest.fixture(scope="module")
def anna(jsettings: Settings, jdb: dict) -> Iterator[Person]:
    yield from _person(jsettings, jdb["ids"], "anna")


def as_role(dsn: str, fn: Callable[[psycopg.AsyncConnection], Awaitable[Any]]) -> Any:
    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            return await fn(conn)

    return asyncio.run(main())


def pref(su: psycopg.Connection, statement: str, **kw: Any) -> int:
    """Insert a profile item as the journal job does. Return its id."""
    row = su.execute(
        """
        INSERT INTO core.preference_item (person_user_id, topic, statement, polarity, strength, evidence,
                                          locked_by_person, status, journal_entry_id, created_by, updated_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'journal:1', 'journal:1') RETURNING id
        """,
        (
            kw.get("person"),
            kw.get("topic", "schools"),
            statement,
            kw.get("polarity", "likes"),
            kw.get("strength", 1),
            Jsonb(kw.get("evidence", [])),
            kw.get("locked", False),
            kw.get("status", "active"),
            kw.get("entry"),
        ),
    ).fetchone()
    assert row is not None
    return int(row[0])


def entry(
    su: psycopg.Connection, ids: dict[str, int], key: str, summary: dict[str, Any], kind: str = "daily"
) -> dict[str, int]:
    """Insert a done journal entry with its post, as the journal job does. Return both ids."""
    usage = su.execute(
        "INSERT INTO ops.ai_usage (feature, model, input_tokens, cache_write_tokens, cache_read_tokens,"
        " output_tokens, cost_usd) VALUES ('journal', 'claude-sonnet-5-5', 1, 0, 0, 1, 0.01) RETURNING id"
    ).fetchone()[0]
    mid = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, refs, state, model)"
        " VALUES (%s, 'ai', 'text', %s, '[]', 'done', 'claude-sonnet-5-5') RETURNING id",
        (ids["thread"], f"**Scouting journal {key}**\n\n- Anna: likes Oakwood Elementary (evidence: note 1)"),
    ).fetchone()[0]
    eid = su.execute(
        """
        INSERT INTO core.journal_entry (kind, period_key, period_start, period_end, state, model, summary,
                                        stats, message_id, usage_id)
        VALUES (%s, %s, now() - interval '1 day', now(), 'done', 'claude-sonnet-5-5', %s, %s, %s, %s)
        RETURNING id
        """,
        (
            kind,
            key,
            Jsonb(summary),
            Jsonb({"profile": {"added": [1, 2], "strengthened": [3], "conflicts": []}}),
            mid,
            usage,
        ),
    ).fetchone()[0]
    return {"entry": int(eid), "message": int(mid)}


def audit(su: psycopg.Connection, item_id: int) -> list[tuple]:
    return su.execute(
        "SELECT actor, channel, action, field, old_value, new_value, change_set_id FROM ops.audit_log"
        " WHERE table_name = 'core.preference_item' AND row_id = %s ORDER BY id",
        (str(item_id),),
    ).fetchall()


def by_id(items: list[dict[str, Any]], item_id: int) -> dict[str, Any]:
    return next(i for i in items if i["preference_id"] == item_id)


# Guards -----------------------------------------------------------------------------------------


def test_each_route_needs_a_session(jsettings: Settings) -> None:
    with TestClient(create_app(jsettings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        for path in ("/api/journal", "/api/profile"):
            assert c.get(path).status_code == 401, path
        for path in (
            "/api/profile/items",
            "/api/profile/items/1/lock",
            "/api/profile/items/1/reject",
            "/api/profile/changes/1/undo",
            "/api/profile/items/1/criterion-suggestion",
        ):
            assert c.post(path, json={}).status_code == 401, path
        assert c.patch("/api/profile/items/1", json={"statement": "x"}).status_code == 401


def test_change_without_csrf_token_is_refused(jason: Person, su: psycopg.Connection) -> None:
    item = pref(su, "A large yard")
    assert jason.c.post(f"/api/profile/items/{item}/lock").status_code == 403
    assert jason.c.patch(f"/api/profile/items/{item}", json={"statement": "x"}).status_code == 403


def test_agent_role_is_refused() -> None:
    from scout.api import plan
    from scout.api import profile as profile_api

    deps = [d.dependency for d in profile_api.router.dependencies]
    assert plan.require_person in deps


# Journal (acceptance: entries with evidence links) --------------------------------------------------


def test_journal_shows_entries_with_evidence_links(
    jason: Person, su: psycopg.Connection, ids: dict[str, int]
) -> None:
    mark = su.execute(
        "INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite)"
        " VALUES ('listing', %s, %s, 'ui', true) RETURNING id",
        (ids["listing"], ids["jason"]),
    ).fetchone()[0]
    first = entry(
        su,
        ids,
        "2026-11-13",
        {
            "likes": [
                {
                    "person_user_id": ids["anna"],
                    "text": "Oakwood Elementary",
                    "evidence": [f"note:{ids['note_a']}", "submission:999999"],
                },
                {
                    "person_user_id": ids["jason"],
                    "text": "The Example Ave home",
                    "evidence": [f"mark:{mark}"],
                },
            ],
            "dislikes": [],
            "signals": [],
            "open_questions": [{"person_user_id": None, "text": "Which boundary?", "evidence": ["bad id"]}],
        },
    )
    week = entry(
        su,
        ids,
        "2026-W46",
        {
            "signals": [
                {"person_user_id": None, "text": "Schools matter", "evidence": [f"entry:{first['entry']}"]}
            ]
        },
        kind="weekly",
    )
    # A failed entry is not in the journal.
    su.execute(
        "INSERT INTO core.journal_entry (kind, period_key, period_start, period_end, state, error)"
        " VALUES ('daily', '2026-11-14', now(), now(), 'failed', 'The cap is reached.')"
    )
    r = jason.get("/api/journal")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["thread_id"] == ids["thread"]
    assert [e["entry_id"] for e in data["entries"]] == [week["entry"], first["entry"]]
    assert data["next_offset"] is None
    daily = data["entries"][1]
    assert daily["kind"] == "daily" and daily["period_key"] == "2026-11-13"
    assert daily["message_id"] == first["message"]
    assert daily["scout_url"] == f"{ORIGIN}/plan/journal?entry={first['entry']}"
    assert daily["profile_changes"] == {
        "added": 2,
        "strengthened": 1,
        "weakened": 0,
        "superseded": 0,
        "conflicts": 0,
    }
    like = daily["likes"][0]
    assert like["person"] == "Anna" and like["text"] == "Oakwood Elementary"
    note_ev, sub_ev = like["evidence"]
    assert note_ev == {
        "id": f"note:{ids['note_a']}",
        "type": "note",
        "record_id": ids["note_a"],
        "label": "Oakwood Elementary is very good",
        "scout_url": f"{ORIGIN}/n/{ids['note_a']}",
    }
    # A record that does not exist has no link.
    assert sub_ev["type"] == "submission" and sub_ev["scout_url"] is None
    mark_ev = daily["likes"][1]["evidence"][0]
    assert mark_ev["type"] == "mark" and mark_ev["scout_url"] == f"{ORIGIN}/l/{ids['listing']}"
    assert mark_ev["label"] == "Favorite: 1234 E Example Ave"
    question = daily["open_questions"][0]
    assert question["person"] == "both"
    assert question["evidence"] == [
        {"id": "bad id", "type": "unknown", "record_id": None, "label": "bad id", "scout_url": None}
    ]
    entry_ev = data["entries"][0]["signals"][0]["evidence"][0]
    assert entry_ev["type"] == "entry"
    assert entry_ev["scout_url"] == f"{ORIGIN}/plan/journal?entry={first['entry']}"
    assert entry_ev["label"] == "Journal 2026-11-13"

    # Pages and the kind filter.
    page = jason.get("/api/journal", limit=1).json()
    assert [e["entry_id"] for e in page["entries"]] == [week["entry"]] and page["next_offset"] == 1
    page = jason.get("/api/journal", limit=1, offset=1).json()
    assert [e["entry_id"] for e in page["entries"]] == [first["entry"]] and page["next_offset"] is None
    only = jason.get("/api/journal", kind="weekly").json()
    assert [e["entry_id"] for e in only["entries"]] == [week["entry"]]


def test_pin_on_a_journal_entry_uses_the_pin_service(
    anna: Person, su: psycopg.Connection, ids: dict[str, int]
) -> None:
    made = entry(
        su,
        ids,
        "2026-11-12",
        {"likes": [{"person_user_id": ids["anna"], "text": "Oakwood Elementary", "evidence": ["note:1"]}]},
    )
    shown = anna.get("/api/journal").json()["entries"][0]
    # The Journal tab sends the message id of the entry and the item text as the title.
    r = anna.post(
        "/api/plan/pins",
        {"message_id": shown["message_id"], "title": shown["likes"][0]["text"], "stance": "likes"},
    )
    assert r.status_code == 201, r.text
    note_id = r.json()["note"]["note_id"]
    row = su.execute(
        "SELECT author_user_id, client, origin, source_message_id, thread_id, title, stance,"
        " pinned_text LIKE '**Scouting journal%%' FROM core.scouting_note WHERE id = %s",
        (note_id,),
    ).fetchone()
    assert row == (
        ids["anna"],
        "scout_chat",
        "pinned_message",
        made["message"],
        ids["thread"],
        "Oakwood Elementary",
        "likes",
        True,
    )
    # The journal thread stays read only for a person.
    assert anna.post(f"/api/threads/{ids['thread']}/messages", {"body": "hello"}).status_code == 409


# Profile: read ----------------------------------------------------------------------------------------


def test_profile_lists_active_items_by_person_and_topic(
    jason: Person, su: psycopg.Connection, ids: dict[str, int]
) -> None:
    a = pref(su, "Oakwood Elementary", person=ids["anna"], evidence=[f"note:{ids['note_a']}"], strength=3)
    b = pref(su, "A large yard", topic="yard", polarity="must", locked=True)
    c = pref(su, "A short commute", person=ids["jason"], topic="commute", polarity="dislikes")
    pref(su, "Old item", status="superseded")
    rejected = pref(su, "Rejected item", status="rejected")
    hidden = pref(su, "Hidden item")
    su.execute(
        "UPDATE core.preference_item SET hidden_at = now(), hidden_by = 'user:1' WHERE id = %s", (hidden,)
    )
    r = jason.get("/api/profile")
    assert r.status_code == 200, r.text
    data = r.json()
    items = data["items"]
    assert {i["preference_id"] for i in items} == {a, b, c}
    # Shared items come first. Then the items of each person.
    assert [i["person"] for i in items] == ["both", "Jason", "Anna"]
    assert {p["name"] for p in data["persons"]} == {"Jason", "Anna"}
    assert {"schools", "yard"} <= {t["key"] for t in data["topics"]}
    one = by_id(items, a)
    assert one == {
        "preference_id": a,
        "person_user_id": ids["anna"],
        "person": "Anna",
        "topic": "schools",
        "topic_label": "Schools",
        "statement": "Oakwood Elementary",
        "polarity": "likes",
        "strength": 3,
        "locked": False,
        "status": "active",
        "source": "journal",
        "journal_entry_id": None,
        "evidence": [
            {
                "id": f"note:{ids['note_a']}",
                "type": "note",
                "record_id": ids["note_a"],
                "label": "Oakwood Elementary is very good",
                "scout_url": f"{ORIGIN}/n/{ids['note_a']}",
            }
        ],
        "first_seen_at": one["first_seen_at"],
        "last_seen_at": one["last_seen_at"],
        "updated_at": one["updated_at"],
        "changed_by": "Scouting journal",
    }
    assert by_id(items, b)["locked"] is True
    assert [i["preference_id"] for i in jason.items("rejected")] == [rejected]
    assert jason.get("/api/profile", state="all").status_code == 422


# Profile: edit, lock, reject, undo (acceptance) ---------------------------------------------------------


def test_edit_changes_the_item_locks_it_and_undo_restores_it(
    jason: Person, anna: Person, su: psycopg.Connection, ids: dict[str, int]
) -> None:
    item = pref(su, "Oakwood Elementary", person=ids["anna"])
    r = jason.patch(
        f"/api/profile/items/{item}",
        {"statement": "  Oakwood   Elementary is the first choice ", "polarity": "must", "strength": 3},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["changed"] is True and out["change_set_id"]
    assert out["item"]["statement"] == "Oakwood Elementary is the first choice"
    assert out["item"]["polarity"] == "must" and out["item"]["strength"] == 3
    # A person edit locks the item, so the journal job cannot replace the text.
    assert out["item"]["locked"] is True
    assert out["item"]["changed_by"] == "Jason"
    rows = audit(su, item)
    assert {r[3] for r in rows} == {"statement", "polarity", "strength", "locked_by_person"}
    assert all(r[0] == f"user:{ids['jason']}" and r[1] == "ui" and r[2] == "update" for r in rows)
    assert {r[6] for r in rows} == {out["change_set_id"]}

    # The same values again change nothing and write no change set.
    r = jason.patch(f"/api/profile/items/{item}", {"polarity": "must"})
    assert r.status_code == 200 and r.json()["changed"] is False and r.json()["change_set_id"] is None

    # The other person can undo the change. Each value and the lock go back.
    r = anna.post(f"/api/profile/changes/{out['change_set_id']}/undo")
    assert r.status_code == 200, r.text
    back = r.json()["items"][0]
    assert back["statement"] == "Oakwood Elementary" and back["polarity"] == "likes"
    assert back["strength"] == 1 and back["locked"] is False
    # A second undo of the same change set is refused.
    assert anna.post(f"/api/profile/changes/{out['change_set_id']}/undo").status_code == 409


def test_edit_refuses_bad_values(jason: Person, su: psycopg.Connection) -> None:
    item = pref(su, "A large yard", topic="yard")
    for body in (
        {},
        {"statement": "x" * 201},
        {"polarity": "loves"},
        {"strength": 4},
        {"strength": 0},
        {"status": "rejected"},
        {"locked_by_person": False},
    ):
        assert jason.patch(f"/api/profile/items/{item}", body).status_code == 422, body
    assert jason.patch(f"/api/profile/items/{item}", {"topic": "no_such_topic"}).status_code == 400
    assert jason.patch(f"/api/profile/items/{item}", {"statement": "   "}).status_code == 400
    assert jason.patch(f"/api/profile/items/{item}", {"person_user_id": 999999}).status_code == 400
    assert jason.patch("/api/profile/items/999999", {"statement": "x"}).status_code == 404
    assert audit(su, item) == []
    assert su.execute("SELECT statement FROM core.preference_item WHERE id = %s", (item,)).fetchone() == (
        "A large yard",
    )


def test_lock_stops_the_journal_job_and_unlock_permits_it(
    jason: Person, su: psycopg.Connection, jdb: dict, ids: dict[str, int]
) -> None:
    made = entry(su, ids, "2026-11-11", {})
    item = pref(su, "A large yard", topic="yard")
    r = jason.post(f"/api/profile/items/{item}/lock")
    assert r.status_code == 200, r.text
    lock_set = r.json()["change_set_id"]
    assert r.json()["item"]["locked"] is True and lock_set
    assert jason.post(f"/api/profile/items/{item}/lock").json()["changed"] is False

    update = pref_store.PreferenceUpdate(
        action="weaken",
        item_id=item,
        person_user_id=None,
        topic="yard",
        statement="A large yard",
        polarity="likes",
        evidence=(f"note:{ids['note_a']}",),
    )

    async def journal_job(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        async with conn.transaction():
            report = await pref_store.apply_updates(
                conn, [update], journal_entry_id=made["entry"], actor=f"journal:{made['entry']}"
            )
        return report.as_dict()

    report = as_role(jdb["worker"], journal_job)
    # The locked item does not change. The job writes one review item.
    assert report["weakened"] == [] and len(report["conflicts"]) == 1
    assert su.execute(
        "SELECT status, strength FROM core.preference_item WHERE id = %s", (item,)
    ).fetchone() == (
        "active",
        1,
    )
    kinds = su.execute("SELECT kind, state FROM ops.review_item").fetchall()
    assert kinds == [("preference_conflict", "open")]

    r = jason.post(f"/api/profile/items/{item}/unlock")
    assert r.status_code == 200 and r.json()["item"]["locked"] is False
    report = as_role(jdb["worker"], journal_job)
    assert report["weakened"] == [item]
    assert su.execute("SELECT status FROM core.preference_item WHERE id = %s", (item,)).fetchone() == (
        "superseded",
    )
    # The item is not active now. A person change is refused.
    assert jason.post(f"/api/profile/items/{item}/lock").status_code == 409
    assert jason.patch(f"/api/profile/items/{item}", {"strength": 2}).status_code == 409


def test_reject_removes_the_item_from_each_reader_and_undo_restores_it(
    anna: Person, su: psycopg.Connection, jdb: dict, ids: dict[str, int]
) -> None:
    item = pref(su, "Near a loud road", topic="noise", polarity="avoid", locked=True)
    r = anna.post(f"/api/profile/items/{item}/reject")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["item"]["status"] == "rejected" and out["change_set_id"]
    assert anna.items() == []
    assert [i["preference_id"] for i in anna.items("rejected")] == [item]
    assert anna.post(f"/api/profile/items/{item}/reject").status_code == 409

    async def readers(conn: psycopg.AsyncConnection) -> tuple[Any, Any, Any]:
        ctx = await plan_tools.preferences(conn, [])
        prof, _ = await pref_tools.preference_profile(conn, ids["anna"], ORIGIN)
        manifest = await agent_manifest.household_preferences(conn)
        return ctx, prof["preferences"], manifest

    assert as_role(jdb["app"], readers) == ([], [], [])

    r = anna.post(f"/api/profile/changes/{out['change_set_id']}/undo")
    assert r.status_code == 200, r.text
    assert r.json()["items"][0]["status"] == "active" and r.json()["items"][0]["locked"] is True
    assert [i["preference_id"] for i in anna.items()] == [item]

    # Restore is the late undo of a reject.
    anna.post(f"/api/profile/items/{item}/reject")
    r = anna.post(f"/api/profile/items/{item}/restore")
    assert r.status_code == 200 and r.json()["item"]["status"] == "active"
    assert anna.post(f"/api/profile/items/{item}/restore").status_code == 409


def test_add_makes_a_locked_person_item_and_undo_hides_it(
    jason: Person, su: psycopg.Connection, jdb: dict, ids: dict[str, int]
) -> None:
    r = jason.post(
        "/api/profile/items",
        {"statement": "A basement for the workshop", "topic": "house_layout", "polarity": "must"},
    )
    assert r.status_code == 201, r.text
    out = r.json()
    item = out["item"]
    assert item["source"] == "person" and item["locked"] is True and item["person"] == "both"
    assert item["strength"] == 2 and item["evidence"] == [] and item["changed_by"] == "Jason"
    assert (
        jason.post("/api/profile/items", {"statement": "x", "topic": "nope", "polarity": "must"}).status_code
        == 400
    )
    r = jason.post(f"/api/profile/changes/{out['change_set_id']}/undo")
    assert r.status_code == 200, r.text
    assert jason.items() == []
    hidden = su.execute(
        "SELECT hidden_at IS NOT NULL FROM core.preference_item WHERE id = %s", (item["preference_id"],)
    ).fetchone()
    assert hidden == (True,)

    async def readers(conn: psycopg.AsyncConnection) -> tuple[Any, Any]:
        return await plan_tools.preferences(conn, []), await agent_manifest.household_preferences(conn)

    # A hidden item is not in the profile of get_scout_context and of the manifest.
    assert as_role(jdb["app"], readers) == ([], [])
    # A hidden item cannot change.
    assert jason.post(f"/api/profile/items/{item['preference_id']}/lock").status_code == 404


def test_undo_refuses_a_change_set_of_another_table(
    jason: Person, su: psycopg.Connection, ids: dict[str, int]
) -> None:
    cs = su.execute(
        "INSERT INTO ops.change_set (actor, origin) VALUES (%s, 'ui') RETURNING id", (f"user:{ids['jason']}",)
    ).fetchone()[0]
    su.execute(
        "INSERT INTO ops.audit_log (actor, channel, table_name, row_id, action, field, old_value, new_value,"
        " change_set_id) VALUES (%s, 'ui', 'core.listing', %s, 'update', 'beds', '4', '5', %s)",
        (f"user:{ids['jason']}", str(ids["listing"]), cs),
    )
    r = jason.post(f"/api/profile/changes/{cs}/undo")
    assert r.status_code == 400, r.text
    assert jason.post("/api/profile/changes/99999999/undo").status_code == 404
    assert su.execute("SELECT undone_at FROM ops.change_set WHERE id = %s", (cs,)).fetchone() == (None,)


# Same values in the UI and in the MCP tools (acceptance) -------------------------------------------------


def test_mcp_tools_return_the_same_values_as_the_ui(
    jason: Person, su: psycopg.Connection, jdb: dict, ids: dict[str, int]
) -> None:
    made = entry(
        su,
        ids,
        "2026-11-10",
        {
            "likes": [
                {
                    "person_user_id": ids["anna"],
                    "text": "Oakwood Elementary",
                    "evidence": [f"note:{ids['note_a']}"],
                }
            ],
            "dislikes": [{"person_user_id": ids["jason"], "text": "Traffic", "evidence": ["note:2"]}],
        },
    )
    entry(su, ids, "2026-W45", {"signals": []}, kind="weekly")
    pref(
        su, "Oakwood Elementary", person=ids["anna"], evidence=[f"note:{ids['note_a']}"], entry=made["entry"]
    )
    pref(su, "A large yard", topic="yard", polarity="must", locked=True, strength=3)
    mine = pref(su, "A short commute", person=ids["jason"], topic="commute")
    pref(su, "Rejected item", status="rejected")

    async def tools(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        prof, more = await pref_tools.preference_profile(conn, ids["jason"], ORIGIN)
        jrn, jmore = await pref_tools.journal(conn, ORIGIN)
        me, _ = await pref_tools.preference_profile(conn, ids["jason"], ORIGIN, person="me")
        other, _ = await pref_tools.preference_profile(conn, ids["jason"], ORIGIN, person="other")
        yard, _ = await pref_tools.preference_profile(conn, ids["jason"], ORIGIN, topics=["yard"])
        weekly, _ = await pref_tools.journal(conn, ORIGIN, kind="weekly")
        return {
            "profile": prof,
            "journal": jrn,
            "more": (more, jmore),
            "me": me,
            "other": other,
            "yard": yard,
            "weekly": weekly,
        }

    got = as_role(jdb["app"], tools)
    ui_items = jason.items()
    ui_entries = jason.get("/api/journal").json()["entries"]
    # JSON text of both sides, so that a different value type also fails.
    assert json.dumps(got["profile"]["preferences"], sort_keys=True) == json.dumps(ui_items, sort_keys=True)
    assert json.dumps(got["journal"]["entries"], sort_keys=True) == json.dumps(ui_entries, sort_keys=True)
    assert len(ui_items) == 3 and len(ui_entries) == 2
    assert got["more"] == (False, False)
    assert got["profile"]["scout_url"] == f"{ORIGIN}/plan/profile"
    assert "data" in got["profile"]["how_to_use"] and "how_to_use" in got["journal"]
    # "me" gives the caller's items and the shared items. "other" gives the items of the other person.
    assert {p["preference_id"] for p in got["me"]["preferences"]} == {mine} | {
        p["preference_id"] for p in ui_items if p["person"] == "both"
    }
    assert [p["person"] for p in got["other"]["preferences"]] == ["Anna"]
    assert [p["topic"] for p in got["yard"]["preferences"]] == ["yard"]
    assert [e["kind"] for e in got["weekly"]["entries"]] == ["weekly"]


# get_scout_context (acceptance: 8 or fewer preferences) ----------------------------------------------------


def test_scout_context_returns_8_or_fewer_preferences(
    su: psycopg.Connection, jdb: dict, ids: dict[str, int]
) -> None:
    for n in range(12):
        pref(su, f"Statement {n}", topic="yard", strength=3)
    school = pref(su, "Oakwood Elementary", person=ids["anna"], topic="schools")
    hidden = pref(su, "Hidden school item", topic="schools", strength=3)
    su.execute(
        "UPDATE core.preference_item SET hidden_at = now(), hidden_by = 'user:1' WHERE id = %s", (hidden,)
    )

    async def go(conn: psycopg.AsyncConnection) -> dict[str, Any]:
        return await plan_tools.scout_context(
            conn, ids["jason"], ORIGIN, area="Millcreek", topics=["schools"]
        )

    result = as_role(jdb["app"], go)
    prefs = result["preferences"]
    assert len(prefs) == 8
    assert prefs[0]["preference_id"] == school and prefs[0]["person"] == "Anna"
    assert all(p["preference_id"] != hidden for p in prefs)


# Candidate manifest (acceptance: household_preferences) ----------------------------------------------------


def _preference_validator() -> Draft202012Validator:
    schema = json.loads(CONTRACT.read_text(encoding="utf-8"))
    prop = schema["properties"]["household_preferences"]
    return Draft202012Validator({**prop, "$defs": schema["$defs"]})


def test_candidate_manifest_carries_household_preferences(
    su: psycopg.Connection, jdb: dict, ids: dict[str, int]
) -> None:
    """The manifest route of AG-5 (scout/api/agent_manifest.py) reads the profile of this package."""
    strong = pref(su, "A large yard", topic="yard", polarity="must", locked=True, strength=3)
    for n in range(25):
        pref(su, f"Statement {n}", person=ids["anna"] if n % 2 else None, strength=1 + n % 2)
    pref(su, "Rejected item", status="rejected", strength=3)
    hidden = pref(su, "Hidden item", strength=3)
    su.execute(
        "UPDATE core.preference_item SET hidden_at = now(), hidden_by = 'user:1' WHERE id = %s", (hidden,)
    )

    async def go(conn: psycopg.AsyncConnection) -> Any:
        return await agent_manifest.household_preferences(conn)

    prefs = as_role(jdb["app"], go)
    assert len(prefs) == 20
    assert list(_preference_validator().iter_errors(prefs)) == []
    assert prefs[0]["id"] == strong
    assert [p["strength"] for p in prefs] == sorted((p["strength"] for p in prefs), reverse=True)
    assert set(prefs[0]) == {"id", "person_user_id", "topic", "statement", "polarity", "strength"}
    assert all(p["statement"] not in ("Rejected item", "Hidden item") for p in prefs)

    # A reject in the Profile tab removes the item from the next manifest.
    async def reject(conn: psycopg.AsyncConnection) -> Any:
        await profile.reject_item(conn, ids["jason"], strong)
        return await agent_manifest.household_preferences(conn)

    assert all(p["id"] != strong for p in as_role(jdb["app"], reject))


# Criterion suggestion (acceptance: never changes core.photo_criterion) --------------------------------------


def test_criterion_suggestion_never_changes_photo_criteria(
    jason: Person, su: psycopg.Connection, ids: dict[str, int]
) -> None:
    su.execute(
        "INSERT INTO core.saved_search (user_id, name, filters, created_via)"
        " VALUES (%s, 'Millcreek homes', '{}', 'ui')"
        " ON CONFLICT DO NOTHING",
        (ids["jason"],),
    )
    sid = su.execute("SELECT id FROM core.saved_search ORDER BY id LIMIT 1").fetchone()[0]
    item = pref(su, "A basement for the workshop", topic="house_layout", polarity="must")

    def criteria_state() -> tuple[Any, Any]:
        rows = su.execute("SELECT to_jsonb(c) FROM core.photo_criterion c ORDER BY id").fetchall()
        versions = su.execute(
            "SELECT saved_search_id, version FROM core.criteria_version ORDER BY 1"
        ).fetchall()
        return rows, versions

    before = criteria_state()
    r = jason.post(
        f"/api/profile/items/{item}/criterion-suggestion",
        {"saved_search_id": sid, "where_visible": "interior"},
    )
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["created"] is True
    row = su.execute(
        "SELECT kind, state, refs FROM ops.review_item WHERE id = %s", (out["review_item_id"],)
    ).fetchone()
    assert row[0] == "criterion_suggestion" and row[1] == "open"
    refs = row[2]
    assert refs["saved_search_id"] == sid and refs["action"] == "add"
    assert refs["preference_item_id"] == item
    assert refs["criterion"]["label"] == "A basement for the workshop"
    assert refs["criterion"]["importance"] == "must" and refs["criterion"]["where_visible"] == "interior"
    # The suggestion is a review item only. The criteria and their versions do not change.
    assert criteria_state() == before
    assert su.execute("SELECT count(*) FROM core.photo_criterion").fetchone() == (0,)
    # The same suggestion again adds no second review item.
    r = jason.post(
        f"/api/profile/items/{item}/criterion-suggestion",
        {"saved_search_id": sid, "where_visible": "interior"},
    )
    assert r.status_code == 200 and r.json() == {"review_item_id": out["review_item_id"], "created": False}
    assert su.execute("SELECT count(*) FROM ops.review_item").fetchone() == (1,)
    # Bad input.
    assert (
        jason.post(
            f"/api/profile/items/{item}/criterion-suggestion",
            {"saved_search_id": 99999999, "where_visible": "interior"},
        ).status_code
        == 404
    )
    assert (
        jason.post(
            f"/api/profile/items/{item}/criterion-suggestion",
            {"saved_search_id": sid, "where_visible": "sky"},
        ).status_code
        == 422
    )
    # A reject of the review item also leaves the criteria as they are.
    assert jason.post(f"/api/review/{out['review_item_id']}/reject").status_code == 200
    assert criteria_state() == before
