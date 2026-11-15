"""Database tests of the tax-rate loader and the new-owner tax estimate (work package PC-11).

The tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/records.sh starts an empty
postgis/postgis:16-3.6 server and sets the variable. The loader and the reader connect as scout_worker,
so the tests also prove the grants of the worker role.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

from scout.records import tax_estimate as te
from scout.records import tax_rates as tr
from scout.records.match import MatchResult, ParcelRow, store_match

# The session database with all migrations, from the worker tests.
from tests.jobs.conftest import database  # noqa: F401

ACTOR = "connector:pc-11-test"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SEED = Path(__file__).resolve().parents[2] / "db" / "seeds" / "property_context.sql"
UT_URL = "https://files.tax.utah.gov/propertytax/tax-rates/area-rates/taxarearates2025.pdf"
ID_URL = "https://tax.idaho.gov/example-levy-file"
LEHI_KEY = "tax.join_check.49049"

CLEAN_SQL = """
DELETE FROM core.tax_history;
DELETE FROM core.listing_context;
DELETE FROM core.parcel;
DELETE FROM core.listing WHERE created_by = 'test:pc-11';
DELETE FROM ref.tax_rate;
DELETE FROM ops.setting WHERE key LIKE 'tax.join_check.%';
INSERT INTO core.source (slug, name, kind) VALUES ('pc-11-test', 'PC-11 test parcel layer', 'api')
  ON CONFLICT (slug) DO NOTHING;
"""

LISTINGS = {
    # name: (address_line, address_key, lon, lat)
    "slco": ("1 Test St", "1testst|84111", -111.893, 40.732),
    "lehi": ("2 Test St", "2testst|84043", -111.856, 40.380),
    "ada": ("3 Test St", "3testst|83706", -116.160, 43.570),
}

PARCELS = {
    "slco": ParcelRow(
        county_fips="49035",
        apn_raw="15134280190000",
        tax_year=2026,
        values={
            "market_value": 351_800,
            "taxable_value": 193_490,
            "tax_rate": Decimal("0.009611"),
            "tax_district": "01V",
        },
    ),
    "lehi": ParcelRow(
        county_fips="49049",
        apn_raw="130230112",
        tax_year=2026,
        values={"market_value": 500_000, "tax_district": "10"},
    ),
    # The Ada connector trims CODEAREA. The test stores the raw value with spaces to prove the format map.
    "ada": ParcelRow(
        county_fips="16001",
        apn_raw="R1523300005",
        tax_year=2026,
        values={"market_value": 400_000, "taxable_value": 275_000, "tax_district": "01-6  "},
    ),
}


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, object]]:  # noqa: F811
    """Empty the PC-11 tables, load the seed and store one parcel for each area. Yield the ids."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
        source_id = conn.execute("SELECT id FROM core.source WHERE slug = 'pc-11-test'").fetchone()[0]
        listings: dict[str, int] = {}
        for name, (line, key, lon, lat) in LISTINGS.items():
            listings[name] = conn.execute(
                """INSERT INTO core.listing (address_line, address_key, geom, status, source_id,
                                             created_by, updated_by)
                   VALUES (%s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'active', %s,
                           'test:pc-11', 'test:pc-11')
                   RETURNING id""",
                (line, key, lon, lat, source_id),
            ).fetchone()[0]

    async def store_all() -> None:
        async with await psycopg.AsyncConnection.connect(database["worker"]) as conn:
            for name, parcel in PARCELS.items():
                await store_match(
                    conn,
                    listing_id=listings[name],
                    result=MatchResult(method="apn", parcel=parcel, candidates=1, reason="test"),
                    source_id=source_id,
                    actor=ACTOR,
                )
            await conn.commit()

    asyncio.run(store_all())
    yield {"dsn": database["dsn"], "worker": database["worker"], "listings": listings, "source_id": source_id}


def _load(db: dict[str, object], name: str, state: str, year: int, url: str, unit: str = "fraction") -> None:
    table = tr.read_rate_file(FIXTURES / name, state=state, year=year, source_url=url, rate_unit=unit)
    with psycopg.connect(str(db["worker"])) as conn:
        tr.load_rate_table(conn, table, actor=ACTOR)


def _estimate(db: dict[str, object], listing: str) -> dict[str, object]:
    async def go() -> dict[str, object]:
        async with await psycopg.AsyncConnection.connect(str(db["worker"])) as conn:
            lid = db["listings"][listing]  # type: ignore[index]
            return await te.estimate_for_listing(conn, lid, today=date(2026, 11, 15))

    return asyncio.run(go())


def _rows(db: dict[str, object], query: str, *args: object) -> list[tuple]:
    with psycopg.connect(str(db["dsn"])) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


def test_loader_writes_ref_tax_rate_as_the_worker(db: dict[str, object]) -> None:
    _load(db, "tax_rates_ut_fixture.csv", "UT", 2025, UT_URL)
    _load(db, "tax_rates_id_fixture.csv", "ID", 2026, ID_URL, "percent")
    rows = _rows(
        db,
        """SELECT state, county_fips, year, district_code, district_code_raw, rate::text, source_url,
                  loaded_by
           FROM ref.tax_rate ORDER BY county_fips, district_code""",
    )
    assert [(r[1], r[3], r[4], r[5]) for r in rows] == [
        ("16001", "1-0", "01-0", "0.0110000000"),
        ("16001", "1-6", "001-6", "0.0098765430"),
        ("16001", "2-12", "2-12", "0.0085000000"),
        ("49035", "1V", "01V", "0.0096110000"),
        ("49049", "10", "010", "0.0101200000"),
        ("49049", "11", "011", "0.0104500000"),
        ("49049", "130", "130", "0.0099800000"),
    ]
    assert {r[7] for r in rows} == {ACTOR}
    assert {(r[0], r[2], r[6]) for r in rows if r[1] == "16001"} == {("ID", 2026, ID_URL)}


def test_a_second_load_replaces_the_year_and_keeps_other_years(db: dict[str, object]) -> None:
    _load(db, "tax_rates_ut_fixture.csv", "UT", 2024, UT_URL)
    _load(db, "tax_rates_ut_fixture.csv", "UT", 2025, UT_URL)
    _load(db, "tax_rates_ut_fixture.csv", "UT", 2025, UT_URL)
    counts = _rows(db, "SELECT year, count(*) FROM ref.tax_rate GROUP BY year ORDER BY year")
    assert counts == [(2024, 4), (2025, 4)]


def test_a_bad_load_changes_nothing(db: dict[str, object]) -> None:
    _load(db, "tax_rates_ut_fixture.csv", "UT", 2025, UT_URL)
    table = tr.read_rate_file(FIXTURES / "tax_rates_ut_fixture.csv", state="UT", year=2025, source_url=UT_URL)
    bad = tr.RateTable(state="UT", year=2025, source_url=UT_URL, rows=[*table.rows, table.rows[0]])
    with psycopg.connect(str(db["worker"])) as conn, pytest.raises(psycopg.errors.UniqueViolation):
        tr.load_rate_table(conn, bad, actor=ACTOR)
    assert _rows(db, "SELECT count(*) FROM ref.tax_rate") == [(4,)]


def test_join_report_counts_parcel_codes(db: dict[str, object]) -> None:
    _load(db, "tax_rates_id_fixture.csv", "ID", 2026, ID_URL, "percent")
    _load(db, "tax_rates_ut_fixture.csv", "UT", 2025, UT_URL)
    with psycopg.connect(str(db["worker"])) as conn:
        ada = tr.join_report(conn, "ID", 2026)
        ut = {r.county_fips: r for r in tr.join_report(conn, "UT", 2025)}
    assert ada == [tr.JoinReport("16001", 2026, 1, 1, 1, 1, ())]
    assert ut["49049"].codes_matched == 1 and ut["49049"].parcels_matched == 1
    assert ut["49035"].codes_matched == 1


def test_seed_stores_the_verified_idaho_rule(db: dict[str, object]) -> None:
    rows = _rows(
        db,
        "SELECT state, exemption_percent::text, exemption_cap, verified, verified_on "
        "FROM ref.tax_rule ORDER BY state",
    )
    assert rows[0][:4] == ("ID", "0.5000", 125_000, True)
    assert rows[0][4] is not None


def test_salt_lake_county_estimate_from_the_database(db: dict[str, object]) -> None:
    with psycopg.connect(str(db["dsn"]), autocommit=True) as conn:
        conn.execute(
            "INSERT INTO core.tax_history "
            "(listing_id, roll_year, taxes_due, source_id, created_by, updated_by) "
            "VALUES (%s, 2025, 1804.11, %s, 'test:pc-11', 'test:pc-11')",
            (db["listings"]["slco"], db["source_id"]),  # type: ignore[index]
        )
    lines = _estimate(db, "slco")
    est = lines["new_owner"]
    assert est["status"] == "ok"  # type: ignore[index]
    assert est["amount_usd"] == 1_860  # type: ignore[index]
    assert est["rate_source"] == "parcel_layer"  # type: ignore[index]
    assert lines["current_owner"] == {
        "label": "Tax paid by the current owner, 2025",
        "year": 2025,
        "amount": "1804.11",
    }


def test_lehi_estimate_needs_test_t3(db: dict[str, object]) -> None:
    _load(db, "tax_rates_ut_fixture.csv", "UT", 2025, UT_URL)
    est = _estimate(db, "lehi")["new_owner"]
    assert est["status"] == "rate_not_available"  # type: ignore[index]
    assert est["message"] == "rate not available"  # type: ignore[index]
    with psycopg.connect(str(db["dsn"]), autocommit=True) as conn:
        conn.execute(
            "INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, %s, 'test:pc-11')",
            (LEHI_KEY, Jsonb({"status": "passed", "test": "T3", "checked_on": "2026-12-01"})),
        )
    est = _estimate(db, "lehi")["new_owner"]
    assert est["status"] == "ok"  # type: ignore[index]
    assert est["rate"] == "0.01012"  # type: ignore[index]
    assert est["rate_year"] == 2025  # type: ignore[index]
    assert est["amount_usd"] == 2_783  # type: ignore[index]


def test_ada_estimate_finds_the_tca_rate(db: dict[str, object]) -> None:
    est = _estimate(db, "ada")["new_owner"]
    assert est["status"] == "rate_not_available"  # type: ignore[index]
    _load(db, "tax_rates_id_fixture.csv", "ID", 2026, ID_URL, "percent")
    est = _estimate(db, "ada")["new_owner"]
    assert est["status"] == "ok"  # type: ignore[index]
    assert est["district_code"] == "1-6"  # type: ignore[index]
    assert est["exemption"] == "125000"  # type: ignore[index]
    assert est["rule_verified"] is True  # type: ignore[index]
    # (400,000 - 125,000) x 0.009876543 = 2,716 USD.
    assert est["amount_usd"] == 2_716  # type: ignore[index]


def test_listing_with_no_parcel(db: dict[str, object]) -> None:
    with psycopg.connect(str(db["dsn"]), autocommit=True) as conn:
        conn.execute("DELETE FROM core.listing_context WHERE listing_id = %s", (db["listings"]["ada"],))  # type: ignore[index]
    lines = _estimate(db, "ada")
    assert lines["current_owner"] is None
    assert lines["new_owner"]["status"] == "no_parcel"  # type: ignore[index]
