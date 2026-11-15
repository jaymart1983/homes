"""PLC-02: the places API sends the attribution of each source of a place.

Set SCOUT_TEST_PG_URL to run the test (see conftest.py).

An OSM place and a place with an OSM column (field_source) show "© OpenStreetMap contributors" (ODbL 1.0).
"""

from __future__ import annotations

import base64
import time
from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth import totp
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from tests.app.conftest import ORIGIN, PASSWORD, make_user

PREFIX = "plc02-db "
OSM_TEXT = "© OpenStreetMap contributors"


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


def _code(secret_b32: str) -> str:
    secret = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    return totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))


@pytest.fixture(scope="module")
def places(database: dict) -> Iterator[None]:
    """Three places in a box far from the other test rows: OSM, user with an OSM column, user only."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        osm = conn.execute("SELECT id FROM core.source WHERE slug = 'osm'").fetchone()
        user = conn.execute("SELECT id FROM core.source WHERE slug = 'user'").fetchone()
        assert osm and user
        rows = [
            ("osm row", osm[0], {"name": osm[0]}),
            ("user row with osm hours", user[0], {"opening_hours": osm[0]}),
            ("user row", user[0], {}),
        ]
        for i, (name, source_id, field_source) in enumerate(rows):
            conn.execute(
                """
                INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by, field_source)
                VALUES ('brewery', %s, ST_SetSRID(ST_MakePoint(-111.70 + %s * 0.001, 40.60), 4326)::geography,
                        %s, 'test:plc02', 'test:plc02', %s)
                """,
                (PREFIX + name, i, source_id, psycopg.types.json.Jsonb(field_source)),
            )
    try:
        yield
    finally:
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            conn.execute("DELETE FROM core.place WHERE name LIKE %s", (PREFIX + "%",))


@pytest.fixture(scope="module")
def member(db_settings: Settings, database: dict, places: None) -> Iterator[TestClient]:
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


def test_places_geojson_shows_the_osm_attribution(member: TestClient) -> None:
    r = member.get(
        "/api/places.geojson", params={"category": "brewery", "bbox": "-111.71,40.59,-111.69,40.61"}
    )
    assert r.status_code == 200, r.text
    got = {f["properties"]["name"]: f["properties"] for f in r.json()["features"]}
    assert got[PREFIX + "osm row"]["attribution"] == [OSM_TEXT]
    assert got[PREFIX + "osm row"]["source"] == "osm"
    assert got[PREFIX + "user row with osm hours"]["attribution"] == [OSM_TEXT]
    assert got[PREFIX + "user row"]["attribution"] == []
