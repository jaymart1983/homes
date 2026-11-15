"""Unit tests of the reconcile rules (work package L7). No database and no network.

Sources: subsystem-listings.md section 6.5 (rules 1 to 5), section 5.1 (rule 2) and section 11 (row L7),
PLAN.md section 13.3 (row L7).

The database tests are in tests/egress/test_l7_reconcile_db.py.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from typing import Any

import pytest

from scout.connectors import realtyapi_redfin as r
from scout.connectors.realtyapi_redfin_client import ApiKey
from scout.ingest import reconcile as rc
from scout.ingest.reconcile import PartBaseline, PartRead, check_area, count_change, miss_limit
from tests.connectors.test_realtyapi_redfin import (
    FAKE_KEY,
    NOW,
    FakeCtx,
    FakeHttp,
    make_home,
    page,
    parts,
)

AREA = 7


@pytest.fixture(scope="module")
def areas() -> r.AreaIndex:
    return r.AreaIndex.from_seed()


def ids(prefix: str, n: int, start: int = 0) -> tuple[str, ...]:
    return tuple(f"{prefix}{i:04d}" for i in range(start, start + n))


def read(
    part_id: int, property_ids: tuple[str, ...], *, rows: int | None = None, full: bool = False
) -> PartRead:
    return PartRead(
        part_id=part_id,
        area_id=AREA,
        source_rows=len(property_ids) if rows is None else rows,
        property_ids=property_ids,
        full=full,
    )


def base(part_id: int, last_rows: int | None = None) -> PartBaseline:
    return PartBaseline(part_id=part_id, label=f"t{part_id:02d}", last_rows=last_rows)


# ------------------------------------------------------------------------------------------ count change


def test_count_change_needs_a_baseline() -> None:
    assert count_change(None, 10) is None
    assert count_change(0, 10) is None


def test_a_35_percent_drop_is_more_than_the_limit() -> None:
    change = count_change(100, 65)
    assert change is not None and change > rc.CHANGE_LIMIT
    assert rc.exceeds_limit(100, 65)


def test_a_35_percent_rise_is_more_than_the_limit() -> None:
    assert rc.exceeds_limit(100, 135)


def test_exactly_30_percent_is_not_more_than_the_limit() -> None:
    assert not rc.exceeds_limit(20, 14)
    assert not rc.exceeds_limit(20, 26)
    assert rc.exceeds_limit(20, 13)


def test_no_baseline_never_exceeds_the_limit() -> None:
    assert not rc.exceeds_limit(None, 0)
    assert not rc.exceeds_limit(0, 500)


# ------------------------------------------------------------------------------------------ area check


def test_a_clean_area_is_complete() -> None:
    check = check_area(
        AREA,
        [base(1, 100), base(2, 50)],
        [read(1, ids("a", 100)), read(2, ids("b", 50))],
        previous_unique=150,
    )
    assert check.complete and check.reasons == ()
    assert (check.source_rows, check.unique_rows, check.duplicate_rows) == (150, 150, 0)
    assert check.part_rows == {1: 100, 2: 50}


def test_duplicates_between_tiles_keep_the_area_complete() -> None:
    # Tiles touch. 5 rows are in both tiles. Dedupe by propertyId applies (design 5.1, rule 3).
    shared = ids("s", 5)
    check = check_area(
        AREA,
        [base(1), base(2)],
        [read(1, ids("a", 20) + shared), read(2, ids("b", 30) + shared)],
        previous_unique=None,
    )
    assert check.complete
    assert (check.source_rows, check.unique_rows, check.duplicate_rows) == (60, 55, 5)


def test_a_part_that_was_not_read_makes_the_area_incomplete() -> None:
    check = check_area(AREA, [base(1), base(2)], [read(1, ids("a", 10))], previous_unique=None)
    assert not check.complete and check.reasons == (rc.REASON_PART_MISSING,)
    assert check.parts_enabled == 2 and check.parts_read == 1


def test_a_missing_part_gives_no_area_count_change() -> None:
    # The area count of a partial read is not comparable. Only part_missing is the reason.
    check = check_area(AREA, [base(1, 100), base(2, 100)], [read(1, ids("a", 100))], previous_unique=200)
    assert check.reasons == (rc.REASON_PART_MISSING,) and check.area_change is None


def test_an_area_with_no_read_is_incomplete() -> None:
    check = check_area(AREA, [base(1)], [], previous_unique=None)
    assert not check.complete
    assert rc.REASON_PART_MISSING in check.reasons and rc.REASON_NO_ROWS in check.reasons


def test_a_full_part_makes_the_area_incomplete() -> None:
    check = check_area(
        AREA,
        [base(1), base(2)],
        [read(1, ids("a", 10), full=True), read(2, ids("b", 10))],
        previous_unique=None,
    )
    assert not check.complete and check.reasons == (rc.REASON_PART_FULL,)
    assert check.parts_full == 1


def test_duplicate_rows_inside_one_part_make_the_area_incomplete() -> None:
    # The same propertyId on page 1 and page 2 of a part (design 6.5, rule 4).
    rows = ids("a", 10) + ("a0003",)
    check = check_area(AREA, [base(1)], [read(1, rows)], previous_unique=None)
    assert not check.complete and rc.REASON_REPEATED_ROWS in check.reasons
    assert check.repeated_rows == 1


def test_a_unique_count_that_differs_from_the_part_sum_makes_the_area_incomplete() -> None:
    # The source returned 60 rows. One row failed the schema check, so 59 ids remain.
    check = check_area(AREA, [base(1)], [read(1, ids("a", 59), rows=60)], previous_unique=None)
    assert not check.complete and check.reasons == (rc.REASON_COUNT_MISMATCH,)
    assert (check.source_rows, check.unique_rows) == (60, 59)


def test_a_35_percent_part_drop_makes_the_area_incomplete() -> None:
    check = check_area(
        AREA,
        [base(1, 100), base(2, 100)],
        [read(1, ids("a", 65)), read(2, ids("b", 100))],
        previous_unique=200,
    )
    assert not check.complete and rc.REASON_PART_COUNT_CHANGE in check.reasons
    assert check.changed_parts == (1,)


def test_a_35_percent_area_drop_makes_the_area_incomplete() -> None:
    # Each part changes by 25 percent or less, so only the area check sees the change.
    check = check_area(
        AREA,
        [base(1, 100), base(2, 100)],
        [read(1, ids("a", 100)), read(2, ids("b", 100))],
        previous_unique=310,
    )
    assert not check.complete and check.reasons == (rc.REASON_AREA_COUNT_CHANGE,)
    assert check.previous_rows == 310 and check.area_change is not None and check.area_change > 0.35


def test_the_area_check_waits_for_a_baseline_of_each_part() -> None:
    # A part with no last_rows is new or was reset. The area then has no baseline for this run.
    check = check_area(
        AREA,
        [base(1, 100), base(2, None)],
        [read(1, ids("a", 100)), read(2, ids("b", 10))],
        previous_unique=500,
    )
    assert check.complete and check.area_change is None


def test_an_area_with_zero_rows_is_never_complete() -> None:
    check = check_area(AREA, [base(1)], [read(1, ())], previous_unique=None)
    assert not check.complete and check.reasons == (rc.REASON_NO_ROWS,)


def test_reads_of_another_area_are_ignored() -> None:
    other = PartRead(part_id=9, area_id=AREA + 1, source_rows=5, property_ids=ids("z", 5))
    check = check_area(AREA, [base(1)], [read(1, ids("a", 10)), other], previous_unique=None)
    assert check.complete and check.part_rows == {1: 10}


def test_a_reject_with_a_property_id_keeps_the_area_complete() -> None:
    # The source returned 60 rows. One row failed the schema check, but it has a property id.
    got = PartRead(1, AREA, 60, ids("a", 59), reject_ids=("r0001",))
    check = check_area(AREA, [base(1)], [got], previous_unique=None)
    assert check.complete and check.reasons == ()
    assert (check.source_rows, check.unique_rows, check.reject_rows) == (60, 60, 1)


def test_a_reject_id_that_is_also_a_property_id_counts_one_time() -> None:
    # The connector can put a reject id in property_ids too (L5). The check counts it one time only.
    got = PartRead(1, AREA, 60, ids("a", 59) + ("r0001",), reject_ids=("r0001",))
    check = check_area(AREA, [base(1)], [got], previous_unique=None)
    assert check.complete and (check.unique_rows, check.repeated_rows, check.reject_rows) == (60, 0, 1)


def test_a_reject_with_no_property_id_makes_count_mismatch() -> None:
    # 61 rows: 59 valid rows, 1 reject with an id and 1 reject with no id.
    got = PartRead(1, AREA, 61, ids("a", 59), reject_ids=("r0001",))
    check = check_area(AREA, [base(1)], [got], previous_unique=None)
    assert check.reasons == (rc.REASON_COUNT_MISMATCH,)
    assert (check.unique_rows, check.reject_rows) == (60, 1)


def test_a_reject_id_in_two_tiles_counts_between_tiles() -> None:
    a = PartRead(1, AREA, 11, ids("a", 10), reject_ids=("r0001",))
    b = PartRead(2, AREA, 11, ids("b", 10), reject_ids=("r0001",))
    check = check_area(AREA, [base(1), base(2)], [a, b], previous_unique=None)
    assert check.complete
    assert (check.unique_rows, check.duplicate_rows, check.reject_rows) == (21, 1, 1)


def test_the_same_reject_on_two_pages_of_a_part_is_a_repeated_row() -> None:
    got = PartRead(1, AREA, 12, ids("a", 10), reject_ids=("r0001", "r0001"), pages=2)
    check = check_area(AREA, [base(1)], [got], previous_unique=None)
    assert check.reasons == (rc.REASON_REPEATED_ROWS,) and check.repeated_rows == 1


def test_each_reason_is_a_known_code() -> None:
    assert set(rc.REASONS) == {
        "part_missing",
        "part_full",
        "repeated_rows",
        "count_mismatch",
        "part_count_change",
        "area_count_change",
        "no_rows",
    }


# ------------------------------------------------------------------------------------------ miss limit


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 2), (2, 2), (3, 3), (1, 2), (0, 2), (4, 2), ("3", 2), (True, 2), (2.0, 2), ({"v": 3}, 2)],
)
def test_the_miss_limit_is_2_or_3(value: Any, expected: int) -> None:
    assert miss_limit(value) == expected


# ------------------------------------------------------------------------------------------ connector reads


def run_fetch(conn: r.RealtyApiRedfinConnector, ctx: FakeCtx) -> None:
    async def go() -> None:
        for request in conn.plan(None, ctx.params):
            await conn.fetch(ctx, request)  # type: ignore[arg-type]

    asyncio.run(go())


def test_fetch_records_one_read_for_each_part(areas: r.AreaIndex) -> None:
    a, b = make_home("990700001"), make_home("990700002")
    http = FakeHttp([page(a, b), page(make_home("990700003"), make_home("990700002"))])
    conn = r.RealtyApiRedfinConnector(
        api_key=ApiKey(FAKE_KEY), areas=areas, stored_property_ids=set(), parts=parts(4, 4), now=NOW
    )
    run_fetch(conn, FakeCtx(http))
    reads = conn.stats.part_reads
    assert sorted(reads) == [1, 2]
    assert reads[1] == PartRead(1, 4, 2, ("990700001", "990700002"), full=False, pages=1)
    # Part 2 keeps the id that part 1 had already. The reconcile counts it between tiles.
    assert reads[2].property_ids == ("990700003", "990700002") and reads[2].source_rows == 2
    assert [p.id for p in conn.planned_parts] == [1, 2]


def test_fetch_records_a_full_part_with_both_pages(areas: r.AreaIndex) -> None:
    http = FakeHttp([page(make_home("990700011"), next_page=True), page(make_home("990700011"))])
    conn = r.RealtyApiRedfinConnector(
        api_key=ApiKey(FAKE_KEY), areas=areas, stored_property_ids=set(), parts=parts(4), now=NOW
    )
    run_fetch(conn, FakeCtx(http))
    got = conn.stats.part_reads[1]
    assert got.full and got.pages == 2 and got.source_rows == 2
    assert got.property_ids == ("990700011", "990700011")


def test_fetch_counts_rows_that_fail_the_schema_check(areas: r.AreaIndex) -> None:
    homes = [make_home(f"99070{i:04d}") for i in range(60)]
    bad = make_home("990709999")
    del bad["addressInfo"]["centroid"]
    # A reject with a propertyId gets a raw record and counts as seen (L5). This reject has no id.
    del bad["propertyId"]
    http = FakeHttp([page(*homes, bad)])
    conn = r.RealtyApiRedfinConnector(
        api_key=ApiKey(FAKE_KEY), areas=areas, stored_property_ids=set(), parts=parts(4), now=NOW
    )
    run_fetch(conn, FakeCtx(http))
    got = conn.stats.part_reads[1]
    assert got.source_rows == 61 and len(got.property_ids) == 60
    check = check_area(4, [PartBaseline(1, "t01", None)], [got], previous_unique=None)
    assert check.reasons == (rc.REASON_COUNT_MISMATCH,)


def test_fetch_records_the_reject_ids_of_a_part(areas: r.AreaIndex) -> None:
    homes = [make_home(f"99070{i:04d}") for i in range(60)]
    bad = make_home("990709998")
    del bad["addressInfo"]["centroid"]
    http = FakeHttp([page(*homes, bad)])
    conn = r.RealtyApiRedfinConnector(
        api_key=ApiKey(FAKE_KEY), areas=areas, stored_property_ids=set(), parts=parts(4), now=NOW
    )
    run_fetch(conn, FakeCtx(http))
    got = conn.stats.part_reads[1]
    assert got.source_rows == 61 and got.reject_ids == ("990709998",)
    check = check_area(4, [PartBaseline(1, "t01", None)], [got], previous_unique=None)
    assert check.complete and (check.unique_rows, check.reject_rows) == (61, 1)


def test_part_reads_hold_no_listing_value(areas: r.AreaIndex) -> None:
    home = make_home("990700021", price="777001", street="4242 Secret Lane")
    conn = r.RealtyApiRedfinConnector(
        api_key=ApiKey(FAKE_KEY), areas=areas, stored_property_ids=set(), parts=parts(4), now=NOW
    )
    run_fetch(conn, FakeCtx(FakeHttp([page(home)])))
    text = json.dumps([asdict(p) for p in conn.stats.part_reads.values()])
    assert "777001" not in text and "Secret" not in text
