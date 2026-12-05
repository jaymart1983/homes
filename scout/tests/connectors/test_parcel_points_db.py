"""Database tests of the parcel point import (work package AI-9).

The tests run only when SCOUT_TEST_PG_URL is set (see tests/jobs/conftest.py).
scout/ops/ci/parcel-points.sh starts an empty postgis/postgis:16-3.6 server and sets the variable.

Each run uses the real egress client (scout.egress.http) with an httpx mock transport. The transport
answers with fixture data, so no request leaves the computer. The tests connect as scout_worker,
so they also prove the grants of the worker role.

Checks of design row AI-9:
- B3 pages with a position and maxAllowableOffset, 80 or fewer pages each day. The import keeps a point
  inside each polygon and no polygon.
- The Sugar House box sums to 2,669 units within 5 %.
- Lehi layer 51 counts apartment units. Hotel rooms and storage units are not housing units.
- The Ada is_res count is within 2 % of the distinct PARCEL values of resichar.dbf.
- The request limits: 80, 30 and 12 each day, and 230 or fewer for one import of all sources.

Checks of the review of AI-9:
- The row count of the layer: a short answer or new object ids hold the import, also the first import.
- Two runs of one source at the same time: the second run sends no request.
- A B3 run reads 30 pages or fewer. A cycle that reaches its request limit is held (kind limit).
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable, Iterator
from datetime import date
from typing import Any
from urllib.parse import parse_qs

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from scout.connectors import parcel_points as pp
from scout.egress.http import EgressHttpClient
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunError, execute_run
from tests.connectors import parcel_points_fixture as fx
from tests.jobs import fakes
from tests.jobs.conftest import CLEAN_SQL, database, test_sink  # noqa: F401

SLCO_HOST, SLCO_PATH = "apps.saltlakecounty.gov", "/slcogis/rest/services/Land/MapServer/1/query"
LEHI_HOST = "services5.arcgis.com"
LEHI_PATH = "/rObWD7PYeLl9jJPT/arcgis/rest/services/Parcels_for_AGOL/FeatureServer/51/query"
ADA_FILE_HOST, ADA_LAYER_HOST = "adacountyassessor.org", "services2.arcgis.com"
ADA_LAYER_PATH = "/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5/query"
PROVIDERS = ("slco-res-units", "lehi-res-units", "ada-res-units")

AI9_CLEAN_SQL = """
DELETE FROM core.parcel_point;
UPDATE jobs.parcel_point_import
   SET state = 'idle', cycle_first_run_id = NULL, cycle_started_at = NULL, cursor_value = 0, pages_done = 0,
       rows_done = 0, rows_skipped = 0, hold_reason = NULL, hold_kind = NULL, completed_at = NULL,
       completed_run_id = NULL,
       point_count = NULL, res_count = NULL, unit_sum = NULL, as_of = NULL;
"""

AI9_READY_SQL = """
UPDATE ops.setting SET value = 'false', updated_by = 'test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0
 WHERE key IN ('slco-res-units', 'lehi-res-units', 'ada-res-units');
UPDATE jobs.provider SET daily_request_budget = 80 WHERE key = 'slco-res-units';
DELETE FROM jobs.egress_host;
INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled)
VALUES ('parcel_points.slco', 'slco-res-units', NULL, '{}', interval '12 hours', false),
       ('parcel_points.lehi', 'lehi-res-units', NULL, '{}', interval '1 day', false),
       ('parcel_points.ada',  'ada-res-units',  NULL, '{}', interval '1 day', false)
ON CONFLICT (kind, area_id) DO NOTHING;
"""


def test_migration_seeds(database: dict[str, str]) -> None:  # noqa: F811
    """This test runs first, before a test empties jobs.schedule."""
    with psycopg.connect(database["dsn"], autocommit=True, row_factory=dict_row) as conn:
        providers = {
            r["key"]: r
            for r in conn.execute(
                "SELECT * FROM jobs.provider WHERE key = ANY(%s)", (list(PROVIDERS),)
            ).fetchall()
        }
        assert set(providers) == set(PROVIDERS)
        assert all(not p["enabled"] and p["egress_class"] == "open_data" for p in providers.values())
        assert providers["slco-res-units"]["min_gap_ms"] == 3000
        assert providers["slco-res-units"]["daily_request_budget"] == 80
        assert providers["lehi-res-units"]["min_gap_ms"] == 3000
        assert providers["ada-res-units"]["min_gap_ms"] == 10000
        assert providers["ada-res-units"]["daily_request_budget"] == 12
        assert all(p["path_prefixes"] for p in providers.values())
        sources = conn.execute(
            "SELECT slug, provider_key, licence, attribution FROM core.source WHERE slug = ANY(%s)",
            (list(PROVIDERS),),
        ).fetchall()
        assert {s["slug"] for s in sources} == set(PROVIDERS)
        assert all(s["provider_key"] == s["slug"] and s["licence"] and s["attribution"] for s in sources)
        states = conn.execute("SELECT * FROM jobs.parcel_point_import ORDER BY source_slug").fetchall()
        assert [(s["source_slug"], s["county_fips"], s["state"]) for s in states] == [
            ("ada-res-units", "16001", "idle"),
            ("lehi-res-units", "49049", "idle"),
            ("slco-res-units", "49035", "idle"),
        ]
        grants = conn.execute(
            "SELECT grantee, privilege_type FROM information_schema.role_table_grants "
            "WHERE table_schema = 'jobs' AND table_name = 'parcel_point_import'"
        ).fetchall()
        by_role: dict[str, set[str]] = {}
        for g in grants:
            by_role.setdefault(g["grantee"], set()).add(g["privilege_type"])
        assert by_role["scout_worker"] == {"SELECT", "INSERT", "UPDATE"}
        assert by_role["scout_app"] == {"SELECT"} and by_role["scout_explorer"] == {"SELECT"}
        assert "scout_readonly" not in by_role


def test_migration_schedules_are_off(database: dict[str, str]) -> None:  # noqa: F811
    with psycopg.connect(database["dsn"], autocommit=True, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT kind, enabled, run_interval FROM jobs.schedule WHERE kind LIKE 'parcel_points.%'"
        ).fetchall()
    if not rows:
        pytest.skip("An other test module emptied jobs.schedule before this test.")
    assert {r["kind"] for r in rows} == {"parcel_points.slco", "parcel_points.lehi", "parcel_points.ada"}
    assert all(not r["enabled"] for r in rows)
    hours = {r["kind"]: r["run_interval"].total_seconds() / 3600 for r in rows}
    # A B3 run reads 30 pages or fewer. Two runs each day keep the import at 3 days.
    assert hours == {"parcel_points.slco": 12, "parcel_points.lehi": 24, "parcel_points.ada": 24}


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, str]]:  # noqa: F811
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(AI9_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(AI9_READY_SQL)  # type: ignore[arg-type]
    fakes.reset()
    yield database


@pytest.fixture
def su(db: dict[str, str]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db["dsn"], autocommit=True, row_factory=dict_row) as conn:
        yield conn


Handler = Callable[[httpx.Request], httpx.Response]


def run(dsn: str, connector_key: str, handler: Handler, **kwargs: Any) -> Any:
    async def go() -> Any:
        pool = fakes.worker_pool(dsn)
        await pool.open(wait=True)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(handler))
        try:
            return await execute_run(pool, get_connector(connector_key), egress=client, **kwargs)
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(go())


def slco_layer(features: list[dict[str, Any]] | None = None, page_size: int = 50) -> fx.MockLayer:
    if features is None:
        features = fx.load_features("slco_sugar_house.json")
    return fx.MockLayer(SLCO_HOST, SLCO_PATH, features, page_size=page_size)


def run_slco(db: dict[str, str], layer: fx.MockLayer, **params: Any) -> Any:  # noqa: F811
    return run(db["worker"], pp.SLCO.connector_key, layer.handler, params=params)


def state(su: psycopg.Connection, slug: str = "slco-res-units") -> dict[str, Any]:
    row = su.execute("SELECT * FROM jobs.parcel_point_import WHERE source_slug = %s", (slug,)).fetchone()
    assert row is not None
    return row  # type: ignore[return-value]


def totals(su: psycopg.Connection, slug: str = "slco-res-units") -> dict[str, Any]:
    row = su.execute(
        """
        SELECT count(*) AS points, count(*) FILTER (WHERE p.is_res) AS res,
               coalesce(sum(p.units) FILTER (WHERE p.is_res), 0)::float8 AS units
          FROM core.parcel_point p JOIN core.source s ON s.id = p.source_id WHERE s.slug = %s
        """,
        (slug,),
    ).fetchone()
    assert row is not None
    return row  # type: ignore[return-value]


# ---------------------------------------------------------------- Salt Lake County


def test_slco_import_over_two_runs(db: dict[str, str], su: psycopg.Connection) -> None:
    layer = slco_layer()
    first = run_slco(db, layer, max_pages=2)
    assert first.outcome == "ok" and first.requests_made == 2 and first.complete_pull is False
    after_first = state(su)
    assert after_first["state"] == "running" and after_first["pages_done"] == 2
    assert after_first["cycle_first_run_id"] == first.run_id and after_first["rows_done"] == 100
    assert totals(su)["points"] == 100

    second = run_slco(db, layer)
    # 2 pages and the row count of the layer.
    assert second.outcome == "ok" and second.requests_made == 3 and second.complete_pull is True
    assert [r.url.params["where"] for r in layer.count_requests] == ["num_housing_units > 0"]
    end = su.execute("SELECT payload FROM raw.record WHERE external_id = 'slco#done'").fetchone()
    assert end is not None and end["payload"]["count"] == 156
    done = state(su)
    assert done["state"] == "idle" and done["cycle_first_run_id"] is None and done["pages_done"] == 4
    assert (
        done["completed_run_id"] == second.run_id and done["point_count"] == 156 and done["res_count"] == 156
    )
    assert done["as_of"] is not None and done["rows_skipped"] == 0

    # The second run continued after the last OBJECTID of the first run. No page was read two times.
    wheres = [r.url.params["where"] for r in layer.requests]
    cursors = [int(w.rsplit("> ", 1)[1]) for w in wheres]
    assert cursors[0] == 0 and cursors == sorted(set(cursors)) and len(cursors) == 4
    assert cursors[2] == after_first["cursor_value"]
    assert all(r.url.params["maxAllowableOffset"] == "0.00002" for r in layer.requests)
    assert all("own" not in r.url.params["outFields"].lower() for r in layer.requests)

    # Design check: the Sugar House box sums to 2,669 units within 5 %.
    result = totals(su)
    assert result["points"] == 156 and result["res"] == 156
    assert abs(result["units"] - 2669) <= 2669 * 0.05
    assert done["unit_sum"] == result["units"]
    rows = su.execute(
        "SELECT county_fips, ST_SRID(geom_m) AS srid, last_run_id, land_use FROM core.parcel_point"
    ).fetchall()
    assert {r["county_fips"] for r in rows} == {"49035"} and {r["srid"] for r in rows} == {5070}
    assert {r["last_run_id"] for r in rows} == {first.run_id, second.run_id}
    assert all(r["land_use"] for r in rows)

    # The ledger has one row for each request. The schedule moved about 365 days forward.
    assert su.execute("SELECT count(*) AS n FROM jobs.request_log WHERE outcome = 'ok'").fetchone()["n"] == 5  # type: ignore[index]
    due = su.execute(
        "SELECT (next_due_at - now()) AS wait FROM jobs.schedule WHERE kind = 'parcel_points.slco'"
    ).fetchone()
    assert due is not None and 364 <= due["wait"].days <= 365


def test_slco_point_is_inside_the_polygon_and_no_polygon_is_stored(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    features = fx.load_features("slco_sugar_house.json")
    run_slco(db, slco_layer(features, page_size=2000))
    # PostGIS checks the point of each parcel against the source polygon.
    for feature in features:
        rings = feature["geometry"]["rings"]
        polygon = json.dumps({"type": "Polygon", "coordinates": rings})
        row = su.execute(
            """
            SELECT ST_Contains(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)),
                               ST_Transform(geom_m, 4326)) AS inside
              FROM core.parcel_point WHERE county_fips = '49035' AND apn_norm = %s
            """,
            (polygon, feature["attributes"]["parcel_id"]),
        ).fetchone()
        assert row is not None and row["inside"], feature["attributes"]["parcel_id"]
    raws = su.execute("SELECT external_id, payload::text AS body FROM raw.record ORDER BY id").fetchall()
    assert [r["external_id"] for r in raws] == ["slco:page:000000000000", "slco#done"]
    assert all("rings" not in r["body"] and "own" not in r["body"].lower() for r in raws)
    page = json.loads(raws[0]["body"])
    assert len(page["rows"]) == 156 and all(len(row) == 6 for row in page["rows"])


def test_slco_fresh_import_sends_no_request(db: dict[str, str], su: psycopg.Connection) -> None:
    layer = slco_layer(page_size=2000)
    run_slco(db, layer)
    again = run_slco(db, layer)
    assert again.outcome == "ok" and again.requests_made == 0 and len(layer.requests) == 1
    assert totals(su)["points"] == 156
    # refresh_days is the age that permits a new import. An import of today is too young.
    assert run_slco(db, layer, refresh_days=30).requests_made == 0
    su.execute("UPDATE jobs.parcel_point_import SET completed_at = now() - interval '31 days'")
    assert run_slco(db, layer, refresh_days=30).requests_made == 2


def test_slco_restart_removes_old_points_and_old_raw_pages(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    features = fx.load_features("slco_sugar_house.json")
    run_slco(db, slco_layer(features, page_size=50))
    gone = {f["attributes"]["parcel_id"] for f in features[:3]}
    rest = [dict(f, attributes=dict(f["attributes"])) for f in features[3:]]
    rest[0]["attributes"]["num_housing_units"] = 77.0
    result = run_slco(db, slco_layer(rest, page_size=80), restart=True)
    assert result.outcome == "ok" and result.complete_pull
    assert totals(su)["points"] == 153
    left = su.execute(
        "SELECT apn_norm FROM core.parcel_point WHERE apn_norm = ANY(%s)", (list(gone),)
    ).fetchall()
    assert left == []
    changed = su.execute(
        "SELECT units FROM core.parcel_point WHERE apn_norm = %s", (rest[0]["attributes"]["parcel_id"],)
    ).fetchone()
    assert changed is not None and changed["units"] == 77.0
    current = su.execute(
        "SELECT external_id, last_run_id FROM raw.record WHERE is_current ORDER BY external_id"
    ).fetchall()
    assert all(r["last_run_id"] == result.run_id for r in current)
    assert len([r for r in current if ":page:" in r["external_id"]]) == 2
    assert state(su)["point_count"] == 153


def test_slco_shrink_guard_holds_the_import(
    db: dict[str, str], su: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pp, "SHRINK_MIN_POINTS", 100)
    features = fx.load_features("slco_sugar_house.json")
    run_slco(db, slco_layer(features, page_size=2000))
    small = slco_layer(features[:20], page_size=2000)
    held = run_slco(db, small, restart=True)
    assert held.outcome == "ok"
    st = state(su)
    assert st["state"] == "held" and "20 points" in st["hold_reason"] and st["point_count"] == 156
    assert totals(su)["points"] == 156
    notes = su.execute(
        "SELECT severity, body FROM ops.notification WHERE kind = 'parcel_points.held'"
    ).fetchall()
    assert len(notes) == 1 and notes[0]["severity"] == "alert"

    # A held import sends no request.
    idle = run_slco(db, small)
    assert idle.outcome == "ok" and idle.requests_made == 0 and state(su)["state"] == "held"
    # allow_shrink accepts the result with no request.
    released = run_slco(db, small, allow_shrink=True)
    assert released.outcome == "ok" and released.requests_made == 0 and len(small.requests) == 1
    st = state(su)
    assert st["state"] == "idle" and st["hold_reason"] is None and st["point_count"] == 20
    assert totals(su)["points"] == 20


def test_slco_empty_source_never_removes_the_points(db: dict[str, str], su: psycopg.Connection) -> None:
    run_slco(db, slco_layer(page_size=2000))
    empty = run_slco(db, slco_layer([], page_size=2000), restart=True)
    assert empty.outcome == "ok" and empty.requests_made == 2
    assert state(su)["state"] == "held" and totals(su)["points"] == 156


def test_slco_daily_limit(db: dict[str, str], su: psycopg.Connection) -> None:
    su.execute("UPDATE jobs.provider SET daily_request_budget = 3 WHERE key = 'slco-res-units'")
    layer = slco_layer(page_size=40)
    first = run_slco(db, layer)
    assert first.outcome == "ok" and first.requests_made == 3 and len(layer.requests) == 3
    assert state(su)["state"] == "running" and state(su)["pages_done"] == 3
    refused = run_slco(db, layer)
    assert refused.outcome == "budget" and refused.requests_made == 0 and len(layer.requests) == 3
    assert state(su)["pages_done"] == 3
    # The next day: the old ledger rows do not count.
    su.execute("UPDATE jobs.request_log SET at = at - interval '2 days'")
    last = run_slco(db, layer)
    assert last.outcome == "ok" and last.requests_made == 2 and state(su)["state"] == "idle"
    assert totals(su)["points"] == 156


def test_slco_code_limit_is_80_each_day(db: dict[str, str], su: psycopg.Connection) -> None:
    su.execute("UPDATE jobs.provider SET daily_request_budget = 5000 WHERE key = 'slco-res-units'")
    features = [
        {
            "attributes": {
                "OBJECTID": i,
                "parcel_id": f"{i:014d}",
                "num_housing_units": 1.0,
                "property_type": "111",
            },
            "geometry": {"rings": [[[-111.9, 40.7], [-111.899, 40.7], [-111.899, 40.701], [-111.9, 40.701]]]},
        }
        for i in range(1, 91)
    ]
    layer = slco_layer(features, page_size=1)
    result = run_slco(db, layer, max_pages=1000)
    assert result.outcome == "ok" and result.requests_made == 80 and result.complete_pull is False
    assert state(su)["pages_done"] == 80 and state(su)["state"] == "running"
    # The limit of the day also stops the row count. Day 2: 10 pages, then no request is left for the count.
    su.execute("UPDATE jobs.request_log SET at = at - interval '1 day'")
    su.execute("UPDATE jobs.provider SET daily_request_budget = 10 WHERE key = 'slco-res-units'")
    day2 = run_slco(db, layer, max_pages=1000)
    assert day2.outcome == "ok" and day2.requests_made == 10 and day2.complete_pull is False
    assert state(su)["pages_done"] == 90 and state(su)["state"] == "running" and not layer.count_requests
    # Day 3: the empty last page and the row count.
    su.execute("UPDATE jobs.request_log SET at = at - interval '1 day'")
    day3 = run_slco(db, layer)
    assert day3.outcome == "ok" and day3.requests_made == 2 and day3.complete_pull is True
    assert state(su)["state"] == "idle" and state(su)["point_count"] == 90


def test_slco_run_reads_30_pages_or_fewer(db: dict[str, str], su: psycopg.Connection) -> None:
    """One lost run then costs 30 requests or fewer. Two runs stay below the limit of the day."""
    layer = slco_layer(page_size=1)
    first = run_slco(db, layer)
    assert first.outcome == "ok" and first.requests_made == 30 and state(su)["pages_done"] == 30
    second = run_slco(db, layer)
    assert second.requests_made == 30 and state(su)["pages_done"] == 60
    third = run_slco(db, layer)
    # The third run of the day gets the 20 requests that are left.
    assert third.requests_made == 20 and state(su)["pages_done"] == 80
    assert run_slco(db, layer).outcome == "budget" and len(layer.requests) == 80


def test_slco_cycle_limit(
    db: dict[str, str], su: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pp.SlcoParcelPointConnector, "spec", pp.SourceSpec(**{**pp.SLCO.__dict__, "cycle_limit": 3})
    )
    layer = slco_layer(page_size=30)
    first = run_slco(db, layer)
    assert first.outcome == "ok" and first.requests_made == 3
    with pytest.raises(RunError) as error:
        run_slco(db, layer)
    assert "limit of one import is 3" in str(error.value) and len(layer.requests) == 3
    # The cycle is held with the kind limit. The pages of the first run stay. The admins get one notice.
    st = state(su)
    assert (
        st["state"] == "held"
        and st["hold_kind"] == "limit"
        and "limit of one import is 3" in st["hold_reason"]
    )
    assert st["pages_done"] == 3 and st["cycle_first_run_id"] == first.run_id and totals(su)["points"] == 90
    notes = su.execute("SELECT refs FROM ops.notification WHERE kind = 'parcel_points.held'").fetchall()
    assert [n["refs"] for n in notes] == [{"source": "slco-res-units", "run": first.run_id}]
    # A later run sends no request and shows no error.
    quiet = run_slco(db, layer)
    assert quiet.outcome == "ok" and quiet.requests_made == 0 and state(su)["state"] == "held"
    # allow_shrink cannot accept a cycle that did not read all pages. No point is removed.
    kept = run_slco(db, layer, allow_shrink=True)
    assert kept.outcome == "ok" and kept.requests_made == 0 and len(layer.requests) == 3
    assert state(su)["state"] == "held" and totals(su)["points"] == 90
    assert len(su.execute("SELECT 1 FROM ops.notification WHERE kind = 'parcel_points.held'").fetchall()) == 1
    # restart starts a new cycle.
    again = run_slco(db, layer, restart=True)
    st = state(su)
    assert again.outcome == "ok" and again.requests_made == 3
    assert st["state"] == "running" and st["hold_kind"] is None and st["hold_reason"] is None
    assert st["cycle_first_run_id"] == again.run_id and st["pages_done"] == 3


def test_slco_short_answer_holds_the_first_import(db: dict[str, str], su: psycopg.Connection) -> None:
    """The server ends the pages early. The first import has no earlier count for the shrink guard."""
    layer = slco_layer(page_size=50)
    layer.cut_after = 120
    held = run_slco(db, layer)
    # 3 pages (50, 50 and 20 rows with no "more rows" flag) and the row count.
    assert held.outcome == "ok" and held.requests_made == 4 and len(layer.requests) == 3
    st = state(su)
    assert st["state"] == "held" and st["hold_kind"] == "result" and st["completed_at"] is None
    assert "read 120 rows" in st["hold_reason"] and "has 156 rows" in st["hold_reason"]
    assert st["point_count"] is None and st["rows_done"] == 120
    notes = su.execute("SELECT body FROM ops.notification WHERE kind = 'parcel_points.held'").fetchall()
    assert len(notes) == 1 and "has 156 rows" in notes[0]["body"]
    # The schedule did not move 365 days forward.
    due = su.execute(
        "SELECT (next_due_at - now()) AS wait FROM jobs.schedule WHERE kind = 'parcel_points.slco'"
    ).fetchone()
    assert due is not None and (due["wait"] is None or due["wait"].days < 2)
    # A held import sends no request. A restart with a complete answer ends the import.
    assert run_slco(db, layer).requests_made == 0
    layer.cut_after = None
    done = run_slco(db, layer, restart=True)
    assert done.outcome == "ok" and done.complete_pull
    st = state(su)
    assert st["state"] == "idle" and st["hold_kind"] is None and st["point_count"] == 156


def test_slco_short_answer_removes_no_old_point(db: dict[str, str], su: psycopg.Connection) -> None:
    """A later import loses 25 % of the rows. The shrink guard (50 %) does not see it. The count does."""
    run_slco(db, slco_layer(page_size=2000))
    layer = slco_layer(page_size=50)
    layer.cut_after = 117
    held = run_slco(db, layer, restart=True)
    assert held.outcome == "ok"
    st = state(su)
    assert st["state"] == "held" and st["hold_kind"] == "result" and st["point_count"] == 156
    assert totals(su)["points"] == 156
    # The admin can accept the result.
    released = run_slco(db, layer, allow_shrink=True)
    assert released.outcome == "ok" and released.requests_made == 0
    assert state(su)["state"] == "idle" and totals(su)["points"] == 117


def test_slco_renumbered_layer_holds_the_import(db: dict[str, str], su: psycopg.Connection) -> None:
    """The layer gets new object ids between two runs of one import (a layer reload)."""
    features = fx.load_features("slco_sugar_house.json")
    layer = slco_layer(features, page_size=50)
    first = run_slco(db, layer, max_pages=2)
    assert first.requests_made == 2 and state(su)["rows_done"] == 100
    # The new ids have the opposite order. The rows after the stored position are rows of the first run.
    ordered = sorted(features, key=lambda f: f["attributes"]["OBJECTID"])
    ids = [f["attributes"]["OBJECTID"] for f in ordered]
    renumbered = copy.deepcopy(ordered)
    for feature, new_id in zip(renumbered, reversed(ids), strict=True):
        feature["attributes"]["OBJECTID"] = new_id
    second = run_slco(db, slco_layer(renumbered, page_size=50))
    # The second run read 56 rows. The sum is 156 rows, equal to the row count, but only 100 parcels.
    assert second.outcome == "ok" and second.requests_made == 3
    st = state(su)
    assert st["state"] == "held" and st["hold_kind"] == "result" and st["rows_done"] == 156
    assert "56 of them are parcels that the import read before" in st["hold_reason"]
    assert totals(su)["points"] == 100 and st["completed_at"] is None
    assert len(su.execute("SELECT 1 FROM ops.notification WHERE kind = 'parcel_points.held'").fetchall()) == 1


def test_slco_shifted_object_ids_hold_the_import(db: dict[str, str], su: psycopg.Connection) -> None:
    """All new object ids are larger than the stored position. The second run reads each row again."""
    features = fx.load_features("slco_sugar_house.json")
    run_slco(db, slco_layer(features, page_size=50), max_pages=2)
    shifted = copy.deepcopy(features)
    for feature in shifted:
        feature["attributes"]["OBJECTID"] += 10_000_000
    run_slco(db, slco_layer(shifted, page_size=50))
    st = state(su)
    assert st["state"] == "held" and "read 256 rows" in st["hold_reason"]


def test_slco_no_row_count_keeps_the_pages(db: dict[str, str], su: psycopg.Connection) -> None:
    layer = slco_layer(page_size=50)
    layer.count_status = 500
    partial = run_slco(db, layer)
    # 4 pages and the count request that failed.
    assert partial.outcome == "ok" and partial.requests_made == 5 and partial.complete_pull is False
    st = state(su)
    assert st["state"] == "running" and st["pages_done"] == 4 and totals(su)["points"] == 156
    # The next run has no stored page. The same error is then the error of the run.
    with pytest.raises(RunError):
        run_slco(db, layer)
    assert state(su)["state"] == "running" and len(layer.requests) == 5
    # A count answer with no count is an error too.
    layer.count_status, layer.count = 200, -1
    with pytest.raises(RunError):
        run_slco(db, layer)
    layer.count = None
    done = run_slco(db, layer)
    # The empty last page and the row count.
    assert done.outcome == "ok" and done.requests_made == 2 and done.complete_pull
    st = state(su)
    assert st["state"] == "idle" and st["point_count"] == 156 and st["pages_done"] == 4


def test_slco_second_run_at_the_same_time_sends_no_request(
    db: dict[str, str], su: psycopg.Connection
) -> None:
    """A schedule run and a manual run overlap. The second run must not read the same pages again."""
    layer = slco_layer(page_size=50)

    async def one(handler: Any) -> Any:
        pool = fakes.worker_pool(db["worker"])
        await pool.open(wait=True)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(handler))
        try:
            return await execute_run(pool, get_connector(pp.SLCO.connector_key), egress=client, params={})
        finally:
            await client.aclose()
            await pool.close()

    async def go() -> tuple[Any, Any, int]:
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(request: httpx.Request) -> httpx.Response:
            # The first run waits in its first request until the second run ended.
            started.set()
            await release.wait()
            return layer.handler(request)

        first_task = asyncio.create_task(one(slow))
        await asyncio.wait_for(started.wait(), 60)
        second = await one(layer.handler)
        seen = len(layer.requests)
        release.set()
        return await first_task, second, seen

    first, second, seen = asyncio.run(go())
    assert second.outcome == "blocked" and second.requests_made == 0 and seen == 0
    assert "Another run of slco-res-units is in progress" in second.error
    assert first.outcome == "ok" and first.complete_pull and first.requests_made == 5
    # Each page left one time: 4 pages and 1 row count.
    assert len(layer.requests) == 4 and len(layer.count_requests) == 1
    sent = su.execute("SELECT count(*) AS n FROM jobs.request_log").fetchone()
    assert sent is not None and sent["n"] == 5
    assert state(su)["state"] == "idle" and totals(su)["points"] == 156
    run_row = su.execute("SELECT outcome FROM jobs.run WHERE id = %s", (second.run_id,)).fetchone()
    assert run_row is not None and run_row["outcome"] == "blocked"
    # The lock ended with the first run. A later run gets it.
    assert run_slco(db, layer, restart=True).outcome == "ok"
    # A reprocess run needs no lock and sends no request.
    assert run(db["worker"], pp.SLCO.connector_key, layer.handler, reprocess=True).outcome == "ok"


def test_slco_error_after_a_page_keeps_the_pages(db: dict[str, str], su: psycopg.Connection) -> None:
    layer = slco_layer(page_size=50)
    layer.status = [200, 200, 500]
    partial = run_slco(db, layer)
    assert partial.outcome == "ok" and partial.requests_made == 3 and partial.complete_pull is False
    st = state(su)
    assert st["state"] == "running" and st["pages_done"] == 2 and totals(su)["points"] == 100
    done = run_slco(db, layer)
    assert done.outcome == "ok" and done.complete_pull and totals(su)["points"] == 156


def test_slco_error_on_the_first_page_fails_the_run(db: dict[str, str], su: psycopg.Connection) -> None:
    layer = slco_layer()
    layer.status = [500]
    with pytest.raises(RunError):
        run_slco(db, layer)
    assert state(su)["state"] == "idle" and totals(su)["points"] == 0
    bad = slco_layer()
    bad.features[1]["attributes"]["OBJECTID"] = bad.features[0]["attributes"]["OBJECTID"]
    with pytest.raises(RunError):
        run_slco(db, bad)
    assert totals(su)["points"] == 0


def test_slco_block_pauses_the_provider(db: dict[str, str], su: psycopg.Connection) -> None:
    layer = slco_layer()
    layer.status = [403]
    blocked = run_slco(db, layer)
    assert blocked.outcome == "blocked" and len(layer.requests) == 1
    provider = su.execute(
        "SELECT paused_until, block_count FROM jobs.provider WHERE key = 'slco-res-units'"
    ).fetchone()
    assert provider is not None and provider["paused_until"] is not None and provider["block_count"] == 1
    again = run_slco(db, layer)
    assert again.outcome == "blocked" and len(layer.requests) == 1


def test_slco_disabled_provider_and_other_path(db: dict[str, str], su: psycopg.Connection) -> None:
    su.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'slco-res-units'")
    layer = slco_layer()
    assert run_slco(db, layer).outcome == "blocked" and layer.requests == []
    # The provider row allows the query path of the parcel layer only.
    prefixes = su.execute("SELECT path_prefixes FROM jobs.provider WHERE key = 'slco-res-units'").fetchone()
    assert prefixes is not None and prefixes["path_prefixes"] == [SLCO_HOST + SLCO_PATH]


def test_slco_duplicate_parcel_keeps_the_most_units(db: dict[str, str], su: psycopg.Connection) -> None:
    def feature(oid: int, parcel: str, units: float, lon: float) -> dict[str, Any]:
        ring = [[lon, 40.7], [lon + 0.001, 40.7], [lon + 0.001, 40.701], [lon, 40.701]]
        return {
            "attributes": {
                "OBJECTID": oid,
                "parcel_id": parcel,
                "num_housing_units": units,
                "property_type": "111",
            },
            "geometry": {"rings": [ring]},
        }

    features = [feature(1, "A1", 4.0, -111.9), feature(2, "B1", 1.0, -111.8), feature(3, "A1", 2.0, -111.7)]
    run_slco(db, slco_layer(features, page_size=2))
    row = su.execute(
        "SELECT units, ST_X(ST_Transform(geom_m, 4326)) AS lon FROM core.parcel_point WHERE apn_norm = 'A1'"
    ).fetchone()
    assert row is not None and row["units"] == 4.0 and abs(row["lon"] + 111.8995) < 1e-4
    assert totals(su)["points"] == 2


def test_reprocess_sends_no_request_and_keeps_the_state(db: dict[str, str], su: psycopg.Connection) -> None:
    run_slco(db, slco_layer(page_size=60))
    before = state(su)
    su.execute("UPDATE core.parcel_point SET units = 0, is_res = false")
    layer = slco_layer()
    result = run(db["worker"], pp.SLCO.connector_key, layer.handler, reprocess=True)
    assert result.outcome == "ok" and result.requests_made == 0 and layer.requests == []
    after = state(su)
    assert after["state"] == "idle" and after["completed_run_id"] == before["completed_run_id"]
    result_totals = totals(su)
    assert result_totals["points"] == 156 and abs(result_totals["units"] - 2665) < 1
    runs = su.execute("SELECT DISTINCT last_run_id FROM core.parcel_point").fetchall()
    assert result.run_id not in {r["last_run_id"] for r in runs}


# ---------------------------------------------------------------- Lehi


def test_lehi_counts_apartment_units_and_no_hotel_rooms(db: dict[str, str], su: psycopg.Connection) -> None:
    features = fx.load_features("lehi_units.json")
    layer = fx.MockLayer(LEHI_HOST, LEHI_PATH, features, page_size=20)
    result = run(db["worker"], pp.LEHI.connector_key, layer.handler)
    # 2 pages and the row count of the layer.
    assert result.outcome == "ok" and result.requests_made == 3 and result.complete_pull
    assert [r.url.params["where"] for r in layer.count_requests] == ["TOTAL_UNIT_COUNT > 0"]
    assert all(r.url.params["returnCentroid"] == "true" for r in layer.requests)
    assert all(r.url.params["returnGeometry"] == "false" for r in layer.requests)
    result_totals = totals(su, "lehi-res-units")
    assert result_totals["points"] == 32 and result_totals["res"] == 10
    # 8 apartment parcels, 1 subsidized housing parcel and 1 mixed use parcel: 2,985 units (fixture).
    assert result_totals["units"] == 2985
    rows = {
        r["apn_norm"]: r
        for r in su.execute(
            "SELECT apn_norm, county_fips, is_res, units, land_use FROM core.parcel_point"
        ).fetchall()
    }
    assert all(r["county_fips"] == "49049" for r in rows.values())
    # The 5 apartment parcels of the build check. The UGRC LIR layer gives 17, 20, 5, 8 and 5 for them.
    for apn, units in (
        ("664110005", 440),
        ("653370021", 344),
        ("456780001", 330),
        ("536720002", 317),
        ("457030006", 232),
    ):
        assert rows[apn]["is_res"] and rows[apn]["units"] == units and rows[apn]["land_use"] == "APARTMENTS"
    assert rows["456090001"]["is_res"] is False and rows["456090001"]["units"] == 0
    assert rows["456090001"]["land_use"] == "COMMERCIAL - LODGING"
    assert rows["666660001"]["is_res"] is False and rows["666660001"]["units"] == 0
    assert state(su, "lehi-res-units")["res_count"] == 10


# ---------------------------------------------------------------- Ada County

# Points in county feet near Boise. R0000000009 has resichar rows and no point: the parcel layer fills it.
ADA_POINTS = [
    ("R0000000001", "R", (2485309.2288714647, 725734.9471355975)),
    ("R0000000002", "R", (2474806.1880775504, 727649.0561451465)),
    ("R0000000002", "R", (2474906.0, 727649.0)),
    ("R0000000003", "R", (2491668.0277494006, 725032.0818718448)),
    ("O0000000004", "C", (2480000.0, 720000.0)),
    ("R0000000005", "L", (2481000.0, 721000.0)),
]
ADA_RESI = [
    ("R0000000001", "1"),
    ("R0000000002", "4"),
    ("R0000000002", "4"),
    ("R0000000003", "2"),
    ("R0000000005", ""),
    ("R0000000009", "1"),
]


class AdaServer:
    def __init__(self, fill: list[dict[str, Any]] | None = None, fill_status: int = 200) -> None:
        self.points = fx.ada_points_zip(ADA_POINTS)
        self.chars = fx.ada_chars_zip(ADA_RESI, updated=date(2026, 11, 11))
        default = [
            {
                "attributes": {"PARCEL": "R0000000009", "PROPCODE": "R"},
                "centroid": {"x": -116.207065, "y": 43.617843},
            }
        ]
        self.fill = default if fill is None else fill
        self.fill_status = fill_status
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == ADA_FILE_HOST:
            assert request.method == "GET"
            data = {
                "/public/parcelpointspublic.zip": self.points,
                "/public/parcelCharacteristics.zip": self.chars,
            }[request.url.path]
            return httpx.Response(200, content=data, headers={"content-type": "application/zip"})
        assert request.url.host == ADA_LAYER_HOST and request.url.path == ADA_LAYER_PATH
        assert request.method == "POST"
        if self.fill_status != 200:
            return httpx.Response(self.fill_status, text="error")
        form = parse_qs(request.content.decode())
        assert form["outFields"] == ["PARCEL,PROPCODE"] and form["returnCentroid"] == ["true"]
        assert form["where"] == ["PARCEL IN ('R0000000009')"]
        return httpx.Response(200, content=json.dumps({"features": self.fill}).encode())


def test_ada_import(db: dict[str, str], su: psycopg.Connection) -> None:
    server = AdaServer()
    result = run(db["worker"], pp.ADA.connector_key, server.handler)
    assert result.outcome == "ok" and result.complete_pull and result.requests_made == 3
    assert [r.url.host for r in server.requests] == [ADA_FILE_HOST, ADA_FILE_HOST, ADA_LAYER_HOST]
    rows = {
        r["apn_norm"]: r
        for r in su.execute(
            """
            SELECT apn_norm, county_fips, is_res, units, land_use, as_of,
                   ST_X(ST_Transform(geom_m, 4326)) AS lon, ST_Y(ST_Transform(geom_m, 4326)) AS lat
              FROM core.parcel_point
            """
        ).fetchall()
    }
    assert sorted(rows) == [
        "O0000000004",
        "R0000000001",
        "R0000000002",
        "R0000000003",
        "R0000000005",
        "R0000000009",
    ]
    assert all(r["county_fips"] == "16001" and r["as_of"] == date(2026, 11, 11) for r in rows.values())
    # Design check: the is_res count is within 2 % of the distinct PARCEL values of resichar.dbf.
    distinct = len({parcel for parcel, _ in ADA_RESI})
    res = [apn for apn, r in rows.items() if r["is_res"]]
    assert abs(len(res) - distinct) <= distinct * 0.02
    # Units: the sum of NOOFDWELLI of the rows of the parcel. An empty value counts as 1.
    assert [rows[a]["units"] for a in ("R0000000001", "R0000000002", "R0000000003", "R0000000005")] == [
        1,
        8,
        2,
        1,
    ]
    assert rows["O0000000004"]["is_res"] is False and rows["O0000000004"]["units"] == 0
    assert rows["O0000000004"]["land_use"] == "C"
    # The parcel with no point got the centroid of the parcel layer.
    assert abs(rows["R0000000009"]["lon"] + 116.207065) < 1e-6 and rows["R0000000009"]["is_res"]

    # PROJ in PostGIS gives the same place as the projection code of the import (less than 5 cm).
    for apn, _, point in (ADA_POINTS[0], ADA_POINTS[1], ADA_POINTS[3]):
        assert point is not None
        check = su.execute(
            """
            SELECT ST_Distance(ST_Transform(ST_MakePoint(%s, %s), %s, 4326)::geography,
                               ST_Transform(geom_m, 4326)::geography) AS meters
              FROM core.parcel_point WHERE apn_norm = %s
            """,
            (point[0], point[1], fx.ADA_PROJ4, apn),
        ).fetchone()
        assert check is not None and check["meters"] < 0.05, (apn, check)

    # No address and no other field of the files reaches storage.
    raws = su.execute("SELECT external_id, payload::text AS body FROM raw.record ORDER BY id").fetchall()
    assert [r["external_id"] for r in raws] == ["ada:page:000000000000", "ada#done"]
    assert all("SECRET" not in r["body"] for r in raws)
    st = state(su, "ada-res-units")
    assert st["state"] == "idle" and st["point_count"] == 6 and st["res_count"] == 5 and st["unit_sum"] == 13
    assert st["as_of"] == date(2026, 11, 11)


def test_ada_fill_error_does_not_stop_the_import(db: dict[str, str], su: psycopg.Connection) -> None:
    server = AdaServer(fill_status=500)
    result = run(db["worker"], pp.ADA.connector_key, server.handler)
    assert result.outcome == "ok" and result.complete_pull
    result_totals = totals(su, "ada-res-units")
    assert result_totals["points"] == 5 and result_totals["res"] == 4


def test_ada_bad_file_fails_the_run(db: dict[str, str], su: psycopg.Connection) -> None:
    server = AdaServer()
    server.points = b"not a zip file"
    with pytest.raises(RunError):
        run(db["worker"], pp.ADA.connector_key, server.handler)
    assert totals(su, "ada-res-units")["points"] == 0 and state(su, "ada-res-units")["state"] == "idle"


def test_ada_file_host_limit_of_the_day(db: dict[str, str], su: psycopg.Connection) -> None:
    server = AdaServer(fill=[])
    for _ in range(2):
        assert (
            run(db["worker"], pp.ADA.connector_key, server.handler, params={"restart": True}).outcome == "ok"
        )
    refused = run(db["worker"], pp.ADA.connector_key, server.handler, params={"restart": True})
    assert refused.outcome == "budget"
    files = [r for r in server.requests if r.url.host == ADA_FILE_HOST]
    assert len(files) == 4
