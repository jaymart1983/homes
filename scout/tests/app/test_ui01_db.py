"""UI-01 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

Checks:
- Marks through the API and scout.core.marks: favorite, "not for us", the listing rating (thumb up 1 to 5,
  thumb down -1 to -5) and its sync with the old flags. Visited on a listing is refused. A rating on a place
  or an event is refused. Each change writes ops.audit_log rows. A person changes only his or her own row.
- Saved searches: create, list, replace, delete, own rows only, notify values, new matches.
- Feed > New: new, active and removed counts for an area, saved search matches, price changes, favorites.
- Area filter ids and the provenance drawer. No response holds a portal image URL or a payload.
No test sends a request to a portal or to a data source.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api.app import create_app
from scout.api.config import load_settings
from scout.auth.deps import check_change, require_any_session, require_user
from scout.auth.sessions import SessionInfo
from scout.core import changesets, marks, saved_search
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env

PORTAL_IMAGE_MARKERS = ("cdn-redfin.com", "zillowstatic.com", "rdcpix.com", "truliacdn.com")
PAGE = "https://www.redfin.com/UT/Salt-Lake-City/1-Test-St-84101/home/91000001"
PHOTO = "https://ssl.cdn-redfin.com/photo/48/bigphoto/001/91000001_0.jpg"

# Area A covers x -111.95 to -111.85. Area B covers x -111.75 to -111.65. Both cover y 40.6 to 40.8.
SEED = """
INSERT INTO core.source (slug, name, kind) VALUES ('realtyapi-redfin', 'RealtyAPI Redfin (test)', 'api')
  ON CONFLICT (slug) DO NOTHING;
INSERT INTO auth.app_user (username, display_name, role)
VALUES ('anna', 'Anna', 'admin'), ('ben', 'Ben', 'member');
INSERT INTO core.account_share (owner_user_id, shared_with_user_id, permission)
VALUES (1, 2, 'view'), (2, 1, 'view');
INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
SELECT v.slug, v.name, 'city', 'utah', ST_Multi(ST_MakeEnvelope(v.w, 40.6, v.e, 40.8, 4326))::geography,
       s.id, 'test', 'test'
  FROM (VALUES ('ut-test-a', 'Test Area A', -111.95, -111.85),
               ('ut-test-b', 'Test Area B', -111.75, -111.65)) AS v(slug, name, w, e),
       core.source s
 WHERE s.slug = 'realtyapi-redfin';

INSERT INTO core.listing (id, address_line, city, state, postal_code, address_key, geom, status, list_price,
                          in_band, beds, baths, sqft, list_date, off_market_date, is_builder_plan,
                          listing_kind, source_id, created_by, updated_by, first_seen_at, hidden_at,
                          hidden_by, field_source, locked_fields)
OVERRIDING SYSTEM VALUE
SELECT v.id, v.id || ' Test St', 'Salt Lake City', 'UT', '84101', v.id || ' test st 84101',
       ST_SetSRID(ST_MakePoint(v.x, 40.7), 4326)::geography, v.status, v.price, v.price <= 1200000,
       3, 2.0, 2000, current_date - v.age, v.off_date, v.plan,
       CASE WHEN v.plan THEN 'builder_plan' ELSE 'mls' END,
       s.id, 'connector:realtyapi-redfin', 'connector:realtyapi-redfin', now() - make_interval(days => v.age),
       CASE WHEN v.hidden THEN now() END, CASE WHEN v.hidden THEN 'user:1' END,
       jsonb_build_object('list_price', s.id), CASE WHEN v.id = 1 THEN '{list_price}'::text[] ELSE '{}' END
  FROM (VALUES
         (1, 'active',      450000,  2,  NULL::date,          false, false, -111.90),  -- new, area A
         (2, 'active',      430000,  60, NULL,                false, false, -111.89),  -- old, price change
         (3, 'off_market',  500000,  90, current_date - 1,    false, false, -111.88),  -- removed
         (4, 'active',      500000,  1,  NULL,                true,  false, -111.87),  -- builder plan
         (5, 'active',      1300000, 1,  NULL,                false, false, -111.86),  -- out of band
         (6, 'pending',     600000,  45, NULL,                false, false, -111.91),  -- pending, old
         (7, 'active',      600000,  1,  NULL,                false, true,  -111.92),  -- hidden
         (8, 'coming_soon', 700000,  3,  NULL,                false, false, -111.70)   -- new, area B
       ) AS v(id, status, price, age, off_date, plan, hidden, x),
       core.source s
 WHERE s.slug = 'realtyapi-redfin';

INSERT INTO core.listing_event (listing_id, at, kind, price, source_id)
SELECT 2, now() - interval '60 days', 'listed', 450000, id
  FROM core.source WHERE slug = 'realtyapi-redfin'
UNION ALL
SELECT 2, now() - interval '1 day', 'price_change', 430000, id
  FROM core.source WHERE slug = 'realtyapi-redfin';

INSERT INTO core.place (category, name, geom, city, state, source_id, created_by, updated_by)
SELECT 'restaurant', 'Test Diner', ST_SetSRID(ST_MakePoint(-111.9, 40.7), 4326)::geography,
       'Salt Lake City', 'UT', id, 'test', 'test' FROM core.source WHERE slug = 'realtyapi-redfin';
INSERT INTO core.event (title, starts_at, source_id, created_by, updated_by)
SELECT 'Test Fair', now() + interval '3 days', id, 'test', 'test'
  FROM core.source WHERE slug = 'realtyapi-redfin';
"""


class Who:
    """The user of the next request. The tests switch it."""

    def __init__(self) -> None:
        self.user_id = 1
        self.name = "anna"

    def session(self) -> SessionInfo:
        return SessionInfo(
            id=1,
            user_id=self.user_id,
            username=self.name,
            display_name=self.name.title(),
            role="member",
            mfa_passed=True,
            totp_enrolled=True,
            csrf_token_hash=None,
        )


@pytest.fixture(scope="module")
def ui01_db() -> Iterator[str]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "ui01_" + secrets.token_hex(4)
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
            with conn.transaction(), conn.cursor() as cur:
                cur.execute(SEED)  # type: ignore[arg-type]
                cur.execute(
                    "INSERT INTO core.listing_external_id"
                    " (scheme, external_id, listing_id, listing_ref, portal_path)"
                    " VALUES ('redfin', '91000001', 1, '191000001',"
                    " '/UT/Salt-Lake-City/1-Test-St-84101/home/91000001')"
                )
                cur.execute(
                    """
                    INSERT INTO raw.record (source_id, external_id, content_hash, payload, source_url,
                                            entity_type, entity_id)
                    SELECT id, 'redfin:91000001', '\\x00'::bytea, %s::jsonb, %s, 'listing', 1
                      FROM core.source WHERE slug = 'realtyapi-redfin'
                    """,
                    (json.dumps({"photoUrls": {"mediumRes": [PHOTO]}, "url": PAGE}), PAGE),
                )
        yield dsn
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def who() -> Who:
    return Who()


@pytest.fixture(scope="module")
def client(ui01_db: str, who: Who) -> Iterator[TestClient]:
    params = conninfo_to_dict(ui01_db)
    settings = load_settings(
        make_env(
            SCOUT_DB_HOST=str(params.get("host", "127.0.0.1")),
            SCOUT_DB_PORT=str(params.get("port", "5432")),
            SCOUT_DB_NAME=str(params["dbname"]),
        )
    )
    app = create_app(settings)
    app.dependency_overrides[require_any_session] = who.session
    app.dependency_overrides[require_user] = who.session
    app.dependency_overrides[check_change] = lambda: None
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        yield c


@pytest.fixture
def db(ui01_db: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(ui01_db, autocommit=True) as conn:
        yield conn


@pytest.fixture(autouse=True)
def as_anna(who: Who) -> Iterator[None]:
    who.user_id, who.name = 1, "anna"
    yield
    who.user_id, who.name = 1, "anna"


def _no_portal_image(text: str) -> None:
    low = text.lower()
    for marker in PORTAL_IMAGE_MARKERS:
        assert marker not in low, f"The response holds a portal image URL ({marker})."


def _area_id(db: psycopg.Connection, slug: str) -> int:
    row = db.execute("SELECT id FROM core.area WHERE slug = %s", (slug,)).fetchone()
    assert row
    return row[0]


# Marks --------------------------------------------------------------------------------------------


def test_favorite_on_a_listing_writes_the_mark_and_the_audit_rows(
    client: TestClient, db: psycopg.Connection
) -> None:
    r = client.put("/api/marks/listing/1", json={"is_favorite": True})
    assert r.status_code == 200, r.text
    mark = r.json()["mark"]
    assert mark["is_favorite"] is True and mark["dismissed"] is False and mark["user_id"] == 1
    assert mark["user_name"] == "Anna" and mark["via"] == "ui"
    rows = db.execute(
        "SELECT action, field, new_value, actor, channel FROM ops.audit_log"
        " WHERE table_name = 'core.note' ORDER BY id"
    ).fetchall()
    assert ("insert", None, None, "user:1", "ui") in rows
    assert ("update", "is_favorite", True, "user:1", "ui") in rows


def test_not_for_us_clears_the_favorite_and_back(client: TestClient) -> None:
    r = client.put("/api/marks/listing/2", json={"is_favorite": True})
    assert r.json()["mark"]["is_favorite"] is True
    r = client.put("/api/marks/listing/2", json={"dismissed": True})
    assert r.json()["mark"]["dismissed"] is True and r.json()["mark"]["is_favorite"] is False
    r = client.put("/api/marks/listing/2", json={"is_favorite": True})
    assert r.json()["mark"]["dismissed"] is False and r.json()["mark"]["is_favorite"] is True
    assert (
        client.put("/api/marks/listing/2", json={"is_favorite": True, "dismissed": True}).status_code == 422
    )


def test_rating_on_a_listing_sets_the_flags_and_visited_is_refused(
    client: TestClient, db: psycopg.Connection
) -> None:
    def flags(r: object) -> tuple:
        m = r.json()["mark"]  # type: ignore[attr-defined]
        return (m["rating"], m["is_favorite"], m["dismissed"])

    assert flags(client.put("/api/marks/listing/6", json={"rating": 4})) == (4, True, False)
    assert flags(client.put("/api/marks/listing/6", json={"rating": -5})) == (-5, False, True)
    assert flags(client.put("/api/marks/listing/6", json={"clear_rating": True})) == (None, False, False)
    # The old flags set the rating: a favorite gives up 3 and keeps an up rating, "not for us" gives down 3.
    assert flags(client.put("/api/marks/listing/6", json={"dismissed": True})) == (-3, False, True)
    assert flags(client.put("/api/marks/listing/6", json={"rating": 5})) == (5, True, False)
    assert flags(client.put("/api/marks/listing/6", json={"is_favorite": True})) == (5, True, False)
    assert flags(client.put("/api/marks/listing/6", json={"is_favorite": False})) == (None, False, False)
    assert flags(client.put("/api/marks/listing/6", json={"is_favorite": True})) == (3, True, False)
    for bad in ({"rating": 6}, {"rating": -6}, {"rating": 0}, {"rating": 2, "is_favorite": True}):
        assert client.put("/api/marks/listing/6", json=bad).status_code == 422, bad
    r = client.put("/api/marks/listing/6", json={"visited": True})
    assert r.status_code == 422 and "Visited" in r.json()["detail"]
    # The table checks are the second guards: no visited mark on a listing, no rating 0.
    note = db.execute("SELECT id FROM core.note WHERE entity_type = 'listing' AND entity_id = 6").fetchone()
    assert note is not None
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE core.note SET visited = true WHERE id = %s", (note[0],))
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("UPDATE core.note SET rating = 0 WHERE id = %s", (note[0],))
    # The trigger keeps the flags in step with a direct write of the rating.
    db.execute("UPDATE core.note SET rating = -1 WHERE id = %s", (note[0],))
    assert db.execute(
        "SELECT is_favorite, dismissed FROM core.note WHERE id = %s", (note[0],)
    ).fetchone() == (False, True)
    db.execute("UPDATE core.note SET rating = 3 WHERE id = %s", (note[0],))


@pytest.mark.parametrize("entity_type", ["place", "event"])
def test_a_rating_on_a_place_or_an_event_is_refused(
    client: TestClient, db: psycopg.Connection, entity_type: str
) -> None:
    table = "core.place" if entity_type == "place" else "core.event"
    row = db.execute(f"SELECT min(id) FROM {table}").fetchone()  # noqa: S608 - constant names.
    assert row and row[0]
    r = client.put(f"/api/marks/{entity_type}/{row[0]}", json={"rating": 5})
    assert r.status_code == 422 and "listing only" in r.json()["detail"]
    stored = db.execute(
        "SELECT count(*) FROM core.note WHERE entity_type = %s AND rating IS NOT NULL", (entity_type,)
    ).fetchone()
    assert stored == (0,)
    # A favorite on the same record is accepted.
    ok = client.put(f"/api/marks/{entity_type}/{row[0]}", json={"is_favorite": True})
    assert ok.status_code == 200 and ok.json()["mark"]["rating"] is None


def test_the_core_function_refuses_a_place_rating_before_any_write(ui01_db: str) -> None:
    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(ui01_db) as conn:
            before = await (await conn.execute("SELECT count(*) FROM ops.audit_log")).fetchone()
            with pytest.raises(marks.MarkRefused):
                await marks.set_mark(
                    conn,
                    user_id=2,
                    entity_type="place",
                    entity_id=1,
                    change=marks.MarkChange(rating=3),
                    via="scout_parser",
                )
            after = await (await conn.execute("SELECT count(*) FROM ops.audit_log")).fetchone()
            assert before == after
            # A parser mark gets the parser channel, the AI actor text and the change set id.
            cs = await (
                await conn.execute(
                    "INSERT INTO ops.change_set (actor, origin)"
                    " VALUES ('ai:2:scout_parser', 'parser') RETURNING id"
                )
            ).fetchone()
            assert cs
            row = await marks.set_mark(
                conn,
                user_id=2,
                entity_type="listing",
                entity_id=8,
                change=marks.MarkChange(want_to_go=True),
                via="scout_parser",
                change_set_id=cs[0],
            )
            assert row["via"] == "scout_parser" and row["want_to_go"] is True
            audit = await (
                await conn.execute(
                    "SELECT actor, channel, change_set_id FROM ops.audit_log"
                    " WHERE field = 'want_to_go' AND row_id = ("
                    " SELECT id::text FROM core.note WHERE entity_id = 8 AND author_user_id = 2)"
                )
            ).fetchone()
            assert audit == ("ai:2:scout_parser", "parser", cs[0])
            await conn.commit()

    asyncio.run(run())


def _note(db: psycopg.Connection, entity_id: int, user_id: int) -> tuple:
    row = db.execute(
        "SELECT id, is_favorite, dismissed, visited, want_to_go, rating, deleted_at IS NOT NULL"
        " FROM core.note WHERE entity_type = 'listing' AND entity_id = %s AND author_user_id = %s",
        (entity_id, user_id),
    ).fetchone()
    assert row is not None
    return row


def test_a_hidden_mark_row_comes_back_with_no_old_mark(ui01_db: str, db: psycopg.Connection) -> None:
    # Review finding: a tap on "Want to go" must not bring back an undone rating.
    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(ui01_db) as conn:
            await marks.set_mark(
                conn,
                user_id=2,
                entity_type="listing",
                entity_id=3,
                change=marks.MarkChange(rating=5),
            )
            await conn.commit()
            await conn.execute(
                "UPDATE core.note SET deleted_at = now()"
                " WHERE entity_type = 'listing' AND entity_id = 3 AND author_user_id = 2"
            )
            await conn.commit()
            last = await (await conn.execute("SELECT max(id) FROM ops.audit_log")).fetchone()
            assert last
            row = await marks.set_mark(
                conn, user_id=2, entity_type="listing", entity_id=3, change=marks.MarkChange(want_to_go=True)
            )
            await conn.commit()
            assert row["is_favorite"] is False and row["rating"] is None and row["want_to_go"] is True
            note_id, *flags, hidden = _note(db, 3, 2)
            assert flags == [False, False, False, True, None] and hidden is False
            audit = db.execute(
                "SELECT action, field, old_value, new_value FROM ops.audit_log"
                " WHERE table_name = 'core.note' AND row_id = %s AND id > %s ORDER BY id",
                (str(note_id), last[0]),
            ).fetchall()
            assert audit[0][0] == "unhide" and audit[0][1] is None
            assert audit[0][2]["deleted_at"] is not None and audit[0][3] == {"deleted_at": None}
            assert sorted((a, f, o, n) for a, f, o, n in audit[1:]) == [
                ("update", "is_favorite", True, False),
                ("update", "rating", 5, None),
                ("update", "want_to_go", False, True),
            ]

    asyncio.run(run())


def test_the_undo_of_a_revived_mark_row_hides_it_with_the_old_marks(
    ui01_db: str, db: psycopg.Connection
) -> None:
    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(ui01_db) as conn:
            await marks.set_mark(
                conn,
                user_id=1,
                entity_type="listing",
                entity_id=3,
                change=marks.MarkChange(rating=4),
            )
            await conn.execute(
                "UPDATE core.note SET deleted_at = now()"
                " WHERE entity_type = 'listing' AND entity_id = 3 AND author_user_id = 1"
            )
            await conn.commit()
            cs = await (
                await conn.execute(
                    "INSERT INTO ops.change_set (actor, origin) VALUES ('user:1', 'ui') RETURNING id"
                )
            ).fetchone()
            assert cs
            # A favorite on the hidden row. is_favorite stays true. The rating starts again at up 3.
            row = await marks.set_mark(
                conn,
                user_id=1,
                entity_type="listing",
                entity_id=3,
                change=marks.MarkChange(is_favorite=True),
                change_set_id=cs[0],
            )
            await conn.commit()
            assert row["is_favorite"] is True and row["rating"] == 3
            fields = db.execute(
                "SELECT action, field FROM ops.audit_log WHERE change_set_id = %s ORDER BY id", (cs[0],)
            ).fetchall()
            assert fields == [("unhide", None), ("update", "rating")]
            await changesets.undo(conn, cs[0], "user:1")
            await conn.commit()
            _, *flags, hidden = _note(db, 3, 1)
            assert flags == [True, False, False, False, 4] and hidden is True

    asyncio.run(run())


def test_the_change_set_mark_write_runs_as_scout_worker_and_revives_a_clean_row(
    ui01_db: str, db: psycopg.Connection
) -> None:
    # SUB-01 and the Scout chat card write marks through a change set. scout_worker has no right on auth.
    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(ui01_db) as conn:
            await conn.execute("SET ROLE scout_worker")
            cs = changesets.create(conn, "ai:2:scout_parser", "parser")
            values = await marks.write_mark_in_change_set(
                cs,
                user_id=2,
                entity_type="listing",
                entity_id=2,
                change=marks.MarkChange(rating=2),
                via="scout_parser",
            )
            assert values == {"is_favorite": True, "dismissed": False, "rating": 2}
            await conn.commit()
            first = cs.id
            await conn.execute("RESET ROLE")
            await conn.execute(
                "UPDATE core.note SET deleted_at = now()"
                " WHERE entity_type = 'listing' AND entity_id = 2 AND author_user_id = 2"
            )
            await conn.commit()
            await conn.execute("SET ROLE scout_worker")
            cs2 = changesets.create(conn, "ai:2:scout_parser", "parser")
            await marks.write_mark_in_change_set(
                cs2,
                user_id=2,
                entity_type="listing",
                entity_id=2,
                change=marks.MarkChange(want_to_go=True),
                via="scout_parser",
            )
            await conn.commit()
            assert first is not None and cs2.id is not None and cs2.id != first
            _, *flags, hidden = _note(db, 2, 2)
            assert flags == [False, False, False, True, None] and hidden is False
            with pytest.raises(marks.MarkRefused):
                await marks.write_mark_in_change_set(
                    changesets.create(conn, "ai:2:scout_parser", "parser"),
                    user_id=2,
                    entity_type="place",
                    entity_id=1,
                    change=marks.MarkChange(rating=3),
                    via="scout_parser",
                )
            await conn.execute("RESET ROLE")
            await changesets.undo(conn, cs2.id, "user:2")
            await conn.commit()
            _, *flags, hidden = _note(db, 2, 2)
            assert flags == [True, False, False, False, 2] and hidden is True

    asyncio.run(run())


def test_a_mark_on_a_missing_record_gives_404(client: TestClient) -> None:
    assert client.put("/api/marks/listing/999999", json={"rating": 2}).status_code == 404
    assert client.put("/api/marks/parcel/1", json={"want_to_go": True}).status_code == 422


def test_each_person_changes_only_the_own_row(client: TestClient, who: Who) -> None:
    client.put("/api/marks/listing/1", json={"is_favorite": True})
    who.user_id, who.name = 2, "ben"
    r = client.put("/api/marks/listing/1", json={"rating": 2})
    assert r.status_code == 200 and r.json()["mark"]["user_id"] == 2 and r.json()["mark"]["rating"] == 2
    marks_1 = client.get("/api/marks", params={"entity_type": "listing", "entity_id": 1}).json()["marks"]
    by_user = {m["user_id"]: m for m in marks_1}
    assert by_user[1]["is_favorite"] is True and by_user[1]["rating"] == 3
    assert by_user[2]["rating"] == 2 and by_user[2]["is_favorite"] is True
    all_marks = client.get("/api/marks").json()["marks"]
    assert {m["entity_id"] for m in all_marks} >= {1, 2, 6}


# Saved searches -----------------------------------------------------------------------------------


def test_saved_search_life_cycle(client: TestClient, who: Who) -> None:
    body = {"name": "Three beds", "notify": "push", "filters": {"beds_min": 3, "price_max": 800000}}
    r = client.post("/api/saved-searches", json=body)
    assert r.status_code == 201, r.text
    created = r.json()["saved_search"]
    assert created["mine"] is True and created["notify"] == "push" and created["created_via"] == "ui"
    assert created["filters"]["beds_min"] == 3 and created["filters"]["include_builder_plans"] is False
    assert client.post("/api/saved-searches", json=body).status_code == 409
    assert client.post("/api/saved-searches", json={**body, "notify": "mail"}).status_code == 422
    assert (
        client.post(
            "/api/saved-searches", json={**body, "filters": {"price_min": 9, "price_max": 1}}
        ).status_code
        == 422
    )

    who.user_id, who.name = 2, "ben"
    listed = client.get("/api/saved-searches").json()["saved_searches"]
    mine = {s["name"]: s["mine"] for s in listed}
    assert mine["Three beds"] is False
    sid = created["id"]
    assert client.put(f"/api/saved-searches/{sid}", json={**body, "name": "Taken"}).status_code == 404
    assert client.delete(f"/api/saved-searches/{sid}").status_code == 404
    # The other person can read the matches of a search.
    assert client.get(f"/api/saved-searches/{sid}/matches").status_code == 200

    who.user_id, who.name = 1, "anna"
    r = client.put(f"/api/saved-searches/{sid}", json={**body, "name": "Three beds near", "notify": "feed"})
    assert r.status_code == 200 and r.json()["saved_search"]["name"] == "Three beds near"
    assert client.delete(f"/api/saved-searches/{sid}").status_code == 204
    assert client.get(f"/api/saved-searches/{sid}/matches").status_code == 404


def test_new_matches_follow_the_filter_rules(client: TestClient, db: psycopg.Connection, who: Who) -> None:
    area_a = _area_id(db, "ut-test-a")
    r = client.post("/api/saved-searches", json={"name": "All new", "notify": "feed"})
    sid_all = r.json()["saved_search"]["id"]
    r = client.post("/api/saved-searches", json={"name": "Area A", "filters": {"area_ids": [area_a]}})
    sid_a = r.json()["saved_search"]["id"]
    ids = [m["id"] for m in client.get(f"/api/saved-searches/{sid_all}/matches").json()["matches"]]
    # 1 and 8 are new. 4 is a builder plan, 5 is out of band, 7 is hidden, 2, 3 and 6 are old.
    assert sorted(ids) == [1, 8]
    ids_a = [m["id"] for m in client.get(f"/api/saved-searches/{sid_a}/matches").json()["matches"]]
    assert ids_a == [1]
    # "Not for us" from either person hides the listing from the default filters.
    who.user_id, who.name = 2, "ben"
    client.put("/api/marks/listing/8", json={"dismissed": True})
    ids = [m["id"] for m in client.get(f"/api/saved-searches/{sid_all}/matches").json()["matches"]]
    assert ids == [1]
    client.put("/api/marks/listing/8", json={"dismissed": False})
    who.user_id, who.name = 1, "anna"
    for sid in (sid_all, sid_a):
        client.delete(f"/api/saved-searches/{sid}")


def test_stored_filters_that_are_not_valid_do_not_break_the_feed(
    client: TestClient, db: psycopg.Connection
) -> None:
    db.execute(
        "INSERT INTO core.saved_search (user_id, name, filters, notify, created_via)"
        " VALUES (1, 'Broken', '{\"price_min\": \"x\"}', 'feed', 'migration')"
    )
    try:
        r = client.get("/api/feed/new")
        assert r.status_code == 200
        broken = [g for g in r.json()["saved_searches"] if g["saved_search"]["name"] == "Broken"]
        assert broken and broken[0]["error"] and broken[0]["matches"] == []
    finally:
        db.execute("DELETE FROM core.saved_search WHERE name = 'Broken'")


# Feed > New --------------------------------------------------------------------------------------


def test_feed_summary_counts(client: TestClient, db: psycopg.Connection) -> None:
    r = client.get("/api/feed/summary")
    assert r.status_code == 200
    counts = r.json()["counts"]
    # Scope: visible, in band, no builder plan: 1, 2, 3, 6, 8.
    assert counts == {"new": 2, "active": 3, "pending": 1, "unknown_status": 0, "removed": 1}
    area_a = _area_id(db, "ut-test-a")
    r = client.get("/api/feed/summary", params={"area_id": area_a, "days": 7})
    assert r.json()["area"]["name"] == "Test Area A"
    assert r.json()["counts"] == {"new": 1, "active": 2, "pending": 1, "unknown_status": 0, "removed": 1}
    area_b = _area_id(db, "ut-test-b")
    assert client.get("/api/feed/summary", params={"area_id": area_b}).json()["counts"]["new"] == 1
    assert client.get("/api/feed/summary", params={"area_id": 99999}).status_code == 404
    assert client.get("/api/feed/summary", params={"days": 0}).status_code == 422


def test_feed_new_lists(client: TestClient) -> None:
    client.put("/api/marks/listing/1", json={"is_favorite": True})
    client.post("/api/saved-searches", json={"name": "Quiet", "notify": "none"})
    client.post("/api/saved-searches", json={"name": "Loud", "notify": "push"})
    try:
        r = client.get("/api/feed/new")
        assert r.status_code == 200
        body = r.json()
        names = [g["saved_search"]["name"] for g in body["saved_searches"]]
        assert "Loud" in names and "Quiet" not in names
        change = next(c for c in body["price_changes"] if c["id"] == 2)
        assert change["old_price"] == 450000 and change["new_price"] == 430000
        fav = next(f for f in body["favorites"] if f["id"] == 1)
        assert "Anna" in fav["favorite_of"]
        _no_portal_image(r.text)
    finally:
        for s in client.get("/api/saved-searches").json()["saved_searches"]:
            if s["mine"]:
                client.delete(f"/api/saved-searches/{s['id']}")


# Area filter and provenance ----------------------------------------------------------------------


def test_area_listing_ids(client: TestClient, db: psycopg.Connection) -> None:
    area_a = _area_id(db, "ut-test-a")
    r = client.get(f"/api/areas/{area_a}/listing-ids")
    assert r.status_code == 200
    # 7 is hidden. 8 is in area B.
    assert r.json()["ids"] == [1, 2, 3, 4, 5, 6]
    assert client.get("/api/areas/99999/listing-ids").status_code == 404


def test_provenance_drawer(client: TestClient) -> None:
    r = client.get("/api/listings/1/provenance")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["listing"]["source"] == "realtyapi-redfin"
    assert body["listing"]["field_source"] == {"list_price": "realtyapi-redfin"}
    assert body["listing"]["locked_fields"] == ["list_price"]
    assert body["external_ids"] == [{"scheme": "redfin", "external_id": "91000001"}]
    assert body["raw_records"][0]["external_id"] == "redfin:91000001"
    assert "payload" not in body["raw_records"][0] and "source_url" not in body["raw_records"][0]
    _no_portal_image(r.text)
    assert "redfin.com/" not in r.text
    assert client.get("/api/listings/7/provenance").status_code == 404


def test_each_new_get_route_has_no_portal_image_url(client: TestClient, db: psycopg.Connection) -> None:
    area_a = _area_id(db, "ut-test-a")
    for path in (
        "/api/marks",
        "/api/saved-searches",
        "/api/feed/summary",
        "/api/feed/new",
        f"/api/areas/{area_a}/listing-ids",
        "/api/listings/1/provenance",
    ):
        r = client.get(path)
        assert r.status_code == 200, f"{path}: {r.status_code}"
        _no_portal_image(r.text)


FIRST_PULL_SQL = """
INSERT INTO core.listing (id, address_line, city, state, postal_code, address_key, geom, status, list_price,
                          in_band, beds, baths, sqft, list_date, is_builder_plan, listing_kind, source_id,
                          created_by, updated_by, first_seen_at)
OVERRIDING SYSTEM VALUE
SELECT v.id, v.id || ' Test St', 'Salt Lake City', 'UT', '84101', v.id || ' test st 84101',
       ST_SetSRID(ST_MakePoint(-111.70, 40.7), 4326)::geography, 'active', 500000, true, 3, 2.0, 2000,
       v.list_date, false, 'mls', s.id, 'connector:realtyapi-redfin', 'connector:realtyapi-redfin', v.seen
  FROM (VALUES (9,  current_date - 400, now()),                       -- old listing, first pull now
               (10, NULL::date,         now()),                       -- no list date, first sighting now
               (11, NULL::date,         now() - interval '30 days')   -- no list date, old sighting
       ) AS v(id, list_date, seen),
       core.source s
 WHERE s.slug = 'realtyapi-redfin'
"""


def test_a_listing_from_the_first_pull_with_an_old_list_date_is_not_new(
    ui01_db: str, client: TestClient, db: psycopg.Connection
) -> None:
    # Review finding: the first pull sets first_seen_at = now on each old listing. The list date decides.
    db.execute(FIRST_PULL_SQL)  # type: ignore[arg-type]
    try:

        async def run() -> list[int]:
            async with await psycopg.AsyncConnection.connect(ui01_db) as conn:
                from datetime import UTC, datetime, timedelta

                rows = await saved_search.new_matches(
                    conn, saved_search.ListingFilters(), datetime.now(UTC) - timedelta(days=7)
                )
                return sorted(r["id"] for r in rows)

        assert asyncio.run(run()) == [1, 8, 10]
        area_b = _area_id(db, "ut-test-b")
        assert client.get("/api/feed/summary", params={"area_id": area_b}).json()["counts"]["new"] == 2
    finally:
        db.execute("DELETE FROM core.listing WHERE id IN (9, 10, 11)")


def test_saved_search_module_matches_the_api(ui01_db: str) -> None:
    async def run() -> list[int]:
        async with await psycopg.AsyncConnection.connect(ui01_db) as conn:
            from datetime import UTC, datetime, timedelta

            rows = await saved_search.new_matches(
                conn,
                saved_search.ListingFilters(include_builder_plans=True),
                datetime.now(UTC) - timedelta(days=7),
            )
            return sorted(r["id"] for r in rows)

    assert asyncio.run(run()) == [1, 4, 8]
