"""AI-1 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

Covered checks of the AI-1 row (subsystem-area-intel.md section 11): the explorer and the read paths
still read core.place.status after the area-intel schema, and the explorer shows the AI-1 tables.
The MCP tool search_places filters on status. The tool query_data uses the role scout_readonly, so one
test reads status with that role.
"""

from __future__ import annotations

import base64
import time
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api import photos
from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from tests.app.conftest import ORIGIN, PASSWORD, ROLE_PASSWORD, make_user
from tests.app.test_mcp00_oauth_db import CLAUDE_ID, CLAUDE_REDIRECT, auth_params, new_verifier
from tests.app.test_mcp02_tools_db import call, token_for

# Place name prefix of this module. The fixture removes these rows at the end.
PREFIX = "ai1-db "

# (name, status_user, status_osm, status_overture, expected status)
STATUS_CASES = [
    ("user closed over Overture open", "closed", None, "open", "closed"),
    ("OSM closed over Overture open", None, "closed", "open", "closed"),
    ("Overture permanently_closed", None, None, "permanently_closed", "closed"),
    ("temporarily_closed gives open", None, None, "temporarily_closed", "open"),
    ("gone with OSM open gives open", None, "open", "gone", "open"),
    ("gone alone gives unknown", None, None, "gone", "unknown"),
    ("no votes gives unknown", None, None, None, "unknown"),
]
AI_1_TABLES = {
    "gis_layer",
    "city_link",
    "listing_report",
    "listing_report_layer",
    "permit",
    "activity_item",
    "plan_item",
    "listing_item_link",
    "parcel_district",
    "parcel_document",
    "parcel_point",
    "cluster_rule",
    "amenity_cluster",
    "amenity_cluster_place",
}


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


def _code(secret_b32: str) -> str:
    secret = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    return totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))


@pytest.fixture(scope="module")
def places(database: dict) -> Iterator[None]:
    """Insert the 7 status fixture places in a box far from the other test rows."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        for i, (name, s_user, s_osm, s_ov, _) in enumerate(STATUS_CASES):
            conn.execute(
                """
                INSERT INTO core.place (category, name, geom, status_user, status_user_by, status_osm,
                                        status_overture, source_id, created_by, updated_by)
                SELECT 'restaurant', %s,
                       ST_SetSRID(ST_MakePoint(-111.86 + %s * 0.001, 40.72), 4326)::geography,
                       %s, CASE WHEN %s::text IS NOT NULL THEN 'user:1' END, %s, %s,
                       id, 'test:ai1', 'test:ai1'
                  FROM core.source WHERE slug = 'user'
                """,
                (PREFIX + name, i, s_user, s_user, s_osm, s_ov),
            )
    try:
        yield
    finally:
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            conn.execute("DELETE FROM core.place WHERE name LIKE %s", (PREFIX + "%",))


@pytest.fixture(scope="module")
def member(db_settings: Settings, database: dict, places: None) -> Iterator[TestClient]:
    """A client with a full session of a member."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        username = make_user(conn, "member")
    with TestClient(create_app(db_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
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
        yield c


def test_status_has_the_expected_value_in_the_7_cases(superuser: psycopg.Connection, places: None) -> None:
    got = dict(superuser.execute("SELECT name, status FROM core.place WHERE name LIKE %s", (PREFIX + "%",)))
    assert got == {PREFIX + name: expected for name, *_, expected in STATUS_CASES}


def test_explorer_catalog_shows_status_as_generated(member: TestClient) -> None:
    info = member.get("/api/explorer/tables/core/place").json()
    status_col = next(col for col in info["columns"] if col["name"] == "status")
    assert status_col["generated"] is True
    assert status_col["comment"]
    geom_m = next(col for col in info["columns"] if col["name"] == "geom_m")
    assert geom_m["generated"] is True


def test_explorer_filters_read_status(member: TestClient) -> None:
    for value, count in (("closed", 3), ("open", 2), ("unknown", 2)):
        r = member.get(
            "/api/explorer/tables/core/place/rows",
            params={"f": [f"status:eq:{value}"], "q": PREFIX.strip(), "limit": 100},
        )
        assert r.status_code == 200, r.text
        rows = [row for row in r.json()["rows"] if row["name"].startswith(PREFIX)]
        assert len(rows) == count, (value, rows)
        assert {row["status"] for row in rows} == {value}
        assert all(row["geom_m"] is not None for row in rows)


def test_explorer_sql_reads_status(member: TestClient) -> None:
    r = member.post(
        "/api/explorer/sql",
        json={
            "sql": f"SELECT status, count(*) AS n FROM core.place WHERE name LIKE '{PREFIX}%' GROUP BY status"
        },
        headers=_csrf(member),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    rows = body["rows"]
    if rows and isinstance(rows[0], list):
        rows = [dict(zip(body["columns"], row, strict=True)) for row in rows]
    assert {row["status"]: row["n"] for row in rows} == {"closed": 3, "open": 2, "unknown": 2}


def test_places_geojson_shows_status(member: TestClient) -> None:
    r = member.get(
        "/api/places.geojson", params={"category": "restaurant", "bbox": "-111.87,40.71,-111.84,40.73"}
    )
    assert r.status_code == 200, r.text
    got = {f["properties"]["name"]: f["properties"]["status"] for f in r.json()["features"]}
    assert got == {PREFIX + name: expected for name, *_, expected in STATUS_CASES}


def test_query_data_role_filters_by_status(database: dict, places: None) -> None:
    dsn = psycopg.conninfo.make_conninfo(database["dsn"], user="scout_readonly", password=ROLE_PASSWORD)
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            "SELECT count(*) FROM core.place WHERE name LIKE %s AND status = 'closed'", (PREFIX + "%",)
        ).fetchone()
        assert row == (3,)
        for table in sorted(AI_1_TABLES):
            conn.execute(f"SELECT count(*) FROM core.{table}")  # noqa: S608 - fixed names.


def test_mcp_search_places_filters_by_status(db_settings: Settings, database: dict, places: None) -> None:
    """Call the MCP tool search_places with each status value. Each call returns only that status."""
    expected: dict[str, set[str]] = {"closed": set(), "open": set(), "unknown": set()}
    for case_name, *_, value in STATUS_CASES:
        expected[value].add(PREFIX + case_name)
    with (
        psycopg.connect(database["dsn"], autocommit=True) as conn,
        TestClient(create_app(db_settings), base_url=ORIGIN) as c,
    ):
        c.app.state.img_proxy = photos.ProxyConfig(key=bytes(32))  # type: ignore[attr-defined]
        # The Claude client row comes from the first /authorize request.
        assert c.get("/authorize", params=auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())).status_code
        token = token_for(conn, db_settings, make_user(conn, "member"))
        base = {"name": PREFIX.strip(), "categories": ["restaurant"], "limit": 50}
        for value, names in expected.items():
            out = call(c, token, "search_places", {**base, "status": [value]})
            got = [p for p in out["places"] if p["name"].startswith(PREFIX)]
            assert {p["name"] for p in got} == names, value
            assert {p["status"] for p in got} == {value}
        # Two values together give the two sets. The default leaves out the closed places.
        out = call(c, token, "search_places", {**base, "status": ["closed", "unknown"]})
        got_names = {p["name"] for p in out["places"] if p["name"].startswith(PREFIX)}
        assert got_names == expected["closed"] | expected["unknown"]
        out = call(c, token, "search_places", base)
        got_names = {p["name"] for p in out["places"] if p["name"].startswith(PREFIX)}
        assert got_names == expected["open"] | expected["unknown"]


def test_explorer_catalog_lists_the_ai_1_tables(member: TestClient) -> None:
    r = member.get("/api/explorer/catalog")
    assert r.status_code == 200
    tables = {t["name"] for t in r.json()["tables"] if t["schema"] == "core"}
    assert AI_1_TABLES <= tables
    info = member.get("/api/explorer/tables/core/listing_item_link").json()
    assert {fk["ref_table"] for fk in info["foreign_keys"]} >= {"permit", "activity_item", "plan_item"}
