"""Optional map layers API against a real database (work package OPT-LAYERS).

The tests need SCOUT_TEST_PG_URL (see conftest.py). They use their own database. No test sends a request.

Checks:
- After install, each provider is off. The list is empty and the feature route returns 404,
  also when the layer has stored features.
- With the provider on, the list holds the layer with style, attribution and import time. The feature
  route returns the features that are not hidden. The bbox filter works.
- A layer with no import (no core.ref_layer row) is not in the list.
- An unknown layer key and a reference layer of another package return 404.
- The routes need a session.
- A live value layer (air quality, weather) does not send a feature that no run saw for longer than its
  age limit. The crime layer has no age limit.
- The place feature of /api/places.geojson sends the Google place ID and the DABS licence type.
"""

from __future__ import annotations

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
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env

PROVIDERS = ("opt-crime-boise", "airnow", "nws-weather")

SEED = """
-- Layers as the import job writes them: crime with 3 points (one hidden), air quality with 1 monitor.
-- The weather layer has no row: no import yet.
INSERT INTO core.ref_layer (key, name, layer_group, source_id, attribution, map_style, note, imported_at,
                            feature_count)
SELECT v.key, v.name, 'other', s.id, v.attribution, v.style::jsonb, v.note, '2026-11-15 12:00+00', v.n
  FROM (VALUES
    ('crime_boise', 'Crime reports (Boise, last 90 days)', 'opt-crime-boise', 'Boise Police Department',
     '{"type": "circle", "color_field": "CrimeType"}', 'One point for each charge.', 3),
    ('air_quality', 'Air quality (AQI now)', 'airnow', 'U.S. EPA AirNow',
     '{"type": "circle", "color_field": "category"}', 'Preliminary data.', 1)
  ) AS v(key, name, source, attribution, style, note, n)
  JOIN core.source s ON s.slug = v.source;

INSERT INTO core.ref_feature (layer_key, external_id, name, geom, properties, source_id, created_by,
                              updated_by, hidden_at, hidden_by)
SELECT v.layer, v.ext, v.name, ST_SetSRID(ST_MakePoint(v.lon, v.lat), 4326)::geography, v.props::jsonb,
       s.id, 'connector:test', 'connector:test',
       CASE WHEN v.hidden THEN now() END, CASE WHEN v.hidden THEN 'user:1' END
  FROM (VALUES
    ('crime_boise', 'c1', 'Larceny/Theft Offenses', -116.20, 43.61, '{"CrimeType": "Property"}', false),
    ('crime_boise', 'c2', 'Assault Offenses', -116.30, 43.60, '{"CrimeType": "Person"}', false),
    ('crime_boise', 'c3', 'Hidden Charge', -116.21, 43.61, '{"CrimeType": "Society"}', true),
    ('air_quality', 'a1', 'Hawthorne', -111.87, 40.73, '{"aqi": 62, "category": "2"}', false)
  ) AS v(layer, ext, name, lon, lat, props, hidden)
  JOIN core.ref_layer l ON l.key = v.layer
  JOIN core.source s ON s.id = l.source_id;
"""


def _session() -> SessionInfo:
    return SessionInfo(
        id=1,
        user_id=7,
        username="tester",
        display_name="Tester",
        role="member",
        mfa_passed=True,
        totp_enrolled=True,
        csrf_token_hash=None,
    )


@pytest.fixture(scope="module")
def layers_db() -> Iterator[str]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "optlayers_" + secrets.token_hex(4)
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
        yield dsn
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def app_and_client(layers_db: str) -> Iterator[tuple]:
    params = conninfo_to_dict(layers_db)
    settings = load_settings(
        make_env(
            SCOUT_DB_HOST=str(params.get("host", "127.0.0.1")),
            SCOUT_DB_PORT=str(params.get("port", "5432")),
            SCOUT_DB_NAME=str(params["dbname"]),
        )
    )
    app = create_app(settings)
    app.dependency_overrides[require_any_session] = _session
    app.dependency_overrides[require_user] = _session
    app.dependency_overrides[check_change] = lambda: None
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        yield app, c


@pytest.fixture
def client(app_and_client: tuple) -> TestClient:
    return app_and_client[1]


@pytest.fixture
def switches(layers_db: str) -> Iterator[psycopg.Connection]:
    """Yield a superuser connection. Set each provider off again after the test."""
    with psycopg.connect(layers_db, autocommit=True) as conn:
        yield conn
        conn.execute("UPDATE jobs.provider SET enabled = false WHERE key = ANY (%s)", (list(PROVIDERS),))
        conn.execute("UPDATE core.ref_layer SET enabled = true")


def turn_on(conn: psycopg.Connection, key: str) -> None:
    conn.execute("UPDATE jobs.provider SET enabled = true WHERE key = %s", (key,))


def test_each_layer_is_off_after_install(client: TestClient) -> None:
    assert client.get("/api/optional-layers").json() == {"layers": []}
    for key in ("crime_boise", "air_quality", "weather_forecast"):
        r = client.get(f"/api/optional-layers/{key}/features.geojson")
        assert r.status_code == 404, key
        assert "off" in r.json()["detail"]


def test_one_switch_turns_on_one_layer(client: TestClient, switches: psycopg.Connection) -> None:
    turn_on(switches, "opt-crime-boise")
    layers = client.get("/api/optional-layers").json()["layers"]
    assert layers == [
        {
            "key": "crime_boise",
            "kind": "crime",
            "name": "Crime reports (Boise, last 90 days)",
            "attribution": "Boise Police Department",
            "note": "One point for each charge.",
            "style": {"type": "circle", "color_field": "CrimeType"},
            "feature_count": 3,
            "imported_at": "2026-11-15T12:00:00Z",
        }
    ]
    assert client.get("/api/optional-layers/air_quality/features.geojson").status_code == 404

    r = client.get("/api/optional-layers/crime_boise/features.geojson")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/geo+json")
    features = r.json()["features"]
    # The hidden feature is not in the result.
    by_name = {f["properties"]["name"]: f for f in features}
    assert {n: f["properties"]["CrimeType"] for n, f in by_name.items()} == {
        "Larceny/Theft Offenses": "Property",
        "Assault Offenses": "Person",
    }
    assert by_name["Larceny/Theft Offenses"]["geometry"] == {"type": "Point", "coordinates": [-116.2, 43.61]}

    boxed = client.get(
        "/api/optional-layers/crime_boise/features.geojson", params={"bbox": "-116.25,43.5,-116.1,43.7"}
    ).json()["features"]
    assert [f["properties"]["name"] for f in boxed] == ["Larceny/Theft Offenses"]
    assert (
        client.get("/api/optional-layers/crime_boise/features.geojson", params={"bbox": "x"}).status_code
        == 400
    )


def test_layer_with_no_import_is_not_in_the_list(client: TestClient, switches: psycopg.Connection) -> None:
    for key in PROVIDERS:
        turn_on(switches, key)
    keys = [layer["key"] for layer in client.get("/api/optional-layers").json()["layers"]]
    assert keys == ["air_quality", "crime_boise"]
    assert client.get("/api/optional-layers/weather_forecast/features.geojson").status_code == 404
    # The layer switch of core.ref_layer also hides a layer.
    switches.execute("UPDATE core.ref_layer SET enabled = false WHERE key = 'air_quality'")
    keys = [layer["key"] for layer in client.get("/api/optional-layers").json()["layers"]]
    assert keys == ["crime_boise"]
    assert client.get("/api/optional-layers/air_quality/features.geojson").status_code == 404


def test_unknown_keys_return_404(client: TestClient, switches: psycopg.Connection) -> None:
    for key in PROVIDERS:
        turn_on(switches, key)
    # fema_flood_zones is a reference layer of another package. This route does not serve it.
    for key in ("nope", "fema_flood_zones"):
        assert client.get(f"/api/optional-layers/{key}/features.geojson").status_code == 404
    assert client.get("/api/optional-layers/Bad-Key/features.geojson").status_code == 422


def test_routes_need_a_session(app_and_client: tuple) -> None:
    app, client = app_and_client
    saved = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    try:
        assert client.get("/api/optional-layers").status_code == 401
        assert client.get("/api/optional-layers/crime_boise/features.geojson").status_code == 401
    finally:
        app.dependency_overrides.update(saved)


WEATHER_SQL = """
INSERT INTO core.ref_layer (key, name, layer_group, source_id, attribution, map_style, imported_at,
                            feature_count)
SELECT 'weather_forecast', 'Weather', 'other', s.id, 'National Weather Service (NOAA)', '{}', now(), 2
  FROM core.source s WHERE s.slug = 'nws-weather';
INSERT INTO core.ref_feature (layer_key, external_id, name, geom, properties, source_id, created_by,
                              updated_by, last_seen_at)
SELECT 'weather_forecast', v.ext, v.name, ST_SetSRID(ST_MakePoint(v.lon, 40.7), 4326)::geography,
       '{"label": "56°F"}', s.id, 'connector:test', 'connector:test', now() - v.age
  FROM (VALUES ('new', 'Sandy', -111.86, interval '11 hours'),
               ('old', 'Lehi', -111.85, interval '13 hours')) AS v(ext, name, lon, age)
  JOIN core.source s ON s.slug = 'nws-weather';
"""


def names(client: TestClient, key: str, **params: str) -> list[str]:
    r = client.get(f"/api/optional-layers/{key}/features.geojson", params=params)
    assert r.status_code == 200, r.text
    return sorted(f["properties"]["name"] for f in r.json()["features"])


def test_old_values_of_a_live_layer_do_not_show(client: TestClient, switches: psycopg.Connection) -> None:
    for key in PROVIDERS:
        turn_on(switches, key)
    try:
        with switches.transaction():
            switches.execute(WEATHER_SQL)  # type: ignore[arg-type]
        # Weather: the limit is 12 hours. The point that no run saw for 13 hours is not in the response.
        assert names(client, "weather_forecast") == ["Sandy"]
        assert names(client, "weather_forecast", bbox="-112,40,-111,41") == ["Sandy"]
        # Air quality: the limit is 3 hours.
        assert names(client, "air_quality") == ["Hawthorne"]
        switches.execute(
            "UPDATE core.ref_feature SET last_seen_at = now() - interval '4 hours' "
            "WHERE layer_key = 'air_quality'"
        )
        assert names(client, "air_quality") == []
        # Crime: no limit. An old report stays.
        switches.execute(
            "UPDATE core.ref_feature SET last_seen_at = now() - interval '60 days' "
            "WHERE layer_key = 'crime_boise'"
        )
        assert names(client, "crime_boise") == ["Assault Offenses", "Larceny/Theft Offenses"]
    finally:
        switches.execute("DELETE FROM core.ref_feature WHERE layer_key = 'weather_forecast'")
        switches.execute("DELETE FROM core.ref_layer WHERE key = 'weather_forecast'")
        switches.execute("UPDATE core.ref_feature SET last_seen_at = now()")


def test_place_feature_has_the_place_id_and_the_licence(
    client: TestClient, switches: psycopg.Connection
) -> None:
    switches.execute(
        """
        INSERT INTO core.place (category, name, geom, google_place_id, alcohol_licence, source_id,
                                created_by, updated_by)
        SELECT v.category, v.name, ST_SetSRID(ST_MakePoint(-111.89, 40.76), 4326)::geography, v.gid,
               v.licence, s.id, 'test:opt-layers', 'test:opt-layers'
          FROM (VALUES ('bar', 'Red Rock Tavern', 'ChIJredrocktavern001', 'Bar; Restaurant - Full Service'),
                       ('coffee', 'Plain Cafe', NULL, NULL)) AS v(category, name, gid, licence)
          JOIN core.source s ON s.slug = 'utah-dabs'
        """
    )
    try:
        features = client.get("/api/places.geojson").json()["features"]
        props = {f["properties"]["name"]: f["properties"] for f in features}
        assert props["Red Rock Tavern"]["google_place_id"] == "ChIJredrocktavern001"
        assert props["Red Rock Tavern"]["alcohol_licence"] == "Bar; Restaurant - Full Service"
        assert props["Plain Cafe"]["google_place_id"] is None
        assert props["Plain Cafe"]["alcohol_licence"] is None
    finally:
        switches.execute("DELETE FROM core.place WHERE created_by = 'test:opt-layers'")
