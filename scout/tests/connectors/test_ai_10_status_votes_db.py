"""AI-10: open-status votes through both place loaders (Overture and OSM) and the person vote.

The tests run only when SCOUT_TEST_PG_URL is set (see tests/jobs/conftest.py).
scout/ops/ci/place-status.sh starts an empty postgis/postgis:16-3.6 server and sets the variable.

Each load goes through the real framework (execute_run) and the real egress client (scout.egress) with an
httpx.MockTransport: a fake Overture bucket and a fake Overpass server. No request leaves the computer.
The loaders connect as scout_worker.

Acceptance checks of subsystem-area-intel.md row AI-10 (with the PLAN.md delta):
- An Overture "open" record and an OSM disused:/was: lifecycle element of the same name within 60 m
  give the status closed (the Current Fish & Oyster case).
- "Mark closed" and "Mark open" write status_user and audit rows (scout.core.place_status).
  The next Overture load and the next OSM load keep status_user.
- The Overture load keeps permanently_closed target rows. A record with confidence under 0.7 is not
  loaded. The "Cakes By Edith" fixture gives one visible place and one row with duplicate_of set.
- A vote on a duplicate row goes to the kept place. The next duplicate merge keeps that place.
The gone rule (2 releases) and the BrightQuery-only hide have their full tests in
test_overture_places_db.py (PLC-01). overture-places.sh runs that file.
No MCP tool writes the vote (PLAN.md delta). tests/core/test_place_status_unit.py checks the tool list.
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

from scout.connectors import osm_places as osm
from scout.connectors import overture_places as op
from scout.core import place_status as ps
from scout.egress.http import EgressHttpClient
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunResult, execute_run
from tests.connectors import overture_fixture as fx
from tests.connectors.test_osm_places_db import Overpass, node
from tests.jobs import fakes
from tests.jobs.conftest import CLEAN_SQL, database  # noqa: F401

AREA_SEED = Path(__file__).resolve().parents[2] / "db" / "seeds" / "areas.sql"
R_A, R_B = "2026-10-21.0", "2026-11-18.0"
TODAY = {R_A: "2026-11-14", R_B: "2026-11-25"}
OWNER, WIFE = 1, 2

CLEAN_PLACES_SQL = """
UPDATE core.place SET duplicate_of = NULL WHERE duplicate_of IS NOT NULL;
DELETE FROM ops.audit_log WHERE table_name = 'core.place';
DELETE FROM core.place;
DELETE FROM jobs.overture_load;
DELETE FROM jobs.egress_host;
"""

READY_SQL = """
UPDATE ops.setting SET value = 'false', updated_by = 'ai10-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, daily_request_budget = NULL
 WHERE key = 'overture-s3';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0 WHERE key = 'osm-overpass';
"""

FISH = "Current Fish And Oyster"
#: The real Overture point of Current Fish And Oyster (fixtures/overture_real_rows.json).
FISH_LON, FISH_LAT = -111.882858, 40.763153


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, str]]:  # noqa: F811
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(AREA_SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
        conn.execute(CLEAN_PLACES_SQL)  # type: ignore[arg-type]
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(READY_SQL)  # type: ignore[arg-type]
    fakes.reset()
    try:
        yield database
    finally:
        with psycopg.connect(database["dsn"], autocommit=True) as conn:
            conn.execute(CLEAN_PLACES_SQL)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def files(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Path]]:
    """Two releases with the same rows. Current Fish And Oyster has a second source, so it is visible."""
    base = tmp_path_factory.mktemp("ai10-overture")
    rows = fx.default_regions_rows()
    for r in rows["utah"]:
        if r["names"]["primary"] == FISH:
            r["sources"].insert(0, {**copy.deepcopy(r["sources"][0]), "dataset": "meta"})
    return {R_A: fx.write_release(base / "a", rows), R_B: fx.write_release(base / "b", rows)}


async def _overture(dsn: str, bucket: fx.FakeBucket, today: str) -> RunResult:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    client = EgressHttpClient(pool, transport=httpx.MockTransport(bucket.handler))
    try:
        return await execute_run(
            pool,
            get_connector(op.CONNECTOR_KEY),
            params={"today": today},
            egress=client,
            requested_by="test:ai10",
        )
    finally:
        await client.aclose()
        await pool.close()


def load_overture(db: Mapping[str, str], files: Mapping[str, Mapping[str, Path]], release: str) -> RunResult:
    bucket = fx.FakeBucket()
    for rel in (R_A, R_B):
        bucket.add_release(rel, files[rel])
    result = asyncio.run(_overture(db["worker"], bucket, TODAY[release]))
    assert result.outcome == "ok", result.error
    return result


def overpass() -> Overpass:
    """OSM: Current Fish & Oyster has only lifecycle tags (it closed on 2025-11-08). About 20 m away."""
    utah = [
        node(
            101,
            FISH_LAT + 0.00015,
            FISH_LON + 0.0001,
            {"was:amenity": "restaurant", "was:name": "Current Fish & Oyster"},
            timestamp="2025-11-21T09:00:00Z",
        )
    ]
    return Overpass({"utah_places": utah, "ada_places_campgrounds": [], "utah_campgrounds": []})


def load_osm(db: Mapping[str, str]) -> Any:
    server = overpass()

    async def go() -> Any:
        pool = fakes.worker_pool(db["worker"])
        await pool.open(wait=True)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(server.handler))
        try:
            return await execute_run(pool, get_connector(osm.CONNECTOR_KEY), egress=client)
        finally:
            await client.aclose()
            await pool.close()

    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        # The OSM code limit is 10 requests each day. Each test run sends 3.
        conn.execute("DELETE FROM jobs.request_log WHERE provider_key = 'osm-overpass'")
    result = asyncio.run(go())
    assert result.outcome == "ok", result.error
    return result


def vote(db: Mapping[str, str], place_id: int, status: str | None, user_id: int) -> ps.VoteResult:
    async def go() -> ps.VoteResult:
        conn = await psycopg.AsyncConnection.connect(db["dsn"], autocommit=True)
        try:
            return await ps.set_place_status(conn, place_id, status, user_id=user_id)
        finally:
            await conn.close()

    return asyncio.run(go())


def rows(db: Mapping[str, str], name: str) -> list[dict[str, Any]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        cur = conn.cursor(row_factory=dict_row)
        cur.execute(
            """
            SELECT id, name, status, status_overture, status_osm, status_osm_at, status_user, status_user_by,
                   status_user_at, fsq_date_closed, hidden_at, hidden_by, duplicate_of, locked_fields
              FROM core.place WHERE name = %s ORDER BY id
            """,
            (name,),
        )
        return cur.fetchall()


def one(db: Mapping[str, str], name: str) -> dict[str, Any]:
    found = rows(db, name)
    assert len(found) == 1, (name, found)
    return found[0]


def audit_fields(db: Mapping[str, str], place_id: int, actor_like: str) -> list[str]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        return [
            r[0]
            for r in conn.execute(
                "SELECT field FROM ops.audit_log WHERE table_name = 'core.place' AND row_id = %s "
                "AND actor LIKE %s ORDER BY id",
                (str(place_id), actor_like),
            )
        ]


def test_current_fish_case_and_the_person_vote_survive_both_loads(
    db: dict[str, str], files: dict[str, dict[str, Path]]
) -> None:
    # 1. Overture release A: the record says open with confidence 1.0 from the signal pipeline.
    load_overture(db, files, R_A)
    fish = one(db, FISH)
    assert (fish["status_overture"], fish["status"], fish["hidden_at"]) == ("open", "open", None)

    # Loader filters of the cluster input.
    assert rows(db, fx.NAMES["low_conf"]) == []  # confidence under 0.7: not loaded
    closed = one(db, fx.NAMES["closed"])  # permanently_closed target row kept
    assert (closed["status_overture"], closed["status"]) == ("permanently_closed", "closed")
    cakes = rows(db, "Cakes By Edith")
    assert len(cakes) == 2
    assert len([c for c in cakes if c["hidden_at"] is None]) == 1
    assert len([c for c in cakes if c["duplicate_of"] is not None]) == 1

    # 2. OSM: the lifecycle element matches within 60 m by name. The vote closes the place.
    load_osm(db)
    fish = one(db, FISH)
    assert (fish["status_overture"], fish["status_osm"], fish["status"]) == ("open", "closed", "closed")
    assert str(fish["status_osm_at"]) == "2025-11-21"
    assert ps.status_reason(fish).reason == "osm_closed"
    assert rows(db, "Current Fish & Oyster") == []  # No new row for a closed place.

    # 3. The owner taps "Mark open" (for example, the place opened again). The vote wins.
    result = vote(db, fish["id"], "open", OWNER)
    assert result.changed and result.status == "open" and result.change_set_id is not None
    assert audit_fields(db, fish["id"], "user:%") == [
        "status_user",
        "status_user_by",
        "status_user_at",
        "locked_fields",
        "field_source",
    ]

    # The wife marks BTG Wine Bar closed. Overture says open.
    wine = one(db, fx.NAMES["wine_bar"])
    assert wine["status"] == "open"
    assert vote(db, wine["id"], "closed", WIFE).changed

    # 4. The next loads (Overture release B and OSM again) keep each person vote.
    before = {n: one(db, n) for n in (FISH, fx.NAMES["wine_bar"])}
    load_overture(db, files, R_B)
    load_osm(db)
    for name, old in before.items():
        new = one(db, name)
        assert (new["status_user"], new["status_user_by"], new["status_user_at"]) == (
            old["status_user"],
            old["status_user_by"],
            old["status_user_at"],
        ), name
        assert set(ps.VOTE_COLUMNS) <= set(new["locked_fields"])
        # The connectors wrote no audit row for a vote column.
        with psycopg.connect(db["dsn"], autocommit=True) as conn:
            n = conn.execute(
                "SELECT count(*) FROM ops.audit_log WHERE table_name = 'core.place' AND row_id = %s "
                "AND actor LIKE 'connector:%%' AND field LIKE 'status_user%%'",
                (str(new["id"]),),
            ).fetchone()
        assert n == (0,)
    fish = one(db, FISH)
    assert (fish["status"], fish["status_osm"], fish["status_overture"]) == ("open", "closed", "open")
    assert one(db, fx.NAMES["wine_bar"])["status"] == "closed"

    # 5. A clear gives the source votes back: OSM closed wins again.
    assert vote(db, fish["id"], None, OWNER).changed
    fish = one(db, FISH)
    assert (fish["status_user"], fish["status"]) == (None, "closed")
    assert not set(ps.VOTE_COLUMNS) & set(fish["locked_fields"])


def test_the_duplicate_merge_keeps_the_place_with_a_person_vote(
    db: dict[str, str], files: dict[str, dict[str, Path]]
) -> None:
    load_overture(db, files, R_A)
    cakes = rows(db, "Cakes By Edith")
    dup = next(c for c in cakes if c["duplicate_of"] is not None)
    kept = next(c for c in cakes if c["duplicate_of"] is None)
    assert kept["hidden_at"] is None and dup["duplicate_of"] == kept["id"]
    # A vote on the duplicate row goes to the kept place.
    result = vote(db, dup["id"], "closed", OWNER)
    assert result.changed and result.place_id == kept["id"]
    after = {c["id"]: c for c in rows(db, "Cakes By Edith")}
    assert after[dup["id"]]["status_user"] is None
    assert (after[kept["id"]]["status_user"], after[kept["id"]]["status"]) == ("closed", "closed")
    # The next load keeps the voted place as the visible place of the group.
    load_overture(db, files, R_B)
    after = {c["id"]: c for c in rows(db, "Cakes By Edith")}
    assert after[kept["id"]]["duplicate_of"] is None and after[kept["id"]]["hidden_at"] is None
    assert after[dup["id"]]["duplicate_of"] == kept["id"]
    assert after[kept["id"]]["status"] == "closed" and after[kept["id"]]["status_user_by"] == f"user:{OWNER}"
