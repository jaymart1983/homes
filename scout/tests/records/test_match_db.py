"""Database tests of the parcel match storage (work package PC-2, acceptance check "parcel_match is stored").

The tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/records.sh starts an empty
postgis/postgis:16-3.6 server and sets the variable. Each test writes as scout_worker,
so the tests also prove the grants of the worker role.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime

import psycopg
import pytest

from scout.records.match import MatchResult, ParcelRow, store_match

# The session database with all migrations, from the worker tests.
from tests.jobs.conftest import database  # noqa: F401

ACTOR = "connector:pc-2-test"
SLCO = "49035"
ADA = "16001"

CLEAN_SQL = """
DELETE FROM core.listing_context;
DELETE FROM core.parcel;
DELETE FROM core.listing WHERE created_by = 'test:pc-2';
INSERT INTO core.source (slug, name, kind) VALUES ('pc-2-test', 'PC-2 test parcel layer', 'api')
  ON CONFLICT (slug) DO NOTHING;
"""


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, object]]:  # noqa: F811
    """Empty the PC-2 tables. Make one listing. Yield the DSNs, the listing id and the source id."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        source_id = conn.execute("SELECT id FROM core.source WHERE slug = 'pc-2-test'").fetchone()[0]
        listing_id = conn.execute(
            """INSERT INTO core.listing (address_line, unit, address_key, geom, status, source_id,
                                         created_by, updated_by)
               VALUES ('440 E 100 S', '2', '440e100s|2|84111',
                       'SRID=4326;POINT(-111.88 40.768)'::geography, 'active', %s, 'test:pc-2', 'test:pc-2')
               RETURNING id""",
            (source_id,),
        ).fetchone()[0]
    yield {
        "dsn": database["dsn"],
        "worker": database["worker"],
        "listing_id": listing_id,
        "source_id": source_id,
    }


def _store(db: dict[str, object], result: MatchResult, run_id: int | None = None) -> int | None:
    async def go() -> int | None:
        async with await psycopg.AsyncConnection.connect(str(db["worker"])) as conn:
            parcel_id = await store_match(
                conn,
                listing_id=int(db["listing_id"]),  # type: ignore[arg-type]
                result=result,
                source_id=int(db["source_id"]),  # type: ignore[arg-type]
                actor=ACTOR,
                run_id=run_id,
            )
            await conn.commit()
            return parcel_id

    return asyncio.run(go())


def _one(db: dict[str, object], query: str, *args: object) -> tuple:
    with psycopg.connect(str(db["dsn"])) as conn:
        found = conn.execute(query, args).fetchone()  # type: ignore[arg-type]
    assert found is not None
    return found


def _parcel(**kw: object) -> ParcelRow:
    base: dict[str, object] = {
        "county_fips": SLCO,
        "apn_raw": "15-13-428-019-0000",
        "tax_year": 2026,
        "values": {
            "market_value": 351_800,
            "taxable_value": 193_490,
            "tax_rate": 0.009611,
            "tax_district": "01V",
        },
        "flags": {"source_layer": "slco"},
        "fetched_at": datetime(2026, 11, 14, 12, 0, tzinfo=UTC),
    }
    base.update(kw)
    return ParcelRow(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize("method", ["apn", "point", "buffer", "address"])
def test_parcel_match_is_stored(db: dict[str, object], method: str) -> None:
    # Acceptance check: parcel_match is stored.
    parcel_id = _store(db, MatchResult(method=method, parcel=_parcel(), candidates=1, reason="test"))  # type: ignore[arg-type]
    assert parcel_id is not None
    got = _one(
        db,
        "SELECT parcel_id, parcel_match, value_sources FROM core.listing_context WHERE listing_id = %s",
        db["listing_id"],
    )
    assert got[0] == parcel_id
    assert got[1] == method
    assert got[2] == {"parcel_id": db["source_id"], "parcel_match": db["source_id"]}
    p = _one(
        db,
        "SELECT county_fips, apn_raw, apn_norm, market_value, taxable_value, tax_rate::text, created_by, "
        "source_id, field_source FROM core.parcel WHERE id = %s",
        parcel_id,
    )
    assert p[:7] == (SLCO, "15-13-428-019-0000", "15134280190000", 351_800, 193_490, "0.0096110000", ACTOR)
    assert p[7] == db["source_id"]
    assert p[8]["market_value"] == db["source_id"]


def test_none_is_stored_with_no_parcel(db: dict[str, object]) -> None:
    assert _store(db, MatchResult(method="none", parcel=None, candidates=3, reason="test")) is None
    got = _one(
        db, "SELECT parcel_id, parcel_match FROM core.listing_context WHERE listing_id = %s", db["listing_id"]
    )
    assert got == (None, "none")
    assert _one(db, "SELECT count(*) FROM core.parcel") == (0,)


def test_a_second_match_updates_the_rows(db: dict[str, object]) -> None:
    first = _store(db, MatchResult(method="point", parcel=_parcel(), candidates=1, reason="test"))
    newer = _parcel(values={"market_value": 360_000})
    second = _store(db, MatchResult(method="apn", parcel=newer, candidates=1, reason="test"))
    assert first == second
    assert _one(db, "SELECT count(*), max(market_value) FROM core.parcel") == (1, 360_000)
    got = _one(db, "SELECT parcel_match FROM core.listing_context WHERE listing_id = %s", db["listing_id"])
    assert got == ("apn",)
    # A later "none" removes the parcel link but keeps the parcel row.
    _store(db, MatchResult(method="none", parcel=None, candidates=0, reason="test"))
    got = _one(
        db, "SELECT parcel_id, parcel_match FROM core.listing_context WHERE listing_id = %s", db["listing_id"]
    )
    assert got == (None, "none")
    assert _one(db, "SELECT count(*) FROM core.parcel") == (1,)


def test_a_null_tax_year_updates_the_same_row(db: dict[str, object]) -> None:
    a = _store(db, MatchResult(method="point", parcel=_parcel(tax_year=None), candidates=1, reason="t"))
    b = _store(db, MatchResult(method="point", parcel=_parcel(tax_year=None), candidates=1, reason="t"))
    assert a == b
    assert _one(db, "SELECT count(*) FROM core.parcel") == (1,)


def test_a_locked_field_keeps_its_value(db: dict[str, object]) -> None:
    parcel_id = _store(db, MatchResult(method="apn", parcel=_parcel(), candidates=1, reason="t"))
    with psycopg.connect(str(db["dsn"]), autocommit=True) as conn:
        conn.execute(
            "UPDATE core.parcel SET market_value = 1, locked_fields = '{market_value}', "
            "field_source = field_source || '{\"market_value\": 999}' WHERE id = %s",
            (parcel_id,),
        )
    _store(
        db,
        MatchResult(
            method="apn",
            parcel=_parcel(values={"market_value": 5, "zoning": "R-1"}),
            candidates=1,
            reason="t",
        ),
    )
    got = _one(
        db,
        "SELECT market_value, zoning, field_source->>'market_value' FROM core.parcel WHERE id = %s",
        parcel_id,
    )
    assert got == (1, "R-1", "999")


def test_duplicate_flag_and_unit_are_stored(db: dict[str, object]) -> None:
    p = ParcelRow(
        county_fips=ADA, apn_raw="r0044300030", unit="2", tax_year=2026, flags={"duplicate_rows": 2}
    )
    parcel_id = _store(db, MatchResult(method="address", parcel=p, candidates=3, reason="t"))
    got = _one(db, "SELECT apn_norm, unit, flags FROM core.parcel WHERE id = %s", parcel_id)
    assert got == ("R0044300030", "2", {"duplicate_rows": 2})


def test_store_refuses_a_parcel_with_the_method_none(db: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        _store(db, MatchResult(method="none", parcel=_parcel(), candidates=1, reason="t"))
