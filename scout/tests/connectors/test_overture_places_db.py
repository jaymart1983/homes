"""Database tests of the Overture places connector (work package PLC-01).

The tests run only when SCOUT_TEST_PG_URL is set (see tests/jobs/conftest.py).
scout/ops/ci/connectors.sh starts an empty postgis/postgis:16-3.6 server and sets the variable.

Each run goes through the real framework (execute_run) and the real egress client (scout.egress) with an
httpx.MockTransport that serves the fixture bucket. No test sends a request to the network.
Each test connects as scout_worker, so the tests also prove the grants of the worker role.

Acceptance checks of PLAN.md section 13.5 row PLC-01:
- Files download through scout.egress only: each request has a jobs.request_log row of the provider
  overture-s3, and the run count equals the bucket count.
- Filters: confidence 0.7 or more, BrightQuery-only rows hidden, duplicate merge ("Cakes By Edith").
- permanently_closed target rows kept (status closed).
- A GERS id absent in 2 releases gets "gone".
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.connectors import overture_places as op
from scout.egress.http import EgressHttpClient
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunResult, execute_run
from tests.connectors import overture_fixture as fx

# The session database of the worker tests (all migrations, role scout_worker with a password).
from tests.jobs.conftest import CLEAN_SQL, database  # noqa: F401

R_A, R_B, R_C, R_D = "2026-10-21.0", "2026-11-18.0", "2026-12-16.0", "2027-01-13.0"
TODAY = {R_A: "2026-11-14", R_B: "2026-11-25", R_C: "2026-12-23", R_D: "2027-01-20"}

PLACE_CLEAN_SQL = """
UPDATE core.place SET duplicate_of = NULL WHERE duplicate_of IS NOT NULL;
DELETE FROM core.place;
DELETE FROM jobs.overture_load;
DELETE FROM ops.audit_log WHERE table_name = 'core.place';
DELETE FROM jobs.egress_host;
"""

SETUP_SQL = """
UPDATE ops.setting SET value = 'false', updated_by = 'plc01-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, daily_request_budget = NULL
 WHERE key = 'overture-s3';
"""


@pytest.fixture
def plc(database: dict[str, str]) -> Iterator[dict[str, str]]:  # noqa: F811
    """Empty the place tables and the run tables. Turn on the provider. Clean again at the end."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(PLACE_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(SETUP_SQL)  # type: ignore[arg-type]
    try:
        yield database
    finally:
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            conn.execute(PLACE_CLEAN_SQL)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def files(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Path]]:
    """Four releases. B and C do not have "La Casa Del Tamal". D has it again."""
    base = tmp_path_factory.mktemp("overture")
    cfish = [r for r in fx.real_rows() if r["names"]["primary"] == fx.NAMES["bq_only"]][0]
    confirmed = copy.deepcopy(cfish)
    confirmed["sources"].insert(0, {**confirmed["sources"][0], "dataset": "meta"})
    without = fx.default_regions_rows(drop=[fx.NAMES["gone"]])
    without_conf = {**without, "utah": [confirmed if r["id"] == cfish["id"] else r for r in without["utah"]]}
    return {
        R_A: fx.write_release(base / "a", fx.default_regions_rows()),
        R_B: fx.write_release(base / "b", without_conf),
        R_C: fx.write_release(base / "c", without),
        R_D: fx.write_release(base / "d", fx.default_regions_rows()),
    }


def bucket_for(files: Mapping[str, Mapping[str, Path]], *releases: str) -> fx.FakeBucket:
    bucket = fx.FakeBucket()
    for rel in releases:
        bucket.add_release(rel, files[rel])
    return bucket


async def _run(
    dsn: str, bucket: fx.FakeBucket, params: Mapping[str, Any], *, reprocess: bool = False
) -> RunResult:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    client = EgressHttpClient(pool, transport=httpx.MockTransport(bucket.handler))
    try:
        return await execute_run(
            pool,
            get_connector(op.CONNECTOR_KEY),
            params=params,
            egress=client,
            reprocess=reprocess,
            requested_by="test:plc01",
        )
    finally:
        await client.aclose()
        await pool.close()


def run(db: Mapping[str, str], bucket: fx.FakeBucket, release: str, **extra: Any) -> RunResult:
    result = asyncio.run(_run(db["worker"], bucket, {"today": TODAY[release], **extra}))
    assert result.outcome == "ok", result.error
    return result


def places(db: Mapping[str, str], name: str) -> list[dict[str, Any]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        cur = conn.cursor(row_factory=dict_row)
        cur.execute(
            """
            SELECT id, name, category, status, status_overture, status_overture_src, status_overture_at,
                   status_user, hidden_at, hidden_by, duplicate_of, confidence, locked_fields, source_id,
                   tags, field_source
              FROM core.place WHERE name = %s ORDER BY id
            """,
            (name,),
        )
        return cur.fetchall()


def one(db: Mapping[str, str], name: str) -> dict[str, Any]:
    rows = places(db, name)
    assert len(rows) == 1, (name, rows)
    return rows[0]


def scalar(db: Mapping[str, str], sql: str, *args: Any) -> Any:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        row = conn.execute(sql, args).fetchone()  # type: ignore[arg-type]
        return None if row is None else row[0]


# ---------------------------------------------------------------- tests


def test_first_load_through_egress(plc: dict[str, str], files: dict[str, dict[str, Path]]) -> None:
    bucket = bucket_for(files, R_A, R_B)
    result = run(plc, bucket, R_A)
    assert result.complete_pull

    # Files download through scout.egress only: one ledger row for each request, one host.
    assert result.requests_made == len(bucket.requests) > 0
    assert scalar(
        plc, "SELECT count(*) FROM jobs.request_log WHERE provider_key = 'overture-s3' AND outcome = 'ok'"
    ) == len(bucket.requests)
    assert scalar(plc, "SELECT array_agg(DISTINCT host) FROM jobs.request_log") == [fx.HOST]
    assert scalar(plc, "SELECT requests_made FROM jobs.run WHERE id = %s", result.run_id) == len(
        bucket.requests
    )

    # Filters.
    assert places(plc, "Nutty Bavarian of Utah") == []  # confidence 0.38
    assert places(plc, "Bountiful Pizza") == []  # Davis County
    assert places(plc, "Danny's Auto Sales & Services INC") == []
    assert one(plc, "Lehi Roller Mills Cafe")["category"] == "coffee"
    assert one(plc, "Kuna Coffee")["hidden_at"] is None

    # permanently_closed target rows stay with the status closed.
    closed = one(plc, "Bangkok Terrace")
    assert closed["status_overture"] == "permanently_closed" and closed["status"] == "closed"

    # BrightQuery-only rows are hidden by the rule.
    fish = one(plc, "Current Fish And Oyster")
    assert fish["hidden_by"] == "rule:brightquery-only" and fish["hidden_at"] is not None
    assert fish["duplicate_of"] is None

    # "Cakes By Edith": two records, two sources, about 20 m apart. One visible place, one duplicate.
    cakes = places(plc, "Cakes By Edith")
    assert len(cakes) == 2
    visible = [c for c in cakes if c["hidden_at"] is None]
    assert len(visible) == 1
    other = [c for c in cakes if c["id"] != visible[0]["id"]][0]
    assert other["duplicate_of"] == visible[0]["id"]
    assert visible[0]["tags"]["overture"]["datasets"] == ["meta"]

    # A visible synthetic pair: the higher confidence stays.
    keep, dup = one(plc, "Sugar House Pizza Co"), one(plc, "Sugar House Pizza Co.")
    assert keep["hidden_at"] is None and keep["duplicate_of"] is None
    assert dup["duplicate_of"] == keep["id"] and dup["hidden_by"] == "rule:duplicate"

    # Status vote, source, date, provenance.
    wine = one(plc, "BTG Wine Bar")
    assert wine["status"] == "open" and wine["status_overture_src"] == "Overture-signals"
    assert wine["status_overture_at"] is not None
    src = scalar(plc, "SELECT id FROM core.source WHERE slug = 'overture'")
    assert wine["source_id"] == src and wine["field_source"]["name"] == src

    # Load records and raw records.
    loads = scalar(plc, "SELECT array_agg(region || '/' || release ORDER BY region) FROM jobs.overture_load")
    assert loads == [f"boise/{R_A}", f"utah/{R_A}"]
    assert (
        scalar(
            plc, "SELECT count(*) FROM raw.record WHERE external_id LIKE 'release:%%' AND entity_id IS NULL"
        )
        == 2
    )
    assert scalar(plc, "SELECT count(*) FROM raw.record WHERE parse_status = 'reject'") == 0
    assert scalar(
        plc, "SELECT count(*) FROM ops.audit_log WHERE route = 'overture-places' AND action = 'insert'"
    ) == scalar(plc, "SELECT count(*) FROM core.place")


def test_second_run_of_a_loaded_release_sends_one_request(
    plc: dict[str, str], files: dict[str, dict[str, Path]]
) -> None:
    bucket = bucket_for(files, R_A)
    run(plc, bucket, R_A)
    count = scalar(plc, "SELECT count(*) FROM core.place")
    bucket.requests.clear()
    again = run(plc, bucket, R_A)
    assert again.requests_made == 1 == len(bucket.requests)
    assert again.counters.records_seen == 0
    assert not again.complete_pull
    assert scalar(plc, "SELECT count(*) FROM core.place") == count


def test_reprocess_sends_no_request(plc: dict[str, str], files: dict[str, dict[str, Path]]) -> None:
    bucket = bucket_for(files, R_A)
    run(plc, bucket, R_A)
    count = scalar(plc, "SELECT count(*) FROM core.place")
    audits = scalar(plc, "SELECT count(*) FROM ops.audit_log")
    bucket.requests.clear()
    result = asyncio.run(_run(plc["worker"], bucket, {}, reprocess=True))
    assert result.outcome == "ok" and result.requests_made == 0 and bucket.requests == []
    assert scalar(plc, "SELECT count(*) FROM core.place") == count
    assert scalar(plc, "SELECT count(*) FROM ops.audit_log") == audits


def test_gone_after_two_releases_and_person_values_stay(
    plc: dict[str, str], files: dict[str, dict[str, Path]]
) -> None:
    bucket = bucket_for(files, R_A, R_B, R_C, R_D)
    run(plc, bucket, R_A)
    casa = one(plc, fx.NAMES["gone"])
    assert casa["status"] == "open"
    with psycopg.connect(plc["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE core.place SET status_user = 'closed', status_user_by = 'user:1', status_user_at = now() "
            "WHERE name = 'Subway'"
        )
        conn.execute(
            "UPDATE core.place SET category = 'bar', locked_fields = ARRAY['category'] WHERE name = %s",
            (fx.NAMES["brewery"],),
        )
    hides = scalar(plc, "SELECT count(*) FROM ops.audit_log WHERE action = 'hide'")

    # Release B: absent one time. No change.
    run(plc, bucket, R_B)
    casa = one(plc, fx.NAMES["gone"])
    assert casa["status_overture"] == "open" and casa["status"] == "open"
    # The second source confirms the BrightQuery record in release B. The rule hide ends.
    fish = one(plc, fx.NAMES["bq_only"])
    assert fish["hidden_at"] is None and fish["hidden_by"] is None
    # The duplicate marks stay. No new hide row.
    assert scalar(plc, "SELECT count(*) FROM ops.audit_log WHERE action = 'hide'") == hides

    # Release C: absent two times. Gone.
    run(plc, bucket, R_C)
    casa = one(plc, fx.NAMES["gone"])
    assert casa["status_overture"] == "gone" and casa["status_overture_src"] == "Overture-release"
    assert str(casa["status_overture_at"]) == "2026-12-16"
    assert casa["status"] == "unknown"
    # The record of release C is BrightQuery-only again. The rule hides it again.
    assert one(plc, fx.NAMES["bq_only"])["hidden_by"] == "rule:brightquery-only"

    # A person's vote and a locked column stay after three loads.
    subway = one(plc, "Subway")
    assert subway["status_user"] == "closed" and subway["status"] == "closed"
    assert one(plc, fx.NAMES["brewery"])["category"] == "bar"

    # Release D has the place again. The Overture vote is open again.
    run(plc, bucket, R_D)
    casa = one(plc, fx.NAMES["gone"])
    assert casa["status_overture"] == "open" and casa["status"] == "open"
    assert scalar(plc, "SELECT count(*) FROM jobs.overture_load WHERE region = 'utah'") == 4


def reprocess(db: Mapping[str, str], bucket: fx.FakeBucket) -> RunResult:
    bucket.requests.clear()
    result = asyncio.run(_run(db["worker"], bucket, {}, reprocess=True))
    assert result.outcome == "ok", result.error
    assert result.requests_made == 0 and bucket.requests == []
    return result


def test_reprocess_between_releases_does_not_change_the_gone_rule(
    plc: dict[str, str], files: dict[str, dict[str, Path]]
) -> None:
    """Review finding: a reprocess run must not replace the pull run of jobs.overture_load."""
    bucket = bucket_for(files, R_A, R_B, R_C)
    first = run(plc, bucket, R_A)
    reprocess(plc, bucket)
    # The load rows keep the pull run.
    assert scalar(plc, "SELECT array_agg(DISTINCT run_id) FROM jobs.overture_load") == [first.run_id]

    # Release B: absent one time. Not gone.
    run(plc, bucket, R_B)
    casa = one(plc, fx.NAMES["gone"])
    assert casa["status_overture"] == "open" and casa["status"] == "open"
    reprocess(plc, bucket)
    assert one(plc, fx.NAMES["gone"])["status_overture"] == "open"

    # Release C: absent two times. Gone.
    run(plc, bucket, R_C)
    assert one(plc, fx.NAMES["gone"])["status_overture"] == "gone"


def test_reprocess_after_gone_writes_nothing_for_the_gone_place(
    plc: dict[str, str], files: dict[str, dict[str, Path]]
) -> None:
    """Review finding: the old raw record of a gone place must not write its old status vote."""
    bucket = bucket_for(files, R_A, R_B, R_C)
    for rel in (R_A, R_B, R_C):
        run(plc, bucket, rel)
    casa = one(plc, fx.NAMES["gone"])
    assert casa["status_overture"] == "gone"
    state_sql = (
        "SELECT status_overture || '/' || status_overture_src || '/' || status_overture_at || '/' "
        "|| updated_at FROM core.place WHERE id = %s"
    )
    state = scalar(plc, state_sql, casa["id"])
    audit_sql = "SELECT count(*) FROM ops.audit_log WHERE table_name = 'core.place' AND row_id = %s"
    audits = scalar(plc, audit_sql, str(casa["id"]))
    all_audits = scalar(plc, "SELECT count(*) FROM ops.audit_log")

    reprocess(plc, bucket)
    assert scalar(plc, audit_sql, str(casa["id"])) == audits
    assert scalar(plc, state_sql, casa["id"]) == state
    assert scalar(plc, "SELECT count(*) FROM ops.audit_log") == all_audits

    # No load row: the gone mark is the only signal. The old vote still stays out.
    with psycopg.connect(plc["dsn"], autocommit=True) as conn:
        conn.execute("DELETE FROM jobs.overture_load")
    reprocess(plc, bucket)
    assert scalar(plc, state_sql, casa["id"]) == state
    assert scalar(plc, "SELECT count(*) FROM jobs.overture_load") == 0


def test_brightquery_rule_does_not_hide_a_place_of_another_source(
    plc: dict[str, str], files: dict[str, dict[str, Path]]
) -> None:
    """Review finding: a place that a person or another source made confirms a BrightQuery record."""
    cfish = [r for r in fx.real_rows() if r["names"]["primary"] == fx.NAMES["bq_only"]][0]
    with psycopg.connect(plc["dsn"], autocommit=True) as conn:
        legacy = conn.execute("SELECT id FROM core.source WHERE slug = 'legacy-osm'").fetchone()
        assert legacy is not None
        row = conn.execute(
            """
            INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by)
            VALUES ('restaurant', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s,
                    'user:1', 'user:1')
            RETURNING id
            """,
            (fx.NAMES["bq_only"], cfish["bbox"]["xmin"], cfish["bbox"]["ymin"], legacy[0]),
        ).fetchone()
        assert row is not None
    bucket = bucket_for(files, R_A)
    run(plc, bucket, R_A)
    fish = one(plc, fx.NAMES["bq_only"])
    assert fish["id"] == row[0]
    assert fish["tags"]["overture"]["id"] == cfish["id"]
    assert fish["hidden_at"] is None and fish["hidden_by"] is None
    reprocess(plc, bucket)
    assert one(plc, fx.NAMES["bq_only"])["hidden_at"] is None


def test_record_merges_into_a_place_of_another_source(
    plc: dict[str, str], files: dict[str, dict[str, Path]]
) -> None:
    brewery = [r for r in fx.real_rows() if r["names"]["primary"] == fx.NAMES["brewery"]][0]
    lon, lat = brewery["bbox"]["xmin"], brewery["bbox"]["ymin"] + 0.00018  # about 20 m north
    with psycopg.connect(plc["dsn"], autocommit=True) as conn:
        legacy = conn.execute("SELECT id FROM core.source WHERE slug = 'legacy-osm'").fetchone()
        assert legacy is not None
        row = conn.execute(
            """
            INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by, field_source)
            VALUES ('brewery', 'Desert Edge Brewery Pub', ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography,
                    %s, 'test:plc01', 'test:plc01', jsonb_build_object('name', %s::int))
            RETURNING id
            """,
            (lon, lat, legacy[0], legacy[0]),
        ).fetchone()
        assert row is not None
    run(plc, bucket_for(files, R_A), R_A)
    merged = places(plc, fx.NAMES["brewery"])
    assert len(merged) == 1 and merged[0]["id"] == row[0]
    assert places(plc, "Desert Edge Brewery Pub") == []
    assert merged[0]["tags"]["overture"]["id"] == brewery["id"]
    # The legacy row keeps its creator source. Overture (trust 70) replaced the legacy name (trust 90).
    assert merged[0]["source_id"] == legacy[0]


def test_duplicate_marks_pure_function() -> None:
    from scout.connectors.overture_places_sink import duplicate_marks

    rows = [
        {"id": 1, "confidence": 0.9, "voted": False, "hidden_at": None, "hidden_by": None},
        {"id": 2, "confidence": 0.95, "voted": False, "hidden_at": "t", "hidden_by": "rule:brightquery-only"},
        {"id": 3, "confidence": 0.5, "voted": True, "hidden_at": None, "hidden_by": None},
        {"id": 4, "confidence": 0.7, "voted": False, "hidden_at": None, "hidden_by": None},
        {"id": 5, "confidence": 0.7, "voted": False, "hidden_at": None, "hidden_by": None},
    ]
    # 1-2: the visible place stays. 3-4: the place with a vote stays. 4-5 chain into 3.
    assert duplicate_marks(rows, [(1, 2), (3, 4), (4, 5)]) == {2: 1, 4: 3, 5: 3}
    # Equal values: the lower id stays.
    assert duplicate_marks(rows, [(4, 5)]) == {5: 4}

    # Review finding: a place with the Overture vote "gone" loses against a place that is not gone.
    old = {"id": 6, "confidence": 0.9, "voted": False, "hidden_at": None, "hidden_by": None}
    new = {"id": 7, "confidence": 0.9, "voted": False, "hidden_at": None, "hidden_by": None}
    assert duplicate_marks(
        [{**old, "status_overture": "gone"}, {**new, "status_overture": "open"}], [(6, 7)]
    ) == {6: 7}
    # The new place had the duplicate mark before the old place got "gone". The mark moves.
    marked = {**new, "status_overture": "open", "hidden_at": "t", "hidden_by": "rule:duplicate"}
    assert duplicate_marks([{**old, "status_overture": "gone"}, marked], [(6, 7)]) == {6: 7}
    # A gone place with higher confidence loses too. A person's vote still wins.
    assert duplicate_marks(
        [{**old, "confidence": 0.99, "status_overture": "gone"}, {**new, "status_overture": None}], [(6, 7)]
    ) == {6: 7}
    assert duplicate_marks(
        [{**old, "voted": True, "status_overture": "gone"}, {**new, "status_overture": "open"}], [(6, 7)]
    ) == {7: 6}
    # Two gone places: the old order applies.
    assert duplicate_marks(
        [{**old, "status_overture": "gone"}, {**new, "status_overture": "gone"}], [(6, 7)]
    ) == {7: 6}
