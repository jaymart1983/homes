"""Live measurement of the Overture filters (work package PLC-01). Off by default.

Acceptance check of PLAN.md section 13.5 row PLC-01: the Salt Lake Valley box gives about 4,484 food and
drink places before the BrightQuery rule and hides about 695 (each within 5 percent).
The numbers come from research/poi.md section 5.3 and its verification (release 2026-10-21.0).

The test runs only when SCOUT_LIVE_OVERTURE=1 and SCOUT_TEST_PG_URL are set. It sends about 40 requests
(about 50 MB) to the public Overture bucket through the real egress client. The ledger rows go to the
test database. It writes no place row. Release 2026-10-21.0 stays in the bucket until 2026-12-21.
Command (from scout/):

    SCOUT_LIVE_OVERTURE=1 SCOUT_TEST_PG_URL=postgresql://... \
        uv run pytest tests/connectors/test_overture_places_live.py -s
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors import overture_places as op
from scout.egress.http import EgressHttpClient
from tests.jobs.conftest import CLEAN_SQL, database  # noqa: F401

pytestmark = pytest.mark.skipif(
    os.environ.get("SCOUT_LIVE_OVERTURE") != "1",
    reason="SCOUT_LIVE_OVERTURE is not 1. The live test does not run.",
)

RELEASE = "2026-10-21.0"
SLC_VALLEY_BOX = [-112.15, 40.45, -111.75, 40.82]
EXPECTED_FOOD = 4484
EXPECTED_BRIGHTQUERY = 695


class _Http:
    """ctx.http for a fetch with no run row: the real egress client, provider overture-s3."""

    def __init__(self, client: EgressHttpClient) -> None:
        self.client = client
        self.requests_made = 0

    async def get(self, url: str, **kwargs: Any) -> Any:
        self.requests_made += 1
        return await self.client.request("GET", url, provider_key=op.PROVIDER_KEY, run_id=None, **kwargs)


class _Ctx:
    def __init__(self, http: _Http) -> None:
        self.http = http
        self.complete_pull = False

    def mark_complete(self) -> None:
        self.complete_pull = True


async def _measure(dsn: str) -> tuple[list[Mapping[str, Any]], int]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=2, open=False)
    await pool.open(wait=True, timeout=30)
    client = EgressHttpClient(pool)  # Real transport. Only scout.egress opens the connection.
    try:
        http = _Http(client)
        params = {"release": RELEASE, "boxes": {"slc-valley": SLC_VALLEY_BOX}}
        items = await op.OverturePlacesConnector().fetch(_Ctx(http), params)  # type: ignore[arg-type]
        return [i.payload for i in items], http.requests_made
    finally:
        await client.aclose()
        await pool.close()


def test_salt_lake_valley_counts(database: dict[str, str]) -> None:  # noqa: F811
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute("UPDATE ops.setting SET value = 'false' WHERE key = 'egress.global_pause'")
        conn.execute("UPDATE jobs.provider SET enabled = true WHERE key = 'overture-s3'")
    payloads, requests = asyncio.run(_measure(database["worker"]))
    records = [p for p in payloads if p.get("kind") != "release_manifest"]
    food = [
        p
        for p in records
        if (p["taxonomy"]["hierarchy"] or [None])[0] == "food_and_drink"
        and p["operating_status"] != "permanently_closed"
    ]
    hidden = [p for p in food if op.is_brightquery_only(p["sources"])]
    closed_kept = sum(1 for p in records if p["operating_status"] == "permanently_closed")
    print(
        f"\nRelease {RELEASE}, Salt Lake Valley box: {len(records)} target records, "
        f"{len(food)} food and drink (not closed), {len(hidden)} BrightQuery-only, "
        f"{closed_kept} permanently_closed kept, {requests} requests."
    )
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*), array_agg(DISTINCT host), sum(bytes) FROM jobs.request_log "
            "WHERE provider_key = 'overture-s3'"
        ).fetchone()
    assert row is not None and row[0] == requests and row[1] == [op.BUCKET_HOST]
    print(f"Ledger: {row[0]} rows, host {row[1][0]}, {row[2]} bytes.")
    assert abs(len(food) - EXPECTED_FOOD) <= 0.05 * EXPECTED_FOOD
    assert abs(len(hidden) - EXPECTED_BRIGHTQUERY) <= 0.05 * EXPECTED_BRIGHTQUERY
    assert closed_kept > 0
