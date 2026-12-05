"""Database tests of the Utah reference layer import (work package REF-01).

Acceptance checks of PLAN.md section 13.5, row REF-01:
- FEMA NFHL, UGS faults and rupture zones, SGID liquefaction, FFSL wildfire boundary, TRAX and FrontRunner
  lines and stations load into core.ref_feature with attribution and import date.
- A known SLC point gets the right flood zone and liquefaction class (slc.md 10.2 fixtures).

The runs use the real egress client (scout.egress.http) with an httpx.MockTransport. Thus the tests also
prove the provider rows and path prefixes of migration 0370. No test sends a request to the network.
The tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/records.sh starts an empty
postgis/postgis:16-3.6 server and sets the variable. Each run connects as scout_worker.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors import ref_layers as rl
from scout.connectors import ref_layers_utah as ut
from scout.egress.http import EgressHttpClient, path_allowed
from scout.ingest.provider_state import GLOBAL_PAUSE_KEY
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunError, RunResult, execute_run

# The session database with all migrations, from the worker tests.
from tests.jobs.conftest import database  # noqa: F401

FIXTURES = Path(__file__).resolve().parents[1] / "connectors" / "fixtures" / "ref_layers"
CATALOG = rl.load_catalog()
SOURCES = ("ref-fema", "ref-ugs", "ref-ugrc", "ref-ffsl", "ref-uta")
LAYER_KEYS = tuple(layer.key for layer in CATALOG.layers)
HOSTS = ("hazards.fema.gov", "services.arcgis.com", "services1.arcgis.com", "maps.rideuta.com")

# Test points of slc.md 10.2 and 4.3 as (longitude, latitude).
SLC_CENTER = (-111.8910, 40.7608)
ROSE_PARK = (-111.9238, 40.7902)
SUGAR_HOUSE = (-111.8652, 40.7258)
EAST_BENCH = (-111.8540, 40.7500)
HOLLADAY = (-111.8247, 40.6688)
DAYBREAK = (-112.005, 40.546)
EMIGRATION = (-111.7411, 40.7894)
LEHI = (-111.8508, 40.3916)
LAYTON = (-111.9711, 41.0602)

CLEAN_SQL = """
DELETE FROM core.ref_feature WHERE layer_key = ANY (%(layers)s);
DELETE FROM core.ref_layer WHERE key = ANY (%(layers)s);
DELETE FROM raw.record WHERE source_id IN (SELECT id FROM core.source WHERE slug = ANY (%(sources)s));
DELETE FROM jobs.request_log WHERE provider_key = ANY (%(sources)s);
DELETE FROM jobs.run WHERE source_id IN (SELECT id FROM core.source WHERE slug = ANY (%(sources)s));
DELETE FROM jobs.egress_host WHERE host = ANY (%(hosts)s);
UPDATE jobs.provider SET enabled = false, paused_until = NULL, pause_reason = NULL, block_count = 0,
       min_gap_ms = 2000
 WHERE key = ANY (%(sources)s);
"""


def clean(conn: psycopg.Connection, args: dict[str, Any]) -> None:
    """Run each statement of CLEAN_SQL. A statement with parameters cannot hold more than one command."""
    for statement in CLEAN_SQL.split(";"):
        if statement.strip():
            conn.execute(statement, args)  # type: ignore[arg-type]


def _fixture(key: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{key}.geojson").read_text(encoding="utf-8"))


class ArcGISMock:
    """Mock ArcGIS query endpoint. It serves the fixture file of each catalog layer.

    features[key] replaces the features of a layer. drop[key] removes features from the chunk answers only.
    """

    def __init__(self) -> None:
        self.features: dict[str, list[dict[str, Any]]] = {}
        self.drop: dict[str, set[int]] = {}
        self.requests: list[httpx.URL] = []
        self.by_path = {
            f"{httpx.URL(layer.query_url).host}{httpx.URL(layer.query_url).path}": layer
            for layer in CATALOG.layers
        }

    def layer_features(self, key: str) -> list[dict[str, Any]]:
        if key not in self.features:
            self.features[key] = _fixture(key)["features"]
        return self.features[key]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url)
        layer = self.by_path.get(f"{request.url.host}{request.url.path}")
        if layer is None:
            return httpx.Response(404, json={"error": {"code": 404, "message": "not found"}})
        params = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        features = self.layer_features(layer.key)
        if params.get("returnIdsOnly") == "true":
            return httpx.Response(
                200, json={"objectIdFieldName": "OBJECTID", "objectIds": [f["id"] for f in features]}
            )
        wanted = {int(i) for i in params["objectIds"].split(",")}
        dropped = self.drop.get(layer.key, set())
        chosen = [f for f in features if f["id"] in wanted and f["id"] not in dropped]
        return httpx.Response(200, json={"type": "FeatureCollection", "features": chosen})


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, str]]:  # noqa: F811
    """Remove the REF-01 rows. Enable the five providers with no gap. Global pause off. Restore at the end."""
    args = {"layers": list(LAYER_KEYS), "sources": list(SOURCES), "hosts": list(HOSTS)}
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        clean(conn, args)
        conn.execute(
            "UPDATE jobs.provider SET enabled = true, min_gap_ms = 0 WHERE key = ANY (%s)", (list(SOURCES),)
        )
        conn.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    try:
        yield database
    finally:
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            clean(conn, args)
            conn.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (GLOBAL_PAUSE_KEY,))


def run(
    db: dict[str, str],
    mock: ArcGISMock,
    connector: str,
    *,
    params: dict[str, Any] | None = None,
    reprocess: bool = False,
) -> RunResult:
    async def go() -> RunResult:
        pool = AsyncConnectionPool(
            db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=6, open=False
        )
        await pool.open(wait=True, timeout=30)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(mock))
        try:
            return await execute_run(
                pool, get_connector(connector), params=params, egress=client, reprocess=reprocess
            )
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(go())


def run_all(db: dict[str, str], mock: ArcGISMock) -> dict[str, RunResult]:
    return {slug: run(db, mock, slug) for slug in SOURCES}


def facts(db: dict[str, str], point: tuple[float, float]) -> ut.PointFacts:
    async def go() -> ut.PointFacts:
        async with await psycopg.AsyncConnection.connect(db["worker"]) as conn:
            return await ut.point_facts(conn, *point)

    return asyncio.run(go())


def rows(db: dict[str, str], query: str, *args: object) -> list[tuple[Any, ...]]:
    with psycopg.connect(db["dsn"]) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


# ---------------------------------------------------------------- provider rows


def test_provider_rows_allow_the_catalog_urls_only(db: dict[str, str]) -> None:
    found = {
        key: (enabled, cls, list(hosts), list(prefixes))
        for key, enabled, cls, hosts, prefixes in rows(
            db,
            "SELECT key, enabled, egress_class, hosts, path_prefixes FROM jobs.provider WHERE key = ANY (%s)",
            list(SOURCES),
        )
    }
    assert set(found) == set(SOURCES)
    for layer in CATALOG.layers:
        _, cls, hosts, prefixes = found[layer.source]
        url = httpx.URL(layer.query_url)
        assert cls == "open_data"
        assert url.host in hosts
        assert path_allowed(prefixes, url.host, url.path), layer.key
        # Another service on the same host is refused.
        assert not path_allowed(prefixes, url.host, "/arcgis/rest/services/Other/FeatureServer/0/query")
    # Each provider and each schedule is off after install (W-01 rule).
    off = rows(
        db,
        "SELECT kind, enabled, run_interval FROM jobs.schedule "
        "WHERE kind LIKE 'ref\\_layers.%%' ORDER BY kind",
    )
    assert [r[0] for r in off] == sorted(ut.SCHEDULE_KINDS)
    assert all(r[1] is False and r[2].days == 365 for r in off)
    sources = dict(rows(db, "SELECT slug, attribution FROM core.source WHERE slug = ANY (%s)", list(SOURCES)))
    assert sources["ref-ugrc"] == "Data Sources: UGRC SGID (data modified)"
    assert all(sources[s] for s in SOURCES)


# ---------------------------------------------------------------- import


def test_import_loads_each_layer_with_attribution_and_import_date(db: dict[str, str]) -> None:
    mock = ArcGISMock()
    results = run_all(db, mock)
    for slug, result in results.items():
        assert result.outcome == "ok" and result.complete_pull, slug
    # Each request went to a catalog layer on an allowed host.
    assert {u.host for u in mock.requests} <= set(HOSTS)
    assert all(f"{u.host}{u.path}" in mock.by_path for u in mock.requests)
    layers = {
        r[0]: r[1:]
        for r in rows(
            db,
            """SELECT l.key, l.layer_group, l.attribution, l.imported_at, l.feature_count, s.slug,
                      l.service_url, l.note, ST_AsText(l.import_extent::geometry)
                 FROM core.ref_layer l JOIN core.source s ON s.id = l.source_id
                WHERE l.key = ANY (%s)""",
            list(LAYER_KEYS),
        )
    }
    assert set(layers) == set(LAYER_KEYS)
    for layer in CATALOG.layers:
        group, attribution, imported_at, count, slug, url, note, extent = layers[layer.key]
        assert group == layer.group and attribution == layer.attribution and slug == layer.source
        assert imported_at is not None, layer.key
        assert count == len(_fixture(layer.key)["features"]) > 0, layer.key
        assert url == layer.url and note == layer.note
        assert extent.startswith("POLYGON((-112.27 40.35")
    features = rows(
        db,
        """SELECT f.layer_key, count(*), count(*) FILTER (WHERE f.source_id = l.source_id),
                  min(f.first_seen_at) IS NOT NULL, bool_and(f.created_by LIKE 'connector:ref-%%'),
                  bool_and(f.last_run_id IS NOT NULL)
             FROM core.ref_feature f JOIN core.ref_layer l ON l.key = f.layer_key
            WHERE f.layer_key = ANY (%s) GROUP BY f.layer_key""",
        list(LAYER_KEYS),
    )
    for key, total, same_source, dated, by_connector, with_run in features:
        assert total == same_source and dated and by_connector and with_run, key
    stations = rows(
        db,
        "SELECT name, properties FROM core.ref_feature "
        "WHERE layer_key = 'uta_frontrunner_stations' ORDER BY name",
    )
    assert "Woods Cross" in {s[0] for s in stations}
    assert set(stations[0][1]) <= {"objectid", "name", "address", "p_and_r", "status"}
    # The ledger has one row for each request. Each row has outcome ok.
    ledger = rows(
        db,
        "SELECT provider_key, host, outcome FROM jobs.request_log WHERE provider_key = ANY (%s)",
        list(SOURCES),
    )
    assert len(ledger) == len(mock.requests) and {r[2] for r in ledger} == {"ok"}


def test_known_points_get_the_slc_research_values(db: dict[str, str]) -> None:
    run_all(db, ArcGISMock())
    # slc.md 10.2: SLC center High and X. Rose Park High and X. Sugar House High.
    center = facts(db, SLC_CENTER)
    assert (center.flood_zone, center.flood_sfha, center.liquefaction_class) == ("X", False, "H")
    assert center.liquefaction_label == "High"
    assert center.flood_zone_subtype == "AREA OF MINIMAL FLOOD HAZARD"
    assert center.wildfire_wui is False and center.fault_rupture_zone is False
    rose = facts(db, ROSE_PARK)
    assert (rose.flood_zone, rose.liquefaction_class) == ("X", "H")
    assert facts(db, SUGAR_HOUSE).liquefaction_class == "H"
    # East bench and Holladay: inside a fault rupture zone. Holladay and Daybreak: very low liquefaction.
    bench = facts(db, EAST_BENCH)
    assert bench.fault_rupture_zone is True and bench.flood_zone == "X"
    assert bench.fault_distance_m is not None and bench.fault_distance_m < 1000
    holladay = facts(db, HOLLADAY)
    assert (holladay.fault_rupture_zone, holladay.liquefaction_class) == (True, "VL")
    assert facts(db, DAYBREAK).liquefaction_class == "VL"
    # Emigration Canyon: inside the high risk wildfire boundary. No liquefaction polygon gives "unknown".
    canyon = facts(db, EMIGRATION)
    assert canyon.wildfire_wui is True and canyon.liquefaction_class is None
    # Lehi: moderate liquefaction, zone X.
    lehi = facts(db, LEHI)
    assert (lehi.flood_zone, lehi.liquefaction_class) == ("X", "M")
    # Transit: the nearest TRAX station to the SLC center is less than 1 km away.
    assert center.nearest_trax_station is not None and center.nearest_trax_station.distance_m < 1000
    assert center.nearest_trax_station.name
    assert center.nearest_frontrunner_station is not None
    assert center.nearest_frontrunner_station.distance_m < 5000


def test_unknown_values_outside_the_box_and_before_an_import(db: dict[str, str]) -> None:
    before = facts(db, SLC_CENTER)
    assert before.flood_zone == "unknown" and before.liquefaction_class is None
    assert before.fault_rupture_zone is None and before.wildfire_wui is None
    assert before.nearest_trax_station is None
    run_all(db, ArcGISMock())
    layton = facts(db, LAYTON)
    assert (layton.flood_zone, layton.flood_sfha, layton.liquefaction_class) == ("unknown", None, None)
    assert layton.fault_rupture_zone is None and layton.wildfire_wui is None
    # Inside the box, no flood polygon gives "unknown", not zone X (design PC-5).
    mock = ArcGISMock()
    mock.features["fema_flood_zones"] = [
        f for f in mock.layer_features("fema_flood_zones") if f["properties"]["FLD_AR_ID"] != "49035C_2204"
    ]
    assert run(db, mock, "ref-fema", params={"allow_shrink": True}).outcome == "ok"
    assert facts(db, SLC_CENTER).flood_zone == "unknown"
    with pytest.raises(ValueError):
        facts(db, (-200.0, 40.0))


def test_second_import_changes_nothing_and_removes_gone_features(db: dict[str, str]) -> None:
    mock = ArcGISMock()
    first = run(db, mock, "ref-uta")
    assert first.counters.rows_created == 58 + 8 + 4 + 4
    first_import = rows(db, "SELECT imported_at FROM core.ref_layer WHERE key = 'uta_trax_stations'")[0][0]
    again = run(db, mock, "ref-uta")
    assert again.outcome == "ok"
    assert (again.counters.rows_created, again.counters.rows_updated, again.counters.records_changed) == (
        0,
        0,
        0,
    )
    second_import = rows(db, "SELECT imported_at FROM core.ref_layer WHERE key = 'uta_trax_stations'")[0][0]
    assert second_import > first_import
    # A person locks one station. The source drops it and one other station.
    stations = mock.layer_features("uta_trax_stations")
    locked, gone = stations[0], stations[1]
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE core.ref_feature SET locked_fields = '{name}' WHERE layer_key = 'uta_trax_stations' "
            "AND external_id = %s",
            (str(locked["properties"]["objectid"]),),
        )
    mock.features["uta_trax_stations"] = stations[2:]
    renamed = copy.deepcopy(stations[2])
    renamed["properties"]["stationnam"] = "Renamed station"
    mock.features["uta_trax_stations"][0] = renamed
    third = run(db, mock, "ref-uta")
    assert third.outcome == "ok" and third.counters.rows_updated == 1
    names = dict(
        rows(db, "SELECT external_id, name FROM core.ref_feature WHERE layer_key = 'uta_trax_stations'")
    )
    assert str(gone["properties"]["objectid"]) not in names
    assert str(locked["properties"]["objectid"]) in names
    assert names[str(renamed["properties"]["objectid"])] == "Renamed station"
    count = rows(db, "SELECT feature_count FROM core.ref_layer WHERE key = 'uta_trax_stations'")[0][0]
    assert count == 57


def test_incomplete_layer_keeps_the_old_features(db: dict[str, str]) -> None:
    mock = ArcGISMock()
    assert run(db, mock, "ref-uta").outcome == "ok"
    before = rows(
        db, "SELECT imported_at, feature_count FROM core.ref_layer WHERE key = 'uta_trax_stations'"
    )[0]
    first_id = mock.layer_features("uta_trax_stations")[0]["id"]
    mock.drop["uta_trax_stations"] = {first_id}
    result = run(db, mock, "ref-uta")
    assert result.outcome == "ok" and not result.complete_pull
    after = rows(db, "SELECT imported_at, feature_count FROM core.ref_layer WHERE key = 'uta_trax_stations'")[
        0
    ]
    assert after == before
    assert rows(db, "SELECT count(*) FROM core.ref_feature WHERE layer_key = 'uta_trax_stations'")[0][0] == 58
    # The other layers of the run are complete. They have a new import time.
    lines = rows(db, "SELECT imported_at FROM core.ref_layer WHERE key = 'uta_trax_lines'")[0][0]
    assert lines > before[0]


def _trax_state(db: dict[str, str]) -> tuple[Any, ...]:
    layer = rows(db, "SELECT imported_at, feature_count FROM core.ref_layer WHERE key = 'uta_trax_stations'")
    count = rows(db, "SELECT count(*) FROM core.ref_feature WHERE layer_key = 'uta_trax_stations'")[0][0]
    return (*layer[0], count)


def test_layer_with_only_rejected_features_keeps_the_old_features(db: dict[str, str]) -> None:
    mock = ArcGISMock()
    assert run(db, mock, "ref-uta").outcome == "ok"
    before = _trax_state(db)
    assert before[1:] == (58, 58)
    mock.features["uta_trax_stations"] = [
        {**f, "geometry": None} for f in mock.layer_features("uta_trax_stations")
    ]
    result = run(db, mock, "ref-uta")
    assert result.outcome == "ok" and not result.complete_pull
    assert result.counters.rejects == 58
    assert _trax_state(db) == before
    # The other layers of the run are complete. They have a new import time.
    assert rows(db, "SELECT imported_at FROM core.ref_layer WHERE key = 'uta_trax_lines'")[0][0] > before[0]


def test_sink_counts_the_written_features_not_the_fetched_items(
    db: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sink does not trust the counts of the layer end record. It counts the rows that the run wrote."""
    mock = ArcGISMock()
    assert run(db, mock, "ref-uta").outcome == "ok"
    before = _trax_state(db)
    mock.features["uta_trax_stations"] = [
        {**f, "geometry": None} for f in mock.layer_features("uta_trax_stations")
    ]
    # The connector counts each feature as usable. Thus the layer end record says "complete".
    monkeypatch.setattr(rl.ArcGISRefLayerConnector, "_usable", lambda self, layer, feature: True)
    result = run(db, mock, "ref-uta")
    assert result.outcome == "ok" and not result.complete_pull
    assert result.counters.rejects == 58
    assert _trax_state(db) == before
    # A part of the features is rejected: the same result, and the good features have the new values.
    stations = _fixture("uta_trax_stations")["features"]
    mock.features["uta_trax_stations"] = [{**f, "geometry": None} for f in stations[:40]] + stations[40:]
    result = run(db, mock, "ref-uta")
    assert result.outcome == "ok" and not result.complete_pull and result.counters.rejects == 40
    assert _trax_state(db) == before


def test_small_layer_that_becomes_empty_stops_the_run(db: dict[str, str]) -> None:
    mock = ArcGISMock()
    assert run(db, mock, "ref-uta").outcome == "ok"
    # The shrink guard of the ratio applies to 10 features or more. The layer uta_trax_lines has 4.
    mock.features["uta_trax_lines"] = []
    with pytest.raises(RunError) as err:
        run(db, mock, "ref-uta")
    assert err.value.result.outcome == "error" and "allow_shrink" in (err.value.result.error or "")
    assert rows(db, "SELECT count(*) FROM core.ref_feature WHERE layer_key = 'uta_trax_lines'")[0][0] == 4
    # A small layer that loses a part of its features is not an error.
    mock.features["uta_trax_lines"] = _fixture("uta_trax_lines")["features"][:1]
    assert run(db, mock, "ref-uta").outcome == "ok"
    assert rows(db, "SELECT count(*) FROM core.ref_feature WHERE layer_key = 'uta_trax_lines'")[0][0] == 1
    mock.features["uta_trax_lines"] = []
    ok = run(db, mock, "ref-uta", params={"allow_shrink": True, "layers": ["uta_trax_lines"]})
    assert ok.outcome == "ok" and ok.complete_pull
    assert rows(db, "SELECT feature_count FROM core.ref_layer WHERE key = 'uta_trax_lines'")[0][0] == 0


def test_bad_id_answer_keeps_the_old_features(db: dict[str, str]) -> None:
    mock = ArcGISMock()
    assert run(db, mock, "ref-uta").outcome == "ok"
    before = _trax_state(db)

    class NoIds(ArcGISMock):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if b"returnIdsOnly" in request.url.query:
                return httpx.Response(200, json={})
            return super().__call__(request)

    with pytest.raises(RunError) as err:
        run(db, NoIds(), "ref-uta")
    assert err.value.result.outcome == "error"
    assert _trax_state(db) == before
    assert rows(db, "SELECT count(*) FROM core.ref_feature WHERE layer_key = 'uta_trax_lines'")[0][0] == 4


def test_fema_budget_covers_three_tries_of_one_run(db: dict[str, str]) -> None:
    budget = rows(db, "SELECT daily_request_budget FROM jobs.provider WHERE key = 'ref-fema'")[0][0]
    layer = CATALOG.get("fema_flood_zones")
    assert layer is not None
    # 3,721 polygons were in the box on 2026-11-14. The worker tries a failed run 3 times in all.
    requests_in_one_run = 1 + -(-3721 // layer.chunk_size)
    assert budget >= 3 * requests_in_one_run


def test_shrink_guard_stops_the_run(db: dict[str, str]) -> None:
    mock = ArcGISMock()
    assert run(db, mock, "ref-uta").outcome == "ok"
    mock.features["uta_trax_stations"] = mock.layer_features("uta_trax_stations")[:10]
    with pytest.raises(RunError) as err:
        run(db, mock, "ref-uta")
    assert err.value.result.outcome == "error" and "allow_shrink" in (err.value.result.error or "")
    # The run kept no partial data.
    assert rows(db, "SELECT count(*) FROM core.ref_feature WHERE layer_key = 'uta_trax_stations'")[0][0] == 58
    ok = run(db, mock, "ref-uta", params={"allow_shrink": True, "layers": ["uta_trax_stations"]})
    assert ok.outcome == "ok" and ok.complete_pull
    assert rows(db, "SELECT count(*) FROM core.ref_feature WHERE layer_key = 'uta_trax_stations'")[0][0] == 10


def test_reprocess_sends_no_request_and_keeps_the_features(db: dict[str, str]) -> None:
    mock = ArcGISMock()
    run(db, mock, "ref-ugrc")
    imported = rows(db, "SELECT imported_at FROM core.ref_layer WHERE key = 'sgid_liquefaction'")[0][0]
    sent = len(mock.requests)
    result = run(db, mock, "ref-ugrc", reprocess=True)
    assert result.outcome == "ok" and result.requests_made == 0 and len(mock.requests) == sent
    assert rows(db, "SELECT imported_at, feature_count FROM core.ref_layer WHERE key = 'sgid_liquefaction'")[
        0
    ] == (
        imported,
        3,
    )
    assert facts(db, SLC_CENTER).liquefaction_class == "H"


def test_hidden_feature_stays_hidden_and_is_not_used(db: dict[str, str]) -> None:
    mock = ArcGISMock()
    run(db, mock, "ref-ffsl")
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE core.ref_feature SET hidden_at = now(), hidden_by = 'user:1' "
            "WHERE layer_key = 'ffsl_wildfire_wui'"
        )
    run(db, mock, "ref-ffsl")
    hidden = rows(
        db, "SELECT hidden_at IS NOT NULL FROM core.ref_feature WHERE layer_key = 'ffsl_wildfire_wui'"
    )
    assert hidden == [(True,)]
    assert facts(db, EMIGRATION).wildfire_wui is False


def test_disabled_provider_sends_no_request(db: dict[str, str]) -> None:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'ref-fema'")
    mock = ArcGISMock()
    result = run(db, mock, "ref-fema")
    assert result.outcome == "blocked" and mock.requests == []
