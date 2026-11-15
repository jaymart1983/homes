"""Database tests of the area report job (work package AI-4, subsystem-area-intel.md row AI-4).

Each test uses the real migrations, the area seed, the layer catalog seed and the full egress chain
(GatedHttp, BudgetedClient, EgressHttpClient with the real provider rows). The job connects as scout_worker.
No test sends a request to the network. Each request goes to an httpx.MockTransport.

Acceptance checks in this file:
- The fixture listing at 40.7319291, -111.8931668 selects exactly the Salt Lake City layers of design
  section 8.3. A Lehi listing selects the Lehi layers.
- Two reports at the same time keep a gap of 2 s or more for each host (global provider lock).
- A report in the queue "interactive" starts within 5 s while long jobs run.
- ACHD RITA with FINISH before today, UDOT with 765 segments and 7 pins, COMPASS "Built" and the Boise
  child records, through the full job.
- The bands for 300 m, 700 m and 1,500 m. Plan items after 2031 in the long-range group.
- HTTP 500 gives a core.listing_report_layer row with "error" and the report state "partial".
- A second report within the cache time sends 0 requests for the cached layers.

The tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/records.sh sets the variable.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable, Iterator
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

import httpx
import procrastinate
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.core.areas_seed import SEED_FILE as AREAS_SEED
from scout.egress.http import EgressHttpClient
from scout.jobs.area_report import (
    AREA_REPORT_TASK,
    HostPacer,
    ReportResult,
    defer_area_report,
    recover_reports,
    run_report,
    select_layers,
)
from scout.jobs.runtime import RuntimeOptions, WorkerRuntime
from scout.records.gis_layers_seed import SEED_FILE as LAYERS_SEED
from scout.records.gis_layers_seed import load_catalog

# The session database with all migrations, from the worker tests.
from tests.jobs.conftest import database  # noqa: F401
from tests.records.area_report_fixtures import (
    BOISE_LAT,
    BOISE_LON,
    LEHI_LAT,
    LEHI_LON,
    SLC_LAT,
    SLC_LON,
    UDOT_LOCAL_PINS,
    arcgis_json,
    epoch_ms,
    feature,
    line,
    north_of,
    point,
    square,
    udot_features,
)

ACTOR = "test:ai-4"
TODAY = date(2026, 11, 15)
CATALOG = load_catalog()
KEYS = [layer.key for layer in CATALOG.layers]
PROVIDERS = sorted({layer.provider for layer in CATALOG.layers})
URL_TO_KEY = {layer.url: layer.key for layer in CATALOG.layers}
ALL_PARTS = ["parcel", "house_permit", "activity", "plan"]

# Design section 8.3, row "Salt Lake City", without A2 (optional key, AI-7).
SLC_LAYERS = {
    "slco_parcels",
    "slco_legal",
    "slco_zones",
    "ugrc_lir_slco",
    "ugrc_tax_entities",
    "slc_parcels",
    "udot_projects",
    "slc_closures",
    "slc_petitions",
    "slc_bldg_permits",
    "wfrc_rtp_roads",
    "wfrc_rtp_transit_points",
    "wfrc_rtp_transit_lines",
    "wfrc_tip_points",
    "wfrc_tip_lines",
    "wfrc_flu",
}
# Design section 8.3, row "Lehi", without A2. P8 is only the fallback of P7.
LEHI_LAYERS = {
    "lehi_parcels",
    "lehi_zoning",
    "lehi_general_plan",
    "lehi_subdivisions",
    "ugrc_tax_entities",
    "udot_projects",
    "lehi_closures",
    "lehi_encroachments",
    "mag_roadway",
}
SLC_ACTIVITY_PLAN = SLC_LAYERS - {
    "slco_parcels",
    "slco_legal",
    "slco_zones",
    "ugrc_lir_slco",
    "ugrc_tax_entities",
    "slc_parcels",
}

CLEAN_SQL = """
DELETE FROM jobs.procrastinate_events;
DELETE FROM jobs.procrastinate_jobs;
DELETE FROM core.listing_item_link;
DELETE FROM core.listing_report_layer;
DELETE FROM core.listing_report;
DELETE FROM raw.record WHERE first_run_id IN (SELECT id FROM jobs.run WHERE requested_by = %(a)s)
                          OR last_run_id IN (SELECT id FROM jobs.run WHERE requested_by = %(a)s);
DELETE FROM core.permit;
DELETE FROM core.activity_item;
DELETE FROM core.plan_item;
DELETE FROM jobs.request_log WHERE run_id IN (SELECT id FROM jobs.run WHERE requested_by = %(a)s);
DELETE FROM jobs.run WHERE requested_by = %(a)s;
DELETE FROM core.listing WHERE created_by = %(a)s;
DELETE FROM jobs.egress_host;
DELETE FROM jobs.provider_usage WHERE provider_key = ANY (%(p)s);
"""

Handler = Callable[[httpx.Request], httpx.Response]


def _sql(dsn: str, query: str, *args: object) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.execute(query, args)  # type: ignore[arg-type]
        return cur.fetchall() if cur.description else []


def _clean(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        for statement in CLEAN_SQL.split(";\n"):
            if statement.strip():
                conn.execute(statement, {"a": ACTOR, "p": PROVIDERS})  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _handlers_of_ai_4_only() -> None:
    """Run each test with the handlers of AI-4 only. The worker also installs AI-5 and AI-6."""
    from scout.records import house_permits, parcel_context

    house_permits.uninstall()
    parcel_context.uninstall()


@pytest.fixture(scope="module")
def seeded(database: dict[str, str]) -> dict[str, str]:  # noqa: F811
    """Load the area seed and the layer catalog seed one time. Both seeds are idempotent."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(AREAS_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
        conn.execute(LAYERS_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
        # The AI-7 statewide_cache layers are not in the AI-2 catalog. The report would add an "off" row for
        # each one. tests/egress/test_ai_7_traffic_db.py tests these layers, so this test removes them.
        conn.execute("DELETE FROM core.gis_layer WHERE query_mode = 'statewide_cache'")
        conn.execute(
            "INSERT INTO core.source (slug, name, kind) VALUES ('ai4-test', 'AI-4 test listings', 'import') "
            "ON CONFLICT (slug) DO NOTHING"
        )
    return database


@pytest.fixture
def db(seeded: dict[str, str]) -> Iterator[dict[str, Any]]:
    """Empty the report tables. Set each layer to its planned state. Enable the providers with no gap."""
    dsn = seeded["dsn"]
    _clean(dsn)
    _sql(
        dsn,
        "UPDATE core.gis_layer SET fields_checked_at = now(), state = planned_state, fail_streak = 0, "
        "last_ok_at = NULL, last_error_at = NULL WHERE key = ANY (%s)",
        KEYS,
    )
    _sql(
        dsn,
        "UPDATE ops.setting SET value = 'false', updated_by = %s WHERE key = 'egress.global_pause'",
        ACTOR,
    )
    _sql(
        dsn,
        "UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, pause_reason = NULL, "
        "block_count = 0 WHERE key = ANY (%s)",
        PROVIDERS,
    )
    listings = {}
    for name, lon, lat in (
        ("slc", SLC_LON, SLC_LAT),
        ("lehi", LEHI_LON, LEHI_LAT),
        ("boise", BOISE_LON, BOISE_LAT),
    ):
        listings[name] = _sql(
            dsn,
            """
            INSERT INTO core.listing (address_line, address_key, geom, status, source_id,
                                      created_by, updated_by)
            VALUES (%s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'active',
                    (SELECT id FROM core.source WHERE slug = 'ai4-test'), %s, %s)
            RETURNING id
            """,
            f"AI-4 test {name}",
            f"ai4-test-{name}",
            lon,
            lat,
            ACTOR,
            ACTOR,
        )[0][0]
    try:
        yield {**seeded, "listings": listings}
    finally:
        _clean(dsn)
        _sql(
            dsn,
            "UPDATE jobs.provider SET enabled = false, min_gap_ms = 2000, paused_until = NULL, "
            "pause_reason = NULL, block_count = 0 WHERE key = ANY (%s)",
            PROVIDERS,
        )
        _sql(
            dsn,
            "UPDATE ops.setting SET value = 'true', updated_by = %s WHERE key = 'egress.global_pause'",
            ACTOR,
        )
        _sql(
            dsn,
            "UPDATE core.gis_layer SET state = 'off', fields_checked_at = NULL, "
            "fields_check_note = 'Waiting for the metadata check.' WHERE key = ANY (%s)",
            KEYS,
        )


class Server:
    """The mock transport handler. It serves one body for each layer key and records each request."""

    def __init__(self) -> None:
        self.bodies: dict[str, Any] = {}
        self.status: dict[str, int] = {}
        self.calls: list[tuple[str, str, float, dict[str, str]]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url.copy_with(query=None)))
        assert url.endswith("/query"), url
        key = URL_TO_KEY[url.removesuffix("/query")]
        self.calls.append((key, request.url.host, time.monotonic(), dict(request.url.params)))
        status = self.status.get(key, 200)
        if status != 200:
            return httpx.Response(status, text="The test server failed.")
        return httpx.Response(200, json=self.bodies.get(key, {"features": []}))

    def keys(self) -> list[str]:
        return [call[0] for call in self.calls]


def new_report(
    db: dict[str, Any],
    listing: str = "slc",
    parts: list[str] | None = None,
    *,
    radius_m: int = 1609,
    trigger: str = "button",
    state: str = "queued",
) -> int:
    return _sql(
        db["dsn"],
        "INSERT INTO core.listing_report (listing_id, parts, radius_m, trigger, requested_by, state) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        db["listings"][listing],
        parts or ["activity", "plan"],
        radius_m,
        trigger,
        ACTOR,
        state,
    )[0][0]


def run(db: dict[str, Any], server: Handler, *report_ids: int, pacer_gap_s: float = 0.0) -> list[Any]:
    """Run the reports at the same time on one pool, as scout_worker."""

    async def body() -> list[Any]:
        pool = AsyncConnectionPool(
            db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=10, open=False
        )
        await pool.open(wait=True, timeout=30)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(server))
        try:
            return await asyncio.gather(
                *(
                    run_report(pool, client, rid, today=TODAY, pacer=HostPacer(pacer_gap_s))
                    for rid in report_ids
                )
            )
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(body())


def layer_rows(db: dict[str, Any], report_id: int) -> dict[str, tuple[Any, ...]]:
    rows = _sql(
        db["dsn"],
        "SELECT layer_key, outcome, http_status, error_text, item_count, fetched_at "
        "FROM core.listing_report_layer WHERE report_id = %s",
        report_id,
    )
    return {r[0]: r[1:] for r in rows}


def report_row(db: dict[str, Any], report_id: int) -> tuple[Any, ...]:
    return _sql(
        db["dsn"],
        "SELECT state, requests_made, summary, run_id, started_at, finished_at FROM "
        "core.listing_report WHERE id = %s",
        report_id,
    )[0]


# Layer selection ---------------------------------------------------------------------------------------


def test_fixture_listings_select_exactly_the_layers_of_their_area(db: dict[str, Any]) -> None:
    async def body() -> dict[str, set[str]]:
        async with await psycopg.AsyncConnection.connect(db["worker"], autocommit=True) as conn:
            out = {}
            for name in ("slc", "lehi"):
                layers = await select_layers(conn, db["listings"][name], frozenset(ALL_PARTS))
                out[name] = {layer.key for layer in layers}
            layers = await select_layers(conn, db["listings"]["slc"], frozenset({"activity", "plan"}))
            out["slc_activity_plan"] = {layer.key for layer in layers}
            layers = await select_layers(conn, db["listings"]["slc"], frozenset({"house_permit"}))
            out["slc_favorite"] = {layer.key for layer in layers}
            return out

    got = asyncio.run(body())
    assert got["slc"] == SLC_LAYERS
    assert got["lehi"] == LEHI_LAYERS
    assert got["slc_activity_plan"] == SLC_ACTIVITY_PLAN
    # Design section 8.3, column "Favorite": P1 and A16.
    assert got["slc_favorite"] == {"slco_parcels", "slc_bldg_permits"}


def test_full_report_writes_one_row_for_each_selected_layer(db: dict[str, Any]) -> None:
    server = Server()
    report_id = new_report(db, "slc", ALL_PARTS)
    (result,) = run(db, server, report_id)
    rows = layer_rows(db, report_id)
    assert set(rows) == SLC_LAYERS
    # The requests go only to the selected layers that have a handler. Each layer gets one request.
    assert sorted(server.keys()) == sorted(SLC_ACTIVITY_PLAN)
    assert {k for k, r in rows.items() if r[0] == "empty"} == SLC_ACTIVITY_PLAN
    # The parcel layers wait for the handler of AI-5. The row says so. No request leaves for them.
    for key in SLC_LAYERS - SLC_ACTIVITY_PLAN:
        assert rows[key][0] == "off" and "No handler" in rows[key][2]
    state, requests, summary, run_id, started, finished = report_row(db, report_id)
    assert (state, requests) == ("done", len(SLC_ACTIVITY_PLAN))
    assert result.state == "done" and result.run_id == run_id
    assert started is not None and finished >= started
    run_row = _sql(
        db["dsn"],
        "SELECT kind, outcome, requests_made, finished_at IS NOT NULL FROM jobs.run WHERE id = %s",
        run_id,
    )
    assert run_row == [("enrich", "ok", len(SLC_ACTIVITY_PLAN), True)]
    ledger = _sql(
        db["dsn"], "SELECT count(*), count(DISTINCT host) FROM jobs.request_log WHERE run_id = %s", run_id
    )
    assert ledger == [(len(SLC_ACTIVITY_PLAN), 3)]
    # The query forms of design section 3.3.
    by_key = {call[0]: call[3] for call in server.calls}
    assert (
        by_key["udot_projects"]["distance"] == "1"
        and by_key["udot_projects"]["maxAllowableOffset"] == "0.0001"
    )
    assert "distance" not in by_key["wfrc_flu"]
    assert by_key["wfrc_flu"]["geometry"] == f"{SLC_LON:.7f},{SLC_LAT:.7f}"
    assert summary["layers"] == {"empty": 10, "off": 6} and summary["failed_layers"] == []


def test_lehi_report_queries_the_lehi_layers(db: dict[str, Any]) -> None:
    server = Server()
    report_id = new_report(db, "lehi")
    run(db, server, report_id)
    expected = {"udot_projects", "lehi_closures", "lehi_encroachments", "mag_roadway", "lehi_general_plan"}
    assert set(server.keys()) == expected
    assert set(layer_rows(db, report_id)) == expected


# Layer rules through the job ---------------------------------------------------------------------------


def test_udot_765_segments_give_5_items(db: dict[str, Any]) -> None:
    server = Server()
    server.bodies["udot_projects"] = arcgis_json(udot_features())
    report_id = new_report(db, "slc", ["activity"])
    run(db, server, report_id)
    assert layer_rows(db, report_id)["udot_projects"][:1] == ("ok",)
    assert layer_rows(db, report_id)["udot_projects"][3] == 5
    items = _sql(
        db["dsn"],
        "SELECT external_id, group_id, kind, agency, GeometryType(geom::geometry), "
        "ST_NumGeometries(geom::geometry), "
        "created_by, source_stale FROM core.activity_item WHERE layer_key = "
        "'udot_projects' ORDER BY external_id",
    )
    assert [r[0] for r in items] == sorted(str(p) for p in UDOT_LOCAL_PINS)
    assert all(r[1] == r[0] and r[2:5] == ("road_project", "UDOT", "MULTILINESTRING") for r in items)
    assert all(r[5] > 1 and r[6] == "connector:area_report" and r[7] is False for r in items)
    links = _sql(
        db["dsn"], "SELECT relation, band_mi FROM core.listing_item_link WHERE report_id = %s", report_id
    )
    assert links == [("nearby", Decimal("0.25"))] * 5
    raw = _sql(
        db["dsn"],
        "SELECT external_id, entity_type, parse_status, jsonb_array_length(payload -> "
        "'rows') FROM raw.record "
        "WHERE external_id LIKE 'udot_projects:%%' ORDER BY external_id",
    )
    assert [r[0] for r in raw] == [f"udot_projects:{p}" for p in sorted(UDOT_LOCAL_PINS)]
    assert all(r[1:] == ("activity_item", "ok", 1) for r in raw)
    summary = report_row(db, report_id)[2]
    assert summary["counts"] == {"activity": {"road_project": {"0.25": 5}}}
    assert summary["dropped"] == {"denied_id": 220}


def test_bands_for_300_m_700_m_and_1500_m(db: dict[str, Any]) -> None:
    def permit(number: str, meters: float) -> Any:
        return feature(
            {
                "PermitNumber": number,
                "PermitType": "Building",
                "ParcelNumber": "16-06-100-001-0000",
                "JobValue": 1000,
            },
            point(*north_of(SLC_LON, SLC_LAT, meters)),
        )

    server = Server()
    server.bodies["slc_bldg_permits"] = arcgis_json(
        [permit("B-300", 300), permit("B-700", 700), permit("B-1500", 1500), permit("B-1700", 1700)]
    )
    server.bodies["udot_projects"] = arcgis_json(
        [feature({"pin": 501, "pin_desc": "Line 750", "pin_stat_nm": "Active"}, line(SLC_LON, SLC_LAT, 750))]
    )
    report_id = new_report(db, "slc", ["activity"])
    run(db, server, report_id)
    rows = _sql(
        db["dsn"],
        "SELECT coalesce(p.external_id, a.external_id), k.band_mi, k.relation, k.distance_m "
        "FROM core.listing_item_link k LEFT JOIN core.permit p ON p.id = k.permit_id "
        "LEFT JOIN core.activity_item a ON a.id = k.activity_item_id WHERE k.report_id = "
        "%s ORDER BY k.distance_m",
        report_id,
    )
    assert [(r[0], r[1], r[2]) for r in rows] == [
        ("B-300", Decimal("0.25"), "nearby"),
        ("B-700", Decimal("0.50"), "nearby"),
        ("501", Decimal("0.50"), "nearby"),
        ("B-1500", Decimal("1.00"), "nearby"),
    ]
    for (_, _, _, got), want in zip(rows, (300, 700, 750, 1500), strict=True):
        assert abs(got - want) < 3.0
    # The permit at 1,700 m is stored. It is outside the radius, so it has no link.
    permits = _sql(
        db["dsn"], "SELECT external_id, apn_norm, source_stale FROM core.permit ORDER BY external_id"
    )
    assert [p[0] for p in permits] == ["B-1500", "B-1700", "B-300", "B-700"]
    assert all(p[1:] == ("16061000010000", True) for p in permits)
    assert report_row(db, report_id)[2]["counts"]["activity"] == {
        "building": {"0.25": 1, "0.50": 1, "1.00": 1},
        "road_project": {"0.50": 1},
    }

    # A report with a radius of 0.5 mile links only the items inside it. The cache gives them.
    small = new_report(db, "slc", ["activity"], radius_m=805)
    before = len(server.calls)
    run(db, server, small)
    assert len(server.calls) == before
    linked = _sql(
        db["dsn"],
        "SELECT count(*), max(distance_m) < 760 FROM core.listing_item_link WHERE report_id = %s",
        small,
    )
    assert linked == [(3, True)]


def test_plan_items_after_2031_go_to_the_long_range_group(db: dict[str, Any]) -> None:
    def rtp(uid: str, phase: int) -> Any:
        return feature({"unique_id": uid, "name": f"Road {uid}", "phase": phase}, line(SLC_LON, SLC_LAT, 500))

    def tip(pin: int, year: int | None) -> Any:
        return feature(
            {"pin": pin, "pin_desc": f"TIP {pin}", "forecast_st_yr": year},
            point(*north_of(SLC_LON, SLC_LAT, 900)),
        )

    server = Server()
    server.bodies["wfrc_rtp_roads"] = arcgis_json([rtp("R-1", 1), rtp("R-2", 2), rtp("R-3", 3)])
    server.bodies["wfrc_tip_points"] = arcgis_json([tip(1, 2031), tip(2, 2032), tip(3, None)])
    server.bodies["wfrc_flu"] = arcgis_json(
        [
            feature(
                {
                    "OBJECTID": 7,
                    "CityLUType": "Medium Density Residential",
                    "GenLUType": "Residential",
                    "MaxDUA": 20,
                },
                square(SLC_LON, SLC_LAT),
            )
        ]
    )
    report_id = new_report(db, "slc", ["plan"])
    run(db, server, report_id)
    years = dict(
        _sql(db["dsn"], "SELECT external_id, start_year FROM core.plan_item WHERE kind <> 'future_land_use'")
    )
    assert years == {"R-1": 2023, "R-2": 2033, "R-3": 2043, "1": 2031, "2": 2032, "3": None}
    summary = report_row(db, report_id)[2]
    assert summary["plan_groups"] == {"default": 4, "long_range": 3}
    assert summary["long_range_after_year"] == 2031
    flu = _sql(
        db["dsn"],
        "SELECT k.relation, k.band_mi, k.distance_m, q.land_use, q.max_du_acre, q.title "
        "FROM core.listing_item_link k "
        "JOIN core.plan_item q ON q.id = k.plan_item_id WHERE k.report_id = %s AND "
        "q.kind = 'future_land_use'",
        report_id,
    )
    assert flu == [
        (
            "contains_listing",
            Decimal("0.25"),
            0.0,
            "Residential",
            Decimal("20.00"),
            "Medium Density Residential",
        )
    ]


def test_boise_layer_rules(db: dict[str, Any]) -> None:
    def rita(gid: str, finish: date) -> Any:
        return feature(
            {
                "GlobalID": gid,
                "ROADWAY": "W State St",
                "PROJECT_STATUS": "Current Projects",
                "FINISH": epoch_ms(finish),
            },
            line(BOISE_LON, BOISE_LAT, 200),
        )

    def plat(pid: int, status: str) -> Any:
        return feature(
            {"projectid": pid, "dev_name": f"Plat {pid}", "status": status, "resunits_total": 12},
            square(*north_of(BOISE_LON, BOISE_LAT, 600)),
        )

    def record(rid: str, parent: str | None) -> Any:
        return feature(
            {"RecordID": rid, "ParentRecordID": parent, "RecordName": rid, "Status": "In Review"},
            square(BOISE_LON, BOISE_LAT),
        )

    server = Server()
    server.bodies["achd_rita_projects"] = arcgis_json(
        [rita("{OLD}", date(2026, 11, 14)), rita("{NOW}", date(2026, 12, 1))]
    )
    server.bodies["compass_entitlements"] = arcgis_json([plat(1, "Built"), plat(2, "Approved")])
    server.bodies["boise_tracker"] = arcgis_json(
        [record("PUD-1", None), record("DRH-2", "PUD-1"), record("SUB-3", "PUD-1")]
    )
    report_id = new_report(db, "boise", ["activity"])
    run(db, server, report_id)
    items = _sql(
        db["dsn"],
        "SELECT layer_key, external_id, group_id FROM core.activity_item ORDER BY layer_key, external_id",
    )
    assert items == [
        ("achd_rita_projects", "{NOW}", None),
        ("boise_tracker", "DRH-2", "PUD-1"),
        ("boise_tracker", "PUD-1", "PUD-1"),
        ("boise_tracker", "SUB-3", "PUD-1"),
        ("compass_entitlements", "2", None),
    ]
    rows = layer_rows(db, report_id)
    assert rows["achd_rita_projects"][3] == 1 and rows["compass_entitlements"][3] == 1
    assert report_row(db, report_id)[2]["dropped"] == {"ended": 1, "where": 1}
    relations = _sql(
        db["dsn"],
        "SELECT a.layer_key, k.relation, k.band_mi FROM core.listing_item_link k "
        "JOIN core.activity_item a ON a.id = k.activity_item_id WHERE k.report_id = %s "
        "GROUP BY 1, 2, 3 ORDER BY 1",
        report_id,
    )
    assert relations == [
        ("achd_rita_projects", "nearby", Decimal("0.25")),
        ("boise_tracker", "contains_listing", Decimal("0.25")),
        ("compass_entitlements", "nearby", Decimal("0.50")),
    ]


def test_feature_with_no_geometry_is_in_the_summary(db: dict[str, Any]) -> None:
    server = Server()
    server.bodies["slc_closures"] = {
        "features": [
            {
                "attributes": {
                    "PermitNumber": "TRN2025-02242",
                    "fullClosure": "no",
                    "EndDate": "2027-08-20",
                    "StAddr": "262 W 1300 S",
                }
            }
        ]
    }
    report_id = new_report(db, "slc", ["activity"])
    run(db, server, report_id)
    assert layer_rows(db, report_id)["slc_closures"][0] == "ok"
    assert _sql(db["dsn"], "SELECT count(*) FROM core.activity_item") == [(0,)]
    summary = report_row(db, report_id)[2]
    assert summary["unplaced_count"] == 1
    assert (
        summary["unplaced"][0]["title"] == "262 W 1300 S"
        and summary["unplaced"][0]["layer_key"] == "slc_closures"
    )
    raw = _sql(
        db["dsn"], "SELECT parse_status FROM raw.record WHERE external_id = 'slc_closures:TRN2025-02242'"
    )
    assert raw == [("skipped",)]
    # The cached copy keeps the unplaced item.
    second = new_report(db, "slc", ["activity"])
    run(db, server, second)
    assert report_row(db, second)[2]["unplaced_count"] == 1


# Failures ----------------------------------------------------------------------------------------------


def test_http_500_gives_an_error_row_and_the_state_partial(db: dict[str, Any]) -> None:
    server = Server()
    server.status["udot_projects"] = 500
    server.bodies["wfrc_tip_points"] = arcgis_json(
        [
            feature(
                {"pin": 9, "pin_desc": "TIP 9", "forecast_st_yr": 2027},
                point(*north_of(SLC_LON, SLC_LAT, 100)),
            )
        ]
    )
    report_id = new_report(db, "slc")
    (result,) = run(db, server, report_id)
    rows = layer_rows(db, report_id)
    assert rows["udot_projects"][:3] == ("error", 500, "The server answered HTTP 500.")
    assert rows["wfrc_tip_points"][0] == "ok"
    state, _, summary, run_id, _, _ = report_row(db, report_id)
    assert state == "partial" and result.state == "partial"
    assert summary["failed_layers"] == ["udot_projects"]
    assert _sql(db["dsn"], "SELECT outcome FROM jobs.run WHERE id = %s", run_id) == [("ok",)]
    health = dict(
        _sql(
            db["dsn"],
            "SELECT key, fail_streak FROM core.gis_layer WHERE key IN ('udot_projects', 'wfrc_tip_points')",
        )
    )
    assert health == {"udot_projects": 1, "wfrc_tip_points": 0}
    assert _sql(
        db["dsn"],
        "SELECT last_error_at IS NOT NULL, last_ok_at FROM core.gis_layer WHERE key = 'udot_projects'",
    ) == [(True, None)]

    # The failed layer has no cached result. The next report sends its request again, and only that one.
    server.status.clear()
    before = len(server.calls)
    second = new_report(db, "slc")
    run(db, server, second)
    assert server.keys()[before:] == ["udot_projects"]
    assert report_row(db, second)[0] == "done"
    assert _sql(db["dsn"], "SELECT fail_streak FROM core.gis_layer WHERE key = 'udot_projects'") == [(0,)]


def test_http_403_gives_blocked_and_pauses_the_provider(db: dict[str, Any]) -> None:
    server = Server()
    server.status["slc_closures"] = 403
    report_id = new_report(db, "slc", ["activity"])
    run(db, server, report_id)
    rows = layer_rows(db, report_id)
    assert rows["udot_projects"][0] == "empty"
    # maps.slc.gov has 3 activity layers. The first block pauses the provider. The others do not leave.
    slc = [rows[k][0] for k in ("slc_bldg_permits", "slc_closures", "slc_petitions")]
    assert slc.count("blocked") >= 2 and "ok" not in slc
    assert sum(1 for key in server.keys() if key.startswith("slc_")) <= 2
    assert report_row(db, report_id)[0] == "partial"
    assert _sql(db["dsn"], "SELECT paused_until > now() FROM jobs.provider WHERE key = 'slc-gis'") == [
        (True,)
    ]


def test_disabled_providers_send_nothing_and_the_report_is_error(db: dict[str, Any]) -> None:
    _sql(db["dsn"], "UPDATE jobs.provider SET enabled = false WHERE key = ANY (%s)", PROVIDERS)
    server = Server()
    report_id = new_report(db, "slc")
    (result,) = run(db, server, report_id)
    assert server.calls == []
    assert {r[0] for r in layer_rows(db, report_id).values()} == {"off"}
    state, requests, summary, run_id, _, _ = report_row(db, report_id)
    assert (state, requests, result.state) == ("error", 0, "error")
    assert sorted(summary["failed_layers"]) == sorted(SLC_ACTIVITY_PLAN)
    assert _sql(db["dsn"], "SELECT outcome FROM jobs.run WHERE id = %s", run_id) == [("error",)]
    # A refused request is not a fault of the layer.
    assert _sql(db["dsn"], "SELECT max(fail_streak) FROM core.gis_layer") == [(0,)]


def test_layer_with_state_off_is_listed_and_not_queried(db: dict[str, Any]) -> None:
    _sql(db["dsn"], "UPDATE core.gis_layer SET state = 'off' WHERE key = 'slc_petitions'")
    server = Server()
    report_id = new_report(db, "slc", ["activity"])
    run(db, server, report_id)
    assert "slc_petitions" not in server.keys()
    assert layer_rows(db, report_id)["slc_petitions"][0] == "off"
    assert report_row(db, report_id)[0] == "done"


# Cache -------------------------------------------------------------------------------------------------


def test_second_report_within_the_cache_time_sends_0_requests(db: dict[str, Any]) -> None:
    server = Server()
    server.bodies["udot_projects"] = arcgis_json(udot_features()[:14])
    first = new_report(db, "slc")
    run(db, server, first)
    sent = len(server.calls)
    assert sent == len(SLC_ACTIVITY_PLAN)

    second = new_report(db, "slc")
    (result,) = run(db, server, second)
    assert len(server.calls) == sent
    rows = layer_rows(db, second)
    assert {r[0] for r in rows.values()} == {"cached"}
    assert rows["udot_projects"][3] == 5
    first_rows = layer_rows(db, first)
    assert all(rows[k][4] == first_rows[k][4] for k in rows)
    state, requests, summary, run_id, _, _ = report_row(db, second)
    assert (state, requests, result.requests_made) == ("done", 0, 0)
    assert _sql(db["dsn"], "SELECT count(*) FROM jobs.request_log WHERE run_id = %s", run_id) == [(0,)]
    # The cached report links the same items.
    assert _sql(db["dsn"], "SELECT count(*) FROM core.listing_item_link WHERE report_id = %s", second) == [
        (5,)
    ]
    assert summary["counts"] == {"activity": {"road_project": {"0.25": 5}}}

    # A report with one more part uses the cache for the layers of the old parts. wfrc_flu also serves
    # the new part "parcel". The earlier reports did not have that part, so the layer is queried again.
    third = new_report(db, "slc", ["activity", "plan", "parcel"])
    run(db, server, third)
    assert server.keys()[sent:] == ["wfrc_flu"]
    sent += 1

    # A refresh sends each request again.
    refresh = new_report(db, "slc", trigger="refresh")
    run(db, server, refresh)
    assert len(server.calls) == sent + len(SLC_ACTIVITY_PLAN)
    assert {r[0] for r in layer_rows(db, refresh).values()} <= {"ok", "empty"}

    # A cached result of a different listing does not count.
    other = new_report(db, "lehi", ["activity"])
    run(db, server, other)
    assert "udot_projects" in server.keys()[sent + len(SLC_ACTIVITY_PLAN) :]


def test_cache_ends_after_7_days_and_does_not_serve_a_larger_radius(db: dict[str, Any]) -> None:
    server = Server()
    first = new_report(db, "slc", ["activity"], radius_m=805)
    run(db, server, first)
    sent = len(server.calls)
    assert sent == 4

    # A larger radius needs new radius queries.
    larger = new_report(db, "slc", ["activity"])
    run(db, server, larger)
    assert len(server.calls) == 2 * sent

    _sql(
        db["dsn"], "UPDATE core.listing_report_layer SET fetched_at = fetched_at - interval '6 days 23 hours'"
    )
    young = new_report(db, "slc", ["activity"])
    run(db, server, young)
    assert len(server.calls) == 2 * sent

    _sql(db["dsn"], "UPDATE core.listing_report_layer SET fetched_at = fetched_at - interval '2 hours'")
    old = new_report(db, "slc", ["activity"])
    run(db, server, old)
    assert len(server.calls) == 3 * sent


def test_hidden_and_ended_items_get_no_link(db: dict[str, Any]) -> None:
    server = Server()
    server.bodies["udot_projects"] = arcgis_json(udot_features()[:14])
    first = new_report(db, "slc", ["activity"])
    run(db, server, first)
    _sql(
        db["dsn"],
        "UPDATE core.activity_item SET hidden_at = now(), hidden_by = %s WHERE external_id = %s",
        ACTOR,
        str(UDOT_LOCAL_PINS[0]),
    )
    _sql(
        db["dsn"],
        "UPDATE core.activity_item SET ends_on = %s WHERE external_id = %s",
        date(2026, 11, 1),
        str(UDOT_LOCAL_PINS[1]),
    )
    cached = new_report(db, "slc", ["activity"])
    run(db, server, cached)
    assert _sql(db["dsn"], "SELECT count(*) FROM core.listing_item_link WHERE report_id = %s", cached) == [
        (3,)
    ]
    refresh = new_report(db, "slc", ["activity"], trigger="refresh")
    run(db, server, refresh)
    # The refresh sets the end date of the source again. The hidden item stays hidden.
    assert _sql(db["dsn"], "SELECT count(*) FROM core.listing_item_link WHERE report_id = %s", refresh) == [
        (4,)
    ]
    assert _sql(db["dsn"], "SELECT count(*) FROM core.activity_item WHERE hidden_at IS NOT NULL") == [(1,)]


# Gap, queue and recovery -------------------------------------------------------------------------------


def test_two_reports_at_the_same_time_keep_the_gap_for_each_host(db: dict[str, Any]) -> None:
    _sql(db["dsn"], "UPDATE jobs.provider SET min_gap_ms = 2000 WHERE key = ANY (%s)", PROVIDERS)
    _sql(db["dsn"], "UPDATE core.gis_layer SET state = 'off' WHERE key = 'slc_petitions'")
    server = Server()
    # Two listings, so no report can use the cache of the other.
    a = new_report(db, "slc", ["activity"])
    b = new_report(db, "lehi", ["activity"])
    results = run(db, server, a, b, pacer_gap_s=2.0)
    assert [r.state for r in results] == ["done", "done"]
    # UDOT serves both listings. Salt Lake City has 2 layers on maps.slc.gov. Lehi has 2 on services5.
    by_host: dict[str, list[float]] = {}
    for _, host, at, _ in server.calls:
        by_host.setdefault(host, []).append(at)
    assert {h: len(t) for h, t in by_host.items()} == {
        "services.arcgis.com": 2,
        "maps.slc.gov": 2,
        "services5.arcgis.com": 2,
    }
    for host, times in by_host.items():
        gaps = [later - earlier for earlier, later in zip(sorted(times), sorted(times)[1:], strict=False)]
        assert min(gaps) >= 1.95, (host, gaps)
    ledger = _sql(
        db["dsn"],
        "SELECT host, min(gap) FROM (SELECT host, extract(epoch FROM at - lag(at) OVER "
        "(PARTITION BY host ORDER BY at)) AS gap "
        "FROM jobs.request_log WHERE run_id IN (SELECT run_id FROM core.listing_report)) "
        "g WHERE gap IS NOT NULL GROUP BY host",
    )
    assert len(ledger) == 3 and all(float(gap) >= 2.0 for _, gap in ledger), ledger
    # The two UDOT requests come from two different reports. Only the global lock can keep them apart.
    runs = _sql(
        db["dsn"], "SELECT count(DISTINCT run_id) FROM jobs.request_log WHERE host = 'services.arcgis.com'"
    )
    assert runs == [(2,)]


async def _long_job(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _long_blueprint() -> procrastinate.Blueprint:
    bp = procrastinate.Blueprint()
    bp.task(name="long_job")(_long_job)
    return bp


def test_report_in_the_queue_interactive_starts_within_5_s_while_long_jobs_run(db: dict[str, Any]) -> None:
    server = Server()
    server.bodies["udot_projects"] = arcgis_json(udot_features()[:14])
    report_id = new_report(db, "slc", ["activity"])

    def counts(task: str) -> dict[str, int]:
        rows = _sql(
            db["dsn"],
            "SELECT status::text, count(*) FROM jobs.procrastinate_jobs WHERE task_name = %s GROUP BY 1",
            task,
        )
        return {s: int(n) for s, n in rows}

    def reports_ended() -> bool:
        c = counts(AREA_REPORT_TASK)
        return c.get("succeeded", 0) >= 1 and not c.get("todo", 0) and not c.get("doing", 0)

    async def wait_until(check: Callable[[], bool], timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while not check():
            assert time.monotonic() < deadline, "The condition did not become true in time."
            await asyncio.sleep(0.1)

    async def body() -> tuple[int | None, int | None]:
        pool = AsyncConnectionPool(
            db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=4, open=False
        )
        await pool.open(wait=True, timeout=30)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(server))
        options = RuntimeOptions(
            blueprints=[_long_blueprint],
            shutdown_grace_s=1.0,
            run_scheduler=False,
            connector_modules=(),
            default_concurrency=2,
        )
        runtime = WorkerRuntime(db["worker"], egress=client, options=options)
        stop = asyncio.Event()
        task = asyncio.create_task(runtime.run(stop))
        try:
            await asyncio.wait_for(runtime.ready.wait(), timeout=60)
            assert runtime.app is not None
            long_task = runtime.app.configure_task("test0:long_job", queue="default")
            # Three long jobs for two default slots. The third waits. It does not take the interactive slot.
            for _ in range(3):
                await long_task.defer_async(seconds=60)
            await wait_until(lambda: counts("test0:long_job").get("doing", 0) == 2)
            job_id = await defer_area_report(runtime.app, report_id)
            again = await defer_area_report(runtime.app, report_id)
            # The first job can end before the second defer. Then the second job also runs and does nothing.
            # So the test waits for each report job to end, with one success or more.
            await wait_until(reports_ended)
            assert counts("test0:long_job") == {"doing": 2, "todo": 1}
            return job_id, again
        finally:
            stop.set()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=60)
            await client.aclose()
            await pool.close()

    job_id, again = asyncio.run(body())
    assert job_id is not None
    # A second job for the same report does not enter the queue while the first one waits or runs.
    assert again is None or again != job_id
    delay = _sql(
        db["dsn"],
        "SELECT extract(epoch FROM s.at - d.at) FROM jobs.procrastinate_events d JOIN "
        "jobs.procrastinate_events s "
        "USING (job_id) WHERE job_id = %s AND d.type = 'deferred' AND s.type = 'started'",
        job_id,
    )[0][0]
    assert float(delay) < 5.0, f"The report job started after {float(delay):.2f} s."
    state, _, summary, _, started, _ = report_row(db, report_id)
    assert state == "done" and summary["counts"] == {"activity": {"road_project": {"0.25": 5}}}
    waited = _sql(
        db["dsn"],
        "SELECT extract(epoch FROM started_at - requested_at) FROM core.listing_report WHERE id = %s",
        report_id,
    )
    assert float(waited[0][0]) < 60.0 and started is not None
    queue = _sql(
        db["dsn"],
        "SELECT DISTINCT queue_name FROM jobs.procrastinate_jobs WHERE task_name = %s",
        AREA_REPORT_TASK,
    )
    assert queue == [("interactive",)]


def test_a_report_that_is_not_queued_does_not_run_again(db: dict[str, Any]) -> None:
    server = Server()
    report_id = new_report(db, "slc", ["activity"])
    first, second = run(db, server, report_id), run(db, server, report_id)
    assert first[0] is not None and second == [None]
    assert len(server.calls) == 4
    refused = _sql(
        db["dsn"],
        "INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by, state, refused_reason) "
        "VALUES (%s, '{activity}', 'button', %s, 'refused', 'daily_limit') RETURNING id",
        db["listings"]["slc"],
        ACTOR,
    )[0][0]
    assert run(db, server, refused) == [None]
    # A favorite that waited for the next day runs like a queued report.
    waiting = new_report(db, "boise", ["activity"], trigger="favorite", state="queued_next_day")
    (result,) = run(db, server, waiting)
    assert isinstance(result, ReportResult) and report_row(db, waiting)[0] == "done"


def test_an_error_in_the_store_step_keeps_no_partial_data(
    db: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.jobs import area_report

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Test failure in the summary step.")

    monkeypatch.setattr(area_report, "_write_summary", broken)
    server = Server()
    server.bodies["udot_projects"] = arcgis_json(udot_features()[:14])
    report_id = new_report(db, "slc", ["activity"])
    with pytest.raises(RuntimeError):
        run(db, server, report_id)
    state, _, summary, run_id, _, finished = report_row(db, report_id)
    assert state == "error" and "Test failure" in summary["error"] and finished is not None
    assert _sql(db["dsn"], "SELECT outcome FROM jobs.run WHERE id = %s", run_id) == [("error",)]
    counts = _sql(
        db["dsn"],
        "SELECT (SELECT count(*) FROM core.activity_item), (SELECT count(*) FROM core.listing_item_link), "
        "(SELECT count(*) FROM core.listing_report_layer), (SELECT count(*) FROM "
        "raw.record WHERE last_run_id = %s)",
        run_id,
    )
    assert counts == [(0, 0, 0, 0)]
    # The session lock of the run is free again.
    assert _sql(
        db["dsn"],
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND objid = %s",
        run_id % 2147483647,
    ) == [(0,)]


def test_an_item_that_the_database_refuses_keeps_the_other_items(db: dict[str, Any]) -> None:
    server = Server()
    rows = [
        feature({"pin": pin, "pin_desc": f"P{pin}", "pin_stat_nm": "Active"}, line(SLC_LON, SLC_LAT, 100))
        for pin in (77, 78)
    ]
    server.bodies["udot_projects"] = arcgis_json(rows)
    report_id = new_report(db, "slc", ["activity"])
    # A test constraint makes the database refuse one item.
    _sql(db["dsn"], "ALTER TABLE core.activity_item ADD CONSTRAINT ai4_test CHECK (external_id <> '77')")
    try:
        run(db, server, report_id)
    finally:
        _sql(db["dsn"], "ALTER TABLE core.activity_item DROP CONSTRAINT ai4_test")
    assert _sql(db["dsn"], "SELECT external_id FROM core.activity_item") == [("78",)]
    raw = dict(
        _sql(
            db["dsn"],
            "SELECT external_id, parse_status FROM raw.record WHERE external_id LIKE 'udot_projects:%%'",
        )
    )
    assert raw == {"udot_projects:77": "reject", "udot_projects:78": "ok"}
    state, _, _, run_id, _, _ = report_row(db, report_id)
    assert state == "done"
    assert _sql(db["dsn"], "SELECT rejects, rows_created FROM jobs.run WHERE id = %s", run_id) == [(1, 1)]


def test_a_store_error_of_one_layer_keeps_the_other_layers(
    db: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.jobs.area_report import ActivityHandler

    real = ActivityHandler.store

    async def store(self: Any, conn: Any, ctx: Any, layer: Any, result: Any) -> int:
        count = await real(self, conn, ctx, layer, result)
        if layer.key == "udot_projects":
            raise RuntimeError("Test failure in the store step.")
        return count

    monkeypatch.setattr(ActivityHandler, "store", store)
    server = Server()
    server.bodies["udot_projects"] = arcgis_json(udot_features()[:14])
    server.bodies["slc_bldg_permits"] = arcgis_json(
        [feature({"PermitNumber": "B-1"}, point(*north_of(SLC_LON, SLC_LAT, 100)))]
    )
    report_id = new_report(db, "slc", ["activity"])
    run(db, server, report_id)
    rows = layer_rows(db, report_id)
    assert rows["udot_projects"][0] == "error" and "store step failed" in rows["udot_projects"][2]
    assert rows["slc_bldg_permits"][0] == "ok"
    assert report_row(db, report_id)[0] == "partial"
    # The savepoint removed the rows of the failed layer.
    assert _sql(db["dsn"], "SELECT count(*) FROM core.activity_item") == [(0,)]
    assert _sql(db["dsn"], "SELECT count(*) FROM core.permit") == [(1,)]


def test_recover_reports_ends_a_running_report_of_a_stopped_worker(db: dict[str, Any]) -> None:
    report_id = new_report(db, "slc", ["activity"])
    run_id = _sql(
        db["dsn"],
        "INSERT INTO jobs.run (kind, requested_by, finished_at, outcome, error) VALUES "
        "('enrich', %s, now(), 'error', 'stopped') RETURNING id",
        ACTOR,
    )[0][0]
    live = new_report(db, "lehi", ["activity"])
    live_run = _sql(
        db["dsn"], "INSERT INTO jobs.run (kind, requested_by) VALUES ('enrich', %s) RETURNING id", ACTOR
    )[0][0]
    _sql(
        db["dsn"],
        "UPDATE core.listing_report SET state = 'running', started_at = now(), run_id = %s WHERE id = %s",
        run_id,
        report_id,
    )
    _sql(
        db["dsn"],
        "UPDATE core.listing_report SET state = 'running', started_at = now(), run_id = %s WHERE id = %s",
        live_run,
        live,
    )

    async def body() -> list[int]:
        pool = AsyncConnectionPool(
            db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=2, open=False
        )
        await pool.open(wait=True, timeout=30)
        try:
            return await recover_reports(pool)
        finally:
            await pool.close()

    assert asyncio.run(body()) == [report_id]
    assert report_row(db, report_id)[0] == "error"
    assert "stopped before the end" in report_row(db, report_id)[2]["error"]
    assert report_row(db, live)[0] == "running"


def _recover(db: dict[str, Any]) -> list[int]:
    async def body() -> list[int]:
        pool = AsyncConnectionPool(
            db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=2, open=False
        )
        await pool.open(wait=True, timeout=30)
        try:
            return await recover_reports(pool)
        finally:
            await pool.close()

    return asyncio.run(body())


def _queue_job(db: dict[str, Any], report_id: int, status: str, task: str = AREA_REPORT_TASK) -> None:
    _sql(
        db["dsn"],
        "INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, args, status) "
        "VALUES ('interactive', %s, jsonb_build_object('report_id', %s::bigint), "
        "%s::jobs.procrastinate_job_status)",
        task,
        report_id,
        status,
    )


def test_recover_reports_ends_a_queued_report_that_has_no_queue_job(db: dict[str, Any]) -> None:
    # Review finding of AI-4: a job that fails before the claim must not leave the report open.
    from scout.core.area_reports import request_report

    old = "UPDATE core.listing_report SET requested_at = now() - interval '5 minutes' WHERE id = %s"
    failed = new_report(db, "slc", ["activity"])
    _queue_job(db, failed, "failed")
    next_day = new_report(db, "boise", ["activity"], trigger="favorite", state="queued_next_day")
    waiting = new_report(db, "lehi", ["activity"])
    _queue_job(db, waiting, "todo")
    started = new_report(db, "lehi", ["plan"])
    _queue_job(db, started, "doing")
    # A job of a different task with the same argument does not count.
    other_task = new_report(db, "boise", ["plan"])
    _queue_job(db, other_task, "todo", task="scout:other.task")
    for report_id in (failed, next_day, waiting, started, other_task):
        _sql(db["dsn"], old, report_id)
    # The age guard: the job of a new report is possibly not in the queue yet.
    young = new_report(db, "slc", ["plan"])

    assert sorted(_recover(db)) == sorted([failed, next_day, other_task])
    for report_id in (failed, next_day, other_task):
        state, _, summary, _, _, finished_at = report_row(db, report_id)
        assert state == "error" and finished_at is not None
        assert "failed before the report started" in summary["error"]
    assert report_row(db, waiting)[0] == "queued"
    assert report_row(db, started)[0] == "queued"
    assert report_row(db, young)[0] == "queued"
    assert _recover(db) == []

    async def ask() -> Any:
        async with await psycopg.AsyncConnection.connect(db["dsn"], autocommit=True) as conn:
            return await request_report(
                conn,
                listing_id=db["listings"]["slc"],
                parts=["activity"],
                trigger="button",
                requested_by=ACTOR,
            )

    result = asyncio.run(ask())
    assert result.created is True and result.report_id != failed and result.state == "queued"


def _udot_segment(pin: int, lon: float, lat: float, meters_north: float) -> Any:
    return feature(
        {
            "pin": pin,
            "pin_desc": f"Project {pin}",
            "pin_stat_nm": "Under Construction",
            "forecast_st_yr": 2026,
            "est_compl_dat": epoch_ms(date(2027, 10, 1)),
        },
        line(lon, lat, meters_north),
    )


def test_a_report_of_a_second_listing_keeps_the_segments_near_the_first_listing(db: dict[str, Any]) -> None:
    # Review finding of AI-4: one UDOT pin has segments near two listings. A radius query gives only
    # the segments near one listing. The shared item must keep the segments of the two reports.
    pin = UDOT_LOCAL_PINS[0]
    near_slc = [_udot_segment(pin, SLC_LON, SLC_LAT, 300.0), _udot_segment(pin, SLC_LON, SLC_LAT, 360.0)]
    near_lehi = [_udot_segment(pin, LEHI_LON, LEHI_LAT, 700.0), _udot_segment(pin, LEHI_LON, LEHI_LAT, 760.0)]
    item_sql = (
        "SELECT ST_NumGeometries(geom::geometry), updated_at, ST_AsBinary(geom), "
        "ST_Distance(geom, (SELECT geom FROM core.listing WHERE id = %s)), "
        "ST_Distance(geom, (SELECT geom FROM core.listing WHERE id = %s)) "
        "FROM core.activity_item WHERE layer_key = 'udot_projects' AND external_id = %s"
    )
    ids = (db["listings"]["slc"], db["listings"]["lehi"], str(pin))
    link_sql = "SELECT distance_m, band_mi FROM core.listing_item_link WHERE report_id = %s"

    server = Server()
    server.bodies["udot_projects"] = arcgis_json(near_slc)
    first = new_report(db, "slc", ["activity"])
    run(db, server, first)
    ((slc_m, slc_band),) = _sql(db["dsn"], link_sql, first)
    assert _sql(db["dsn"], item_sql, *ids)[0][0] == 2

    server.bodies["udot_projects"] = arcgis_json(near_lehi)
    second = new_report(db, "lehi", ["activity"])
    run(db, server, second)
    ((lehi_m, lehi_band),) = _sql(db["dsn"], link_sql, second)
    parts, updated_at, wkb, to_slc, to_lehi = _sql(db["dsn"], item_sql, *ids)[0]
    assert parts == 4
    # The stored geometry agrees with the link of each listing.
    assert to_slc == pytest.approx(slc_m, abs=1.0) and slc_band == Decimal("0.25")
    assert to_lehi == pytest.approx(lehi_m, abs=1.0) and lehi_band == Decimal("0.50")

    # A new report of the first listing brings no new part. The item row does not change.
    server.bodies["udot_projects"] = arcgis_json(near_slc)
    third = new_report(db, "slc", ["activity"], trigger="refresh")
    run(db, server, third)
    assert layer_rows(db, third)["udot_projects"][0] == "ok"
    assert _sql(db["dsn"], item_sql, *ids)[0][:3] == (4, updated_at, wkb)
    assert _sql(db["dsn"], link_sql, third) == [(slc_m, slc_band)]
    assert _sql(db["dsn"], "SELECT count(*) FROM core.activity_item WHERE layer_key = 'udot_projects'") == [
        (1,)
    ]


def test_an_item_of_one_feature_gets_the_new_geometry(db: dict[str, Any]) -> None:
    server = Server()
    sql = (
        "SELECT ST_NumGeometries(geom::geometry), ST_AsText(geom) FROM core.permit WHERE external_id = 'B-1'"
    )
    server.bodies["slc_bldg_permits"] = arcgis_json(
        [feature({"PermitNumber": "B-1"}, point(*north_of(SLC_LON, SLC_LAT, 100)))]
    )
    run(db, server, new_report(db, "slc", ["activity"]))
    before = _sql(db["dsn"], sql)
    server.bodies["slc_bldg_permits"] = arcgis_json(
        [feature({"PermitNumber": "B-1"}, point(*north_of(SLC_LON, SLC_LAT, 200)))]
    )
    run(db, server, new_report(db, "slc", ["activity"], trigger="refresh"))
    after = _sql(db["dsn"], sql)
    assert before[0][0] == after[0][0] == 1 and before[0][1] != after[0][1]
