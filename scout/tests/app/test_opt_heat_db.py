"""Price heat layer and area demographics against a real database (work package OPT-HEAT).

The tests need SCOUT_TEST_PG_URL (see conftest.py). They use their own database. No test sends a request.

Checks:
- With the switch off (install default), /api/heat.geojson returns 404. /api/heat/config says off.
- Only the admin can change the switch.
- With the switch on, the cells hold only the rows of the default map (active or coming soon, not hidden,
  in the band, no builder plan, known price). A cell with fewer than 3 listings is not in the result.
- /api/areas/{id}/demographics returns the latest Census values with period and source.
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

from scout.api import heat
from scout.api.app import create_app
from scout.api.config import load_settings
from scout.auth.deps import check_change, require_admin, require_any_session, require_user
from scout.auth.sessions import SessionInfo
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env

BBOX = "-112.0,40.6,-111.8,40.8"

SEED = """
INSERT INTO core.source (slug, name, kind) VALUES ('heat-test', 'Heat test rows', 'api');

-- Group A: 5 counted homes in one small block near -111.90, 40.70, plus 5 rows that must not count.
INSERT INTO core.listing (address_line, address_key, geom, status, list_price, in_band, sqft,
                          is_builder_plan, listing_kind, source_id, created_by, updated_by, hidden_at)
SELECT v.n || ' Heat St', v.n || ' heat st',
       ST_SetSRID(ST_MakePoint(-111.9 + v.n * 0.00001, 40.7), 4326)::geography,
       v.status, v.price, v.in_band, v.sqft, v.plan, CASE WHEN v.plan THEN 'builder_plan' ELSE 'mls' END,
       s.id, 'test', 'test', CASE WHEN v.hidden THEN now() END
  FROM (VALUES (1, 'active', 400000, true, 2000, false, false),
               (2, 'active', 500000, true, 2500, false, false),
               (3, 'active', 600000, true, 3000, false, false),
               (4, 'coming_soon', 450000, true, 200, false, false),  -- too small for ppsf
               (5, 'active', 550000, true, 2200, false, false),
               (6, 'pending', 9000000, true, 2000, false, false),    -- not active
               (7, 'active', 1300000, false, 2000, false, false),    -- out of band
               (8, 'active', 990000, true, 2000, true, false),       -- builder plan
               (9, 'active', 990000, true, 2000, false, true),       -- hidden
               (10, 'active', NULL, true, 2000, false, false)        -- no price
       ) AS v(n, status, price, in_band, sqft, plan, hidden),
       core.source s
 WHERE s.slug = 'heat-test';

-- Group B: 2 homes far away. The cell has too few listings.
INSERT INTO core.listing (address_line, address_key, geom, status, list_price, in_band, sqft,
                          source_id, created_by, updated_by)
SELECT n || ' Lone St', n || ' lone st',
       ST_SetSRID(ST_MakePoint(-111.82 + n * 0.00001, 40.78), 4326)::geography,
       'active', 700000, true, 2000, s.id, 'test', 'test'
  FROM generate_series(1, 2) n, core.source s WHERE s.slug = 'heat-test';

-- One area with Census values of two periods.
INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
SELECT 'ut-heat-test', 'Heat Test City', 'city', 'utah',
       ST_Multi(ST_MakeEnvelope(-112, 40.6, -111.8, 40.8, 4326))::geography, s.id, 'test', 'test'
  FROM core.source s WHERE s.slug = 'heat-test';
INSERT INTO core.area_metric (area_id, metric_key, period_start, source_id, value)
SELECT a.id, v.key, v.period::date, s.id, v.value
  FROM (VALUES ('acs_population', '2019-01-01', 80000),
               ('acs_population', '2020-01-01', 95000),
               ('acs_median_home_value', '2020-01-01', 560000),
               ('acs_owner_occupied_share', '2020-01-01', 70.0)) AS v(key, period, value),
       core.area a, core.source s
 WHERE a.slug = 'ut-heat-test' AND s.slug = 'census-acs';
"""


def _session(role: str) -> SessionInfo:
    return SessionInfo(
        id=1,
        user_id=7,
        username="tester",
        display_name="Tester",
        role=role,
        mfa_passed=True,
        totp_enrolled=True,
        csrf_token_hash=None,
    )


@pytest.fixture(scope="module")
def heat_db() -> Iterator[str]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "optheat_" + secrets.token_hex(4)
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
def app_and_client(heat_db: str) -> Iterator[tuple]:
    params = conninfo_to_dict(heat_db)
    settings = load_settings(
        make_env(
            SCOUT_DB_HOST=str(params.get("host", "127.0.0.1")),
            SCOUT_DB_PORT=str(params.get("port", "5432")),
            SCOUT_DB_NAME=str(params["dbname"]),
        )
    )
    app = create_app(settings)
    member = lambda: _session("member")  # noqa: E731
    app.dependency_overrides[require_any_session] = member
    app.dependency_overrides[require_user] = member
    app.dependency_overrides[check_change] = lambda: None
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        yield app, c


@pytest.fixture
def client(app_and_client: tuple) -> TestClient:
    return app_and_client[1]


@pytest.fixture
def switch(heat_db: str) -> Iterator[psycopg.Connection]:
    """Yield a superuser connection. Set the switch off again after the test."""
    with psycopg.connect(heat_db, autocommit=True) as conn:
        yield conn
        conn.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (heat.SETTING_KEY,))


def test_install_defaults_are_off(heat_db: str) -> None:
    """The provider census-acs, the schedule census.acs and the heat switch are off after install."""
    with psycopg.connect(heat_db) as conn:
        row = conn.execute(
            "SELECT enabled, egress_class, hosts, path_prefixes, daily_request_budget"
            " FROM jobs.provider WHERE key = 'census-acs'"
        ).fetchone()
        assert row == (False, "open_data", ["api.census.gov"], ["/data/"], 40)
        assert conn.execute("SELECT enabled FROM jobs.schedule WHERE kind = 'census.acs'").fetchone() == (
            False,
        )
        setting = conn.execute("SELECT value FROM ops.setting WHERE key = 'optional.price_heat'").fetchone()
        assert setting == (False,)
        n = conn.execute("SELECT count(*) FROM core.metric_def WHERE key LIKE 'acs\\_%%'").fetchone()
        assert n == (12,)
        src = conn.execute("SELECT provider_key, kind FROM core.source WHERE slug = 'census-acs'").fetchone()
        assert src == ("census-acs", "api")


def test_layer_is_off_after_install(client: TestClient) -> None:
    assert client.get("/api/heat/config").json()["enabled"] is False
    r = client.get("/api/heat.geojson", params={"bbox": BBOX, "zoom": 13})
    assert r.status_code == 404
    assert heat.SETTING_KEY in r.json()["detail"]


def test_only_the_admin_can_change_the_switch(app_and_client: tuple, switch: psycopg.Connection) -> None:
    app, client = app_and_client
    r = client.put("/api/heat/config", json={"enabled": True})
    assert r.status_code == 403
    app.dependency_overrides[require_admin] = lambda: _session("admin")
    try:
        r = client.put("/api/heat/config", json={"enabled": True})
        assert r.status_code == 200 and r.json() == {"enabled": True}
        assert client.put("/api/heat/config", json={"enabled": "yes"}).status_code == 422
    finally:
        app.dependency_overrides.pop(require_admin, None)
    row = switch.execute(
        "SELECT value, updated_by FROM ops.setting WHERE key = %s", (heat.SETTING_KEY,)
    ).fetchone()
    assert row == (True, "user:7")
    assert client.get("/api/heat/config").json()["enabled"] is True


def test_cells_count_only_default_map_rows(client: TestClient, switch: psycopg.Connection) -> None:
    switch.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (heat.SETTING_KEY,))
    r = client.get("/api/heat.geojson", params={"bbox": BBOX, "zoom": 13})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/geo+json")
    fc = r.json()
    # Group B has 2 homes. Its cell is not in the result.
    assert len(fc["features"]) == 1
    props = fc["features"][0]["properties"]
    assert props["count"] == 5
    assert props["median"] == 500000
    assert fc["legend"]["measure"] == "price"
    # ETag
    again = client.get(
        "/api/heat.geojson", params={"bbox": BBOX, "zoom": 13}, headers={"If-None-Match": r.headers["etag"]}
    )
    assert again.status_code == 304


def test_price_per_square_foot_skips_small_homes(client: TestClient, switch: psycopg.Connection) -> None:
    switch.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (heat.SETTING_KEY,))
    fc = client.get("/api/heat.geojson", params={"bbox": BBOX, "zoom": 13, "measure": "ppsf"}).json()
    (cell,) = fc["features"]
    assert cell["properties"]["count"] == 4
    assert cell["properties"]["median"] == 200.0
    assert fc["legend"]["unit"] == "USD per square foot"


def test_wide_view_gives_no_cells_and_no_error(client: TestClient, switch: psycopg.Connection) -> None:
    # The web app sends this box for a far zoom-out. PostGIS refuses a geography box of this size.
    world = "-180,-85,180,85"
    assert client.get("/api/heat.geojson", params={"bbox": world, "zoom": 2}).status_code == 404
    switch.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (heat.SETTING_KEY,))
    for params in (
        {"bbox": world, "zoom": 2},
        {"bbox": world, "zoom": 13},
        {"bbox": "-180,-90,180,90", "zoom": 0},
        {"bbox": "-170,10,20,70", "zoom": 9},
        {"bbox": BBOX, "zoom": 5},
    ):
        r = client.get("/api/heat.geojson", params=params)
        assert r.status_code == 200, params
        fc = r.json()
        assert fc["features"] == [], params
        assert fc["legend"]["measure"] == "price" and fc["legend"]["min_count"] == heat.MIN_COUNT


def test_large_view_below_the_width_limit_has_cells(client: TestClient, switch: psycopg.Connection) -> None:
    switch.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (heat.SETTING_KEY,))
    for bbox in ("-170,-80,0,80", "-150,20,-60,60", "-125,25,-95,50"):
        r = client.get("/api/heat.geojson", params={"bbox": bbox, "zoom": 6})
        assert r.status_code == 200, bbox
        counts = [f["properties"]["count"] for f in r.json()["features"]]
        # Group A (5) and group B (2) are in one large cell or in two cells. Group A is always there.
        assert sum(counts) in (5, 7), bbox


def test_cell_at_the_view_edge_is_complete(client: TestClient, switch: psycopg.Connection) -> None:
    switch.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (heat.SETTING_KEY,))
    full = client.get("/api/heat.geojson", params={"bbox": BBOX, "zoom": 13}).json()
    (want,) = full["features"]
    # Each edge cuts through group A (longitude -111.89999 to -111.89995, latitude 40.7).
    # Only homes 4 and 5, or only homes 1 and 2, are inside the first two boxes.
    for bbox in (
        "-111.899965,40.6,-111.8,40.8",
        "-112.0,40.6,-111.899975,40.8",
        "-112.0,40.7000001,-111.8,40.8",
        "-112.0,40.6,-111.8,40.6999999",
        "-111.899975,40.7000001,-111.899965,40.7000002",
    ):
        fc = client.get("/api/heat.geojson", params={"bbox": bbox, "zoom": 13}).json()
        assert len(fc["features"]) == 1, bbox
        got = fc["features"][0]
        assert got["id"] == want["id"], bbox
        assert got["properties"] == want["properties"], bbox
        assert got["geometry"] == want["geometry"], bbox
    # A view that does not touch the cell of group A has no cell.
    away = client.get("/api/heat.geojson", params={"bbox": "-111.7,40.6,-111.6,40.65", "zoom": 13}).json()
    assert away["features"] == []


def test_bad_parameters(client: TestClient, switch: psycopg.Connection) -> None:
    switch.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (heat.SETTING_KEY,))
    assert client.get("/api/heat.geojson", params={"bbox": "1,2,3"}).status_code == 400
    assert client.get("/api/heat.geojson", params={"bbox": BBOX, "measure": "rent"}).status_code == 422
    assert client.get("/api/heat.geojson").status_code == 422


def test_area_demographics(client: TestClient, heat_db: str) -> None:
    with psycopg.connect(heat_db) as conn:
        area_id = conn.execute("SELECT id FROM core.area WHERE slug = 'ut-heat-test'").fetchone()[0]  # type: ignore[index]
    body = client.get(f"/api/areas/{area_id}/demographics").json()
    assert body["area"]["slug"] == "ut-heat-test"
    assert body["provider_enabled"] is False
    assert body["source"]["licence"].startswith("Public domain")
    keys = [m["key"] for m in body["metrics"]]
    assert keys == ["acs_population", "acs_median_home_value", "acs_owner_occupied_share"]
    pop = body["metrics"][0]
    assert pop["value"] == 95000 and pop["period"] == "ACS 5-year 2020 to 2024"
    assert pop["unit"] == "persons"
    assert client.get("/api/areas/999999/demographics").status_code == 404
