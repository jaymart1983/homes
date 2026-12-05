"""Database tests of the insurance estimate (work package PC-7).

Acceptance checks (subsystem-property-context.md section 10, row PC-7) on a database with all migrations and
the PC-1 seed:
- A Lehi listing with no floodInfo gets the Utah County row of ref.flood_policy_cost.
- core.insurance_estimate gets the values of the pure model (scout.records.insurance.estimate).
- The daily estimate job sends 0 requests and writes only stale estimates.

The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/records.sh). The job connects as scout_worker.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.ingest.runner import RunResult, execute_run
from scout.jobs import insurance_estimate as job
from scout.records import insurance as ins
from scout.records.property_context_seed import load_insurance_params

# The session database with all migrations, from the worker tests.
from tests.jobs.conftest import database  # noqa: F401

SEED = Path(__file__).resolve().parents[2] / "db" / "seeds" / "property_context.sql"
ACTOR = "test:pc-7"
FULL = ins.ModelParams.from_seed(load_insurance_params())
SLC = (-111.8910, 40.7608)
LEHI = (-111.8508, 40.3916)
BOISE = (-116.1800, 43.6550)

CLEAN_SQL = """
DELETE FROM core.insurance_estimate
 WHERE listing_id IN (SELECT id FROM core.listing WHERE created_by = 'test:pc-7');
DELETE FROM core.listing_context
 WHERE listing_id IN (SELECT id FROM core.listing WHERE created_by = 'test:pc-7');
DELETE FROM core.parcel WHERE created_by = 'test:pc-7';
DELETE FROM raw.record WHERE external_id LIKE 'listing:%:floodinfo';
DELETE FROM core.listing WHERE created_by = 'test:pc-7';
DELETE FROM ops.setting WHERE key = 'insurance.k_area';
INSERT INTO core.source (slug, name, kind) VALUES ('pc-7-test', 'PC-7 test listings', 'api')
  ON CONFLICT (slug) DO NOTHING
"""


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, Any]]:  # noqa: F811
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
        for statement in CLEAN_SQL.split(";"):
            if statement.strip():
                conn.execute(statement)  # type: ignore[arg-type]
        ids = dict(
            conn.execute(
                "SELECT slug, id FROM core.source WHERE slug IN ('pc-7-test', 'realtyapi-floodinfo')"
            ).fetchall()
        )
    assert "realtyapi-floodinfo" in ids, "The migration 0540_pc_7_insurance.sql adds the source row."
    yield {**database, "source_id": ids["pc-7-test"], "flood_source": ids["realtyapi-floodinfo"]}
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        for statement in CLEAN_SQL.split(";"):
            if statement.strip():
                conn.execute(statement)  # type: ignore[arg-type]


def q(db: dict[str, Any], query: str, *args: object) -> list[tuple[Any, ...]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


def listing(
    db: dict[str, Any],
    point: tuple[float, float],
    *,
    state: str,
    county: str,
    sqft: int | None = 2000,
    price: int | None = 500_000,
    year: int | None = 2005,
    zone: str | None = "X",
    sfha: bool | None = False,
    wui: bool | None = False,
    liquefaction: str | None = None,
) -> int:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        row = conn.execute(
            """INSERT INTO core.listing (address_line, address_key, geom, state, county, status, list_price,
                                         sqft, year_built, property_type, source_id, created_by, updated_by)
               VALUES ('1 Test St', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s, %s, 'active',
                       %s, %s, %s, 'single_family', %s, %s, %s)
               RETURNING id""",
            (
                f"pc7|{point}|{sqft}|{zone}",
                *point,
                state,
                county,
                price,
                sqft,
                year,
                db["source_id"],
                ACTOR,
                ACTOR,
            ),
        ).fetchone()
        assert row is not None
        if zone is not None:
            conn.execute(
                """INSERT INTO core.listing_context (listing_id, flood_zone, flood_sfha, wui_flag,
                                                     liquefaction_class, hazards_at)
                   VALUES (%s, %s, %s, %s, %s, now())""",
                (row[0], zone, sfha, wui, liquefaction),
            )
    return int(row[0])


def compute_stale(db: dict[str, Any], **kw: Any) -> ins.ComputeStats:
    async def go() -> ins.ComputeStats:
        async with await psycopg.AsyncConnection.connect(db["worker"]) as conn:
            stats = await ins.compute_stale_estimates(conn, **kw)
            await conn.commit()
            return stats

    return asyncio.run(go())


def stored(db: dict[str, Any], listing_id: int) -> dict[str, Any]:
    with psycopg.connect(db["dsn"]) as conn:
        cur = conn.execute("SELECT * FROM core.insurance_estimate WHERE listing_id = %s", (listing_id,))
        row = cur.fetchone()
        assert row is not None and cur.description is not None
        return {d.name: v for d, v in zip(cur.description, row, strict=True)}


def run_job(db: dict[str, Any], **params: Any) -> RunResult:
    async def go() -> RunResult:
        pool = AsyncConnectionPool(
            db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=3, open=False
        )
        await pool.open(wait=True, timeout=30)
        try:
            return await execute_run(
                pool, job.InsuranceEstimateConnector(), params=params, requested_by=ACTOR
            )
        finally:
            await pool.close()

    return asyncio.run(go())


# ------------------------------------------------------------------------------------------ acceptance


def test_a_lehi_listing_with_no_floodinfo_gets_the_utah_county_row(db: dict[str, Any]) -> None:
    lid = listing(db, LEHI, state="UT", county="Utah", zone="X")
    zone_a = listing(db, LEHI, state="UT", county="Utah", zone="AE", sfha=True)
    compute_stale(db)
    row = stored(db, lid)
    assert (row["flood_low"], row["flood_mid"], row["flood_high"]) == (466, 746, 1010)
    assert row["flood_source"] == "openfema" and row["flood_required"] is False
    a = stored(db, zone_a)
    assert (a["flood_low"], a["flood_mid"], a["flood_high"], a["flood_required"]) == (609, 783, 983, True)
    assert row["inputs"]["county_fips"] == "49049"


def test_the_stored_row_has_the_values_of_the_pure_model(db: dict[str, Any]) -> None:
    lid = listing(db, SLC, state="UT", county="Salt Lake", sqft=1200, year=1952, liquefaction="H", wui=True)
    compute_stale(db)
    row = stored(db, lid)
    want = ins.estimate(
        ins.HouseInputs(
            "49035", sqft=1200, price=500_000, year_built=1952, wildfire=True, flood_zone="X",
            flood_sfha=False, liquefaction_class="H", property_type="single_family",
        ),
        FULL,
    )  # fmt: skip
    assert (row["ho3_low"], row["ho3_mid"], row["ho3_high"]) == (want.ho3_low, want.ho3_mid, want.ho3_high)
    assert row["method_version"] == "2026.1"
    assert [f["key"] for f in row["inputs"]["factors"]] == [
        "built_before_1960",
        "ut_wildfire",
        "roof_unknown",
    ]
    assert row["earthquake_note"] == want.earthquake_note
    assert "Liquefaction class: H." in row["earthquake_note"]
    assert row["calibrated"] is False and row["k_area"] is None and row["redfin_estimate"] is None
    assert (row["flood_low"], row["flood_mid"], row["flood_high"]) == (397, 486, 687)


def test_a_floodinfo_record_gives_the_flood_line(db: dict[str, Any]) -> None:
    lid = listing(db, BOISE, state="ID", county="Ada", zone="AE")
    q(
        db,
        """INSERT INTO raw.record (source_id, external_id, content_hash, payload)
           VALUES (%s, %s, '\\x00', %s) RETURNING id""",
        db["flood_source"],
        f"listing:{lid}:floodinfo",
        Jsonb(
            {"query": {}, "data": {"floodFactor": 4, "lowInsurancePrice": 507, "highInsurancePrice": 1088}}
        ),
    )
    compute_stale(db)
    row = stored(db, lid)
    assert (row["flood_low"], row["flood_mid"], row["flood_high"], row["flood_source"]) == (
        507,
        None,
        1088,
        "floodinfo",
    )
    assert row["flood_required"] is True
    assert row["inputs"]["flood_factor"] == 4
    assert "No liquefaction or fault rupture data for Idaho." in row["earthquake_note"]


def test_k_area_of_the_setting_calibrates_the_county(db: dict[str, Any]) -> None:
    lid = listing(db, SLC, state="UT", county="Salt Lake")
    other = listing(db, LEHI, state="UT", county="Utah")
    compute_stale(db)
    before = stored(db, lid)
    q(
        db,
        "INSERT INTO ops.setting (key, value, updated_by) "
        "VALUES ('insurance.k_area', %s, 'test') RETURNING key",
        Jsonb({"49035": 1.2}),
    )
    stats = compute_stale(db)
    assert stats.written == 2  # The setting is newer than both rows.
    after = stored(db, lid)
    assert after["calibrated"] is True and after["k_area"] == Decimal("1.2000")
    for part in ("low", "mid", "high"):
        exact = Decimal(str(before["inputs"]["exact"][part])) * Decimal("1.2")
        assert abs(after[f"ho3_{part}"] - exact) <= 1
    assert stored(db, other)["calibrated"] is False


def test_a_listing_with_no_known_county_gets_no_row(db: dict[str, Any]) -> None:
    lid = listing(db, BOISE, state="ID", county="Canyon")
    stats = compute_stale(db)
    assert stats.skipped.get("county_not_known", 0) >= 1
    assert q(db, "SELECT count(*) FROM core.insurance_estimate WHERE listing_id = %s", lid) == [(0,)]


# ------------------------------------------------------------------------------------- stale rule and job


def test_the_job_writes_only_stale_estimates_and_sends_no_request(db: dict[str, Any]) -> None:
    lid = listing(db, SLC, state="UT", county="Salt Lake")
    first = run_job(db)
    assert first.outcome == "ok" and first.requests_made == 0
    assert first.counters.rows_updated >= 1
    assert stored(db, lid)["ho3_mid"] is not None
    second = run_job(db)
    assert second.outcome == "ok" and second.counters.rows_updated == 0
    # An input change makes the row stale.
    q(db, "UPDATE core.listing SET sqft = 2500, updated_at = now() WHERE id = %s RETURNING id", lid)
    third = run_job(db)
    assert third.counters.rows_updated == 1
    assert stored(db, lid)["inputs"]["C"] == pytest.approx(2500 * 175.92)
    forced = run_job(db, force=True)
    assert forced.counters.rows_updated >= 1
    assert q(db, "SELECT count(*) FROM jobs.request_log") == [(0,)]


def test_the_sources_of_the_migration(db: dict[str, Any]) -> None:
    rows = q(
        db,
        "SELECT s.slug, s.provider_key, s.kind FROM core.source s "
        "WHERE s.slug IN ('realtyapi-floodinfo', 'scout-insurance') ORDER BY s.slug",
    )
    assert rows == [("realtyapi-floodinfo", "realtyapi-redfin", "api"), ("scout-insurance", None, "import")]
