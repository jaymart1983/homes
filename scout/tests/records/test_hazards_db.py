"""Database tests of the hazard flags and the Idaho hazard import (work package PC-5).

Acceptance checks of subsystem-property-context.md section 10, row PC-5:
- Import step for Idaho: Ada County Wildland_Urban_Fire_Interface, Boise WildlandUrbanInterface, the FEMA
  National Risk Index tract table (v1.20) and the USGS Quaternary faults. The seed records each service URL.
- A known Utah point gets the correct flood zone, liquefaction class and WUI flag (slc.md 10.2 fixtures).
- A known Boise point gets the WUI flag and the tract rating (fixture).
- An empty NFHL result gives "unknown", not "X".

The imports use the real egress client (scout.egress.http) with an httpx.MockTransport. Thus the tests also
prove the provider rows and path prefixes of migrations 0370 and 0430. No test sends a request to the network.
The tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/records.sh starts an empty
postgis/postgis:16-3.6 server and sets the variable. The imports and the hazard job connect as scout_worker.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors import ref_layers as rl
from scout.connectors import ref_layers_idaho as idh
from scout.egress.http import EgressHttpClient, path_allowed
from scout.ingest.provider_state import GLOBAL_PAUSE_KEY
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunResult, execute_run
from scout.jobs import hazard_flags as hazard_job
from scout.records import hazards as hz
from scout.records.match import MatchResult, ParcelRow, store_match

# The session database with all migrations, from the worker tests.
from tests.jobs.conftest import database  # noqa: F401

FIXTURES = Path(__file__).resolve().parents[1] / "connectors" / "fixtures"
UTAH = rl.load_catalog()
IDAHO = idh.load_idaho_catalog()
LAYERS = {layer.key: layer for layer in (*UTAH.layers, *IDAHO.layers)}
FIXTURE_DIR = {
    **{layer.key: FIXTURES / "ref_layers" for layer in UTAH.layers},
    **{layer.key: FIXTURES / "ref_layers_idaho" for layer in IDAHO.layers},
}
UTAH_SOURCES = ("ref-fema", "ref-ugs", "ref-ugrc", "ref-ffsl", "ref-uta")
IDAHO_SOURCES = tuple(c.key for c in idh.IDAHO_CONNECTORS)
SOURCES = UTAH_SOURCES + IDAHO_SOURCES
HOSTS = sorted({httpx.URL(layer.url).host for layer in LAYERS.values()})
ACTOR = "test:pc-5"

# Test points as (longitude, latitude). Utah: slc.md 10.2. Boise: fixture README.
SLC_CENTER = (-111.8910, 40.7608)
HOLLADAY = (-111.8247, 40.6688)
EMIGRATION = (-111.7411, 40.7894)
LEHI = (-111.8508, 40.3916)
BOISE = (-116.1800, 43.6550)
BOISE_AE = (-116.2300, 43.6200)
KUNA = (-116.4200, 43.4900)
NAMPA = (-116.5630, 43.5400)

CLEAN_SQL = """
DELETE FROM core.listing_context
 WHERE listing_id IN (SELECT id FROM core.listing WHERE created_by = 'test:pc-5');
DELETE FROM core.parcel WHERE created_by = 'test:pc-5';
DELETE FROM core.listing WHERE created_by = 'test:pc-5';
DELETE FROM core.ref_feature WHERE layer_key = ANY (%(layers)s);
DELETE FROM core.ref_layer WHERE key = ANY (%(layers)s);
DELETE FROM raw.record WHERE source_id IN (SELECT id FROM core.source WHERE slug = ANY (%(sources)s));
DELETE FROM jobs.request_log WHERE provider_key = ANY (%(sources)s);
DELETE FROM jobs.run WHERE source_id IN (SELECT id FROM core.source WHERE slug = ANY (%(sources)s));
DELETE FROM jobs.egress_host WHERE host = ANY (%(hosts)s);
DELETE FROM jobs.run WHERE source_id IN (SELECT id FROM core.source WHERE slug = 'scout-hazards');
UPDATE jobs.provider SET enabled = false, paused_until = NULL, pause_reason = NULL, block_count = 0,
       min_gap_ms = 2000
 WHERE key = ANY (%(sources)s);
INSERT INTO core.source (slug, name, kind) VALUES ('pc-5-test', 'PC-5 test listings and parcels', 'api')
  ON CONFLICT (slug) DO NOTHING
"""


def clean(conn: psycopg.Connection) -> None:
    args = {"layers": list(LAYERS), "sources": list(SOURCES), "hosts": HOSTS}
    for statement in CLEAN_SQL.split(";"):
        if statement.strip():
            conn.execute(statement, args)  # type: ignore[arg-type]


class ArcGISMock:
    """Mock ArcGIS query endpoint. It serves the fixture file of each Utah and Idaho catalog layer.

    The Utah and the Idaho FEMA layers have the same service URL. The id request selects the layer by its box.
    A chunk request selects the layer by its object ids.
    """

    def __init__(self) -> None:
        self.features: dict[str, list[dict[str, Any]]] = {}
        self.requests: list[httpx.URL] = []
        self.by_path: dict[str, list[rl.LayerSpec]] = {}
        for layer in LAYERS.values():
            url = httpx.URL(layer.query_url)
            self.by_path.setdefault(f"{url.host}{url.path}", []).append(layer)

    def layer_features(self, key: str) -> list[dict[str, Any]]:
        if key not in self.features:
            path = FIXTURE_DIR[key] / f"{key}.geojson"
            self.features[key] = json.loads(path.read_text(encoding="utf-8"))["features"]
        return self.features[key]

    def _layer(self, layers: list[rl.LayerSpec], params: dict[str, str]) -> rl.LayerSpec:
        if len(layers) == 1:
            return layers[0]
        if params.get("returnIdsOnly") == "true":
            box = tuple(float(v) for v in params["geometry"].split(","))
            return next(layer for layer in layers if layer.extent == box)
        wanted = {int(i) for i in params["objectIds"].split(",")}
        return next(layer for layer in layers if wanted <= {f["id"] for f in self.layer_features(layer.key)})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url)
        layers = self.by_path.get(f"{request.url.host}{request.url.path}")
        if layers is None:
            return httpx.Response(404, json={"error": {"code": 404, "message": "not found"}})
        params = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        layer = self._layer(layers, params)
        features = self.layer_features(layer.key)
        if params.get("returnIdsOnly") == "true":
            return httpx.Response(
                200, json={"objectIdFieldName": "OBJECTID", "objectIds": [f["id"] for f in features]}
            )
        assert params.get("outSR") == "4326" and params.get("f") == "geojson"
        wanted = {int(i) for i in params["objectIds"].split(",")}
        chosen = [f for f in features if f["id"] in wanted]
        return httpx.Response(200, json={"type": "FeatureCollection", "features": chosen})


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, Any]]:  # noqa: F811
    """Remove the PC-5 rows. Enable the reference providers with no gap. Turn off the global pause.

    The shared ref_feature sink keeps a cache of (run id, layer key). Each test module makes its own
    database, so a run id can come again. The fixture empties the cache before and after each test.
    """
    rl.REF_FEATURE_SINK._ready.clear()
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        clean(conn)
        conn.execute(
            "UPDATE jobs.provider SET enabled = true, min_gap_ms = 0 WHERE key = ANY (%s)", (list(SOURCES),)
        )
        conn.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
        source_id = conn.execute("SELECT id FROM core.source WHERE slug = 'pc-5-test'").fetchone()[0]  # type: ignore[index]
    try:
        yield {**database, "source_id": source_id}
    finally:
        rl.REF_FEATURE_SINK._ready.clear()
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            clean(conn)
            conn.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (GLOBAL_PAUSE_KEY,))


def run(
    db: dict[str, Any], mock: ArcGISMock, connector: str, *, params: dict[str, Any] | None = None
) -> RunResult:
    async def go() -> RunResult:
        pool = AsyncConnectionPool(
            db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=6, open=False
        )
        await pool.open(wait=True, timeout=30)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(mock))
        try:
            return await execute_run(pool, get_connector(connector), params=params, egress=client)
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(go())


def import_all(
    db: dict[str, Any], mock: ArcGISMock | None = None, sources: tuple[str, ...] = SOURCES
) -> None:
    mock = mock or ArcGISMock()
    for slug in sources:
        result = run(db, mock, slug)
        assert result.outcome == "ok" and result.complete_pull, slug


def listing(db: dict[str, Any], point: tuple[float, float], name: str = "1 Test St") -> int:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        row = conn.execute(
            """INSERT INTO core.listing (address_line, address_key, geom, status, source_id,
                                         created_by, updated_by)
               VALUES (%s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'active', %s, %s, %s)
               RETURNING id""",
            (name, f"{name}|{point}", point[0], point[1], db["source_id"], ACTOR, ACTOR),
        ).fetchone()
    assert row is not None
    return int(row[0])


def compute(db: dict[str, Any], ids: list[int]) -> dict[int, hz.HazardFlags]:
    async def go() -> list[hz.HazardFlags]:
        async with await psycopg.AsyncConnection.connect(db["worker"]) as conn:
            flags = await hz.compute_hazards(conn, ids)
            await conn.commit()
            return flags

    return {f.listing_id: f for f in asyncio.run(go())}


def stored(db: dict[str, Any], listing_id: int) -> dict[str, Any]:
    with psycopg.connect(db["dsn"]) as conn:
        cur = conn.execute("SELECT * FROM core.listing_context WHERE listing_id = %s", (listing_id,))
        row = cur.fetchone()
        assert row is not None and cur.description is not None
        return {d.name: v for d, v in zip(cur.description, row, strict=True)}


def source_ids(db: dict[str, Any]) -> dict[str, int]:
    with psycopg.connect(db["dsn"]) as conn:
        return dict(
            conn.execute(
                "SELECT slug, id FROM core.source WHERE slug = ANY (%s)", (list(SOURCES),)
            ).fetchall()
        )


def rows(db: dict[str, Any], query: str, *args: object) -> list[tuple[Any, ...]]:
    with psycopg.connect(db["dsn"]) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


# ---------------------------------------------------------------- Idaho import


def test_idaho_provider_rows_allow_the_catalog_urls_only(db: dict[str, Any]) -> None:
    found = {
        key: (cls, list(hosts), list(prefixes), budget)
        for key, cls, hosts, prefixes, budget in rows(
            db,
            "SELECT key, egress_class, hosts, path_prefixes, daily_request_budget FROM jobs.provider "
            "WHERE key = ANY (%s)",
            list(IDAHO_SOURCES),
        )
    }
    assert set(found) == set(IDAHO_SOURCES)
    for layer in IDAHO.layers:
        cls, hosts, prefixes, budget = found[layer.source]
        url = httpx.URL(layer.query_url)
        assert cls == "open_data" and budget is not None and budget > 0
        assert url.host in hosts
        assert path_allowed(prefixes, url.host, url.path), layer.key
        assert not path_allowed(prefixes, url.host, "/arcgis/rest/services/Other/FeatureServer/0/query")
    # Each schedule is off after install (W-01 rule). The test fixture enabled the providers.
    off = rows(
        db,
        "SELECT kind, enabled, run_interval, provider_key FROM jobs.schedule "
        "WHERE kind LIKE 'ref\\_layers\\_idaho.%%' ORDER BY kind",
    )
    assert [r[0] for r in off] == sorted(idh.SCHEDULE_KINDS)
    assert all(r[1] is False and r[2].days == 365 and r[3] == idh.SCHEDULE_KINDS[r[0]] for r in off)
    sources = {
        slug: (attribution, terms)
        for slug, attribution, terms in rows(
            db,
            "SELECT slug, attribution, terms_url FROM core.source WHERE slug = ANY (%s)",
            list(IDAHO_SOURCES),
        )
    }
    assert set(sources) == set(IDAHO_SOURCES) and all(a for a, _ in sources.values())
    assert "Not endorsed by FEMA" in sources["ref-fema-nri"][0]
    assert sources["ref-fema-nri"][1].startswith("https://fema.maps.arcgis.com/")


def test_idaho_import_loads_each_layer_with_attribution_and_import_date(db: dict[str, Any]) -> None:
    mock = ArcGISMock()
    import_all(db, mock, IDAHO_SOURCES)
    assert {u.host for u in mock.requests} <= set(HOSTS)
    assert all(f"{u.host}{u.path}" in mock.by_path for u in mock.requests)
    layers = {
        r[0]: r[1:]
        for r in rows(
            db,
            """SELECT l.key, l.layer_group, l.attribution, l.imported_at, l.feature_count, s.slug,
                      l.service_url
                 FROM core.ref_layer l JOIN core.source s ON s.id = l.source_id WHERE l.key = ANY (%s)""",
            [layer.key for layer in IDAHO.layers],
        )
    }
    assert set(layers) == {layer.key for layer in IDAHO.layers}
    for layer in IDAHO.layers:
        group, attribution, imported_at, count, slug, url = layers[layer.key]
        assert (group, attribution, slug, url) == ("hazard", layer.attribution, layer.source, layer.url)
        assert imported_at is not None, layer.key
        assert count == len(mock.layer_features(layer.key)) > 0, layer.key
    tracts = dict(
        rows(
            db,
            "SELECT external_id, properties->>'WFIR_RISKR' FROM core.ref_feature WHERE layer_key = %s",
            idh.NRI_TRACT_LAYER,
        )
    )
    assert tracts["16001000202"] == "Relatively High"
    ledger = rows(
        db, "SELECT outcome FROM jobs.request_log WHERE provider_key = ANY (%s)", list(IDAHO_SOURCES)
    )
    assert len(ledger) == len(mock.requests) and {r[0] for r in ledger} == {"ok"}


# ---------------------------------------------------------------- hazard flags


def test_known_utah_points_get_the_slc_research_values(db: dict[str, Any]) -> None:
    import_all(db)
    ids = {
        name: listing(db, point, name)
        for name, point in (
            ("center", SLC_CENTER),
            ("holladay", HOLLADAY),
            ("emigration", EMIGRATION),
            ("lehi", LEHI),
        )
    }
    flags = compute(db, list(ids.values()))
    src = source_ids(db)
    # slc.md 10.2: SLC center liquefaction High, zone X minimal, not inside the wildfire boundary.
    center = stored(db, ids["center"])
    assert (center["flood_zone"], center["flood_sfha"], center["liquefaction_class"], center["wui_flag"]) == (
        "X",
        False,
        "H",
        False,
    )
    assert center["flood_zone_subtype"] == "AREA OF MINIMAL FLOOD HAZARD"
    assert center["fault_rupture_zone"] is False and center["fault_distance_m"] is not None
    assert center["nri_tract"] is None and center["hazards_at"] is not None
    assert center["value_sources"]["flood_zone"] == src["ref-fema"]
    assert center["value_sources"]["liquefaction_class"] == src["ref-ugrc"]
    assert center["value_sources"]["wui_flag"] == src["ref-ffsl"]
    # Holladay: inside a fault rupture zone, very low liquefaction.
    holladay = stored(db, ids["holladay"])
    assert (holladay["fault_rupture_zone"], holladay["liquefaction_class"]) == (True, "VL")
    # Emigration Canyon: inside the high risk wildfire boundary. No liquefaction polygon gives null.
    canyon = stored(db, ids["emigration"])
    assert canyon["wui_flag"] is True and canyon["liquefaction_class"] is None
    # Lehi: moderate liquefaction, zone X.
    lehi = stored(db, ids["lehi"])
    assert (lehi["flood_zone"], lehi["liquefaction_class"]) == ("X", "M")
    assert all(f.idaho is False and f.idaho_wildfire is None for f in flags.values())


def test_known_boise_point_gets_the_wui_flag_and_the_tract_rating(db: dict[str, Any]) -> None:
    import_all(db)
    boise = listing(db, BOISE, "boise")
    flags = compute(db, [boise])[boise]
    got = stored(db, boise)
    src = source_ids(db)
    assert got["wui_flag"] is True and got["value_sources"]["wui_flag"] == src["ref-boise"]
    assert (got["nri_tract"], got["nri_wildfire_rating"], got["nri_risk_rating"], got["nri_version"]) == (
        "16001000202",
        "Relatively High",
        "Relatively Moderate",
        "December 2025",
    )
    assert got["value_sources"]["nri_wildfire_rating"] == src["ref-fema-nri"]
    # Idaho has no liquefaction data and no rupture zone layer (boise-compare.md 5.1).
    assert got["liquefaction_class"] is None and got["fault_rupture_zone"] is None
    assert got["fault_distance_m"] is not None and got["value_sources"]["fault_distance_m"] == src["ref-usgs"]
    # The synthetic NFHL fixture has a zone X box at the point.
    assert got["flood_zone"] == "X" and got["value_sources"]["flood_zone"] == src["ref-fema-ada"]
    assert flags.idaho is True and flags.idaho_wildfire is True
    # A point in the AE box is a special flood hazard area.
    ae = listing(db, BOISE_AE, "boise-ae")
    compute(db, [ae])
    assert (stored(db, ae)["flood_zone"], stored(db, ae)["flood_sfha"]) == ("AE", True)


def test_ada_county_wui_polygon_sets_the_flag(db: dict[str, Any]) -> None:
    import_all(db, sources=IDAHO_SOURCES)
    point = rows(
        db,
        "SELECT ST_X(p), ST_Y(p) FROM (SELECT ST_PointOnSurface(geom::geometry) AS p FROM core.ref_feature "
        "WHERE layer_key = %s) s",
        idh.ADA_WUI_LAYER,
    )[0]
    lid = listing(db, (float(point[0]), float(point[1])), "ada-wui")
    compute(db, [lid])
    got = stored(db, lid)
    assert got["wui_flag"] is True and got["value_sources"]["wui_flag"] == source_ids(db)["ref-ada"]


def test_empty_nfhl_result_gives_unknown_not_x(db: dict[str, Any]) -> None:
    # Before an import, no layer covers the point. The zone is unknown and each other value is null.
    before = listing(db, SLC_CENTER, "before")
    compute(db, [before])
    got = stored(db, before)
    assert got["flood_zone"] == "unknown" and got["hazards_at"] is not None
    assert got["wui_flag"] is None and got["liquefaction_class"] is None and got["fault_distance_m"] is None
    assert got["value_sources"] == {}
    import_all(db)
    src = source_ids(db)
    # Kuna is inside the Ada County box. The NFHL fixture has no polygon there.
    kuna = listing(db, KUNA, "kuna")
    # Nampa is outside each import box (Canyon County, OWNER-DECISIONS.md).
    nampa = listing(db, NAMPA, "nampa")
    compute(db, [kuna, nampa, before])
    assert stored(db, kuna)["flood_zone"] == "unknown"
    assert stored(db, kuna)["value_sources"]["flood_zone"] == src["ref-fema-ada"]
    assert stored(db, nampa)["flood_zone"] == "unknown"
    assert stored(db, nampa)["wui_flag"] is None and stored(db, nampa)["nri_tract"] is None
    assert stored(db, before)["flood_zone"] == "X"
    # The NFHL source drops the SLC center polygon. The point then gets "unknown", not "X".
    mock = ArcGISMock()
    mock.features["fema_flood_zones"] = [
        f for f in mock.layer_features("fema_flood_zones") if f["properties"]["FLD_AR_ID"] != "49035C_2204"
    ]
    assert run(db, mock, "ref-fema", params={"allow_shrink": True}).outcome == "ok"
    compute(db, [before])
    after = stored(db, before)
    assert after["flood_zone"] == "unknown" and after["flood_zone"] != "X"
    assert after["flood_sfha"] is None and after["flood_zone_subtype"] is None
    assert after["value_sources"]["flood_zone"] == src["ref-fema"]
    assert "flood_zone_subtype" not in after["value_sources"]


def test_slc_parcel_wui_flag_and_the_parcel_match_stay(db: dict[str, Any]) -> None:
    import_all(db, sources=UTAH_SOURCES)
    lid = listing(db, SLC_CENTER, "parcel")
    parcel = ParcelRow(
        county_fips="49035",
        apn_raw="15-13-428-019-0000",
        tax_year=2026,
        values={"market_value": 351_800},
        flags={"source_layer": "slc_parcels", "WUI": "Y"},
        fetched_at=datetime(2026, 11, 14, 12, 0, tzinfo=UTC),
    )

    async def match() -> None:
        async with await psycopg.AsyncConnection.connect(db["worker"]) as conn:
            await store_match(
                conn,
                listing_id=lid,
                result=MatchResult(method="apn", parcel=parcel, candidates=1, reason="test"),
                source_id=db["source_id"],
                actor=ACTOR,
            )
            await conn.commit()

    asyncio.run(match())
    compute(db, [lid])
    got = stored(db, lid)
    # The FFSL layer has no polygon at the point. The parcel WUI field "Y" sets true.
    assert got["wui_flag"] is True and got["value_sources"]["wui_flag"] == db["source_id"]
    # The hazard job keeps the parcel match of PC-2 and its value sources.
    assert got["parcel_match"] == "apn" and got["parcel_id"] is not None
    assert got["value_sources"]["parcel_match"] == db["source_id"]
    assert got["liquefaction_class"] == "H"


def test_compute_all_sends_no_request_and_updates_each_listing(db: dict[str, Any]) -> None:
    import_all(db)
    ids = [listing(db, p, f"all-{i}") for i, p in enumerate((SLC_CENTER, BOISE, NAMPA))]
    sent = rows(db, "SELECT count(*) FROM jobs.request_log")[0][0]

    async def go() -> int:
        async with await psycopg.AsyncConnection.connect(db["worker"]) as conn:
            count = await hz.compute_all_hazards(conn, batch_size=2)
            await conn.commit()
            return count

    assert asyncio.run(go()) >= 3
    assert rows(db, "SELECT count(*) FROM jobs.request_log")[0][0] == sent
    done = rows(
        db,
        "SELECT count(*) FROM core.listing_context WHERE listing_id = ANY (%s) AND hazards_at IS NOT NULL",
        ids,
    )[0][0]
    assert done == 3
    # A hidden Boise WUI polygon is not used.
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE core.ref_feature SET hidden_at = now(), hidden_by = 'user:1' WHERE layer_key = %s",
            (idh.BOISE_WUI_LAYER,),
        )
    flags = compute(db, [ids[1]])[ids[1]]
    assert flags.wui_flag is False and flags.idaho_wildfire is True
    assert stored(db, ids[1])["wui_flag"] is False


def test_unknown_listing_id_gives_no_row(db: dict[str, Any]) -> None:
    assert compute(db, [987654321]) == {}
    assert compute(db, []) == {}


# ---------------------------------------------------------------- hazard job (review finding: no manual step)


def run_job(db: dict[str, Any], *, params: dict[str, Any] | None = None) -> RunResult:
    """Run the job hazards.compute as the worker does. The run has no egress client."""

    async def go() -> RunResult:
        pool = AsyncConnectionPool(
            db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=4, open=False
        )
        await pool.open(wait=True, timeout=30)
        try:
            return await execute_run(pool, get_connector(hazard_job.CONNECTOR_KEY), params=params)
        finally:
            await pool.close()

    result = asyncio.run(go())
    assert result.outcome == "ok" and result.requests_made == 0
    return result


def hazards_at(db: dict[str, Any], listing_id: int) -> datetime | None:
    found = rows(db, "SELECT hazards_at FROM core.listing_context WHERE listing_id = %s", listing_id)
    return found[0][0] if found else None


def test_job_gives_a_new_listing_its_flags_with_no_manual_step(db: dict[str, Any]) -> None:
    import_all(db)
    first = listing(db, SLC_CENTER, "job-first")
    sent = rows(db, "SELECT count(*) FROM jobs.request_log")[0][0]
    assert hazards_at(db, first) is None
    assert run_job(db).counters.rows_updated >= 1
    done = stored(db, first)
    assert done["hazards_at"] is not None and done["liquefaction_class"] == "H" and done["wui_flag"] is False
    # A listing that arrives after the first run gets its flags at the next run. The first one stays.
    second = listing(db, BOISE, "job-second")
    result = run_job(db)
    assert result.counters.rows_updated == 1
    assert stored(db, second)["wui_flag"] is True
    assert hazards_at(db, first) == done["hazards_at"]
    # A run with no change writes nothing. The job sends no request.
    assert run_job(db).counters.rows_updated == 0
    assert rows(db, "SELECT count(*) FROM jobs.request_log")[0][0] == sent
    # The parameter force calculates each listing again.
    assert run_job(db, params={"force": True}).counters.rows_updated >= 2
    assert hazards_at(db, first) > done["hazards_at"]  # type: ignore[operator]


def test_job_runs_with_the_global_pause_on(db: dict[str, Any]) -> None:
    import_all(db, sources=("ref-ffsl",))
    lid = listing(db, EMIGRATION, "job-pause")
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    run_job(db)
    assert stored(db, lid)["wui_flag"] is True


def test_job_calculates_a_moved_listing_again(db: dict[str, Any]) -> None:
    import_all(db, sources=("ref-ffsl",))
    lid = listing(db, SLC_CENTER, "job-move")
    run_job(db)
    assert stored(db, lid)["wui_flag"] is False
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE core.listing SET geom = ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, "
            "updated_at = now() WHERE id = %s",
            (EMIGRATION[0], EMIGRATION[1], lid),
        )
    assert run_job(db).counters.rows_updated == 1
    assert stored(db, lid)["wui_flag"] is True


def test_job_calculates_a_listing_again_after_store_match(db: dict[str, Any]) -> None:
    import_all(db, sources=("ref-ffsl",))
    lid = listing(db, SLC_CENTER, "job-match")
    run_job(db)
    assert stored(db, lid)["wui_flag"] is False
    parcel = ParcelRow(
        county_fips="49035",
        apn_raw="15-13-428-020-0000",
        tax_year=2026,
        values={"market_value": 351_800},
        flags={"source_layer": "slc_parcels", "WUI": "Y"},
        fetched_at=datetime(2026, 11, 14, 12, 0, tzinfo=UTC),
    )

    async def match() -> None:
        async with await psycopg.AsyncConnection.connect(db["worker"]) as conn:
            await store_match(
                conn,
                listing_id=lid,
                result=MatchResult(method="apn", parcel=parcel, candidates=1, reason="test"),
                source_id=db["source_id"],
                actor=ACTOR,
            )
            await conn.commit()

    asyncio.run(match())
    assert run_job(db).counters.rows_updated == 1
    got = stored(db, lid)
    assert got["wui_flag"] is True and got["value_sources"]["wui_flag"] == db["source_id"]
    assert got["parcel_match"] == "apn"
    assert run_job(db).counters.rows_updated == 0


def test_job_refreshes_the_flags_after_a_layer_import_only_inside_the_layer_box(db: dict[str, Any]) -> None:
    import_all(db, sources=UTAH_SOURCES)
    slc = listing(db, SLC_CENTER, "job-layer-slc")
    boise = listing(db, BOISE, "job-layer-boise")
    run_job(db)
    slc_at = hazards_at(db, slc)
    before = stored(db, boise)
    assert before["hazards_at"] is not None and before["wui_flag"] is None and before["nri_tract"] is None
    # The Idaho import ends. The next run calculates the Boise listing again. The Utah listing stays.
    import_all(db, sources=IDAHO_SOURCES)
    assert run_job(db).counters.rows_updated == 1
    after = stored(db, boise)
    assert after["wui_flag"] is True and after["nri_tract"] == "16001000202"
    assert after["hazards_at"] > before["hazards_at"]
    assert hazards_at(db, slc) == slc_at


def test_one_idaho_wui_layer_gives_null_until_the_second_layer_is_complete(db: dict[str, Any]) -> None:
    # Review finding: the runbook enables ref-boise first. Ada County has two WUI layers with the same box.
    import_all(db, sources=("ref-boise",))
    inside = listing(db, BOISE, "wui-inside")
    outside = listing(db, KUNA, "wui-outside")
    run_job(db)
    assert stored(db, inside)["wui_flag"] is True
    got = stored(db, outside)
    assert got["wui_flag"] is None and "wui_flag" not in got["value_sources"]
    import_all(db, sources=("ref-ada",))
    assert run_job(db).counters.rows_updated == 2
    got = stored(db, outside)
    assert got["wui_flag"] is False and got["value_sources"]["wui_flag"] in (
        source_ids(db)["ref-ada"],
        source_ids(db)["ref-boise"],
    )
    assert stored(db, inside)["wui_flag"] is True
