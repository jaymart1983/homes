"""AUD-01 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The module makes its own database, so that its rows do not change the counts of the P0-06 tests.

Covered checks (PLAN.md section 13.4, row AUD-01):
- An explorer edit writes an audit row and a lock. The next pull keeps the value. Undo restores it.
- A hidden row stays hidden.
- Recent changes lists change sets with actor and undo.
- The review list shows open items with accept and reject.
- Accept of a fixture item applies it as one change set with the actor user:<id>.
- The "AI added" flag is on AI rows and AI change sets.
"""

from __future__ import annotations

import asyncio
import base64
import os
import secrets
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from scout.core import changesets, review
from tests.app.conftest import ORIGIN, PASSWORD, ROLE_PASSWORD, apply_migrations, make_env, make_user

AREA_SEED = Path(__file__).resolve().parents[2] / "db" / "seeds" / "areas.sql"
FIXTURE_HANDLER = "aud01_fixture"

SEED_SQL = """
INSERT INTO core.source (slug, name, kind) VALUES ('aud01-test', 'AUD-01 test connector', 'api');
INSERT INTO core.listing (address_line, city, state, postal_code, county, address_key, geom, status,
                          list_price, beds, baths, sqft, property_type, source_id, created_by, updated_by)
SELECT g || ' Audit St', 'Boise', 'ID', '83702', 'Ada', g || ' audit st 83702',
       ST_SetSRID(ST_MakePoint(-116.2 + g * 0.0001, 43.6 + g * 0.0001), 4326)::geography,
       'active', 400000 + g * 1000, 3, 2.0, 1800, 'single_family',
       (SELECT id FROM core.source WHERE slug = 'aud01-test'), 'connector:aud01-test', 'connector:aud01-test'
  FROM generate_series(1, 20) g;
"""


def _skip_without_db() -> str:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    return url


@pytest.fixture(scope="module")
def aud_db() -> Iterator[dict[str, Any]]:
    """Make a new database with all migrations, the area seed and 20 test listings."""
    url = _skip_without_db()
    name = "aud01_" + secrets.token_hex(4)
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
            conn.execute(AREA_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
            conn.execute(SEED_SQL)  # type: ignore[arg-type]
        yield {
            "dsn": dsn,
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def aud_settings(aud_db: dict) -> Settings:
    return load_settings(
        make_env(
            SCOUT_DB_HOST=aud_db["host"], SCOUT_DB_PORT=str(aud_db["port"]), SCOUT_DB_NAME=aud_db["name"]
        )
    )


@pytest.fixture
def su(aud_db: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(aud_db["dsn"], autocommit=True) as conn:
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


def _person(settings: Settings, dsn: str, role: str) -> Iterator[Person]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        username = make_user(conn, role)
        row = conn.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()
        assert row
    with TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        _login(c, username)
        yield Person(c, int(row[0]))


@pytest.fixture(scope="module")
def owner(aud_settings: Settings, aud_db: dict) -> Iterator[Person]:
    yield from _person(aud_settings, aud_db["dsn"], "admin")


@pytest.fixture(scope="module")
def wife(aud_settings: Settings, aud_db: dict) -> Iterator[Person]:
    yield from _person(aud_settings, aud_db["dsn"], "member")


def _role_dsn(aud_db: dict, role: str) -> str:
    return make_conninfo(
        host=aud_db["host"], port=aud_db["port"], dbname=aud_db["name"], user=role, password=ROLE_PASSWORD
    )


def _arun(dsn: str, fn: Any) -> Any:
    """Run fn(conn) with an async connection of one role."""

    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            return await fn(conn)

    return asyncio.run(main())


def _listing(su: psycopg.Connection, n: int) -> dict[str, Any]:
    row = su.execute(
        "SELECT id, list_price, beds, status, locked_fields, field_source, hidden_at, updated_by"
        " FROM core.listing WHERE address_key = %s",
        (f"{n} audit st 83702",),
    ).fetchone()
    assert row
    keys = ("id", "list_price", "beds", "status", "locked_fields", "field_source", "hidden_at", "updated_by")
    return dict(zip(keys, row, strict=True))


# Explorer edit, audit, lock, undo ---------------------------------------------------------------


def test_edit_writes_audit_row_and_lock_and_undo_restores(owner: Person, su: psycopg.Connection) -> None:
    before = _listing(su, 1)
    r = owner.post(
        "/api/explorer/tables/core/listing/edit",
        {
            "key": {"id": before["id"]},
            "values": {"list_price": 455000},
            "expected": {"list_price": before["list_price"]},
        },
    )
    assert r.status_code == 200, r.text
    cs_id = r.json()["change_set_id"]
    assert r.json()["changed"] == ["list_price"]

    after = _listing(su, 1)
    assert after["list_price"] == 455000
    assert "list_price" in after["locked_fields"]
    user_source = su.execute("SELECT id FROM core.source WHERE slug = 'user'").fetchone()
    assert user_source and after["field_source"]["list_price"] == user_source[0]
    assert after["updated_by"] == f"user:{owner.id}"

    cs = su.execute("SELECT actor, origin, undone_at FROM ops.change_set WHERE id = %s", (cs_id,)).fetchone()
    assert cs == (f"user:{owner.id}", "explorer", None)
    audit = su.execute(
        "SELECT actor, channel, table_name, row_id, action, field, old_value, new_value FROM ops.audit_log"
        " WHERE change_set_id = %s ORDER BY id",
        (cs_id,),
    ).fetchall()
    data_rows = [a for a in audit if a[5] == "list_price"]
    assert len(data_rows) == 1
    assert data_rows[0] == (
        f"user:{owner.id}",
        "explorer",
        "core.listing",
        str(before["id"]),
        "update",
        "list_price",
        before["list_price"],
        455000,
    )
    assert {a[5] for a in audit} == {"list_price", "locked_fields", "field_source"}

    # Undo restores the old value, removes the lock and restores the field source.
    r = owner.post(f"/api/changes/{cs_id}/undo")
    assert r.status_code == 200, r.text
    assert r.json()["restored"] == 1
    undone = _listing(su, 1)
    assert undone["list_price"] == before["list_price"]
    assert undone["locked_fields"] == before["locked_fields"]
    assert undone["field_source"] == before["field_source"]
    cs = su.execute(
        "SELECT undone_at IS NOT NULL, undone_by FROM ops.change_set WHERE id = %s", (cs_id,)
    ).fetchone()
    assert cs == (True, f"user:{owner.id}")
    n_undo = su.execute(
        "SELECT count(*) FROM ops.audit_log WHERE change_set_id = %s AND action = 'undo'", (cs_id,)
    ).fetchone()
    assert n_undo and n_undo[0] >= 1

    # A second undo is refused.
    assert owner.post(f"/api/changes/{cs_id}/undo").status_code == 409


def test_next_pull_keeps_the_locked_value(owner: Person, su: psycopg.Connection) -> None:
    """The area seed is a loader that honors locked_fields. A second load is the next pull."""
    area = su.execute("SELECT id, name, collect FROM core.area WHERE slug = 'ut-lehi'").fetchone()
    assert area, "The area seed has no row ut-lehi."
    area_id, old_name, old_collect = area
    r = owner.post(
        "/api/explorer/tables/core/area/edit", {"key": {"id": area_id}, "values": {"name": "Lehi (ours)"}}
    )
    assert r.status_code == 200, r.text
    # Another column is not locked. The pull replaces it.
    su.execute("UPDATE core.area SET collect = NOT collect WHERE id = %s", (area_id,))

    su.execute(AREA_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]

    row = su.execute(
        "SELECT name, collect, locked_fields FROM core.area WHERE id = %s", (area_id,)
    ).fetchone()
    assert row
    assert row[0] == "Lehi (ours)", "The pull replaced a locked value."
    assert row[1] == old_collect, "The pull did not update an unlocked value."
    assert "name" in row[2]

    # Undo restores the old name and removes the lock. The next pull then owns the column again.
    assert owner.post(f"/api/changes/{r.json()['change_set_id']}/undo").status_code == 200
    row = su.execute("SELECT name, locked_fields FROM core.area WHERE id = %s", (area_id,)).fetchone()
    assert row and row[0] == old_name and "name" not in row[1]


def test_hidden_row_stays_hidden(owner: Person, su: psycopg.Connection) -> None:
    lst = _listing(su, 2)
    geo_before = owner.get("/api/listings.geojson").json()
    assert any(f["id"] == lst["id"] for f in geo_before["features"])

    r = owner.post("/api/explorer/tables/core/listing/hide", {"key": {"id": lst["id"]}})
    assert r.status_code == 200, r.text
    hide_cs = r.json()["change_set_id"]
    assert hide_cs is not None
    assert _listing(su, 2)["hidden_at"] is not None
    assert all(f["id"] != lst["id"] for f in owner.get("/api/listings.geojson").json()["features"])
    assert owner.get(f"/api/listings/{lst['id']}").status_code == 404

    # A pull updates last_seen_at and the price of a hidden row. It never clears hidden_at.
    su.execute(
        "UPDATE core.listing SET last_seen_at = now(), list_price = list_price + 1 WHERE id = %s",
        (lst["id"],),
    )
    assert _listing(su, 2)["hidden_at"] is not None
    # A hidden area stays hidden after the next load of the area seed.
    area = su.execute("SELECT id FROM core.area WHERE slug = 'id-eagle'").fetchone()
    assert area
    assert owner.post("/api/explorer/tables/core/area/hide", {"key": {"id": area[0]}}).status_code == 200
    su.execute(AREA_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
    hidden = su.execute(
        "SELECT hidden_at IS NOT NULL, hidden_by FROM core.area WHERE id = %s", (area[0],)
    ).fetchone()
    assert hidden == (True, f"user:{owner.id}")

    # A second hide changes nothing and makes no change set.
    r = owner.post("/api/explorer/tables/core/listing/hide", {"key": {"id": lst["id"]}})
    assert r.status_code == 200 and r.json()["change_set_id"] is None

    # Undo of the hide shows the row again.
    assert owner.post(f"/api/changes/{hide_cs}/undo").status_code == 200
    assert _listing(su, 2)["hidden_at"] is None


def test_stale_expected_value_gives_409(owner: Person, su: psycopg.Connection) -> None:
    lst = _listing(su, 3)
    r = owner.post(
        "/api/explorer/tables/core/listing/edit",
        {"key": {"id": lst["id"]}, "values": {"beds": 5}, "expected": {"beds": lst["beds"] + 1}},
    )
    assert r.status_code == 409
    assert "changed after you opened it" in r.json()["detail"]
    assert _listing(su, 3)["beds"] == lst["beds"]


def test_expected_value_with_a_portal_image_url_uses_the_defang_form(
    owner: Person, su: psycopg.Connection
) -> None:
    """The explorer shows the defang form (E-9). The client sends that form back as expected."""
    lst = _listing(su, 14)
    photo = "https://ssl.cdn-redfin.com/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg"
    stored = f"Photo: {photo}"
    su.execute("UPDATE core.listing SET status_detail = %s WHERE id = %s", (stored, lst["id"]))
    r = owner.get("/api/explorer/tables/core/listing/rows", f=f"id:eq:{lst['id']}", limit=1)
    assert r.status_code == 200, r.text
    shown = r.json()["rows"][0]["status_detail"]
    assert shown != stored and "cdn-redfin.com" not in shown and "[.]" in shown

    path = "/api/explorer/tables/core/listing/edit"
    # An edit of another column with the shown portal text as expected.
    r = owner.post(
        path,
        {
            "key": {"id": lst["id"]},
            "values": {"beds": 4},
            "expected": {"status_detail": shown, "beds": lst["beds"]},
        },
    )
    assert r.status_code == 200, r.text
    # A client that sends the stored form also matches.
    r = owner.post(
        path, {"key": {"id": lst["id"]}, "values": {"beds": 5}, "expected": {"status_detail": stored}}
    )
    assert r.status_code == 200, r.text
    # A different portal URL is a conflict.
    other = shown.replace("12345678", "87654321")
    r = owner.post(
        path,
        {"key": {"id": lst["id"]}, "values": {"status_detail": "x"}, "expected": {"status_detail": other}},
    )
    assert r.status_code == 409 and "status_detail" in r.json()["detail"]
    # The edit of the cell itself with the shown form as expected.
    r = owner.post(
        path,
        {
            "key": {"id": lst["id"]},
            "values": {"status_detail": "No photo"},
            "expected": {"status_detail": shown},
        },
    )
    assert r.status_code == 200, r.text
    row = su.execute("SELECT status_detail, beds FROM core.listing WHERE id = %s", (lst["id"],)).fetchone()
    assert row == ("No photo", 5)


def test_undo_stops_when_a_later_change_replaced_the_value(owner: Person, su: psycopg.Connection) -> None:
    lst = _listing(su, 4)
    path = "/api/explorer/tables/core/listing/edit"
    first = owner.post(path, {"key": {"id": lst["id"]}, "values": {"beds": 4}}).json()["change_set_id"]
    second = owner.post(path, {"key": {"id": lst["id"]}, "values": {"beds": 6}}).json()["change_set_id"]
    other = owner.post(path, {"key": {"id": lst["id"]}, "values": {"status": "pending"}}).json()[
        "change_set_id"
    ]

    r = owner.post(f"/api/changes/{first}/undo")
    assert r.status_code == 409 and "core.listing.beds" in r.json()["detail"]
    assert _listing(su, 4)["beds"] == 6

    # The undo of a change of another column does not depend on the beds changes.
    assert owner.post(f"/api/changes/{other}/undo").status_code == 200
    assert owner.post(f"/api/changes/{second}/undo").status_code == 200
    assert owner.post(f"/api/changes/{first}/undo").status_code == 200
    row = _listing(su, 4)
    assert row["beds"] == lst["beds"] and row["status"] == lst["status"]
    assert row["locked_fields"] == lst["locked_fields"]


def test_edit_refusals(owner: Person, wife: Person, su: psycopg.Connection) -> None:
    lst = _listing(su, 5)
    path = "/api/explorer/tables/core/listing/edit"
    # Provenance, key and geometry columns.
    for values in ({"locked_fields": []}, {"created_by": "user:1"}, {"id": 99999}, {"geom": "POINT(0 0)"}):
        r = owner.post(path, {"key": {"id": lst["id"]}, "values": values})
        assert r.status_code == 400, (values, r.text)
    # A bad value gives 400 and no change set.
    count_before = su.execute("SELECT count(*) FROM ops.change_set").fetchone()
    for values in ({"status": "flying"}, {"beds": "many"}, {"list_price": -5}):
        r = owner.post(path, {"key": {"id": lst["id"]}, "values": values})
        assert r.status_code == 400, (values, r.text)
    assert su.execute("SELECT count(*) FROM ops.change_set").fetchone() == count_before
    # A wrong key.
    assert owner.post(path, {"key": {"uid": 1}, "values": {"beds": 1}}).status_code == 400
    assert owner.post(path, {"key": {"id": 987654}, "values": {"beds": 1}}).status_code == 404
    # The schemas raw, jobs and ops are read-only. The schema auth is not visible.
    assert (
        owner.post(
            "/api/explorer/tables/ops/setting/edit", {"key": {"key": "x"}, "values": {"value": 1}}
        ).status_code
        == 400
    )
    assert (
        owner.post(
            "/api/explorer/tables/raw/record/edit", {"key": {"id": 1}, "values": {"entity_id": 1}}
        ).status_code
        == 400
    )
    assert (
        owner.post(
            "/api/explorer/tables/auth/app_user/edit", {"key": {"id": 1}, "values": {"role": "admin"}}
        ).status_code
        == 404
    )
    assert (
        owner.post(
            "/api/explorer/tables/core/submission/edit", {"key": {"id": 1}, "values": {"state": "applied"}}
        ).status_code
        == 400
    )

    # Marks belong to one person. The other person cannot edit them.
    su.execute(
        "INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite)"
        " VALUES ('listing', %s, %s, 'ui', true)",
        (lst["id"], owner.id),
    )
    note = su.execute("SELECT id FROM core.note WHERE author_user_id = %s", (owner.id,)).fetchone()
    assert note
    r = wife.post(
        "/api/explorer/tables/core/note/edit", {"key": {"id": note[0]}, "values": {"is_favorite": False}}
    )
    assert r.status_code == 400 and "other person" in r.json()["detail"]
    r = owner.post(
        "/api/explorer/tables/core/note/edit", {"key": {"id": note[0]}, "values": {"is_favorite": False}}
    )
    assert r.status_code == 200, r.text

    # A change needs the CSRF token.
    r = owner.c.post(path, json={"key": {"id": lst["id"]}, "values": {"beds": 1}})
    assert r.status_code == 403


def test_other_persons_saved_search_and_scouting_note_are_refused(
    owner: Person, wife: Person, su: psycopg.Connection
) -> None:
    """Each core row with a person column (a foreign key to auth.app_user) belongs to that person."""
    row = su.execute(
        "INSERT INTO core.saved_search (user_id, name, filters, notify, created_via)"
        " VALUES (%s, 'Admin search', '{}', 'push', 'ui') RETURNING id",
        (owner.id,),
    ).fetchone()
    assert row
    search_id = row[0]
    row = su.execute(
        "INSERT INTO core.scouting_note (author_user_id, client, origin, title, body)"
        " VALUES (%s, 'ui', 'typed', 'Admin note', 'Body of the admin') RETURNING id",
        (owner.id,),
    ).fetchone()
    assert row
    note_id = row[0]
    count_before = su.execute("SELECT count(*) FROM ops.change_set").fetchone()

    search_path = "/api/explorer/tables/core/saved_search"
    note_path = "/api/explorer/tables/core/scouting_note"
    for path, values in (
        (search_path, {"user_id": wife.id}),
        (search_path, {"name": "Taken"}),
        (search_path, {"notify": "none"}),
        (note_path, {"title": "Changed"}),
        (note_path, {"body": "Changed"}),
        (note_path, {"status": "archived"}),
    ):
        key = {"id": search_id if path == search_path else note_id}
        r = wife.post(path + "/edit", {"key": key, "values": values})
        assert r.status_code == 400, (path, values, r.text)
        if "user_id" not in values:
            assert "other person" in r.json()["detail"], (path, values, r.text)
    for path, key_id in ((search_path, search_id), (note_path, note_id)):
        r = wife.post(path + "/hide", {"key": {"id": key_id}})
        assert r.status_code == 400 and "other person" in r.json()["detail"], (path, r.text)

    # The person column never changes, also for the owner of the row.
    r = owner.post(search_path + "/edit", {"key": {"id": search_id}, "values": {"user_id": wife.id}})
    assert r.status_code == 400 and "person" in r.json()["detail"], r.text
    r = owner.post(note_path + "/edit", {"key": {"id": note_id}, "values": {"author_user_id": wife.id}})
    assert r.status_code == 400, r.text

    assert su.execute("SELECT count(*) FROM ops.change_set").fetchone() == count_before
    assert su.execute(
        "SELECT user_id, name, notify FROM core.saved_search WHERE id = %s", (search_id,)
    ).fetchone() == (owner.id, "Admin search", "push")
    assert su.execute(
        "SELECT author_user_id, title, body, status FROM core.scouting_note WHERE id = %s", (note_id,)
    ).fetchone() == (owner.id, "Admin note", "Body of the admin", "active")

    # edit-info names the person column and marks it as not editable.
    info = wife.get(search_path + "/edit-info").json()
    assert info["owner_column"] == "user_id"
    assert not info["columns"]["user_id"]["editable"]
    info = wife.get(note_path + "/edit-info").json()
    assert info["owner_column"] == "author_user_id"
    assert not info["columns"]["author_user_id"]["editable"]

    # The owner of the row can edit it.
    r = owner.post(search_path + "/edit", {"key": {"id": search_id}, "values": {"notify": "none"}})
    assert r.status_code == 200, r.text
    r = owner.post(note_path + "/edit", {"key": {"id": note_id}, "values": {"title": "Admin note 2"}})
    assert r.status_code == 200, r.text


def test_undo_of_the_other_persons_change_set_gives_403(
    owner: Person, wife: Person, su: psycopg.Connection
) -> None:
    lst = _listing(su, 12)
    row = su.execute(
        "INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite)"
        " VALUES ('listing', %s, %s, 'ui', true) RETURNING id",
        (lst["id"], owner.id),
    ).fetchone()
    assert row
    note_id = row[0]
    r = owner.post(
        "/api/explorer/tables/core/note/edit", {"key": {"id": note_id}, "values": {"is_favorite": False}}
    )
    assert r.status_code == 200, r.text
    cs_id = r.json()["change_set_id"]

    r = wife.post(f"/api/changes/{cs_id}/undo")
    assert r.status_code == 403, r.text
    assert r.json()["detail"] == "This change set changes the other person's marks."
    assert su.execute("SELECT is_favorite FROM core.note WHERE id = %s", (note_id,)).fetchone() == (False,)
    assert su.execute("SELECT undone_at FROM ops.change_set WHERE id = %s", (cs_id,)).fetchone() == (None,)

    # A change set on shared rows (no person column) stays open to each person.
    r = owner.post(
        "/api/explorer/tables/core/listing/edit", {"key": {"id": lst["id"]}, "values": {"beds": 5}}
    )
    assert r.status_code == 200, r.text
    shared_cs = r.json()["change_set_id"]
    assert wife.post(f"/api/changes/{shared_cs}/undo").status_code == 200

    # The owner of the row can undo the change set.
    r = owner.post(f"/api/changes/{cs_id}/undo")
    assert r.status_code == 200, r.text
    assert su.execute("SELECT is_favorite FROM core.note WHERE id = %s", (note_id,)).fetchone() == (True,)


def test_edit_info_lists_choices_and_editable_columns(owner: Person) -> None:
    r = owner.get("/api/explorer/tables/core/listing/edit-info")
    assert r.status_code == 200, r.text
    info = r.json()
    assert info["editable"] and info["can_hide"]
    cols = info["columns"]
    assert cols["status"]["editable"]
    assert {"active", "pending", "sold", "unknown"} <= set(cols["status"]["choices"])
    assert "single_family" in cols["property_type"]["choices"]
    assert (
        not cols["id"]["editable"] and not cols["locked_fields"]["editable"] and not cols["geom"]["editable"]
    )
    assert cols["list_price"]["editable"] and cols["list_price"]["choices"] is None
    ops = owner.get("/api/explorer/tables/ops/audit_log/edit-info").json()
    assert not ops["editable"] and "read-only" in ops["reason"]


# Recent changes ---------------------------------------------------------------------------------


def test_recent_changes_lists_change_sets_with_actor_and_undo(owner: Person, su: psycopg.Connection) -> None:
    lst = _listing(su, 6)
    cs_id = owner.post(
        "/api/explorer/tables/core/listing/edit", {"key": {"id": lst["id"]}, "values": {"beds": 2}}
    ).json()["change_set_id"]
    r = owner.get("/api/changes", limit=10)
    assert r.status_code == 200, r.text
    sets = r.json()["change_sets"]
    top = sets[0]
    assert top["id"] == cs_id
    assert top["actor"] == f"user:{owner.id}" and top["actor_label"]
    assert top["origin"] == "explorer" and top["tables"] == ["core.listing"]
    assert top["change_count"] == 1 and top["can_undo"] and not top["ai"]
    detail = owner.get(f"/api/changes/{cs_id}").json()
    assert any(c["field"] == "beds" and c["new_value"] == 2 for c in detail["changes"])
    hist = owner.get("/api/changes/row", table="core.listing", row_id=str(lst["id"])).json()["changes"]
    assert hist[0]["change_set_id"] == cs_id

    assert owner.post(f"/api/changes/{cs_id}/undo").status_code == 200
    top = owner.get("/api/changes", limit=10).json()["change_sets"][0]
    assert top["undone_at"] is not None and not top["can_undo"] and top["undone_by_label"]
    # Paging.
    page = owner.get("/api/changes", limit=1).json()
    assert len(page["change_sets"]) == 1 and page["next_before"] == page["change_sets"][0]["id"]


def test_changes_need_a_session(aud_settings: Settings) -> None:
    with TestClient(create_app(aud_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        for method, path in (
            ("GET", "/api/changes"),
            ("GET", "/api/changes/1"),
            ("POST", "/api/changes/1/undo"),
            ("GET", "/api/review"),
            ("POST", "/api/review/1/accept"),
            ("POST", "/api/review/1/reject"),
            ("GET", "/api/explorer/tables/core/listing/edit-info"),
            ("POST", "/api/explorer/tables/core/listing/edit"),
            ("POST", "/api/explorer/tables/core/listing/hide"),
        ):
            assert c.request(method, path).status_code == 401, path


# AI rows ----------------------------------------------------------------------------------------


def test_ai_insert_has_ai_mark_and_undo_hides_the_row(
    owner: Person, aud_db: dict, su: psycopg.Connection
) -> None:
    actor = f"ai:{owner.id}:claude"

    async def add_place(conn: psycopg.AsyncConnection) -> tuple[int | None, dict]:
        cs = await changesets.apply(
            conn,
            actor,
            "parser",
            [
                changesets.Insert(
                    "core.place",
                    {
                        "category": "coffee",
                        "name": "AUD-01 Test Coffee",
                        "geom": "SRID=4326;POINT(-111.89 40.76)",
                        "review_state": "unreviewed",
                    },
                )
            ],
            route="test.add_place",
        )
        return cs.id, {}

    cs_id, _ = _arun(_role_dsn(aud_db, "scout_app"), add_place)
    place = su.execute(
        "SELECT id, created_by, source_id, review_state FROM core.place WHERE name = 'AUD-01 Test Coffee'"
    ).fetchone()
    assert place
    claude_src = su.execute("SELECT id FROM core.source WHERE slug = 'ai-claude'").fetchone()
    assert claude_src and place[1] == actor and place[2] == claude_src[0] and place[3] == "unreviewed"

    # The explorer rows carry created_by. The web grid shows the "AI added" mark from it.
    rows = owner.get("/api/explorer/tables/core/place/rows", f=f"id:eq:{place[0]}").json()["rows"]
    assert rows[0]["created_by"].startswith("ai:")
    top = owner.get("/api/changes", limit=5).json()["change_sets"][0]
    assert top["id"] == cs_id and top["ai"] and top["actor_label"].startswith("Claude for ")

    # Undo of an added row hides the row.
    assert owner.post(f"/api/changes/{cs_id}/undo").status_code == 200
    hidden = su.execute("SELECT hidden_at IS NOT NULL FROM core.place WHERE id = %s", (place[0],)).fetchone()
    assert hidden == (True,)


# Review list ------------------------------------------------------------------------------------


@pytest.fixture
def fixture_handler() -> Iterator[list[tuple[int, str]]]:
    calls: list[tuple[int, str]] = []

    async def apply(cs: changesets.ChangeSet, item: review.ReviewItem, choice: str) -> None:
        calls.append((item.id, choice))
        await cs.update("core.listing", {"id": item.refs["listing_id"]}, {"list_price": item.refs["price"]})

    review.register_handler(
        FIXTURE_HANDLER,
        review.ReviewHandler(
            apply=apply, choices=(review.ACCEPT, review.Choice("accept_other", "Accept another way"))
        ),
    )
    try:
        yield calls
    finally:
        review.unregister_handler(FIXTURE_HANDLER)


def _add_item(aud_db: dict, kind: str, summary: str, refs: dict) -> int:
    async def add(conn: psycopg.AsyncConnection) -> int:
        return await review.create(conn, kind, summary, refs)

    return _arun(_role_dsn(aud_db, "scout_app"), add)


def test_review_list_accept_applies_one_change_set(
    owner: Person, aud_db: dict, su: psycopg.Connection, fixture_handler: list
) -> None:
    lst = _listing(su, 7)
    item_id = _add_item(
        aud_db,
        "important_change",
        "Price of 7 Audit St: 407,000 USD to 399,000 USD.",
        {"handler": FIXTURE_HANDLER, "listing_id": lst["id"], "price": 399000},
    )
    items = owner.get("/api/review").json()["items"]
    item = next(i for i in items if i["id"] == item_id)
    assert item["state"] == "open" and item["has_handler"]
    assert [c["id"] for c in item["choices"]] == ["accept", "accept_other"]

    assert owner.post(f"/api/review/{item_id}/accept", {"choice": "nope"}).status_code == 400
    r = owner.post(f"/api/review/{item_id}/accept", {"choice": "accept"})
    assert r.status_code == 200, r.text
    cs_id = r.json()["change_set_id"]
    assert fixture_handler == [(item_id, "accept")]

    cs = su.execute("SELECT actor, origin FROM ops.change_set WHERE id = %s", (cs_id,)).fetchone()
    assert cs == (f"user:{owner.id}", "ui")
    assert _listing(su, 7)["list_price"] == 399000
    n = su.execute(
        "SELECT count(DISTINCT change_set_id) FROM ops.audit_log"
        " WHERE table_name = 'core.listing' AND row_id = %s",
        (str(lst["id"]),),
    ).fetchone()
    assert n == (1,)
    state = su.execute(
        "SELECT state, decided_by, refs->>'change_set_id' FROM ops.review_item WHERE id = %s", (item_id,)
    ).fetchone()
    assert state == ("accepted", f"user:{owner.id}", str(cs_id))
    assert all(i["id"] != item_id for i in owner.get("/api/review").json()["items"])
    assert any(i["id"] == item_id for i in owner.get("/api/review", state="accepted").json()["items"])

    # A second decision is refused. Undo of the accept restores the price.
    assert owner.post(f"/api/review/{item_id}/accept").status_code == 409
    assert owner.post(f"/api/review/{item_id}/reject").status_code == 409
    assert owner.post(f"/api/changes/{cs_id}/undo").status_code == 200
    assert _listing(su, 7)["list_price"] == lst["list_price"]


def test_review_reject_and_missing_handler(
    owner: Person, aud_db: dict, su: psycopg.Connection, fixture_handler: list
) -> None:
    lst = _listing(su, 8)
    item_id = _add_item(
        aud_db,
        "conflict",
        "Fixture conflict.",
        {"handler": FIXTURE_HANDLER, "listing_id": lst["id"], "price": 1},
    )
    r = owner.post(f"/api/review/{item_id}/reject")
    assert r.status_code == 200 and r.json()["state"] == "rejected"
    assert fixture_handler == []
    assert _listing(su, 8)["list_price"] == lst["list_price"]

    lone = _add_item(aud_db, "needs_research", "Research 8 Audit St.", {"handler": "no_such_handler"})
    item = next(i for i in owner.get("/api/review").json()["items"] if i["id"] == lone)
    assert not item["has_handler"] and item["choices"] == []
    assert owner.post(f"/api/review/{lone}/accept").status_code == 409
    assert owner.post(f"/api/review/{lone}/reject").status_code == 200
    assert owner.post("/api/review/99999999/accept").status_code == 404


def test_handler_error_rolls_back_the_accept(owner: Person, aud_db: dict, su: psycopg.Connection) -> None:
    async def apply(cs: changesets.ChangeSet, item: review.ReviewItem, choice: str) -> None:
        await cs.update("core.listing", {"id": item.refs["listing_id"]}, {"beds": 9})
        await cs.update("core.listing", {"id": item.refs["listing_id"]}, {"list_price": -1})

    review.register_handler("aud01_broken", review.ReviewHandler(apply=apply))
    try:
        lst = _listing(su, 9)
        item_id = _add_item(
            aud_db, "conflict", "Broken fixture.", {"handler": "aud01_broken", "listing_id": lst["id"]}
        )
        r = owner.post(f"/api/review/{item_id}/accept")
        assert r.status_code == 409
        assert _listing(su, 9)["beds"] == lst["beds"]
        state = su.execute("SELECT state FROM ops.review_item WHERE id = %s", (item_id,)).fetchone()
        assert state == ("open",)
    finally:
        review.unregister_handler("aud01_broken")


def test_unreviewed_record_handler(owner: Person, aud_db: dict, su: psycopg.Connection) -> None:
    src = su.execute("SELECT id FROM core.source WHERE slug = 'ai-scout'").fetchone()
    assert src
    row = su.execute(
        "INSERT INTO core.event (title, starts_at, geom, review_state, source_id, created_by, updated_by)"
        " VALUES ('AUD-01 Test Event', now() + interval '3 days',"
        " ST_SetSRID(ST_MakePoint(-111.89, 40.76), 4326)::geography, 'unreviewed', %s,"
        " %s, %s) RETURNING id",
        (src[0], f"ai:{owner.id}:scout_parser", f"ai:{owner.id}:scout_parser"),
    ).fetchone()
    assert row
    item_id = _add_item(
        aud_db, "unreviewed_record", "New event: AUD-01 Test Event.", {"table": "core.event", "id": row[0]}
    )
    r = owner.post(f"/api/review/{item_id}/accept")
    assert r.status_code == 200, r.text
    state = su.execute("SELECT review_state FROM core.event WHERE id = %s", (row[0],)).fetchone()
    assert state == ("accepted",)


def test_review_create_refuses_bad_input(aud_db: dict) -> None:
    async def bad(conn: psycopg.AsyncConnection) -> list[str]:
        errors = []
        for kind, summary, refs in (
            ("nonsense", "x", {}),
            ("conflict", "", {}),
            ("conflict", "x" * 2001, {}),
            ("conflict", "x", {"handler": "Bad Key"}),
        ):
            try:
                await review.create(conn, kind, summary, refs)
            except review.ReviewInputError as exc:
                errors.append(str(exc))
        return errors

    assert len(_arun(_role_dsn(aud_db, "scout_app"), bad)) == 4
