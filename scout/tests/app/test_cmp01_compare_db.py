"""Database tests of the compare view and the market numbers (work package CMP-01).

Acceptance checks of PLAN.md section 13.9, row CMP-01:
1. Area cards show Southeast Boise next to a Utah area. Each value has a period and a source.
2. The trend chart (new, active, average days on market, removed) draws from core.listing_event history.
3. The Realtor.com files and the app statistics load.
4. The Redfin Data Center provider stays disabled. Its run sends 0 requests. No view breaks.
5. No Zillow file is fetched (deny list). The unit tests check the code. This file checks the ledger.
6. compare_areas (MCP) returns the same numbers as the view (API).

The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/app-db-tests.sh). This module makes its own
database. It loads the area seed and the reference seed, and it writes test listings with events.
No test sends a network request. The egress client is a test double.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg_pool import AsyncConnectionPool

from scout.api import compare as compare_api
from scout.api.config import load_settings
from scout.auth.deps import check_change, require_user
from scout.auth.oauth_store import Caller
from scout.connectors import market_files as mf
from scout.core import compare
from scout.egress.deny import is_egress_denied_host
from scout.ingest.provider_state import GLOBAL_PAUSE_KEY
from scout.ingest.runner import execute_run
from scout.mcp import compare_tools
from scout.mcp import server as mcp_server
from scout.mcp.output_filter import filter_result
from tests.app.conftest import ROLE_PASSWORD, apply_migrations, make_env
from tests.connectors.test_market_files_unit import COUNTY_CSV

SCOUT_DIR = Path(__file__).resolve().parents[2]
SEEDS = SCOUT_DIR / "db" / "seeds"
WORKER_PASSWORD = "cmp01-worker-" + secrets.token_hex(8)
TODAY = date(2026, 11, 10)

LISTINGS_SQL = """
WITH se AS (SELECT label_point AS p FROM core.area WHERE slug = 'id-boise-southeast'),
     sl AS (SELECT label_point AS p FROM core.area WHERE slug = 'ut-salt-lake-city'),
     le AS (SELECT label_point AS p FROM core.area WHERE slug = 'ut-lehi'),
     src AS (SELECT id FROM core.source WHERE slug = 'legacy-redfin')
INSERT INTO core.listing (address_line, city, state, postal_code, address_key, geom, status, list_price,
                          list_date, beds, baths, sqft, property_type, is_builder_plan, listing_kind,
                          hidden_at, hidden_by, source_id, created_by, updated_by)
SELECT v.addr, v.city, v.state, '00000', v.addr,
       CASE v.region WHEN 'se' THEN se.p WHEN 'le' THEN le.p ELSE sl.p END, v.status,
       v.price, v.list_date::date, v.beds, 2.0, v.sqft, 'single_family', v.plan,
       CASE WHEN v.plan THEN 'builder_plan' END,
       CASE WHEN v.hidden THEN now() END, CASE WHEN v.hidden THEN 'user:1' END,
       src.id, 'test', 'test'
  FROM (VALUES
    ('L1 Test', 'Boise', 'ID', 'se', 'active',  480000, '2026-09-10', 3, 2000, false, false),
    ('L2 Test', 'Boise', 'ID', 'se', 'pending', 600000, '2026-10-20', 4, 2400, false, false),
    ('L3 Test', 'Boise', 'ID', 'se', 'active',  700000, '2026-11-03', 4, 2800, false, false),
    ('L4 Test', 'Boise', 'ID', 'se', 'active',  550000, '2026-10-01', 3, 2200, false, false),
    ('L5 Test', 'Boise', 'ID', 'se', 'active',  500000, '2026-10-15', 3, 2000, false, true),
    ('L6 Test', 'Boise', 'ID', 'se', 'active',  650000, '2026-10-15', 4, 2500, true,  false),
    ('S1 Test', 'Salt Lake City', 'UT', 'sl', 'active', 640000, '2026-10-01', 4, 2600, false, false),
    ('S2 Test', 'Salt Lake City', 'UT', 'sl', 'active', 900000, '2026-11-04', 5, 3000, false, false),
    ('P1 Test', 'Lehi', 'UT', 'le', 'pending', 520000, '2026-10-28', 3, 2100, false, false),
    ('P2 Test', 'Lehi', 'UT', 'le', 'pending', 610000, '2026-10-22', 4, 2500, false, false)
  ) AS v(addr, city, state, region, status, price, list_date, beds, sqft, plan, hidden)
  CROSS JOIN se CROSS JOIN sl CROSS JOIN le CROSS JOIN src;

INSERT INTO core.listing_event (listing_id, at, kind, price, status, source_id)
SELECT l.id, v.at::timestamptz, v.kind, v.price, v.status, l.source_id
  FROM (VALUES
    ('L1 Test', '2026-09-15 12:00-06', 'listed', 500000, 'active'),
    ('L1 Test', '2026-11-01 12:00-06', 'price_change', 480000, NULL),
    ('L2 Test', '2026-10-20 12:00-06', 'listed', 600000, 'active'),
    ('L2 Test', '2026-11-05 12:00-07', 'status_change', NULL, 'pending'),
    ('L3 Test', '2026-11-03 12:00-07', 'listed', 700000, 'active'),
    ('L5 Test', '2026-10-15 12:00-06', 'listed', 500000, 'active'),
    ('L6 Test', '2026-10-15 12:00-06', 'listed', 650000, 'active'),
    ('S1 Test', '2026-10-01 12:00-06', 'listed', 650000, 'active'),
    ('S1 Test', '2026-10-25 12:00-06', 'off_market', NULL, 'off_market'),
    ('S1 Test', '2026-11-02 12:00-07', 'relisted', 640000, 'active'),
    ('S2 Test', '2026-11-04 12:00-07', 'listed', 900000, 'active'),
    -- P1: the first sighting is a pending listing. The merge writes 'listed' with the status 'pending'.
    ('P1 Test', '2026-11-06 12:00-07', 'listed', 520000, 'pending'),
    -- P2: the detail history has 'listed' and 'pending'. Then the merge writes 'listed' (pending).
    ('P2 Test', '2026-10-22 12:00-06', 'listed', 610000, 'active'),
    ('P2 Test', '2026-11-02 12:00-07', 'status_change', NULL, 'pending'),
    ('P2 Test', '2026-11-08 12:00-07', 'listed', 610000, 'pending')
  ) AS v(addr, at, kind, price, status)
  JOIN core.listing l ON l.address_line = v.addr;
"""


@pytest.fixture(scope="module")
def cmp_db() -> Iterator[dict[str, Any]]:
    """Make a new database with all migrations, the area seed, the reference seed and test listings."""
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "cmp01_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("ALTER ROLE scout_app LOGIN PASSWORD {}").format(sql.Literal(ROLE_PASSWORD)))
            conn.execute(
                sql.SQL("ALTER ROLE scout_worker LOGIN PASSWORD {}").format(sql.Literal(WORKER_PASSWORD))
            )
            for seed in ("areas.sql", "compare_reference.sql"):
                conn.execute((SEEDS / seed).read_text(encoding="utf-8"))  # type: ignore[arg-type]
            conn.execute(LISTINGS_SQL)  # type: ignore[arg-type]
        yield {
            "dsn": dsn,
            "app": make_conninfo(**dict(params, user="scout_app", password=ROLE_PASSWORD)),
            "worker": make_conninfo(**dict(params, user="scout_worker", password=WORKER_PASSWORD)),
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def su(cmp_db: dict[str, Any]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(cmp_db["dsn"], autocommit=True) as conn:
        yield conn


def _pool(conninfo: str) -> AsyncConnectionPool:
    return AsyncConnectionPool(conninfo, min_size=1, max_size=4, kwargs={"autocommit": True}, open=False)


async def _with(conninfo: str, fn: Any) -> Any:
    pool = _pool(conninfo)
    await pool.open(wait=True)
    try:
        return await fn(pool)
    finally:
        await pool.close()


def _app_call(cmp_db: dict[str, Any], fn: Any, *args: Any, **kwargs: Any) -> Any:
    async def go(pool: AsyncConnectionPool) -> Any:
        async with pool.connection() as conn:
            return await fn(conn, *args, **kwargs)

    return asyncio.run(_with(cmp_db["app"], go))


class FakeResponse:
    def __init__(self, status_code: int, body: str) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self.content = body.encode("utf-8")


class FakeEgress:
    """Egress double. It records the URL of each request and returns the scripted body."""

    def __init__(self, body: str = "", status_code: int = 200) -> None:
        self.calls: list[str] = []
        self.kwargs: list[dict[str, Any]] = []
        self.body = body
        self.status_code = status_code

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kw: Any
    ) -> Any:
        self.calls.append(url)
        self.kwargs.append(kw)
        return FakeResponse(self.status_code, self.body)


def _run(cmp_db: dict[str, Any], connector: Any, egress: FakeEgress | None = None, **kw: Any) -> Any:
    async def go(pool: AsyncConnectionPool) -> Any:
        return await execute_run(pool, connector, egress=egress, **kw)

    return asyncio.run(_with(cmp_db["worker"], go))


@pytest.fixture
def live(su: psycopg.Connection) -> Iterator[psycopg.Connection]:
    """Global pause off and the Realtor.com provider on. The Redfin provider stays as installed (off)."""
    su.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    su.execute("UPDATE jobs.provider SET enabled = true WHERE key = 'realtor-research-files'")
    try:
        yield su
    finally:
        su.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'realtor-research-files'")
        su.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (GLOBAL_PAUSE_KEY,))


# -- installed state ---------------------------------------------------------------------------------


def test_installed_rows(su: psycopg.Connection) -> None:
    rows = dict(
        su.execute(
            "SELECT key, enabled FROM jobs.provider "
            "WHERE key IN ('realtor-research-files', 'redfin-data-center')"
        ).fetchall()
    )
    assert rows == {"realtor-research-files": False, "redfin-data-center": False}
    hosts = [h for (hs,) in su.execute("SELECT hosts FROM jobs.provider").fetchall() for h in hs]
    # No provider row names a portal host or a portal image host (files.zillowstatic.com included).
    assert hosts and not any(is_egress_denied_host(h) for h in hosts)
    n = su.execute("SELECT count(*) FROM core.area_metric").fetchone()
    assert n is not None and n[0] == 38


# -- Realtor.com files -------------------------------------------------------------------------------


def test_realtor_files_load(cmp_db: dict[str, Any], live: psycopg.Connection) -> None:
    egress = FakeEgress(COUNTY_CSV)
    result = _run(cmp_db, mf.RealtorFilesConnector(), egress, params={"files": ["county"]})
    assert result.outcome == "ok", result.error
    assert egress.calls == [mf.REALTOR_BASE + "RDC_Inventory_Core_Metrics_County.csv"]
    assert egress.kwargs[0]["max_bytes"] == mf.REALTOR_FILES["county"].max_bytes
    assert result.counters.records_seen == 3 and result.counters.rows_created == 3
    rows = live.execute(
        """
        SELECT a.slug, m.period_start, m.median_list_price, m.active_listings, m.median_days_on_market,
               m.price_drops_share, m.run_id
          FROM core.market_stat m
          JOIN core.area a ON a.id = m.area_id
          JOIN core.source s ON s.id = m.source_id
         WHERE s.slug = 'realtor-research' ORDER BY 1, 2
        """
    ).fetchall()
    assert [(r[0], r[1].isoformat(), r[2], r[3]) for r in rows] == [
        ("id-ada-county", "2026-09-01", 565000, 2050),
        ("id-ada-county", "2026-10-01", 559800, 2100),
        ("ut-salt-lake-county", "2026-10-01", 599900, 3300),
    ]
    # A second run with the same file changes no row.
    again = _run(cmp_db, mf.RealtorFilesConnector(), FakeEgress(COUNTY_CSV), params={"files": ["county"]})
    assert again.outcome == "ok" and again.counters.rows_created == 0 and again.counters.rows_updated == 0
    # A reprocess run sends 0 requests and gives the same rows.
    re_egress = FakeEgress(COUNTY_CSV)
    re_run = _run(cmp_db, mf.RealtorFilesConnector(), re_egress, reprocess=True)
    assert re_run.outcome == "ok" and re_egress.calls == [] and re_run.requests_made == 0


def test_realtor_http_error_keeps_no_partial_data(cmp_db: dict[str, Any], live: psycopg.Connection) -> None:
    before = live.execute("SELECT count(*) FROM core.market_stat").fetchone()
    with pytest.raises(Exception) as info:
        _run(
            cmp_db, mf.RealtorFilesConnector(), FakeEgress("x", status_code=500), params={"files": ["county"]}
        )
    result = getattr(info.value, "result", None)
    assert result is not None and result.outcome == "error"
    assert live.execute("SELECT count(*) FROM core.market_stat").fetchone() == before


# -- Redfin stays disabled ---------------------------------------------------------------------------


def test_redfin_run_is_blocked_and_sends_nothing(cmp_db: dict[str, Any], live: psycopg.Connection) -> None:
    egress = FakeEgress("")
    result = _run(cmp_db, mf.RedfinDataCenterConnector(), egress)
    assert result.outcome == "blocked" and result.requests_made == 0 and egress.calls == []
    n = live.execute(
        "SELECT count(*) FROM jobs.request_log WHERE provider_key = 'redfin-data-center'"
    ).fetchone()
    assert n is not None and n[0] == 0
    # The view still works with the Redfin provider off.
    cards = _app_call(cmp_db, compare.compare_areas, None, today=TODAY)
    assert all(r["source"]["slug"] != "redfin-data-center" for g in cards["groups"] for r in g["rows"])


# -- app statistics ----------------------------------------------------------------------------------


def _stat(su: psycopg.Connection, slug: str, start: str) -> dict[str, Any]:
    cur = su.execute(
        """
        SELECT m.* FROM core.market_stat m JOIN core.area a ON a.id = m.area_id
          JOIN core.source s ON s.id = m.source_id
         WHERE a.slug = %s AND s.slug = 'scout-listings' AND m.period_start = %s
        """,
        (slug, start),
    )
    row = cur.fetchone()
    assert row is not None, (slug, start)
    assert cur.description is not None
    return dict(zip([c.name for c in cur.description], row, strict=True))


def test_app_stats_load(cmp_db: dict[str, Any], su: psycopg.Connection) -> None:
    result = _run(
        cmp_db, mf.AppStatsConnector(), FakeEgress(), params={"months": 2, "today": TODAY.isoformat()}
    )
    assert result.outcome == "ok", result.error
    assert result.requests_made == 0
    october = _stat(su, "id-boise-southeast", "2026-10-01")
    assert october["period_end"] == date(2026, 10, 31)
    # End of October: L1, L2 and L4 are active. L2 and L4 (no events, list date 2026-10-01) are new.
    assert (october["active_listings"], october["new_listings"], october["median_list_price"]) == (
        3,
        2,
        550000,
    )
    november = _stat(su, "id-boise-southeast", "2026-11-01")
    assert november["period_end"] == TODAY
    # 2026-11-10: L1, L3 and L4 are active (L2 is pending). L1 dropped its price on 2026-11-01.
    assert (november["active_listings"], november["new_listings"]) == (3, 1)
    assert november["median_list_price"] == 550000
    assert float(november["median_price_per_sqft"]) == 250.0
    assert float(november["price_drops_share"]) == pytest.approx(0.3333, abs=1e-4)
    # Days on market at the start of 2026-11-11: L1 62 (list date 2026-09-10), L3 8, L4 41.
    assert float(november["median_days_on_market"]) == 41.0
    assert november["homes_sold"] is None
    slc = _stat(su, "ut-salt-lake-city", "2026-11-01")
    # S1 relisted on 2026-11-02 and S2 listed on 2026-11-04.
    assert (slc["active_listings"], slc["new_listings"]) == (2, 2)
    county = _stat(su, "ut-salt-lake-county", "2026-10-01")
    assert county["active_listings"] == 0 and county["new_listings"] == 1


def test_app_stats_skip_months_before_the_history(cmp_db: dict[str, Any], su: psycopg.Connection) -> None:
    # The first listing event is on 2026-09-15. August 2026 ends before that date.
    # An old run wrote a row with 0 for August. The value 0 there means "not known".
    su.execute(
        """
        INSERT INTO core.market_stat (area_id, source_id, period_kind, period_start, period_end,
                                      active_listings, new_listings)
        SELECT a.id, s.id, 'month', '2026-08-01', '2026-08-31', 0, 0
          FROM core.area a, core.source s
         WHERE a.slug = 'id-boise-southeast' AND s.slug = 'scout-listings'
        """
    )
    result = _run(
        cmp_db, mf.AppStatsConnector(), FakeEgress(), params={"months": 5, "today": TODAY.isoformat()}
    )
    assert result.outcome == "ok", result.error
    starts = {
        r[0].isoformat()
        for r in su.execute(
            """
            SELECT DISTINCT m.period_start FROM core.market_stat m
              JOIN core.source s ON s.id = m.source_id WHERE s.slug = 'scout-listings'
            """
        ).fetchall()
    }
    # July has no row. August has only the old row. September has the history start, so it has rows.
    assert starts == {"2026-08-01", "2026-09-01", "2026-10-01", "2026-11-01"}
    august = su.execute(
        """
        SELECT a.slug, m.active_listings, m.new_listings FROM core.market_stat m
          JOIN core.area a ON a.id = m.area_id JOIN core.source s ON s.id = m.source_id
         WHERE s.slug = 'scout-listings' AND m.period_start = '2026-08-01'
        """
    ).fetchall()
    # The run sets the old values to NULL. A NULL value does not show in the market trend.
    assert august == [("id-boise-southeast", None, None)]
    september = _stat(su, "id-boise-southeast", "2026-09-01")
    assert (september["active_listings"], september["new_listings"]) == (1, 1)
    trend = _app_call(
        cmp_db,
        compare.market_trend,
        ["id-boise-southeast"],
        "active_listings",
        "scout-listings",
        today=TODAY,
    )
    assert [p["period_start"] for p in trend["series"][0]["points"]] == [
        "2026-09-01",
        "2026-10-01",
        "2026-11-01",
    ]


def test_pending_listed_event_starts_no_active_spell(cmp_db: dict[str, Any]) -> None:
    # A 'listed' or 'relisted' event with a status that is not active does not start an active spell
    # (review finding CMP-01, high). P1 and P2 are the only listings in Lehi.
    trend = _app_call(cmp_db, compare.listing_trend, ["ut-lehi"], days=30, today=TODAY)
    lehi = {p["start"]: p for p in trend["series"][0]["points"]}
    # P2 is active from 2026-10-22 to its pending event on 2026-11-02.
    assert (lehi["2026-10-22"]["listing_new"], lehi["2026-10-22"]["listing_active"]) == (1, 1)
    assert lehi["2026-11-01"]["listing_active"] == 1
    assert (lehi["2026-11-02"]["listing_removed"], lehi["2026-11-02"]["listing_active"]) == (1, 0)
    for day in ("2026-11-06", "2026-11-07", "2026-11-08", "2026-11-09", "2026-11-10"):
        point = lehi[day]
        assert (point["listing_new"], point["listing_active"], point["listing_removed"]) == (0, 0, 0), day
        assert point["listing_avg_dom"] is None
    assert sum(p["listing_new"] for p in lehi.values()) == 1
    lehi_id = _app_call(cmp_db, compare.resolve_areas, ["ut-lehi"])[0]["id"]
    stats = _app_call(cmp_db, compare.app_stats, [lehi_id], date(2026, 11, 1), TODAY)[lehi_id]
    assert (stats["active_listings"], stats["new_listings"], stats["removed_listings"]) == (0, 0, 1)
    assert stats["median_list_price"] is None and stats["median_days_on_market"] is None
    cards = _app_call(cmp_db, compare.compare_areas, ["ut-lehi"], ["active_listings"], today=TODAY)
    cell = next(r for r in cards["groups"][0]["rows"] if r["source"]["slug"] == "scout-listings")["cells"][0]
    assert cell["value"] == 0


def test_listing_trend_is_null_before_the_history(cmp_db: dict[str, Any]) -> None:
    trend = _app_call(cmp_db, compare.listing_trend, ["id-boise-southeast"], days=90, today=TODAY)
    assert trend["history_start"] == "2026-09-15"
    points = {p["start"]: p for p in trend["series"][0]["points"]}
    for day in ("2026-08-13", "2026-09-14"):
        assert all(points[day][k] is None for k in compare.LISTING_METRIC_KEYS), day
    assert (points["2026-09-15"]["listing_new"], points["2026-09-15"]["listing_active"]) == (1, 1)
    # A bucket that holds the history start has values. A bucket that ends before it has none.
    monthly = _app_call(
        cmp_db, compare.listing_trend, ["id-boise-southeast"], days=120, bucket="month", today=TODAY
    )
    by_month = {p["start"]: p for p in monthly["series"][0]["points"]}
    assert by_month["2026-08-01"]["listing_active"] is None and by_month["2026-08-01"]["listing_new"] is None
    assert by_month["2026-09-01"]["listing_active"] == 1


# -- service -----------------------------------------------------------------------------------------


def test_area_cards_default_and_periods(cmp_db: dict[str, Any], live: psycopg.Connection) -> None:
    _run(cmp_db, mf.RealtorFilesConnector(), FakeEgress(COUNTY_CSV), params={"files": ["county"]})
    cards = _app_call(cmp_db, compare.compare_areas, None, today=TODAY)
    assert [a["slug"] for a in cards["areas"]] == ["id-boise-southeast", "ut-salt-lake-county"]
    assert [g["key"] for g in cards["groups"]][:5] == ["market", "cost", "climate", "air", "hazards"]
    filled = 0
    for group in cards["groups"]:
        for row in group["rows"]:
            assert row["source"]["name"] and row["label"] and row["unit"]
            assert len(row["cells"]) == 2
            for cell in row["cells"]:
                if cell["value"] is None:
                    continue
                filled += 1
                assert cell["source"] and cell["period"] and cell["period_start"] and cell["period_end"]
    assert filled > 20
    market = {(r["measure"], r["source"]["slug"]): r for r in cards["groups"][0]["rows"]}
    realtor = market[("median_list_price", "realtor-research")]["cells"]
    # Southeast Boise has no Realtor.com row. It shows the Ada County row with from_area.
    assert realtor[0]["value"] == 559800 and realtor[0]["from_area"] == "Ada County"
    assert realtor[0]["period"] == "October 2026"
    assert realtor[1]["value"] == 599900 and realtor[1]["from_area"] is None
    app = market[("active_listings", "scout-listings")]["cells"]
    assert app[0]["value"] == 3 and app[0]["period"] == "Last 30 days to 2026-11-10"
    # The listing statistics never use a parent area.
    assert all(c.get("from_area") is None for c in app)
    climate = {r["measure"]: r for r in next(g for g in cards["groups"] if g["key"] == "climate")["rows"]}
    snow = climate["climate_annual_snowfall_in"]["cells"]
    assert (snow[0]["value"], snow[1]["value"]) == (17.6, 51.9)
    assert snow[0]["period"] == "1991 to 2020" and snow[0]["from_area"] == "Ada County"
    air = {r["measure"]: r for r in next(g for g in cards["groups"] if g["key"] == "air")["rows"]}
    assert (
        air["aqi_good_days"]["cells"][1]["value"] == 121
        and air["aqi_good_days"]["cells"][1]["period"] == "2025"
    )


def test_area_selection_errors(cmp_db: dict[str, Any]) -> None:
    with pytest.raises(compare.CompareError):
        _app_call(cmp_db, compare.compare_areas, ["no-such-area"])
    with pytest.raises(compare.CompareError):
        _app_call(cmp_db, compare.resolve_areas, ["id-boise", "ut-lehi", "ut-sandy", "ut-murray", "id-eagle"])
    by_name = _app_call(cmp_db, compare.resolve_areas, ["Southeast Boise", "ut-lehi"])
    assert [a["slug"] for a in by_name] == ["id-boise-southeast", "ut-lehi"]
    listing = _app_call(cmp_db, compare.list_compare_areas)
    assert listing["default"] == ["id-boise-southeast", "ut-salt-lake-county"]
    assert not any(a["slug"].startswith(("ut-rule", "id-rule")) for a in listing["areas"])


def test_listing_trend_from_event_history(cmp_db: dict[str, Any]) -> None:
    trend = _app_call(
        cmp_db, compare.listing_trend, ["id-boise-southeast", "ut-salt-lake-city"], days=30, today=TODAY
    )
    assert [m["key"] for m in trend["metrics"]] == list(compare.LISTING_METRIC_KEYS)
    assert trend["source"]["slug"] == "scout-listings" and trend["history_start"] == "2026-09-15"
    se = {p["start"]: p for p in trend["series"][0]["points"]}
    assert len(se) == 30
    assert se["2026-11-03"]["listing_new"] == 1
    assert se["2026-11-05"]["listing_removed"] == 1
    assert se["2026-11-04"]["listing_active"] == 4 and se["2026-11-05"]["listing_active"] == 3
    assert se["2026-11-10"]["listing_active"] == 3
    # Average days on market at the end of 2026-11-10: (62 + 8 + 41) / 3.
    assert se["2026-11-10"]["listing_avg_dom"] == pytest.approx(37.0)
    slc = {p["start"]: p for p in trend["series"][1]["points"]}
    # S1 left on 2026-10-25 and came back on 2026-11-02. A true history, not today's listings only.
    assert slc["2026-10-24"]["listing_active"] == 1 and slc["2026-10-25"]["listing_active"] == 0
    assert slc["2026-10-25"]["listing_removed"] == 1 and slc["2026-11-02"]["listing_new"] == 1
    weekly = _app_call(
        cmp_db, compare.listing_trend, ["id-boise-southeast"], days=60, bucket="week", today=TODAY
    )
    assert all(date.fromisoformat(p["start"]).weekday() == 0 for p in weekly["series"][0]["points"])
    with pytest.raises(compare.CompareError):
        _app_call(cmp_db, compare.listing_trend, None, days=3)


def test_market_trend(cmp_db: dict[str, Any], live: psycopg.Connection) -> None:
    _run(cmp_db, mf.RealtorFilesConnector(), FakeEgress(COUNTY_CSV), params={"files": ["county"]})
    trend = _app_call(
        cmp_db,
        compare.market_trend,
        ["id-ada-county", "ut-salt-lake-county"],
        "median_list_price",
        today=TODAY,
    )
    assert trend["source"]["slug"] == "realtor-research"
    assert [p["value"] for p in trend["series"][0]["points"]] == [565000, 559800]
    assert [p["period"] for p in trend["series"][1]["points"]] == ["October 2026"]
    with pytest.raises(compare.CompareError):
        _app_call(cmp_db, compare.market_trend, None, "drop table")


def test_same_budget(cmp_db: dict[str, Any]) -> None:
    out = _app_call(
        cmp_db,
        compare.same_budget,
        ["id-boise-southeast", "ut-salt-lake-city"],
        min_price=450000,
        max_price=800000,
    )
    se, slc = out["areas"]
    # L1, L3 and L4 are active in the range. L5 is hidden and L6 is a builder plan.
    assert (se["active_count"], se["median_price"], se["median_sqft"]) == (3, 550000, 2200)
    assert [s["address_line"] for s in se["samples"]] == ["L3 Test", "L4 Test", "L1 Test"]
    assert slc["active_count"] == 1
    with pytest.raises(compare.CompareError):
        _app_call(cmp_db, compare.same_budget, None, min_price=10, max_price=5)


# -- API and MCP give the same numbers ---------------------------------------------------------------


@asynccontextmanager
async def _lifespan_for(conninfo: str, app: FastAPI) -> AsyncIterator[None]:
    pool = _pool(conninfo)
    await pool.open(wait=True)
    app.state.pools = SimpleNamespace(app=pool)
    app.state.settings = load_settings(make_env())
    try:
        yield
    finally:
        await pool.close()


def _api(cmp_db: dict[str, Any]) -> TestClient:
    app = FastAPI(lifespan=lambda a: _lifespan_for(cmp_db["app"], a))
    app.include_router(compare_api.router)
    app.dependency_overrides[require_user] = lambda: None
    app.dependency_overrides[check_change] = lambda: None
    return TestClient(app)


def _mcp(cmp_db: dict[str, Any], fn: Any, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> dict[str, Any]:
    async def no_audit(*args: Any, **kw: Any) -> None:
        return None

    monkeypatch.setattr(compare_tools, "write_call_audit", no_audit)

    async def go(pool: AsyncConnectionPool) -> str:
        caller = Caller(
            token_id=1,
            user_id=1,
            username="t",
            display_name="T",
            role="member",
            client_row_id=1,
            client_kind="claude",
            scopes=("scout:read",),
        )
        settings = load_settings(make_env())
        token = mcp_server._request.set(
            mcp_server.RequestContext(caller=caller, pools=SimpleNamespace(app=pool), settings=settings)  # type: ignore[arg-type]
        )
        try:
            return await fn(**kwargs)
        finally:
            mcp_server._request.reset(token)

    return json.loads(asyncio.run(_with(cmp_db["app"], go)))


def _strip_links(payload: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in payload.items() if k not in ("scout_url", "how_to_use")}
    out["areas"] = [{k: v for k, v in a.items() if k != "scout_url"} for a in payload["areas"]]
    return out


def test_mcp_compare_areas_matches_view(
    cmp_db: dict[str, Any], live: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(cmp_db, mf.RealtorFilesConnector(), FakeEgress(COUNTY_CSV), params={"files": ["county"]})
    with _api(cmp_db) as client:
        r = client.get("/api/compare", params={"areas": "id-boise-southeast,ut-salt-lake-county"})
        assert r.status_code == 200, r.text
        view = r.json()
        assert client.get("/api/compare", params={"areas": "nope"}).status_code == 400
        assert client.get("/api/compare/areas").json()["default"] == [
            "id-boise-southeast",
            "ut-salt-lake-county",
        ]
        t = client.get(
            "/api/compare/trend", params={"areas": "id-ada-county", "measure": "median_list_price"}
        )
        assert t.status_code == 200 and t.json()["source"]["slug"] == "realtor-research"
        assert client.get("/api/compare/trend", params={"measure": "x;y"}).status_code == 422
        lt = client.get("/api/compare/listing-trend", params={"areas": "id-boise-southeast", "days": 30})
        assert lt.status_code == 200 and len(lt.json()["series"][0]["points"]) == 30
        b = client.get(
            "/api/compare/budget",
            params={"areas": "id-boise-southeast", "min_price": 0, "max_price": 2000000},
        )
        assert b.status_code == 200 and b.json()["areas"][0]["active_count"] == 3
        trend_view = client.get(
            "/api/compare/trend", params={"areas": "id-ada-county", "measure": "median_list_price"}
        ).json()
    tool = _mcp(
        cmp_db,
        compare_tools.compare_areas,
        monkeypatch,
        areas=["id-boise-southeast", "ut-salt-lake-county"],
    )
    assert re.match(
        r"^https://testserver/compare\?areas=id-boise-southeast,ut-salt-lake-county$", tool["scout_url"]
    )
    assert tool["areas"][0]["scout_url"] == "https://testserver/a/id-boise-southeast"
    # The MCP output filter replaces each portal host name, for example in the source name "Realtor.com".
    # The numbers stay the same. So the test compares the tool result with the filtered view.
    assert _strip_links(tool) == filter_result(view)
    tool_trend = _mcp(
        cmp_db,
        compare_tools.get_market_trend,
        monkeypatch,
        areas=["id-ada-county"],
        measure="median_list_price",
    )
    assert _strip_links(tool_trend) == filter_result(trend_view)
    history = _mcp(
        cmp_db,
        compare_tools.get_market_trend,
        monkeypatch,
        areas=["id-boise-southeast"],
        measure="active",
        months=1,
    )
    assert history["source"]["slug"] == "scout-listings" and history["bucket"] == "day"
    error = _mcp(cmp_db, compare_tools.compare_areas, monkeypatch, areas=["no-such-area"])
    assert "not known" in error["error"]


def test_no_zillow_request_in_the_ledger(su: psycopg.Connection) -> None:
    hosts = [r[0] for r in su.execute("SELECT DISTINCT host FROM jobs.request_log").fetchall()]
    assert not any(is_egress_denied_host(h) for h in hosts)
