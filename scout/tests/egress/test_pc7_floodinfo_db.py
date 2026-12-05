"""Database tests of the floodInfo batch (work package PC-7).

Acceptance check (subsystem-property-context.md section 10, row PC-7): floodInfo is selected only for zone A
or V or a saved listing, in the daily batch, under the cap of 200 (test with a mock).

Each run goes through the real framework and the real egress chain of the L9 tests:
execute_run -> prepare (selection, cap, budget room) -> fetch (GatedHttp -> BudgetedClient ->
EgressHttpClient -> httpx.MockTransport) -> raw store -> normalize -> the floodInfo sink.
No test sends a request to the network. Each test connects as scout_worker.
The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors import realtyapi_floodinfo as fi
from scout.connectors.realtyapi_redfin_client import ApiKey
from scout.connectors.realtyapi_redfin_detail import PROVIDER_LOCK_NS
from scout.ingest.runner import RunResult, execute_run
from scout.jobs.kinds import get_schedule_kind
from tests.egress.test_l5_redfin_db import chain
from tests.egress.test_l9_detail_db import l9, q  # noqa: F401

SEED = Path(__file__).resolve().parents[2] / "db" / "seeds" / "property_context.sql"
FAKE_KEY = "fake-realtyapi-key-PC7db-" + "51c0e9a3"
SLC = (-111.8910, 40.7608)
LEHI = (-111.8508, 40.3916)

PC7_CLEAN_SQL = """
DELETE FROM core.note WHERE author_user_id IN (SELECT id FROM auth.app_user WHERE username = 'pc7-test');
DELETE FROM core.listing WHERE created_by = 'pc7-test';
"""


@pytest.fixture
def env(l9: dict[str, Any]) -> Iterator[dict[str, Any]]:  # noqa: F811
    with psycopg.connect(l9["dsn"], autocommit=True) as conn:
        conn.execute(SEED.read_text(encoding="utf-8"))  # type: ignore[arg-type]
        conn.execute(PC7_CLEAN_SQL)  # type: ignore[arg-type]
        user = conn.execute(
            "INSERT INTO auth.app_user (username, display_name, role) "
            "VALUES ('pc7-test', 'PC-7 test', 'member') "
            "ON CONFLICT (username) DO UPDATE SET display_name = EXCLUDED.display_name RETURNING id"
        ).fetchone()
        source = conn.execute("SELECT id FROM core.source WHERE slug = %s", (fi.SOURCE_SLUG,)).fetchone()
    assert user is not None and source is not None, "The migration 0540_pc_7_insurance.sql adds the source."
    try:
        yield {**l9, "user": user[0], "flood_source": source[0]}
    finally:
        with psycopg.connect(l9["dsn"], autocommit=True) as conn:
            conn.execute(PC7_CLEAN_SQL)  # type: ignore[arg-type]


def add(
    env: dict[str, Any],
    name: str,
    *,
    zone: str | None,
    point: tuple[float, float] = SLC,
    county: str = "Salt Lake",
    apn: str | None = "15134280190000",
    saved: bool = False,
    unsaved_later: bool = False,
    status: str = "active",
    sqft: int = 1800,
) -> int:
    """Add one listing with its hazard context, its detail APN and an optional favorite mark."""
    with psycopg.connect(env["dsn"], autocommit=True) as conn:
        row = conn.execute(
            """INSERT INTO core.listing (address_line, address_key, geom, state, county, status, list_price,
                                         sqft, year_built, property_type, source_id, created_by, updated_by)
               VALUES (%s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'UT', %s, %s, 450000,
                       %s, 2000, 'single_family', %s, 'pc7-test', 'pc7-test')
               RETURNING id""",
            (name, f"pc7|{name}", *point, county, status, sqft, env["search_source"]),
        ).fetchone()
        assert row is not None
        lid = int(row[0])
        if zone is not None:
            conn.execute(
                "INSERT INTO core.listing_context (listing_id, flood_zone, flood_sfha, hazards_at) "
                "VALUES (%s, %s, %s, now())",
                (lid, zone, zone.startswith(("A", "V"))),
            )
        if apn is not None:
            conn.execute(
                "INSERT INTO core.listing_detail (listing_id, parcel_apn, fetched_at, source_id, created_by, "
                "updated_by) VALUES (%s, %s, now(), %s, 'pc7-test', 'pc7-test')",
                (lid, apn, env["detail_source"]),
            )
        if saved:
            conn.execute(
                "INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite, "
                "deleted_at) "
                "VALUES ('listing', %s, %s, 'ui', true, CASE WHEN %s THEN now() END)",
                (lid, env["user"], unsaved_later),
            )
    return lid


class FloodMock:
    """The mock RealtyAPI host for /floodInfo. statuses maps an APN to an HTTP status."""

    def __init__(self, statuses: dict[str, int] | None = None) -> None:
        self.statuses = statuses or {}
        self.requests: list[httpx.Request] = []
        self.balance = 19_000

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "redfin.realtyapi.io" and request.url.path == "/floodInfo"
        assert request.headers["x-realtyapi-key"] == FAKE_KEY
        self.requests.append(request)
        self.balance -= 1
        headers = {"x-credits-limit": "20000", "x-credits-remaining": str(self.balance)}
        status = self.statuses.get(request.url.params["apn"], 200)
        if status != 200:
            return httpx.Response(status, json={"message": "Not found"}, headers=headers)
        body = {
            "status": "success",
            "data": {
                "fsid": 1,
                "floodFactor": 4,
                "femaZones": ["AE"],
                "lowInsurancePrice": 507,
                "highInsurancePrice": 1088,
                "numberOfProviders": 5,
                "ffLink": "https://firststreet.org/property/1",
            },
        }
        return httpx.Response(200, json=body, headers=headers)

    @property
    def listing_names(self) -> list[str]:
        return [r.url.params["apn"] for r in self.requests]


async def run(env: dict[str, Any], mock: FloodMock, *, reprocess: bool = False, **params: Any) -> RunResult:
    connector = fi.RealtyApiFloodInfoConnector(api_key=ApiKey(FAKE_KEY))
    if reprocess:
        pool = AsyncConnectionPool(
            env["worker"], kwargs={"autocommit": True}, min_size=1, max_size=3, open=False
        )
        await pool.open(wait=True, timeout=30)
        try:
            return await execute_run(pool, connector, reprocess=True, requested_by="pc7-test")
        finally:
            await pool.close()
    async with chain(env["worker"], mock) as (pool, budgeted):  # type: ignore[arg-type]
        return await execute_run(pool, connector, params=params, egress=budgeted, requested_by="pc7-test")


def used_before(env: dict[str, Any], calls: int) -> None:
    """Record an earlier floodInfo run of this month with the given count of calls."""
    q(
        env["dsn"],
        "INSERT INTO jobs.run (source_id, kind, requested_by, finished_at, outcome, requests_made) "
        "VALUES (%s, 'enrich', 'pc7-test', now(), 'ok', %s) RETURNING id",
        env["flood_source"],
        calls,
    )


# ------------------------------------------------------------------------------------------ acceptance


async def test_only_zone_a_or_v_and_saved_listings_get_a_call(env: dict[str, Any]) -> None:
    ids = {
        "ae": add(env, "ae", zone="AE", apn="A0001"),
        "ve": add(env, "ve", zone="VE", apn="A0002"),
        "saved_x": add(env, "saved_x", zone="X", apn="A0003", saved=True),
        "lehi_a": add(env, "lehi_a", zone="A", apn="A0004", point=LEHI, county="Utah"),
        "x": add(env, "x", zone="X", apn="A0005"),
        "unknown": add(env, "unknown", zone="unknown", apn="A0006"),
        "no_context": add(env, "no_context", zone=None, apn="A0007"),
        "unsaved": add(env, "unsaved", zone="X", apn="A0008", saved=True, unsaved_later=True),
        "no_apn": add(env, "no_apn", zone="AE", apn=None),
        "sold": add(env, "sold", zone="AE", apn="A0009", status="sold"),
        "saved_sold": add(env, "saved_sold", zone=None, apn="A0010", status="sold", saved=True),
    }
    mock = FloodMock()
    result = await run(env, mock)
    assert result.outcome == "ok" and result.requests_made == 4 + 1
    # Saved listings go first.
    assert mock.listing_names[:2] == ["A0003", "A0010"] or mock.listing_names[:2] == ["A0010", "A0003"]
    assert sorted(mock.listing_names) == ["A0001", "A0002", "A0003", "A0004", "A0010"]
    lehi = next(r for r in mock.requests if r.url.params["apn"] == "A0004")
    assert dict(lehi.url.params) == {
        "fipsCode": "49049",
        "apn": "A0004",
        "lat": "40.391600",
        "lng": "-111.850800",
    }
    slc = next(r for r in mock.requests if r.url.params["apn"] == "A0001")
    assert slc.url.params["fipsCode"] == "49035"
    # Each call gave one raw record, the flood factor and the floodInfo flood line.
    done = {ids[k] for k in ("ae", "ve", "saved_x", "lehi_a", "saved_sold")}
    raw = q(
        env["dsn"],
        "SELECT external_id, parse_status, entity_id FROM raw.record WHERE source_id = %s",
        env["flood_source"],
    )
    assert {(e, s, i) for e, s, i in raw} == {(f"listing:{i}:floodinfo", "ok", i) for i in done}
    factors = dict(
        q(
            env["dsn"],
            "SELECT listing_id, flood_factor FROM core.listing_context WHERE flood_factor IS NOT NULL",
        )
    )
    assert {k: v for k, v in factors.items() if k in ids.values()} == dict.fromkeys(done, 4)
    est = q(
        env["dsn"],
        "SELECT flood_low, flood_mid, flood_high, flood_source, flood_required FROM core.insurance_estimate "
        "WHERE listing_id = %s",
        ids["ae"],
    )
    assert est == [(507, None, 1088, "floodinfo", True)]
    # A second run finds no listing with no result. It sends no call.
    second = FloodMock()
    again = await run(env, second)
    assert again.outcome == "ok" and second.requests == []


async def test_the_cap_of_200_calls_each_month_stops_the_batch(env: dict[str, Any]) -> None:
    used_before(env, 198)
    add(env, "z1", zone="AE", apn="C0001")
    add(env, "z2", zone="AE", apn="C0002")
    add(env, "z3", zone="AE", apn="C0003")
    add(env, "s1", zone="X", apn="C0004", saved=True)
    mock = FloodMock()
    result = await run(env, mock)
    assert result.outcome == "ok" and len(mock.requests) == 2
    assert mock.listing_names[0] == "C0004"  # The saved listing goes first.
    month = q(
        env["dsn"],
        "SELECT sum(requests_made) FROM jobs.run WHERE source_id = %s",
        env["flood_source"],
    )
    assert month == [(200,)]
    after = FloodMock()
    stopped = await run(env, after)
    assert stopped.outcome == "ok" and after.requests == []


async def test_a_run_limit_and_an_old_month_run(env: dict[str, Any]) -> None:
    # A run of the last month does not count.
    q(
        env["dsn"],
        "INSERT INTO jobs.run (source_id, kind, requested_by, started_at, finished_at, outcome, "
        "requests_made) VALUES (%s, 'enrich', 'pc7-test', now() - interval '40 days', "
        "now() - interval '40 days', 'ok', 200) "
        "RETURNING id",
        env["flood_source"],
    )
    for i in range(3):
        add(env, f"s{i}", zone="X", apn=f"D000{i}", saved=True)
    mock = FloodMock()
    result = await run(env, mock, max_calls=2)
    assert result.outcome == "ok" and len(mock.requests) == 2


async def test_a_404_gives_a_record_with_no_data_and_no_second_call(env: dict[str, Any]) -> None:
    lid = add(env, "nf", zone="AE", apn="E0001")
    mock = FloodMock(statuses={"E0001": 404})
    result = await run(env, mock)
    assert result.outcome == "ok" and len(mock.requests) == 1
    raw = q(
        env["dsn"],
        "SELECT parse_status, parse_error, payload ->> 'error' FROM raw.record WHERE external_id = %s",
        f"listing:{lid}:floodinfo",
    )
    assert raw == [("skipped", "floodinfo_http_404", "http_404")]
    # The estimate keeps the OpenFEMA line (no floodInfo price).
    second = FloodMock()
    await run(env, second)
    assert second.requests == []


async def test_reprocess_sends_0_requests_and_writes_the_flood_factor_again(env: dict[str, Any]) -> None:
    lid = add(env, "rp", zone="AE", apn="F0001")
    mock = FloodMock()
    await run(env, mock)
    q(
        env["dsn"],
        "UPDATE core.listing_context SET flood_factor = NULL WHERE listing_id = %s RETURNING 1",
        lid,
    )
    before = int(q(env["dsn"], "SELECT count(*) FROM jobs.request_log")[0][0])
    result = await run(env, FloodMock(), reprocess=True)
    assert result.outcome == "ok" and result.requests_made == 0
    assert int(q(env["dsn"], "SELECT count(*) FROM jobs.request_log")[0][0]) == before
    assert q(env["dsn"], "SELECT flood_factor FROM core.listing_context WHERE listing_id = %s", lid) == [(4,)]


async def test_the_global_pause_gives_no_call(env: dict[str, Any]) -> None:
    add(env, "gp", zone="AE", apn="G0001")
    q(env["dsn"], "UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause' RETURNING key")
    mock = FloodMock()
    result = await run(env, mock)
    assert result.outcome == "blocked" and mock.requests == []


# ------------------------------------------------------------------------------------------ APN rule


async def test_a_lehi_apn_with_colons_gets_a_call(env: dict[str, Any]) -> None:
    # Utah County shows its serial with colons (research/parcel-gis.md section 5).
    add(env, "lehi_colon", zone="AE", apn="13:023:0112", point=LEHI, county="Utah")
    add(env, "slash", zone="AE", apn="R15/233-00005")
    mock = FloodMock()
    result = await run(env, mock)
    assert result.outcome == "ok"
    assert sorted(mock.listing_names) == ["13:023:0112", "R15/233-00005"]
    lehi = next(r for r in mock.requests if r.url.params["apn"] == "13:023:0112")
    assert lehi.url.params["fipsCode"] == "49049"


async def test_a_refused_apn_first_in_the_order_does_not_use_a_place(env: dict[str, Any]) -> None:
    # The room of the cap is 1 call. The newest zone listing and the newest saved listing have a bad APN.
    used_before(env, 198)
    add(env, "good_zone", zone="AE", apn="H0001")
    add(env, "bad_zone", zone="AE", apn="H#0002")
    add(env, "good_saved", zone="X", apn="H0003", saved=True)
    add(env, "bad_saved", zone="X", apn="H0004;x", saved=True)
    add(env, "long_zone", zone="AE", apn="9" * 41)
    mock = FloodMock()
    result = await run(env, mock)
    assert result.outcome == "ok"
    assert mock.listing_names == ["H0003", "H0001"]
    # A listing with a refused APN has no stored result and never gets a call.
    after = FloodMock()
    await run(env, after)
    assert after.requests == []


# ------------------------------------------------------------------------------------------ busy provider


@pytest.fixture
def schedule(env: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Turn on the schedule insurance.floodinfo with a due time of tomorrow. Restore the row at the end."""
    before = q(
        env["dsn"],
        "SELECT enabled, next_due_at, last_run_at FROM jobs.schedule WHERE kind = %s AND area_id IS NULL",
        fi.SCHEDULE_KIND,
    )
    if not before:
        # Another test of this database removed the row of the migration 0540_pc_7_insurance.sql.
        q(
            env["dsn"],
            "INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled) "
            "VALUES (%s, %s, NULL, '{}', interval '1 day', false) RETURNING id",
            fi.SCHEDULE_KIND,
            fi.PROVIDER_KEY,
        )
    q(
        env["dsn"],
        "UPDATE jobs.schedule SET enabled = true, next_due_at = now() + interval '1 day' "
        "WHERE kind = %s AND area_id IS NULL RETURNING id",
        fi.SCHEDULE_KIND,
    )
    try:
        yield env
    finally:
        if before:
            q(
                env["dsn"],
                "UPDATE jobs.schedule SET enabled = %s, next_due_at = %s, last_run_at = %s "
                "WHERE kind = %s AND area_id IS NULL RETURNING id",
                *before[0],
                fi.SCHEDULE_KIND,
            )
        else:
            q(
                env["dsn"],
                "DELETE FROM jobs.schedule WHERE kind = %s AND area_id IS NULL RETURNING id",
                fi.SCHEDULE_KIND,
            )
        q(env["dsn"], "DELETE FROM jobs.run WHERE requested_by = 'pc7-busy' RETURNING id")


def due_in_minutes(env: dict[str, Any]) -> float:
    row = q(
        env["dsn"],
        "SELECT extract(epoch FROM next_due_at - now()) / 60 FROM jobs.schedule "
        "WHERE kind = %s AND area_id IS NULL",
        fi.SCHEDULE_KIND,
    )
    return float(row[0][0])


async def test_an_open_detail_run_gives_no_call_and_an_early_retry(schedule: dict[str, Any]) -> None:
    env = schedule
    add(env, "busy", zone="AE", apn="J0001")
    open_run = q(
        env["dsn"],
        "INSERT INTO jobs.run (source_id, kind, requested_by) VALUES (%s, 'enrich', 'pc7-busy') RETURNING id",
        env["detail_source"],
    )[0][0]
    mock = FloodMock()
    result = await run(env, mock)
    assert result.outcome == "ok" and mock.requests == []
    # The schedule is due again after the retry delay, not after 1 day.
    assert 0 < due_in_minutes(env) <= fi.BUSY_RETRY_MINUTES + 0.5
    # The detail run ends. The next floodInfo run sends the call and does not move the schedule.
    q(
        env["dsn"],
        "UPDATE jobs.run SET finished_at = now(), outcome = 'ok' WHERE id = %s RETURNING id",
        open_run,
    )
    q(
        env["dsn"],
        "UPDATE jobs.schedule SET next_due_at = now() + interval '1 day' WHERE kind = %s RETURNING id",
        fi.SCHEDULE_KIND,
    )
    result = await run(env, mock)
    assert result.outcome == "ok" and mock.listing_names == ["J0001"]
    assert due_in_minutes(env) > 23 * 60


async def test_a_held_provider_lock_gives_no_call_and_an_early_retry(schedule: dict[str, Any]) -> None:
    env = schedule
    add(env, "locked", zone="AE", apn="K0001")
    mock = FloodMock()
    with psycopg.connect(env["dsn"]) as other:
        other.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROVIDER_LOCK_NS, fi.PROVIDER_KEY))
        result = await run(env, mock)
        other.rollback()
    assert result.outcome == "ok" and mock.requests == []
    assert 0 < due_in_minutes(env) <= fi.BUSY_RETRY_MINUTES + 0.5


async def test_a_busy_provider_does_not_move_a_schedule_that_is_off_or_due_sooner(
    schedule: dict[str, Any],
) -> None:
    env = schedule
    add(env, "off", zone="AE", apn="L0001")
    q(
        env["dsn"],
        "INSERT INTO jobs.run (source_id, kind, requested_by) VALUES (%s, 'enrich', 'pc7-busy') RETURNING id",
        env["detail_source"],
    )
    q(
        env["dsn"],
        "UPDATE jobs.schedule SET next_due_at = now() + interval '5 minutes' WHERE kind = %s RETURNING id",
        fi.SCHEDULE_KIND,
    )
    await run(env, FloodMock())
    assert 4 < due_in_minutes(env) <= 5
    q(
        env["dsn"],
        "UPDATE jobs.schedule SET enabled = false, next_due_at = now() + interval '1 day' "
        "WHERE kind = %s RETURNING id",
        fi.SCHEDULE_KIND,
    )
    await run(env, FloodMock())
    assert due_in_minutes(env) > 23 * 60


def test_the_batch_is_the_daily_schedule_kind() -> None:
    kind = get_schedule_kind("insurance.floodinfo")
    assert kind is not None and kind.connector == "realtyapi-floodinfo"
