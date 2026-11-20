"""Database tests of the RealtyAPI Redfin connector (work package L5).

A full run goes through the real framework and the real egress chain:
execute_run -> prepare (areas, stored ids, parts from the database) -> fetch (L4 client -> GatedHttp ->
BudgetedClient -> EgressHttpClient -> httpx.MockTransport) -> raw store -> normalize -> sink.
No test sends a request to the network. Each test connects as scout_worker.

Work package L6 owns the listing sink. This file uses a small test sink that writes the candidate
columns to core.listing. It proves that each candidate fits the columns and the checks of core.listing.

Checks (PLAN.md section 13.3, row L5, and subsystem-listings.md section 11, row L5):
- No price band (owner, 2026-11-20): a 1,250,000 USD new row becomes a listing with in_band = true.
- A stored listing that rises to 1,300,000 USD has in_band = true.
- A null price row is stored with price_known = false.
- A duplicate propertyId gives one raw row and one listing.
- A Saratoga Springs point is skipped (outside_area).
- The city area comes from the polygon.
- A reprocess run sends 0 requests and gives the same result.

The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh).
"""

from __future__ import annotations

import copy
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from scout.connectors import realtyapi_redfin as r
from scout.connectors.realtyapi_redfin_client import PROVIDER_KEY, SOURCE_SLUG, ApiKey
from scout.egress.budget import BudgetedClient
from scout.egress.http import EgressHttpClient
from scout.ingest import sinks
from scout.ingest.connector import Candidate
from scout.ingest.context import RunContext
from scout.ingest.runner import execute_run
from scout.ingest.sinks import SinkResult
from tests.connectors.test_realtyapi_redfin import (
    COTTONWOOD_HEIGHTS,
    LEHI,
    MIDVALE,
    SARATOGA_SPRINGS,
    make_home,
    page,
)

AREA_SEED = Path(__file__).resolve().parents[2] / "db" / "seeds" / "areas.sql"
FAKE_KEY = "fake-realtyapi-key-L5db-" + "7d41a9e2"
RING = [[-112.0, 40.55], [-111.75, 40.55], [-111.75, 40.65], [-112.0, 40.65], [-112.0, 40.55]]

L5_SQL = f"""
DELETE FROM jobs.egress_host;
UPDATE ops.setting SET value = 'false', updated_by = 'l5-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, pause_reason = NULL
 WHERE key = '{PROVIDER_KEY}';
"""

L5_CLEAN_SQL = """
DELETE FROM core.listing_external_id WHERE scheme = 'redfin' AND external_id LIKE '9900%';
DELETE FROM core.listing WHERE created_by IN ('l5-test', 'connector:realtyapi-redfin');
DELETE FROM jobs.search_part WHERE label LIKE 'l5-test-%';
"""


def _seed_areas(conn: psycopg.Connection) -> None:
    """Load the area seed once for the session database. The seed is idempotent."""
    row = conn.execute("SELECT count(*) FROM core.area WHERE collect").fetchone()
    # Two collection areas since 2026-11-20: Salt Lake County and Lehi.
    if row is None or row[0] < 2:
        conn.execute(AREA_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]


@pytest.fixture
def l5(db: dict[str, str]) -> Iterator[dict[str, Any]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        _seed_areas(conn)
        conn.execute(L5_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(L5_SQL)  # type: ignore[arg-type]
        source = conn.execute("SELECT id FROM core.source WHERE slug = %s", (SOURCE_SLUG,)).fetchone()
        assert source is not None, "The migration 0100_l5_redfin_source.sql adds the source row."
        slco = conn.execute("SELECT id FROM core.area WHERE slug = 'ut-salt-lake-county'").fetchone()
        assert slco is not None
        conn.execute(
            """
            INSERT INTO jobs.search_part (provider_key, area_id, kind, query, label)
            VALUES (%(p)s, %(a)s, 'polygon', %(q)s, 'l5-test-a'),
                   (%(p)s, %(a)s, 'polygon', %(q)s, 'l5-test-b')
            """,
            {"p": PROVIDER_KEY, "a": slco[0], "q": psycopg.types.json.Jsonb({"polygon": RING})},
        )
    old = sinks._SINKS.pop("listing", None)
    sinks._SINKS["listing"] = ListingTestSink()
    try:
        yield {**db, "source_id": source[0], "slco": slco[0]}
    finally:
        sinks._SINKS.pop("listing", None)
        if old is not None:
            sinks._SINKS["listing"] = old
        with psycopg.connect(db["dsn"], autocommit=True) as conn:
            conn.execute(L5_CLEAN_SQL)  # type: ignore[arg-type]


class ListingTestSink:
    """A small upsert by Redfin id. Work package L6 replaces it with the real merge."""

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        d = dict(candidate.data)
        d.update(source_id=ctx.source_id, run_id=ctx.run_id, actor="connector:realtyapi-redfin")
        cur = await conn.execute(
            "SELECT listing_id FROM core.listing_external_id WHERE scheme = 'redfin' AND external_id = %s",
            (d["redfin_property_id"],),
        )
        row = await cur.fetchone()
        if row is not None:
            await conn.execute(
                """
                UPDATE core.listing
                   SET list_price = %(list_price)s, in_band = %(in_band)s, status = %(status)s,
                       last_seen_at = now(), last_run_id = %(run_id)s, updated_by = %(actor)s
                 WHERE id = %(id)s
                """,
                {**d, "id": row[0]},
            )
            return SinkResult(row[0], updated=True)
        cur = await conn.execute(
            """
            INSERT INTO core.listing (
              address_line, unit, city, state, postal_code, county, address_key, geom,
              city_area_id, zip_area_id, status, status_detail, list_price, list_date,
              beds, baths, sqft, lot_sqft, year_built,
              property_type, hoa_fee_monthly, mls_number, listing_agent, listing_office, open_house_at,
              is_builder_plan, listing_kind, photo_count, in_band,
              source_id, last_run_id, created_by, updated_by)
            VALUES (
              %(address_line)s, %(unit)s, %(city)s, %(state)s, %(postal_code)s, %(county)s, %(address_key)s,
              ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(city_area_id)s, %(zip_area_id)s,
              %(status)s, %(status_detail)s, %(list_price)s, %(list_date)s, %(beds)s, %(baths)s, %(sqft)s,
              %(lot_sqft)s, %(year_built)s, %(property_type)s, %(hoa_fee_monthly)s, %(mls_number)s,
              %(listing_agent)s, %(listing_office)s, %(open_house_at)s,
              %(is_builder_plan)s, %(listing_kind)s, %(photo_count)s, %(in_band)s,
              %(source_id)s, %(run_id)s, %(actor)s, %(actor)s)
            RETURNING id
            """,
            d,
        )
        new = await cur.fetchone()
        assert new is not None
        await conn.execute(
            """
            INSERT INTO core.listing_external_id (scheme, external_id, listing_id, listing_ref, portal_path)
            VALUES ('redfin', %s, %s, %s, %s)
            """,
            (d["redfin_property_id"], new[0], d["listing_ref"], d["portal_path"]),
        )
        return SinkResult(new[0], created=True)


class Mock:
    """The mock RealtyAPI host. It returns one page for each request, in order."""

    def __init__(self, bodies: list[dict[str, Any]]) -> None:
        self.bodies = bodies
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        i = len(self.requests)
        self.requests.append(request)
        return httpx.Response(
            200,
            json=self.bodies[i],
            headers={"x-credits-limit": "20000", "x-credits-remaining": str(19000 - i)},
        )


@asynccontextmanager
async def chain(dsn: str, mock: Mock) -> AsyncIterator[tuple[AsyncConnectionPool, BudgetedClient]]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=6, open=False)
    await pool.open(wait=True, timeout=30)
    inner = EgressHttpClient(pool, transport=httpx.MockTransport(mock))
    try:
        yield pool, BudgetedClient(pool, inner)
    finally:
        await inner.aclose()
        await pool.close()


def insert_stored_listing(dsn: str, source_id: int, pid: str, price: int) -> int:
    """Insert one stored listing with a Redfin id, as an earlier run or the legacy import did."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(
            """
            INSERT INTO core.listing (address_line, address_key, geom, status, list_price, in_band,
                                      source_id, created_by, updated_by)
            VALUES ('1 Stored Way', '1 stored way||84047',
                    ST_SetSRID(ST_MakePoint(-111.8987, 40.6011), 4326)::geography,
                    'active', %s, true, %s, 'l5-test', 'l5-test')
            RETURNING id
            """,
            (price, source_id),
        ).fetchone()
        assert row is not None
        conn.execute(
            "INSERT INTO core.listing_external_id (scheme, external_id, listing_id) "
            "VALUES ('redfin', %s, %s)",
            (pid, row[0]),
        )
        return int(row[0])


def raw_rows(dsn: str) -> dict[str, tuple[str, str | None, int | None]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT external_id, parse_status, parse_error, entity_id FROM raw.record WHERE is_current"
        ).fetchall()
    return {r[0]: (r[1], r[2], r[3]) for r in rows}


def listing(dsn: str, pid: str) -> dict[str, Any] | None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        cur.execute(
            """
            SELECT l.*, a.slug AS city_slug FROM core.listing l
              JOIN core.listing_external_id x ON x.listing_id = l.id AND x.scheme = 'redfin'
              LEFT JOIN core.area a ON a.id = l.city_area_id
             WHERE x.external_id = %s
            """,
            (pid,),
        )
        return cur.fetchone()


def pages() -> list[dict[str, Any]]:
    dup = make_home("990000610", at=MIDVALE)
    part_a = page(
        make_home("990001250", price="1250000"),
        make_home("990001300", price="1300000"),
        make_home("990000007", price=None),
        make_home("990000104", at=COTTONWOOD_HEIGHTS, city="Cottonwd Hts"),
        make_home("990000205", listing_type=5),
        dup,
        make_home("990000101", at=SARATOGA_SPRINGS, city="Saratoga Springs"),
        make_home("990000103", at=LEHI, city="Lehi"),
    )
    part_b = page(copy.deepcopy(dup), make_home("990000204", listing_type=4))
    return [part_a, part_b]


async def test_a_run_applies_the_area_filter_and_dedupe_and_keeps_each_price(l5: dict[str, Any]) -> None:
    insert_stored_listing(l5["dsn"], l5["source_id"], "990001300", 1_000_000)
    mock = Mock(pages())
    connector = r.RealtyApiRedfinConnector(api_key=ApiKey(FAKE_KEY))
    async with chain(l5["worker"], mock) as (pool, budgeted):
        result = await execute_run(pool, connector, egress=budgeted)

    assert result.outcome == "ok" and result.requests_made == 2 and result.complete_pull is True
    assert [q.url.path for q in mock.requests] == ["/search/bypolygon", "/search/bypolygon"]

    raw = raw_rows(l5["dsn"])
    # The duplicate propertyId gives one raw row. Each other row gives one raw row.
    assert len(raw) == 9
    assert raw["redfin:990000101"][:2] == ("skipped", "outside_area")
    for pid in (
        "990001250",
        "990001300",
        "990000007",
        "990000104",
        "990000205",
        "990000610",
        "990000103",
        "990000204",
    ):
        assert raw[f"redfin:{pid}"][0] == "ok" and raw[f"redfin:{pid}"][2] is not None

    assert listing(l5["dsn"], "990000101") is None
    high = listing(l5["dsn"], "990001250")
    assert high is not None
    assert (high["list_price"], high["in_band"], high["price_known"]) == (1_250_000, True, True)

    stored = listing(l5["dsn"], "990001300")
    assert stored is not None
    assert (stored["list_price"], stored["in_band"], stored["price_known"]) == (1_300_000, True, True)

    no_price = listing(l5["dsn"], "990000007")
    assert no_price is not None
    assert (no_price["list_price"], no_price["price_known"], no_price["in_band"]) == (None, False, True)

    cottonwood = listing(l5["dsn"], "990000104")
    assert cottonwood is not None
    assert cottonwood["city_slug"] == "ut-cottonwood-heights" and cottonwood["city"] == "Cottonwd Hts"
    lehi = listing(l5["dsn"], "990000103")
    assert lehi is not None and lehi["city_slug"] == "ut-lehi" and lehi["county"] == "Utah"

    plan_row = listing(l5["dsn"], "990000205")
    assert plan_row is not None and plan_row["is_builder_plan"] is True
    other = listing(l5["dsn"], "990000204")
    assert other is not None and other["listing_kind"] == "other" and other["is_builder_plan"] is False

    assert connector.stats.duplicates == 1 and connector.stats.unique_rows == 9
    assert connector.stats.skipped == {"outside_area": 1}
    assert connector.stats.warnings["listing_type_other"] == 1


async def test_reprocess_sends_no_request_and_gives_the_same_result(l5: dict[str, Any]) -> None:
    insert_stored_listing(l5["dsn"], l5["source_id"], "990001300", 1_000_000)
    mock = Mock(pages())
    async with chain(l5["worker"], mock) as (pool, budgeted):
        await execute_run(pool, r.RealtyApiRedfinConnector(api_key=ApiKey(FAKE_KEY)), egress=budgeted)
        before = raw_rows(l5["dsn"])
        again = await execute_run(pool, r.RealtyApiRedfinConnector(), reprocess=True, egress=budgeted)
    assert again.outcome == "ok" and again.requests_made == 0 and len(mock.requests) == 2
    after = raw_rows(l5["dsn"])
    assert {k: v[:2] for k, v in after.items()} == {k: v[:2] for k, v in before.items()}
    assert after["redfin:990001250"][:2] == ("ok", None)


async def test_a_run_area_reads_only_its_parts(l5: dict[str, Any]) -> None:
    mock = Mock(pages())
    async with chain(l5["worker"], mock) as (pool, budgeted):
        result = await execute_run(
            pool,
            r.RealtyApiRedfinConnector(api_key=ApiKey(FAKE_KEY)),
            area_id=l5["slco"],
            params={"part_ids": []},
            egress=budgeted,
        )
    # An empty part list sends no request. The run reads no part, so it is not complete.
    assert result.outcome == "ok" and result.requests_made == 0 and result.complete_pull is False


async def test_a_schema_reject_on_the_page_keeps_a_raw_record_and_counts_no_mismatch(
    l5: dict[str, Any],
) -> None:
    # 1 bad row in 100 on part a (1 percent, below the 2 percent limit of the page).
    # The bad row has no coordinates.
    homes = [make_home(f"99000{n:04d}") for n in range(400, 500)]
    bad = homes[37]
    del bad["addressInfo"]["centroid"]
    mock = Mock([page(*homes), page(make_home("990000610"))])
    connector = r.RealtyApiRedfinConnector(api_key=ApiKey(FAKE_KEY))
    async with chain(l5["worker"], mock) as (pool, budgeted):
        result = await execute_run(pool, connector, egress=budgeted)

    assert result.outcome == "ok" and result.complete_pull is True
    raw = raw_rows(l5["dsn"])
    assert raw[f"redfin:{bad['propertyId']}"][0] == "reject"
    assert raw[f"redfin:{bad['propertyId']}"][2] is None
    assert all(f"redfin:{h['propertyId']}" in raw for h in homes)
    assert connector.stats.reject_rows == 1
    with psycopg.connect(l5["dsn"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT reasons, source_rows, unique_rows FROM jobs.run_area WHERE run_id = %s AND area_id = %s",
            (result.run_id, l5["slco"]),
        ).fetchone()
    assert row is not None and list(row[0]) == [] and (row[1], row[2]) == (101, 101)
