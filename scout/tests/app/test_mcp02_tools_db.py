"""MCP-02 tests of the /mcp read tools against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

This module makes its own database, so that its test rows do not change the counts of other tests.
Each test calls /mcp over HTTP with a Bearer token, as an AI client does.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api import photos
from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import oauth_config as cfg
from scout.auth.oauth_store import access_hash
from scout.mcp.tools import read_tools
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env
from tests.app.test_mcp00_oauth_db import (
    CLAUDE_ID,
    CLAUDE_REDIRECT,
    RESOURCE,
    auth_params,
    mcp_call,
    new_verifier,
)

PORTAL_PAGE = "https://www.redfin.com/UT/Testville/1-Center-St-84000/home/7777777"
PHOTO = "https://ssl.cdn-redfin.com/photo/92/bigphoto/777/7777777_{}.jpg"
CENTER = (40.70, -111.90)

SEED_SQL = """
INSERT INTO core.source (slug, name, kind) VALUES ('mcp02-test', 'MCP-02 test rows', 'import'),
                                                  ('legacy-redfin', 'Legacy Redfin rows', 'import')
  ON CONFLICT (slug) DO NOTHING;

INSERT INTO auth.app_user (username, display_name, role, pw_hash) VALUES
  ('mia', 'Mia', 'member', 'x'), ('otto', 'Otto', 'admin', 'x'), ('bot', 'Agent', 'agent', 'x');

INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
SELECT v.slug, v.name, v.kind, 'utah', ST_Multi(ST_MakeEnvelope(v.x1, v.y1, v.x2, v.y2, 4326))::geography,
       s.id, 'test', 'test'
  FROM core.source s,
       (VALUES ('m2-county', 'Test County', 'county', -112.20, 40.40, -111.50, 40.95),
               ('m2-town', 'Testville', 'city', -111.95, 40.65, -111.85, 40.76),
               ('m2-far', 'Farburg', 'city', -116.30, 43.50, -116.10, 43.70))
       AS v(slug, name, kind, x1, y1, x2, y2)
 WHERE s.slug = 'mcp02-test';
UPDATE core.area SET collect = true WHERE slug = 'm2-county';

-- Named listings. A: at the center. B: about 1 km north. C: about 5 km north. D: far away.
-- E: at the center, out of band. F: at the center, hidden.
INSERT INTO core.listing (address_line, city, state, postal_code, address_key, geom, status, list_price,
                          list_date,
                          beds, baths, sqft, property_type, in_band, source_id, created_by, updated_by,
                          hidden_at, hidden_by, city_area_id)
SELECT v.addr, 'Testville', 'UT', '84000', lower(v.addr),
       ST_SetSRID(ST_MakePoint(v.lon, v.lat), 4326)::geography,
       'active', v.price, current_date - v.age, 4, 3.0, v.sqft, 'single_family', v.price <= 1200000,
       s.id, 'test', 'test', CASE WHEN v.hidden THEN now() END, CASE WHEN v.hidden THEN 'user:1' END,
       (SELECT id FROM core.area WHERE slug = 'm2-town')
  FROM core.source s,
       (VALUES ('1 Center St', 40.700, -111.900, 700000, 2500, 3, false),
               ('2 North St', 40.709, -111.900, 650000, 1500, 5, false),
               ('3 Far North St', 40.745, -111.900, 600000, 2600, 7, false),
               ('4 Away Rd', 43.600, -116.200, 500000, 2600, 9, false),
               ('5 Rich St', 40.7001, -111.9001, 1500000, 4000, 1, false),
               ('6 Hidden St', 40.7002, -111.9002, 700000, 2500, 2, true))
       AS v(addr, lat, lon, price, sqft, age, hidden)
 WHERE s.slug = 'mcp02-test';

-- 60 more active listings in Testville for the paging test.
INSERT INTO core.listing (address_line, city, state, postal_code, address_key, geom, status, list_price,
                          list_date,
                          beds, baths, sqft, property_type, source_id, created_by, updated_by, city_area_id)
SELECT g || ' Grid Ave', 'Testville', 'UT', '84000', g || ' grid ave',
       ST_SetSRID(ST_MakePoint(-111.93 + g * 0.0004, 40.68), 4326)::geography, 'active', 400000 + g * 1000,
       current_date - 30, 3, 2.0, 1800, 'single_family', s.id, 'test', 'test',
       (SELECT id FROM core.area WHERE slug = 'm2-town')
  FROM core.source s, generate_series(1, 60) g WHERE s.slug = 'mcp02-test';

INSERT INTO core.listing_external_id (scheme, external_id, listing_id, portal_path)
SELECT 'redfin', '7777777', id, '/UT/Testville/1-Center-St-84000/home/7777777'
  FROM core.listing WHERE address_line = '1 Center St';

INSERT INTO core.listing_detail (listing_id, description, schools, fetched_at, mls_disclaimer, source_id,
                                 created_by, updated_by)
SELECT l.id, 'Nice home. See ' || %(page)s || ' and ' || %(photo0)s || ' for more.',
       '[{"name": "Oak Elementary", "rating": 8}]'::jsonb, now(), 'MLS text', s.id, 'test', 'test'
  FROM core.listing l, core.source s WHERE l.address_line = '1 Center St' AND s.slug = 'mcp02-test';

INSERT INTO core.listing_photo (listing_id, seq, url_medium, url_large, source_id, created_by, updated_by)
SELECT l.id, g, replace(%(photo)s, '{}', g::text), replace(%(photo)s, '{}', g::text), s.id, 'test', 'test'
  FROM core.listing l, core.source s, generate_series(0, 9) g
 WHERE l.address_line IN ('1 Center St', '2 North St') AND s.slug = 'mcp02-test';

INSERT INTO core.listing_event (listing_id, at, kind, price, source_id)
SELECT l.id, now() - interval '3 days', 'listed', 700000, s.id
  FROM core.listing l, core.source s WHERE l.address_line = '1 Center St' AND s.slug = 'mcp02-test';

-- The photo filter: 2,000 sq ft or more. B (1,500 sq ft) fails it.
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('listings.detail_filter', '{"min_sqft": 2000}', 'test')
  ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;

INSERT INTO core.place (category, name, geom, city, state, website, source_id, created_by, updated_by,
                        status_osm)
SELECT v.cat, v.name, ST_SetSRID(ST_MakePoint(v.lon, v.lat), 4326)::geography, 'Testville', 'UT', v.web,
       s.id, 'test', 'test', v.osm
  FROM core.source s,
       (VALUES ('coffee', 'Center Coffee', 40.7005, -111.9005, 'https://example.org/coffee', 'open'),
               ('restaurant', 'Closed Diner', 40.7006, -111.9006, NULL, 'closed'),
               ('brewery', 'Redfin Brewing', 40.7300, -111.9000, 'https://www.redfin.com/brew', 'open'))
       AS v(cat, name, lat, lon, web, osm)
 WHERE s.slug = 'mcp02-test';

INSERT INTO core.event (title, category, starts_at, geom, url, image_url, description, source_id,
                        created_by, updated_by)
SELECT v.title, 'market', now() + v.shift, ST_SetSRID(ST_MakePoint(-111.9003, 40.7003), 4326)::geography,
       'https://example.org/event', 'https://images.example.org/e.jpg', 'Bring a bag.', s.id, 'test', 'test'
  FROM core.source s, (VALUES ('Future Market', interval '2 days'), ('Past Market', interval '-5 days'))
       AS v(title, shift)
 WHERE s.slug = 'mcp02-test';

-- Marks. Mia: favorite on A, B, C, and a rating on A. Otto: favorite on A and D.
INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite, rating)
SELECT 'listing', l.id, u.id, 'ui', true, CASE WHEN l.address_line = '1 Center St' THEN 4 END
  FROM core.listing l, auth.app_user u
 WHERE u.username = 'mia' AND l.address_line IN ('1 Center St', '2 North St', '3 Far North St');
INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite)
SELECT 'listing', l.id, u.id, 'gemini', true
  FROM core.listing l, auth.app_user u
 WHERE u.username = 'otto' AND l.address_line IN ('1 Center St', '4 Away Rd');
INSERT INTO core.note (entity_type, entity_id, author_user_id, via, want_to_go)
SELECT 'place', p.id, u.id, 'ui', true
  FROM core.place p, auth.app_user u WHERE u.username = 'otto' AND p.name = 'Center Coffee';

-- A note of Otto on listing A.
INSERT INTO core.scouting_note (author_user_id, client, origin, kind, stance, title, body)
SELECT u.id, 'gemini', 'ai_saved', 'opinion', 'likes', 'Center St has a great yard', 'Big trees.'
  FROM auth.app_user u WHERE u.username = 'otto';
INSERT INTO core.scouting_note_link (note_id, entity_type, entity_id)
SELECT max(n.id), 'listing', (SELECT id FROM core.listing WHERE address_line = '1 Center St')
  FROM core.scouting_note n;

-- Submissions: one of Mia, one of Otto.
INSERT INTO core.submission (author_user_id, client, untrusted_text, state)
SELECT u.id, 'claude', 'Mia likes Center St. ' || repeat('More text. ', 60), 'in_review'
  FROM auth.app_user u WHERE u.username = 'mia';
INSERT INTO core.submission (author_user_id, client, untrusted_text, state)
SELECT u.id, 'gemini', 'Otto summary.', 'queued' FROM auth.app_user u WHERE u.username = 'otto';
INSERT INTO ops.review_item (kind, refs, summary)
VALUES ('important_change', '{}'::jsonb, 'Price change');
INSERT INTO core.submission_item (submission_id, seq, action, target_type, target_id, decision,
                                  review_item_id)
SELECT s.id, 0, 'field_correction', 'listing',
       (SELECT id FROM core.listing WHERE address_line = '1 Center St'),
       'review', (SELECT max(id) FROM ops.review_item)
  FROM core.submission s JOIN auth.app_user u ON u.id = s.author_user_id WHERE u.username = 'mia';
"""


@pytest.fixture(scope="module")
def world() -> Iterator[dict]:
    """Make a new database with all migrations and the MCP-02 test rows."""
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "mcp02_" + secrets.token_hex(4)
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
                psycopg.ClientCursor(conn).execute(
                    SEED_SQL,  # type: ignore[arg-type]
                    {"page": PORTAL_PAGE, "photo": PHOTO, "photo0": PHOTO.format(0)},
                )
        yield {"dsn": dsn, "host": params.get("host", "127.0.0.1"), "port": params.get("port"), "name": name}
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def settings(world: dict) -> Settings:
    return load_settings(
        make_env(SCOUT_DB_HOST=world["host"], SCOUT_DB_PORT=str(world["port"]), SCOUT_DB_NAME=world["name"])
    )


@pytest.fixture(scope="module")
def db(world: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(world["dsn"], autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="module")
def client(settings: Settings, db: psycopg.Connection) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=ORIGIN) as c:
        c.app.state.img_proxy = photos.ProxyConfig(key=secrets.token_bytes(32))  # type: ignore[attr-defined]
        # The Claude CIMD client row comes from the first /authorize request.
        assert c.get("/authorize", params=auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())).status_code
        yield c


def token_for(db: psycopg.Connection, settings: Settings, username: str, scopes=("scout:read",)) -> str:
    token = cfg.ACCESS_PREFIX + secrets.token_urlsafe(32)
    db.execute(
        """
        INSERT INTO auth.oauth_token (kind, token_hash, client_id, user_id, scopes, resource, expires_at)
        SELECT 'access', %s, c.id, u.id, %s, %s, now() + interval '1 hour'
          FROM auth.oauth_client c, auth.app_user u WHERE c.client_id = %s AND u.username = %s
        """,
        (access_hash(settings.session_key, token), list(scopes), RESOURCE, CLAUDE_ID, username),
    )
    return token


@pytest.fixture(scope="module")
def mia(client: TestClient, db, settings) -> str:
    return token_for(db, settings, "mia")


def call_raw(c: TestClient, token: str, tool: str, args: dict | None = None) -> dict:
    r = mcp_call(c, token, "tools/call", {"name": tool, "arguments": args or {}}, rid=7)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def call(c: TestClient, token: str, tool: str, args: dict | None = None) -> dict:
    result = call_raw(c, token, tool, args)
    assert result.get("isError") is not True, result
    return json.loads(result["content"][0]["text"])


def last_audit(db) -> tuple:
    return db.execute(
        "SELECT tool, status, error_code, result_rows, client_kind, endpoint FROM ops.mcp_call"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()


def audit_count(db) -> int:
    return db.execute("SELECT count(*) FROM ops.mcp_call").fetchone()[0]


def listing_id(db, address: str) -> int:
    return db.execute("SELECT id FROM core.listing WHERE address_line = %s", (address,)).fetchone()[0]


def walk_records(value, out: list) -> list:
    if isinstance(value, dict):
        if value.get("type") in ("listing", "place", "event", "area", "submission") and "id" in value:
            out.append(value)
        for v in value.values():
            walk_records(v, out)
    elif isinstance(value, list):
        for v in value:
            walk_records(v, out)
    return out


POINT = {"lat": CENTER[0], "lon": CENTER[1]}


# Endpoint rules -------------------------------------------------------------------------------------


def test_agent_token_gets_403(client: TestClient, db, settings) -> None:
    token = token_for(db, settings, "bot")
    assert mcp_call(client, token, "tools/list").status_code == 403
    r = mcp_call(client, token, "tools/call", {"name": "get_overview", "arguments": {}})
    assert r.status_code == 403


def test_tool_list_over_http(client: TestClient, mia: str) -> None:
    r = mcp_call(client, mia, "tools/list", rid=2)
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    assert read_tools.READ_TOOL_NAMES <= set(tools)
    # The optional tools are not in this set. A gate hides each one until its switch is on.
    allowed = (
        read_tools.PHASE_2_READ_TOOLS
        | read_tools.PHASE_5_READ_TOOLS
        | read_tools.PHASE_7_READ_TOOLS
        | read_tools.WRITE_TOOLS
    )
    assert set(tools) <= allowed
    assert "write_note" not in tools and "submit_to_scout" not in tools
    for name in read_tools.READ_TOOL_NAMES:
        assert tools[name]["annotations"]["readOnlyHint"] is True
        assert tools[name]["annotations"]["openWorldHint"] is False


# list_marks -------------------------------------------------------------------------------------------


def test_list_marks_with_point_returns_only_favorites_inside_radius(client: TestClient, mia: str, db) -> None:
    out = call(client, mia, "list_marks", {"location": {**POINT, "radius_m": 2000}})
    ids = {(m["type"], m["id"]) for m in out["marks"]}
    a, b, c, d = (listing_id(db, x) for x in ("1 Center St", "2 North St", "3 Far North St", "4 Away Rd"))
    assert ("listing", a) in ids and ("listing", b) in ids
    assert ("listing", c) not in ids and ("listing", d) not in ids
    for m in out["marks"]:
        assert m["distance_m"] <= 2000
        assert m["scout_url"].startswith(ORIGIN + "/")
        assert m["marked_by"]["favorite"] is True
    assert [m["distance_m"] for m in out["marks"]] == sorted(m["distance_m"] for m in out["marks"])
    assert out["location_used"]["radius_m"] == 2000
    # Without a location, each favorite of both persons is in the result.
    out = call(client, mia, "list_marks", {})
    assert {("listing", x) for x in (a, b, c, d)} <= {(m["type"], m["id"]) for m in out["marks"]}
    # Only the marks of the other person.
    out = call(client, mia, "list_marks", {"person": "other"})
    assert {m["marked_by"]["person"] for m in out["marks"]} == {"Otto"}
    # With an area, only the records inside the area.
    out = call(client, mia, "list_marks", {"location": {"area": "Testville"}})
    assert ("listing", d) not in {(m["type"], m["id"]) for m in out["marks"]}
    assert ("listing", c) in {(m["type"], m["id"]) for m in out["marks"]}


def test_list_marks_audit_row_has_no_argument_text(client: TestClient, mia: str, db) -> None:
    secret_area = "Testville"
    call(client, mia, "list_marks", {"location": {"area": secret_area}})
    row = db.execute("SELECT to_jsonb(m) FROM ops.mcp_call m ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert row["tool"] == "list_marks" and row["status"] == "ok"
    assert secret_area not in json.dumps(row)
    columns = {
        r[0]
        for r in db.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'ops' AND table_name = 'mcp_call'"
        )
    }
    assert columns == {
        "id",
        "at",
        "user_id",
        "oauth_client_id",
        "client_kind",
        "endpoint",
        "tool",
        "status",
        "error_code",
        "duration_ms",
        "result_bytes",
        "result_rows",
    }


# search tools ----------------------------------------------------------------------------------------


def test_search_listings_defaults_location_and_scout_url(client: TestClient, mia: str, db) -> None:
    out = call(client, mia, "search_listings", {"location": {**POINT, "radius_m": 500}, "sort": "nearest"})
    addresses = [x["address"] for x in out["listings"]]
    assert addresses[0] == "1 Center St"
    assert "5 Rich St" not in addresses  # out of band
    assert "6 Hidden St" not in addresses  # hidden
    first = out["listings"][0]
    assert first["scout_url"] == f"{ORIGIN}/l/{listing_id(db, '1 Center St')}"
    assert first["distance_m"] == 0
    assert {m["person"] for m in first["marks"]} == {"Mia", "Otto"}
    assert first["plan_notes"][0]["summary_line"]
    assert first["plan_notes"][0]["scout_url"].startswith(ORIGIN + "/n/")
    assert "photos" not in first
    out = call(
        client, mia, "search_listings", {"location": {**POINT, "radius_m": 500}, "include_out_of_band": True}
    )
    assert "5 Rich St" in [x["address"] for x in out["listings"]]
    out = call(client, mia, "search_listings", {"location": {"area": "m2-far"}})
    assert [x["address"] for x in out["listings"]] == ["4 Away Rd"]


def test_search_listings_pages_with_cursor(client: TestClient, mia: str) -> None:
    seen: list[int] = []
    args = {"location": {"area": "Testville"}, "limit": 50}
    out = call(client, mia, "search_listings", args)
    assert out["count"] == 50 and len(out["listings"]) == 50 and out["next_cursor"]
    assert len(json.dumps(out).encode()) <= 50_000 + 2_000
    seen += [x["id"] for x in out["listings"]]
    out = call(client, mia, "search_listings", {**args, "cursor": out["next_cursor"]})
    seen += [x["id"] for x in out["listings"]]
    assert out["next_cursor"] is None
    assert len(seen) == len(set(seen)) == 63  # 60 grid rows, A, B and C
    # A cursor of another search is refused.
    bad = call_raw(client, mia, "search_listings", {"location": {"area": "m2-far"}, "cursor": "eyJ0IjoieCJ9"})
    assert bad["isError"] is True


def test_search_places_and_events(client: TestClient, mia: str) -> None:
    out = call(client, mia, "search_places", {"location": {**POINT, "radius_m": 1000}})
    names = [p["name"] for p in out["places"]]
    assert names == ["Center Coffee"]  # the closed diner is left out by default
    assert out["places"][0]["marks"][0]["want_to_go"] is True
    out = call(client, mia, "search_places", {"name": "Brewing"})
    assert out["places"][0]["website"] == "[portal URL removed]"
    assert "redfin.com" not in json.dumps(out)
    out = call(client, mia, "search_events", {"location": {**POINT, "radius_m": 1000}})
    assert [e["title"] for e in out["events"]] == ["Future Market"]
    assert "image_url" not in out["events"][0] and "images.example.org" not in json.dumps(out)
    assert out["events"][0]["scout_url"].startswith(ORIGIN + "/e/")


def test_nearby_point_area_and_record(client: TestClient, mia: str, db) -> None:
    out = call(client, mia, "nearby", {"location": {**POINT, "radius_m": 300}})
    kinds = {r["type"] for r in out["records"]}
    assert kinds == {"listing", "place", "event"}
    assert [r["distance_m"] for r in out["records"]] == sorted(r["distance_m"] for r in out["records"])
    a = listing_id(db, "1 Center St")
    out = call(
        client, mia, "nearby", {"near_type": "listing", "near_id": a, "radius_m": 300, "kinds": ["place"]}
    )
    assert [r["name"] for r in out["records"]] == ["Center Coffee"]
    assert out["anchor"]["scout_url"] == f"{ORIGIN}/l/{a}"
    bad = call_raw(client, mia, "nearby", {})
    assert bad["isError"] is True
    assert last_audit(db)[:3] == ("nearby", "refused", "no_anchor")


def test_list_areas_and_unknown_area(client: TestClient, mia: str, db) -> None:
    out = call(client, mia, "list_areas", {"location": {"area": "Test County"}})
    assert {a["slug"] for a in out["areas"]} == {"m2-county", "m2-town"}
    assert all(a["scout_url"] == f"{ORIGIN}/a/{a['slug']}" for a in out["areas"])
    out = call(client, mia, "list_areas", {"location": POINT})
    assert {a["slug"] for a in out["areas"]} == {"m2-county", "m2-town"}
    bad = call_raw(client, mia, "search_listings", {"location": {"area": "Atlantis"}})
    assert bad["isError"] is True and "Testville" in bad["content"][0]["text"]
    assert last_audit(db)[:3] == ("search_listings", "refused", "unknown_area")


# get_record and photos --------------------------------------------------------------------------------


def test_get_record_listing_has_no_portal_url(client: TestClient, mia: str, db) -> None:
    a = listing_id(db, "1 Center St")
    out = call(client, mia, "get_record", {"type": "listing", "id": a})
    rec = out["record"]
    assert rec["scout_url"] == f"{ORIGIN}/l/{a}"
    assert rec["detail"]["schools"][0]["name"] == "Oak Elementary"
    assert "untrusted_description" in rec["detail"]
    assert rec["history"][0]["kind"] == "listed"
    assert rec["plan_notes"] and rec["plan_notes"][0]["scout_url"].startswith(ORIGIN + "/n/")
    text = json.dumps(out)
    for host in ("redfin.com", "cdn-redfin", "zillow"):
        assert host not in text
    assert "photos" not in rec
    assert "img.scoutguide.net" not in text
    out = call(client, mia, "get_record", {"type": "area", "id": "Testville"})
    assert out["record"]["scout_url"] == f"{ORIGIN}/a/m2-town"
    assert out["record"]["active_listings_in_band"] >= 3
    bad = call_raw(client, mia, "get_record", {"type": "listing", "id": listing_id(db, "6 Hidden St")})
    assert bad["isError"] is True


def test_photos_only_on_request_six_or_fewer_with_links(client: TestClient, mia: str, db) -> None:
    a = listing_id(db, "1 Center St")
    b = listing_id(db, "2 North St")
    out = call(client, mia, "get_record", {"type": "listing", "id": a, "include_photos": True})
    rec = out["record"]
    assert 1 <= len(rec["photos"]) <= 6
    for p in rec["photos"]:
        assert p["url"].startswith("https://img.scoutguide.net/r/m/")
        assert p["scout_url"] == f"{ORIGIN}/l/{a}?view=photos"
    assert "redfin.com" not in json.dumps(out)
    # B fails the photo filter (1,500 sq ft). It gets no photo URL, only the gallery link.
    out = call(client, mia, "get_record", {"type": "listing", "id": b, "include_photos": True})
    assert out["record"]["photos"] == []
    assert out["record"]["gallery_url"] == f"{ORIGIN}/l/{b}?view=photos"
    out = call(
        client, mia, "search_listings", {"location": {**POINT, "radius_m": 1500}, "include_photos": True}
    )
    by_id = {x["id"]: x for x in out["listings"]}
    assert len(by_id[a]["photos"]) == 6 and by_id[b]["photos"] == []
    out = call(client, mia, "list_marks", {"location": {**POINT, "radius_m": 1500}, "include_photos": True})
    assert all(len(m.get("photos", [])) <= 6 for m in out["marks"])


def test_each_record_has_scout_url(client: TestClient, mia: str, db) -> None:
    calls = [
        ("search_listings", {"location": POINT}),
        ("search_places", {}),
        ("search_events", {}),
        ("nearby", {"location": POINT}),
        ("list_marks", {"mark": "any"}),
        ("list_areas", {}),
        ("get_submission_status", {}),
        ("get_record", {"type": "listing", "id": listing_id(db, "1 Center St")}),
    ]
    for tool, args in calls:
        out = call(client, mia, tool, args)
        records = walk_records(out, [])
        assert records, tool
        for r in records:
            assert str(r.get("scout_url", "")).startswith(ORIGIN + "/"), (tool, r)


# get_submission_status ----------------------------------------------------------------------------------


def test_submission_status_shows_only_own_submissions(client: TestClient, mia: str, db) -> None:
    out = call(client, mia, "get_submission_status", {})
    assert len(out["submissions"]) == 1
    sub = out["submissions"][0]
    assert sub["state"] == "in_review" and sub["client"] == "claude"
    assert sub["scout_url"] == f"{ORIGIN}/s/{sub['id']}"
    assert sub["items"][0]["review_state"] == "open"
    assert len(sub["untrusted_summary_start"]) <= 301
    other = db.execute(
        "SELECT s.id FROM core.submission s JOIN auth.app_user u ON u.id = s.author_user_id"
        " WHERE u.username = 'otto'"
    ).fetchone()[0]
    bad = call_raw(client, mia, "get_submission_status", {"submission_id": other})
    assert bad["isError"] is True


# describe_data and query_data ---------------------------------------------------------------------------


def test_describe_data_hides_auth(client: TestClient, mia: str) -> None:
    out = call(client, mia, "describe_data", {})
    tables = {t["table"] for t in out["tables"]}
    assert "core.listing" in tables and "ops.mcp_call" in tables
    assert not any(t.startswith("auth.") for t in tables)
    assert "core.listing_photo" not in tables
    out = call(client, mia, "describe_data", {"table": "core.listing"})
    assert any(c["name"] == "list_price" and c["comment"] for c in out["columns"])
    assert call_raw(client, mia, "describe_data", {"table": "auth.app_user"})["isError"] is True


def test_query_data_rules(client: TestClient, mia: str, db) -> None:
    out = call(
        client, mia, "query_data", {"sql": "SELECT count(*) AS n FROM core.listing WHERE status = 'active'"}
    )
    assert out["columns"] == ["n"] and out["rows"][0][0] >= 60
    # 200 rows or fewer.
    out = call(client, mia, "query_data", {"sql": "SELECT g FROM generate_series(1, 500) g", "limit": 200})
    assert len(out["rows"]) == 200 and out["truncated"] is True
    assert call_raw(client, mia, "query_data", {"sql": "SELECT 1", "limit": 201})["isError"] is True
    assert last_audit(db)[:3] == ("query_data", "refused", "bad_arguments")
    # A write is refused. The row stays.
    before = db.execute("SELECT count(*) FROM core.listing").fetchone()[0]
    for text in (
        "DELETE FROM core.listing",
        "UPDATE core.listing SET list_price = 1",
        "WITH x AS (DELETE FROM core.listing RETURNING id) SELECT count(*) FROM x",
        "SELECT 1; DELETE FROM core.listing",
        "CREATE TABLE core.x (id int)",
    ):
        res = call_raw(client, mia, "query_data", {"sql": text})
        assert res["isError"] is True, text
        assert last_audit(db)[1] == "refused"
    assert db.execute("SELECT count(*) FROM core.listing").fetchone()[0] == before
    # auth.app_user fails.
    res = call_raw(client, mia, "query_data", {"sql": "SELECT * FROM auth.app_user"})
    assert res["isError"] is True and last_audit(db)[:3] == ("query_data", "refused", "not_permitted")
    # A 10-second query stops at 5 seconds.
    started = time.monotonic()
    res = call_raw(client, mia, "query_data", {"sql": "SELECT pg_sleep(10)"})
    elapsed = time.monotonic() - started
    assert res["isError"] is True and "5 seconds" in res["content"][0]["text"]
    assert 4.5 <= elapsed < 8.0
    assert last_audit(db)[:3] == ("query_data", "refused", "timeout")


def test_query_data_keeps_no_session_advisory_lock(client: TestClient, mia: str, db) -> None:
    # A session advisory lock stays after a ROLLBACK. query_data must release it (review finding).
    out = call(client, mia, "query_data", {"sql": "SELECT pg_advisory_lock(4242, 7)"})
    assert len(out["rows"]) == 1
    # A second session takes the same lock.
    with db.transaction():
        assert db.execute("SELECT pg_try_advisory_xact_lock(4242, 7)").fetchone()[0] is True
    held = db.execute(
        "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
        "WHERE l.locktype = 'advisory' AND a.usename = 'scout_readonly'"
    ).fetchone()[0]
    assert held == 0


def test_query_data_has_a_size_limit(client: TestClient, mia: str, db) -> None:
    # 200 rows of 2 MB each. The tool stops early and cuts each cell (review finding).
    started = time.monotonic()
    out = call(client, mia, "query_data", {"sql": "SELECT repeat('x', 2000000) FROM generate_series(1, 200)"})
    assert time.monotonic() - started < 5.0
    assert out["truncated"] is True and len(out["rows"]) == 1
    assert len(json.dumps(out)) < 60_000
    assert last_audit(db)[:2] == ("query_data", "ok")


def test_query_data_output_has_no_portal_url(client: TestClient, mia: str) -> None:
    out = call(client, mia, "query_data", {"sql": "SELECT description FROM core.listing_detail"})
    text = json.dumps(out)
    assert "redfin.com" not in text and "cdn-redfin" not in text
    assert "[portal" in text


def test_query_data_error_has_no_portal_url(client: TestClient, mia: str, db) -> None:
    # Postgres puts the cast value in the error message. The value holds portal URLs.
    for text in (
        "SELECT description::int FROM core.listing_detail",
        "SELECT ('x\"' || description)::int FROM core.listing_detail",
        "SELECT description::date FROM core.listing_detail",
    ):
        res = call_raw(client, mia, "query_data", {"sql": text})
        assert res["isError"] is True, text
        body = json.dumps(res)
        for host in ("redfin.com", "cdn-redfin", "http"):
            assert host not in body, (text, body)
        assert "The query failed" in res["content"][0]["text"]
        assert last_audit(db)[:3] == ("query_data", "refused", "query_failed")
    # An identifier in the error stays, so the AI can correct its SQL.
    res = call_raw(client, mia, "query_data", {"sql": "SELECT list_prize FROM core.listing"})
    assert res["isError"] is True and '"list_prize"' in res["content"][0]["text"]


# Audit and jobs -----------------------------------------------------------------------------------------


def test_each_call_writes_one_audit_row_and_no_job(client: TestClient, mia: str, db) -> None:
    a = listing_id(db, "1 Center St")
    calls = [
        ("get_overview", {"location": POINT}),
        ("list_areas", {}),
        ("search_listings", {}),
        ("search_places", {}),
        ("search_events", {}),
        ("nearby", {"location": POINT}),
        ("get_record", {"type": "listing", "id": a, "include_photos": True}),
        ("list_marks", {}),
        ("get_submission_status", {}),
        ("describe_data", {}),
        ("query_data", {"sql": "SELECT 1"}),
        ("query_data", {"sql": "SELECT * FROM auth.app_user"}),
        ("search_listings", {"price_min": "cheap"}),
        ("no_such_tool", {}),
    ]
    jobs_before = db.execute("SELECT count(*) FROM jobs.procrastinate_jobs").fetchone()[0]
    for tool, args in calls:
        before = audit_count(db)
        call_raw(client, mia, tool, args)
        assert audit_count(db) == before + 1, tool
        row = last_audit(db)
        assert row[4] == "claude" and row[5] == "mcp"
    assert db.execute("SELECT count(*) FROM jobs.procrastinate_jobs").fetchone()[0] == jobs_before
    assert last_audit(db)[:3] == ("unknown_tool", "refused", "unknown_tool")
