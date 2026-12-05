"""Database tests of the import of stored search pages (scout.connectors.realtyapi_redfin_search_import).

Each import goes through the real framework, the real raw store, the real normalize() of the search connector
and the real listing sink (L6 merge). The pages are small and synthetic. Each run connects as scout_worker.

Checks (owner decision "First pull"):
- The import sends 0 requests with the global pause on and the provider realtyapi-redfin disabled.
- The jobs.run row has kind "import", requests_made 0 and complete_pull false.
- The import does not reconcile: no jobs.run_area row, no miss and no off_market.
- A second import adds no raw row, no listing and no event.
- The detail import writes the stored details to the imported listings, also when it ran first.
- A row that an "ok" pull run saw after the page was saved is not imported.

The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors import realtyapi_redfin_search_import as si
from scout.connectors.realtyapi_redfin_client import PROVIDER_KEY, SOURCE_SLUG
from scout.ingest import merge, sinks
from scout.ingest.runner import RunError, RunResult, execute_run
from tests.connectors.test_realtyapi_redfin import LEHI, MIDVALE, SARATOGA_SPRINGS, make_home, page
from tests.egress.test_l5_redfin_db import _seed_areas
from tests.egress.test_l9_detail_db import import_run as detail_import_run
from tests.egress.test_l9_detail_db import write_detail_file

PREFIX = "99096"
ACTORS = (
    "connector:realtyapi-redfin",
    "connector:realtyapi-redfin-detail",
    "import:realtyapi-redfin-detail",
    "si-test",
)

SI_SQL = """
DELETE FROM ops.setting WHERE key = 'listings.detail_filter';
"""

# The listings hold foreign keys to jobs.run and raw.record. The clean step of the worker fixtures deletes
# those tables, so this step deletes the listings first.
SI_CLEAN_SQL = f"""
DELETE FROM core.listing
 WHERE created_by = 'si-test'
    OR id IN (SELECT listing_id FROM core.listing_external_id WHERE external_id LIKE '{PREFIX}%');
DELETE FROM ops.audit_log WHERE actor IN ({", ".join(f"'{a}'" for a in ACTORS)});
"""


@pytest.fixture
def si_db(db: dict[str, str]) -> Iterator[dict[str, Any]]:
    """The worker fixture leaves the global pause on and each provider disabled. The tests keep that state."""
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        _seed_areas(conn)
        conn.execute(SI_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(SI_SQL)  # type: ignore[arg-type]
        ids = dict(
            conn.execute(
                "SELECT slug, id FROM core.source "
                "WHERE slug IN ('realtyapi-redfin', 'realtyapi-redfin-detail')"
            ).fetchall()
        )
        slco = conn.execute("SELECT id FROM core.area WHERE slug = 'ut-salt-lake-county'").fetchone()
        assert slco is not None
    old = sinks._SINKS.pop("listing", None)
    sinks._SINKS["listing"] = merge.LISTING_SINK
    try:
        yield {**db, "search_source": ids[SOURCE_SLUG], "detail_source": ids["realtyapi-redfin-detail"]}
    finally:
        sinks._SINKS.pop("listing", None)
        if old is not None:
            sinks._SINKS["listing"] = old
        with psycopg.connect(db["dsn"], autocommit=True) as conn:
            conn.execute(SI_CLEAN_SQL)  # type: ignore[arg-type]


# ------------------------------------------------------------------------------------------ helpers


def q(dsn: str, query: str, *args: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


def write_page(folder: Path, name: str, *homes: dict[str, Any], saved: datetime | None = None) -> Path:
    path = folder / name
    path.write_text(json.dumps(page(*homes)), encoding="utf-8")
    if saved is not None:
        os.utime(path, (saved.timestamp(), saved.timestamp()))
    return path


def write_pages(folder: Path) -> None:
    """Two areas. One property is on both pages. One row is at 1,250,000 USD, one outside each area."""
    write_page(
        folder,
        "slco_p1.json",
        make_home(f"{PREFIX}0001", at=MIDVALE),
        make_home(f"{PREFIX}0002", at=MIDVALE, price="1250000", street="102 Example Way"),
        make_home(f"{PREFIX}0003", at=SARATOGA_SPRINGS, street="103 Example Way"),
    )
    write_page(
        folder,
        "lehi_p1.json",
        make_home(f"{PREFIX}0001", at=MIDVALE),
        make_home(f"{PREFIX}0004", at=LEHI, street="104 Example Way", zip_code="84043"),
    )
    # Files that are not search pages.
    (folder / "ids_band225.json").write_text("[]", encoding="utf-8")
    (folder / "detail").mkdir()


async def search_import(dsn: str, folder: Path) -> tuple[RunResult, si.SearchPageImportConnector]:
    """Run the search page import with no egress client, as the command does."""
    connector = si.SearchPageImportConnector(folder)
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=3, open=False)
    await pool.open(wait=True, timeout=30)
    try:
        return await execute_run(pool, connector, requested_by="si-test"), connector
    finally:
        await pool.close()


def listing_ids(dsn: str) -> dict[str, int]:
    rows = q(
        dsn,
        "SELECT external_id, listing_id FROM core.listing_external_id "
        "WHERE scheme = 'redfin' AND external_id LIKE %s",
        f"{PREFIX}%",
    )
    return {str(r[0]): int(r[1]) for r in rows}


def counts(dsn: str, source_id: int) -> tuple[int, int, int, int]:
    (row,) = q(
        dsn,
        """
        SELECT (SELECT count(*) FROM raw.record WHERE source_id = %s),
               (SELECT count(*) FROM core.listing_external_id WHERE external_id LIKE %s),
               (SELECT count(*) FROM core.listing_event e JOIN core.listing_external_id x
                    ON x.listing_id = e.listing_id WHERE x.external_id LIKE %s),
               (SELECT count(*) FROM core.listing_photo p JOIN core.listing_external_id x
                    ON x.listing_id = p.listing_id WHERE x.external_id LIKE %s)
        """,
        source_id,
        f"{PREFIX}%",
        f"{PREFIX}%",
        f"{PREFIX}%",
    )
    return int(row[0]), int(row[1]), int(row[2]), int(row[3])


def status_and_misses(dsn: str, lid: int) -> tuple[str, int]:
    (row,) = q(dsn, "SELECT status, miss_count FROM core.listing WHERE id = %s", lid)
    return str(row[0]), int(row[1])


def add_stored_listing(env: dict[str, Any], pid: str) -> int:
    """Insert one active listing of an earlier search run with one miss. The import must not touch it."""
    with psycopg.connect(env["dsn"], autocommit=True) as conn:
        row = conn.execute(
            """
            INSERT INTO core.listing (address_line, address_key, geom, state, status, list_price, in_band,
                                      miss_count, source_id, created_by, updated_by)
            VALUES ('199 Stored Way', '199 stored way||84047',
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'UT', 'active', 450000, true, 1,
                    %s, 'si-test', 'si-test')
            RETURNING id
            """,
            (MIDVALE[0], MIDVALE[1], env["search_source"]),
        ).fetchone()
        assert row is not None
        conn.execute(
            "INSERT INTO core.listing_external_id (scheme, external_id, listing_id, listing_ref) "
            "VALUES ('redfin', %s, %s, %s)",
            (pid, row[0], "8" + pid[1:]),
        )
        return int(row[0])


# ------------------------------------------------------------------------------------------ tests


async def test_the_import_writes_the_listings_with_0_requests_and_no_reconcile(
    si_db: dict[str, Any], tmp_path: Path
) -> None:
    env = si_db
    stored = add_stored_listing(env, f"{PREFIX}0099")
    write_pages(tmp_path)

    result, conn = await search_import(env["worker"], tmp_path)
    assert result.outcome == "ok" and result.requests_made == 0
    assert result.complete_pull is False
    assert conn.import_stats.files == 2 and conn.stats.duplicates == 1

    run = q(
        env["dsn"],
        "SELECT kind, requests_made, complete_pull, source_id, records_seen, rows_created "
        "FROM jobs.run WHERE id = %s",
        result.run_id,
    )
    # No price band since 2026-11-20: the row at 1,250,000 USD is a listing too.
    assert run == [("import", 0, False, env["search_source"], 4, 3)]
    assert q(env["dsn"], "SELECT count(*) FROM jobs.request_log") == [(0,)]
    # The pause and the provider switch did not change. The import needs neither.
    assert q(env["dsn"], "SELECT value FROM ops.setting WHERE key = 'egress.global_pause'") == [(True,)]
    assert q(env["dsn"], "SELECT enabled FROM jobs.provider WHERE key = %s", PROVIDER_KEY) == [(False,)]

    # The search rules of normalize(): area filter. The duplicate gives one raw row.
    raw = q(
        env["dsn"],
        "SELECT external_id, parse_status, parse_error FROM raw.record WHERE source_id = %s "
        "ORDER BY external_id",
        env["search_source"],
    )
    assert raw == [
        (f"redfin:{PREFIX}0001", "ok", None),
        (f"redfin:{PREFIX}0002", "ok", None),
        (f"redfin:{PREFIX}0003", "skipped", "outside_area"),
        (f"redfin:{PREFIX}0004", "ok", None),
    ]
    ids = listing_ids(env["dsn"])
    assert set(ids) == {f"{PREFIX}0001", f"{PREFIX}0002", f"{PREFIX}0004", f"{PREFIX}0099"}
    # The detail queue of the refresh job: the new listings wait for a detail.
    states = dict(
        q(
            env["dsn"],
            "SELECT x.external_id, l.detail_state FROM core.listing l "
            "JOIN core.listing_external_id x ON x.listing_id = l.id WHERE x.external_id LIKE %s",
            f"{PREFIX}%",
        )
    )
    assert states[f"{PREFIX}0001"] == "queued" and states[f"{PREFIX}0004"] == "queued"
    assert states[f"{PREFIX}0002"] == "queued"
    events = q(
        env["dsn"], "SELECT kind, run_id FROM core.listing_event WHERE listing_id = %s", ids[f"{PREFIX}0001"]
    )
    assert ("listed", result.run_id) in events and {e[1] for e in events} == {result.run_id}

    # No reconcile: the stored listing that the pages do not hold keeps its status and its miss count.
    assert status_and_misses(env["dsn"], stored) == ("active", 1)
    assert q(env["dsn"], "SELECT count(*) FROM jobs.run_area") == [(0,)]

    # A second import changes nothing.
    before = counts(env["dsn"], env["search_source"])
    again, _ = await search_import(env["worker"], tmp_path)
    assert again.outcome == "ok" and again.requests_made == 0
    assert again.counters.rows_created == 0 and again.counters.records_changed == 0
    assert counts(env["dsn"], env["search_source"]) == before
    assert status_and_misses(env["dsn"], stored) == ("active", 1)

    # The detail import writes the stored detail to the imported listing.
    detail_dir = tmp_path / "detail"
    write_detail_file(detail_dir, f"{PREFIX}0001")
    detail, importer = await detail_import_run(env["worker"], detail_dir)
    assert detail.outcome == "ok" and detail.requests_made == 0
    assert importer.stats.written == 1 and importer.stats.listing_missing == 0
    assert q(env["dsn"], "SELECT detail_state FROM core.listing WHERE id = %s", ids[f"{PREFIX}0001"]) == [
        ("done",)
    ]
    assert q(
        env["dsn"], "SELECT count(*) FROM core.listing_detail WHERE listing_id = %s", ids[f"{PREFIX}0001"]
    ) == [(1,)]


async def test_a_detail_import_before_the_search_import_writes_on_its_next_run(
    si_db: dict[str, Any], tmp_path: Path
) -> None:
    env = si_db
    pages = tmp_path / "pages"
    pages.mkdir()
    write_page(pages, "slco_p1.json", make_home(f"{PREFIX}0011", at=MIDVALE))
    details = tmp_path / "detail"
    details.mkdir()
    write_detail_file(details, f"{PREFIX}0011")

    detail, importer = await detail_import_run(env["worker"], details)
    assert detail.outcome == "ok" and importer.stats.listing_missing == 1

    result, _ = await search_import(env["worker"], pages)
    assert result.outcome == "ok" and result.requests_made == 0

    detail, importer = await detail_import_run(env["worker"], details)
    assert detail.outcome == "ok" and detail.requests_made == 0
    assert importer.stats.listing_found == 1 and importer.stats.written == 1
    lid = listing_ids(env["dsn"])[f"{PREFIX}0011"]
    assert q(env["dsn"], "SELECT detail_state FROM core.listing WHERE id = %s", lid) == [("done",)]
    assert q(
        env["dsn"],
        "SELECT parse_status, parse_error FROM raw.record WHERE source_id = %s AND is_current",
        env["detail_source"],
    ) == [("ok", None)]

    # A third detail import changes nothing.
    detail, importer = await detail_import_run(env["worker"], details)
    assert importer.stats.skipped_present == 1 and importer.stats.stored == 0


async def test_a_row_of_a_newer_ok_pull_run_is_not_replaced(si_db: dict[str, Any], tmp_path: Path) -> None:
    env = si_db
    saved = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    write_page(
        tmp_path,
        "slco_p1.json",
        make_home(f"{PREFIX}0021", at=MIDVALE),
        make_home(f"{PREFIX}0022", at=MIDVALE, street="122 Example Way"),
        saved=saved,
    )
    with psycopg.connect(env["dsn"], autocommit=True) as conn:
        run = conn.execute(
            "INSERT INTO jobs.run (source_id, kind, requested_by, finished_at, outcome) "
            "VALUES (%s, 'pull', 'si-test', now(), 'ok') RETURNING id",
            (env["search_source"],),
        ).fetchone()
        assert run is not None
        conn.execute(
            """
            INSERT INTO raw.record (source_id, external_id, content_hash, payload, first_run_id, last_run_id,
                                    first_seen_at, last_seen_at)
            VALUES (%s, %s, '\\x00', '{"newer": true}', %s, %s, now(), now())
            """,
            (env["search_source"], f"redfin:{PREFIX}0021", run[0], run[0]),
        )
    result, conn_ = await search_import(env["worker"], tmp_path)
    assert result.outcome == "ok" and conn_.import_stats.newer_skipped == 1
    rows = q(
        env["dsn"],
        "SELECT external_id, payload = '{\"newer\": true}'::jsonb FROM raw.record "
        "WHERE source_id = %s AND is_current ORDER BY external_id",
        env["search_source"],
    )
    assert rows == [(f"redfin:{PREFIX}0021", True), (f"redfin:{PREFIX}0022", False)]


async def test_the_import_does_not_start_while_another_search_run_is_open(
    si_db: dict[str, Any], tmp_path: Path
) -> None:
    env = si_db
    write_page(tmp_path, "slco_p1.json", make_home(f"{PREFIX}0031", at=MIDVALE))
    q(
        env["dsn"],
        "INSERT INTO jobs.run (source_id, kind, requested_by) VALUES (%s, 'pull', 'si-test') RETURNING id",
        env["search_source"],
    )
    with pytest.raises(RunError, match="Another run of the provider"):
        await search_import(env["worker"], tmp_path)
    assert listing_ids(env["dsn"]) == {}


async def test_an_import_of_a_folder_with_no_page_fails(si_db: dict[str, Any], tmp_path: Path) -> None:
    (tmp_path / "ids_band225.json").write_text("[]", encoding="utf-8")
    with pytest.raises(RunError, match="no file"):
        await search_import(si_db["worker"], tmp_path)
