"""Database tests of the RealtyAPI detail field map for the local records (work package PC-3).

Acceptance checks (subsystem-property-context.md section 10, row PC-3):
- A synthetic detail fixture gives 12 tax_history rows (2014 to 2025) and redfin_estimate = 1039.
- Reprocess sends 0 requests.

The detail run goes through the real framework and the real egress chain of the L9 tests
(execute_run -> L4 client -> BudgetedClient -> EgressHttpClient -> httpx.MockTransport).
No test sends a request to the network. Each test connects as scout_worker.
The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from scout.connectors import realtyapi_normalize_records as nr
from tests.egress.test_l9_detail_db import (  # noqa: F401
    FIXTURES,
    DetailMock,
    add_listing,
    import_run,
    l9,
    q,
    run,
    write_detail_file,
)

RECORDS = json.loads((FIXTURES / "detail_records.json").read_text(encoding="utf-8"))["details"]
PUBLIC = RECORDS["belowTheFold"]["publicRecordsInfo"]
ACTOR = "connector:realtyapi-redfin-detail"


def use_records(body: dict[str, Any]) -> None:
    """Give a mock response the public records and the amenities of the PC-3 fixture."""
    body["details"]["belowTheFold"]["publicRecordsInfo"] = json.loads(json.dumps(PUBLIC))
    body["details"]["amenities"] = json.loads(json.dumps(RECORDS["amenities"]))


def tax_rows(env: dict[str, Any], listing_id: int) -> list[tuple[Any, ...]]:
    return q(
        env["dsn"],
        "SELECT roll_year, taxes_due, land_value, improvement_value, apn_norm FROM core.tax_history "
        "WHERE listing_id = %s ORDER BY roll_year",
        listing_id,
    )


def requests_logged(env: dict[str, Any]) -> int:
    return int(q(env["dsn"], "SELECT count(*) FROM jobs.request_log")[0][0])


async def reprocess(env: dict[str, Any], **kwargs: Any) -> nr.ReprocessStats:
    async with await psycopg.AsyncConnection.connect(env["worker"], autocommit=True) as conn:
        return await nr.reprocess(conn, **kwargs)


async def detail_run(env: dict[str, Any], *pids: str) -> list[int]:
    ids = [add_listing(env, pid, state="queued") for pid in pids]
    result = await run(env["worker"], DetailMock(edits={pid: use_records for pid in pids}))
    assert result.outcome == "ok"
    return ids


# ------------------------------------------------------------------------------------------ acceptance


async def test_a_detail_run_gives_12_tax_rows_from_2014_to_2025(l9: dict[str, Any]) -> None:  # noqa: F811
    (lid,) = await detail_run(l9, "990930001")
    rows = tax_rows(l9, lid)
    assert [r[0] for r in rows] == list(range(2014, 2026))
    assert rows[-1][:4] == (2025, Decimal("2400.25"), None, None)
    assert rows[0][:4] == (2014, Decimal("1294.75"), 90_000, 160_000)
    assert {r[4] for r in rows} == {"99887776660000"}


async def test_the_stored_detail_gives_the_redfin_estimate_1039(l9: dict[str, Any]) -> None:  # noqa: F811
    (lid,) = await detail_run(l9, "990930002")
    async with await psycopg.AsyncConnection.connect(l9["worker"], autocommit=True) as conn:
        fields = await nr.load_record_fields(conn, lid)
        nothing = await nr.load_record_fields(conn, lid + 1_000_000)
    assert fields is not None and fields.redfin_estimate == 1039
    assert fields.has_private_pool is True and fields.apn_norm == "99887776660000"
    assert len(fields.tax_rows) == 12
    assert nothing is None
    # The detail job stores the same value in core.listing_detail.
    assert q(l9["dsn"], "SELECT insurance_estimate FROM core.listing_detail WHERE listing_id = %s", lid) == [
        (1039,)
    ]


async def test_reprocess_sends_0_requests_and_writes_the_rows_again(l9: dict[str, Any]) -> None:  # noqa: F811
    lid, other = await detail_run(l9, "990930003", "990930004")
    before = requests_logged(l9)
    assert before == 2  # One detail request for each listing.
    q(l9["dsn"], "DELETE FROM core.tax_history WHERE listing_id = %s RETURNING 1", lid)
    assert tax_rows(l9, lid) == []
    stats = await reprocess(l9)
    assert requests_logged(l9) == before
    assert (stats.listings, stats.written, stats.rows_inserted) == (2, 2, 12)
    assert (stats.rows_updated, stats.rows_unchanged) == (0, 12)
    assert (stats.rejects, stats.busy, stats.errors) == (0, 0, 0)
    assert [r[0] for r in tax_rows(l9, lid)] == list(range(2014, 2026))
    assert len(tax_rows(l9, other)) == 12
    # The run table has no new run, and the provider counter did not change.
    assert q(l9["dsn"], "SELECT count(*) FROM jobs.run") == [(1,)]


# ------------------------------------------------------------------------------------------ write rules


async def test_the_rows_have_the_provenance_of_the_detail_source(l9: dict[str, Any]) -> None:  # noqa: F811
    (lid,) = await detail_run(l9, "990930011")
    rows = q(
        l9["dsn"],
        "SELECT t.source_id, t.created_by, t.updated_by, t.field_source, t.last_run_id = d.last_run_id, "
        "t.first_seen_at = d.fetched_at FROM core.tax_history t "
        "JOIN core.listing_detail d USING (listing_id) "
        "WHERE t.listing_id = %s AND t.roll_year IN (2014, 2025) ORDER BY t.roll_year",
        lid,
    )
    src = l9["detail_source"]
    assert rows[0] == (
        src,
        ACTOR,
        ACTOR,
        {"apn_norm": src, "taxes_due": src, "land_value": src, "improvement_value": src},
        True,
        True,
    )
    assert rows[1][3] == {"apn_norm": src, "taxes_due": src}
    audit = q(
        l9["dsn"],
        "SELECT action, route, field, old_value, new_value FROM ops.audit_log "
        "WHERE table_name = 'core.tax_history' AND row_id = %s",
        str(lid),
    )
    assert audit == [("insert", nr.AUDIT_ROUTE, None, None, None)]


async def test_a_second_reprocess_changes_no_row(l9: dict[str, Any]) -> None:  # noqa: F811
    (lid,) = await detail_run(l9, "990930012")
    snapshot = (
        "SELECT roll_year, updated_at, updated_by, last_seen_at FROM core.tax_history WHERE listing_id = %s"
    )
    before = sorted(q(l9["dsn"], snapshot, lid))
    stats = await reprocess(l9)
    assert (stats.rows_inserted, stats.rows_updated, stats.rows_unchanged) == (0, 0, 12)
    assert sorted(q(l9["dsn"], snapshot, lid)) == before
    audit = "SELECT count(*) FROM ops.audit_log WHERE table_name = 'core.tax_history' AND row_id = %s"
    assert q(l9["dsn"], audit, str(lid)) == [(1,)]


async def test_reprocess_corrects_a_changed_value_and_keeps_locked_and_hidden_rows(
    l9: dict[str, Any],  # noqa: F811
) -> None:
    (lid,) = await detail_run(l9, "990930013")
    with psycopg.connect(l9["dsn"], autocommit=True) as conn:
        # A wrong value with no lock. The reprocess corrects it.
        conn.execute(
            "UPDATE core.tax_history SET taxes_due = 1 WHERE listing_id = %s AND roll_year = 2020", (lid,)
        )
        # A person corrected and locked the tax value of 2015. The land value is wrong and has no lock.
        conn.execute(
            "UPDATE core.tax_history SET taxes_due = 7777.77, land_value = 5, locked_fields = '{taxes_due}', "
            "updated_by = 'user:1' WHERE listing_id = %s AND roll_year = 2015",
            (lid,),
        )
        # A person hid the row of 2022.
        conn.execute(
            "UPDATE core.tax_history SET taxes_due = 3, hidden_at = now(), hidden_by = 'user:1' "
            "WHERE listing_id = %s AND roll_year = 2022",
            (lid,),
        )
        # A year that the response does not have. The reprocess keeps it.
        conn.execute(
            "INSERT INTO core.tax_history (listing_id, roll_year, taxes_due, source_id, created_by, "
            "updated_by) VALUES (%s, 2013, 1200, %s, 'l9-test', 'l9-test')",
            (lid, l9["detail_source"]),
        )
    stats = await reprocess(l9, listing_ids=[lid])
    assert (stats.rows_inserted, stats.rows_updated, stats.rows_unchanged) == (0, 2, 10)
    rows = {r[0]: r for r in tax_rows(l9, lid)}
    assert rows[2020][1] == Decimal("1897.75")
    assert (rows[2015][1], rows[2015][2]) == (Decimal("7777.77"), 95_000)
    assert rows[2022][1] == Decimal("3.00")
    assert rows[2013][1] == Decimal("1200.00")
    by = dict(q(l9["dsn"], "SELECT roll_year, updated_by FROM core.tax_history WHERE listing_id = %s", lid))
    assert by[2020] == nr.REPROCESS_ACTOR and by[2015] == nr.REPROCESS_ACTOR and by[2022] == ACTOR
    actions = q(
        l9["dsn"],
        "SELECT action, actor FROM ops.audit_log WHERE table_name = 'core.tax_history' AND row_id = %s "
        "ORDER BY id",
        str(lid),
    )
    assert actions == [("insert", ACTOR), ("update", nr.REPROCESS_ACTOR)]


async def test_reprocess_with_a_listing_list_reads_only_these_listings(l9: dict[str, Any]) -> None:  # noqa: F811
    first, second = await detail_run(l9, "990930014", "990930015")
    q(l9["dsn"], "DELETE FROM core.tax_history RETURNING 1")
    stats = await reprocess(l9, listing_ids=[second], batch_size=1)
    assert (stats.listings, stats.rows_inserted) == (1, 12)
    assert tax_rows(l9, first) == [] and len(tax_rows(l9, second)) == 12
    stats = await reprocess(l9, batch_size=1)
    assert (stats.listings, stats.rows_inserted, stats.rows_unchanged) == (2, 12, 12)


async def test_a_bad_stored_payload_is_counted_and_the_other_listings_are_written(
    l9: dict[str, Any],  # noqa: F811
) -> None:
    bad, good = await detail_run(l9, "990930016", "990930017")
    q(l9["dsn"], "DELETE FROM core.tax_history RETURNING 1")
    q(
        l9["dsn"],
        "UPDATE raw.record SET payload = %s WHERE id = "
        "(SELECT raw_record_id FROM core.listing_detail WHERE listing_id = %s) RETURNING id",
        Jsonb({"belowTheFold": {"publicRecordsInfo": {"allTaxInfo": "not a list"}}}),
        bad,
    )
    stats = await reprocess(l9)
    assert (stats.listings, stats.rejects, stats.written) == (2, 1, 1)
    assert tax_rows(l9, bad) == [] and len(tax_rows(l9, good)) == 12


async def test_reprocess_skips_a_listing_row_that_another_transaction_holds(l9: dict[str, Any]) -> None:  # noqa: F811
    held, free = await detail_run(l9, "990930018", "990930019")
    q(l9["dsn"], "DELETE FROM core.tax_history RETURNING 1")
    with psycopg.connect(l9["dsn"]) as holder:
        holder.execute("SELECT 1 FROM core.listing WHERE id = %s FOR UPDATE", (held,))
        stats = await reprocess(l9)
        holder.rollback()
    assert (stats.busy, stats.written, stats.errors) == (1, 1, 0)
    assert tax_rows(l9, held) == [] and len(tax_rows(l9, free)) == 12
    stats = await reprocess(l9)
    assert stats.busy == 0 and len(tax_rows(l9, held)) == 12


async def test_a_failure_of_the_tax_write_keeps_the_detail(l9: dict[str, Any]) -> None:  # noqa: F811
    """A row that the database refuses rolls back only the savepoint of the tax rows."""
    lid = add_listing(l9, "990930020", state="queued")
    with psycopg.connect(l9["dsn"], autocommit=True) as conn:
        conn.execute(
            "ALTER TABLE core.tax_history ADD CONSTRAINT pc3_test_refuse CHECK (roll_year <> 2019) NOT VALID"
        )
    try:
        result = await run(l9["worker"], DetailMock(edits={"990930020": use_records}))
    finally:
        with psycopg.connect(l9["dsn"], autocommit=True) as conn:
            conn.execute("ALTER TABLE core.tax_history DROP CONSTRAINT pc3_test_refuse")
    assert result.outcome == "ok"
    assert q(l9["dsn"], "SELECT detail_state FROM core.listing WHERE id = %s", lid) == [("done",)]
    assert q(l9["dsn"], "SELECT count(*) FROM core.listing_detail WHERE listing_id = %s", lid) == [(1,)]
    assert tax_rows(l9, lid) == []
    # The reprocess writes the rows later, with 0 requests.
    before = requests_logged(l9)
    stats = await reprocess(l9)
    assert stats.rows_inserted == 12 and requests_logged(l9) == before


async def test_a_detail_with_no_tax_data_gives_no_row_and_no_error(l9: dict[str, Any]) -> None:  # noqa: F811
    lid = add_listing(l9, "990930021", state="queued")

    def no_tax(body: dict[str, Any]) -> None:
        del body["details"]["belowTheFold"]["publicRecordsInfo"]

    result = await run(l9["worker"], DetailMock(edits={"990930021": no_tax}))
    assert result.outcome == "ok"
    assert q(l9["dsn"], "SELECT detail_state FROM core.listing WHERE id = %s", lid) == [("done",)]
    assert tax_rows(l9, lid) == []
    async with await psycopg.AsyncConnection.connect(l9["worker"], autocommit=True) as conn:
        fields = await nr.load_record_fields(conn, lid)
    assert fields is not None and fields.redfin_estimate is None and fields.tax_rows == ()


async def test_the_import_of_a_stored_response_writes_the_tax_rows_with_0_requests(
    l9: dict[str, Any],  # noqa: F811
    tmp_path: Any,
) -> None:
    lid = add_listing(l9, "990930022")
    write_detail_file(tmp_path, "990930022")
    result, _connector = await import_run(l9["worker"], tmp_path)
    assert result.outcome == "ok" and result.requests_made == 0
    # The L4 fixture has the years 2024 and 2025.
    assert [r[0] for r in tax_rows(l9, lid)] == [2024, 2025]
    assert requests_logged(l9) == 0


async def test_write_tax_history_is_the_same_for_a_newer_sighting(l9: dict[str, Any]) -> None:  # noqa: F811
    (lid,) = await detail_run(l9, "990930023")
    later = datetime(2030, 1, 1, tzinfo=UTC)
    async with await psycopg.AsyncConnection.connect(l9["worker"], autocommit=True) as conn:
        fields = await nr.load_record_fields(conn, lid)
        assert fields is not None
        async with conn.transaction():
            result = await nr.write_tax_history(
                conn, listing_id=lid, fields=fields, source_id=l9["detail_source"], run_id=None, seen_at=later
            )
    assert (result.inserted, result.updated, result.unchanged) == (0, 0, 12)
    rows = q(
        l9["dsn"],
        "SELECT DISTINCT last_seen_at, last_run_id IS NOT NULL, updated_by FROM core.tax_history "
        "WHERE listing_id = %s",
        lid,
    )
    assert rows == [(later, True, ACTOR)]


async def test_a_response_with_no_value_keeps_the_stored_value(l9: dict[str, Any]) -> None:  # noqa: F811
    """Write rule 6: a null value of a newer response does not replace a stored value."""
    (lid,) = await detail_run(l9, "990930024")
    stored = "SELECT raw_record_id FROM core.listing_detail WHERE listing_id = %s"
    ((payload,),) = q(l9["dsn"], f"SELECT payload FROM raw.record WHERE id = ({stored})", lid)
    public = payload["belowTheFold"]["publicRecordsInfo"]
    years = {item["rollYear"]: item for item in public["allTaxInfo"]}
    # The newer response has no APN.
    del public["basicInfo"]["apn"]
    # The year 2014 has no tax value. Its other values are the same.
    del years[2014]["taxesDue"]
    # The range rule sets the land value of 2015 to null.
    years[2015]["taxableLandValue"] = nr.INT_MAX + 1
    # The year 2016 has a new tax value and no improvement value.
    years[2016]["taxesDue"] = 1500.5
    del years[2016]["taxableImprovementValue"]
    update = f"UPDATE raw.record SET payload = %s WHERE id = ({stored}) RETURNING id"
    q(l9["dsn"], update, Jsonb(payload), lid)
    before = requests_logged(l9)
    stats = await reprocess(l9, listing_ids=[lid])
    assert requests_logged(l9) == before
    assert (stats.rows_inserted, stats.rows_updated, stats.rows_unchanged) == (0, 1, 11)
    rows = {r[0]: r for r in tax_rows(l9, lid)}
    assert {r[4] for r in rows.values()} == {"99887776660000"}
    assert rows[2014][:4] == (2014, Decimal("1294.75"), 90_000, 160_000)
    assert rows[2015][:4] == (2015, Decimal("1395.25"), 95_000, 167_000)
    assert rows[2016][:4] == (2016, Decimal("1500.50"), 100_000, 174_000)
    src = l9["detail_source"]
    meta = {
        r[0]: r[1:]
        for r in q(
            l9["dsn"],
            "SELECT roll_year, updated_by, field_source FROM core.tax_history WHERE listing_id = %s",
            lid,
        )
    }
    full = {"apn_norm": src, "taxes_due": src, "land_value": src, "improvement_value": src}
    assert meta[2014] == (ACTOR, full)
    assert meta[2015] == (ACTOR, full)
    assert meta[2016] == (nr.REPROCESS_ACTOR, full)
