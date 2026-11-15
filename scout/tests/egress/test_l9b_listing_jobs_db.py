"""Database tests of the listing job registration (work package L9b).

Acceptance checks (subsystem-listings.md section 11, row L9b):
- listings.refresh, listings.details and listings.openapi_watch exist in jobs.schedule, disabled at install.
  listings.sold_ada does not exist, because test T5 has no result yet.
- A disabled provider starts no job: the scheduler queues no job, and a run sends no request.

Other checks of this package:
- A refresh queues the new listings for details, makes the detail job due and keeps the 04:30 Denver time.
- The worker egress client applies the budget to each run, with the credit limit of the search run.
- The OpenAPI watch costs no credit, sends no key and writes one alert when the file changes.
- The OpenAPI watch uses its own free provider. An error of its GET never pauses or stops realtyapi-redfin,
  and an open OpenAPI run is not a listing run for the detail job (review finding of L9b).

Each run goes through the real framework and the real egress chain with httpx.MockTransport.
No test sends a request to the network. Each run connects as scout_worker.
The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh).
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.connectors.realtyapi_redfin_client import PROVIDER_KEY, SOURCE_SLUG, ApiKey
from scout.connectors.realtyapi_redfin_detail import listing_run_open
from scout.egress.allowlist import EgressDenied
from scout.egress.budget import RunCreditLimitExceeded
from scout.egress.http import EgressHttpClient
from scout.ingest import merge, sinks
from scout.ingest.registry import get_connector
from scout.ingest.runner import RunError, execute_run
from scout.jobs import listings as jobs
from scout.jobs import run_budget
from scout.jobs.queue import make_app
from scout.jobs.run_budget import RunBudgetEgress
from scout.jobs.scheduler import schedule_tick
from tests.connectors.test_realtyapi_redfin import MIDVALE, make_home, page
from tests.egress.test_l5_redfin_db import _seed_areas

MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "0170_l9b_listing_jobs.sql"
FAKE_KEY = "fake-realtyapi-key-L9bdb-" + "3c7e91a0"
DENVER = ZoneInfo("America/Denver")
RING = [[-112.0, 40.55], [-111.75, 40.55], [-111.75, 40.65], [-112.0, 40.65], [-112.0, 40.55]]
OPENAPI = {"openapi": "3.1.0", "info": {"title": "Redfin", "version": "1"}, "paths": {"/detailsbyid": {}}}
OPENAPI_PROVIDER = jobs.OPENAPI_PROVIDER_KEY

L9B_SQL = f"""
DELETE FROM jobs.egress_host;
DELETE FROM ops.setting WHERE key = 'listings.detail_filter';
UPDATE ops.setting SET value = 'false', updated_by = 'l9b-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, pause_reason = NULL
 WHERE key IN ('{PROVIDER_KEY}', '{OPENAPI_PROVIDER}');
UPDATE jobs.search_part SET enabled = false WHERE provider_key = '{PROVIDER_KEY}';
"""

# The listings hold foreign keys to jobs.run and raw.record. The clean step of the worker fixtures
# deletes those tables, so this step deletes the listings first.
L9B_CLEAN_SQL = """
DELETE FROM core.listing
 WHERE created_by IN ('l9b-test', 'connector:realtyapi-redfin')
    OR id IN (SELECT listing_id FROM core.listing_external_id WHERE external_id LIKE '9909%');
DELETE FROM ops.audit_log WHERE actor IN ('connector:realtyapi-redfin', 'l9b-test');
DELETE FROM jobs.search_part WHERE label LIKE 'l9b-test-%';
DELETE FROM jobs.provider_usage;
"""


def _up_part() -> str:
    text = MIGRATION.read_text(encoding="utf-8")
    match = re.search(r"--\s*migrate:up\b(.*?)--\s*migrate:down\b", text, re.S)
    assert match
    return match.group(1)


def apply_l9b_migration(dsn: str) -> None:
    """Apply the up part of the L9b migration again. The worker fixtures delete each schedule row."""
    with psycopg.connect(dsn) as conn:
        conn.execute(_up_part())  # type: ignore[arg-type]


def q(dsn: str, query: str, *args: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(query, args).fetchall()  # type: ignore[arg-type]


def one(dsn: str, query: str, *args: Any) -> Any:
    rows = q(dsn, query, *args)
    assert rows
    return rows[0][0]


@pytest.fixture
def l9b(db: dict[str, str]) -> Iterator[dict[str, Any]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        _seed_areas(conn)
        conn.execute(L9B_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(L9B_SQL)  # type: ignore[arg-type]
        slco = conn.execute("SELECT id FROM core.area WHERE slug = 'ut-salt-lake-county'").fetchone()
        assert slco is not None
    apply_l9b_migration(db["dsn"])
    run_budget.clear_run_limits()
    old = sinks._SINKS.pop("listing", None)
    sinks._SINKS["listing"] = merge.LISTING_SINK
    try:
        yield {**db, "slco": slco[0]}
    finally:
        sinks._SINKS.pop("listing", None)
        if old is not None:
            sinks._SINKS["listing"] = old
        run_budget.clear_run_limits()
        with psycopg.connect(db["dsn"], autocommit=True) as conn:
            conn.execute(L9B_CLEAN_SQL)  # type: ignore[arg-type]


class Recorder:
    """The mock host. handler gives the response of each request. requests keeps each request."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


@asynccontextmanager
async def worker_chain(
    dsn: str, mock: Recorder
) -> AsyncIterator[tuple[AsyncConnectionPool, RunBudgetEgress]]:
    """The egress chain of the worker: RunBudgetEgress -> EgressHttpClient -> httpx.MockTransport."""
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=6, open=False)
    await pool.open(wait=True, timeout=30)
    egress = RunBudgetEgress(pool, EgressHttpClient(pool, transport=httpx.MockTransport(mock)))
    try:
        yield pool, egress
    finally:
        await egress.aclose()
        await pool.close()


def search_handler(*bodies: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    queue = list(bodies)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "redfin.realtyapi.io" and request.url.path.startswith("/search/")
        return httpx.Response(
            200,
            json=queue.pop(0),
            headers={"x-credits-limit": "20000", "x-credits-remaining": str(19000 - len(queue))},
        )

    return handler


def openapi_handler(spec: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "redfin.realtyapi.io" and request.url.path == "/openapi.json"
        return httpx.Response(200, json=spec)

    return handler


def new_run(dsn: str, slug: str = SOURCE_SLUG) -> int:
    source = one(dsn, "SELECT id FROM core.source WHERE slug = %s", slug)
    return int(
        one(
            dsn,
            "INSERT INTO jobs.run (source_id, kind, requested_by) "
            "VALUES (%s, 'pull', 'l9b-test') RETURNING id",
            source,
        )
    )


def provider_state(dsn: str, key: str) -> tuple[Any, ...]:
    rows = q(
        dsn, "SELECT enabled, paused_until IS NOT NULL, block_count FROM jobs.provider WHERE key = %s", key
    )
    assert len(rows) == 1
    return rows[0]


def usage(dsn: str, key: str) -> tuple[int, int]:
    """Return (requests, credits) of the provider in jobs.provider_usage."""
    rows = q(
        dsn,
        "SELECT coalesce(sum(requests), 0), coalesce(sum(credits), 0) FROM jobs.provider_usage "
        "WHERE provider_key = %s",
        key,
    )
    return int(rows[0][0]), int(rows[0][1])


def schedule(dsn: str) -> dict[str, dict[str, Any]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        cur.execute("SELECT * FROM jobs.schedule ORDER BY kind")
        return {row["kind"]: row for row in cur.fetchall()}


# ------------------------------------------------------------------------------------------ install state


def test_the_listing_jobs_exist_in_jobs_schedule_and_are_off_at_install(l9b: dict[str, Any]) -> None:
    rows = schedule(l9b["dsn"])
    assert set(rows) == {"listings.refresh", "listings.details", "listings.openapi_watch"}
    assert "listings.sold_ada" not in rows
    for job in jobs.LISTING_JOBS:
        row = rows[job.kind]
        assert row["enabled"] is False
        assert row["next_due_at"] is None and row["last_run_at"] is None
        assert row["provider_key"] == job.provider_key and row["area_id"] is None
        assert row["run_interval"] == job.run_interval
        assert row["params"] == dict(job.params)
    source = q(
        l9b["dsn"],
        "SELECT kind, provider_key, storage_rule FROM core.source WHERE slug = %s",
        jobs.OPENAPI_SOURCE_SLUG,
    )
    assert source == [("api", OPENAPI_PROVIDER, "store")]
    assert rows["listings.openapi_watch"]["provider_key"] == OPENAPI_PROVIDER
    assert (
        rows["listings.refresh"]["provider_key"] == rows["listings.details"]["provider_key"] == PROVIDER_KEY
    )


def test_the_openapi_provider_is_free_and_off_at_install(l9b: dict[str, Any]) -> None:
    """Apply the up part to a database with no L9b rows. Then read the provider row. Roll back at the end."""
    with psycopg.connect(l9b["dsn"]) as conn:
        conn.execute("DELETE FROM jobs.schedule WHERE provider_key = %s", (OPENAPI_PROVIDER,))
        conn.execute("DELETE FROM core.source WHERE slug = %s", (jobs.OPENAPI_SOURCE_SLUG,))
        conn.execute("DELETE FROM jobs.provider WHERE key = %s", (OPENAPI_PROVIDER,))
        conn.execute(_up_part())  # type: ignore[arg-type]
        row = conn.execute(
            """
            SELECT enabled, billing_mode, egress_class, hosts, path_prefixes, credit_price_usd,
                   monthly_cap_usd, cost_per_request_usd, paused_until
              FROM jobs.provider WHERE key = %s
            """,
            (OPENAPI_PROVIDER,),
        ).fetchone()
        conn.rollback()
    assert row == (
        False,
        "free",
        "licensed_api",
        ["redfin.realtyapi.io"],
        ["/openapi.json"],
        None,
        None,
        0,
        None,
    )


def test_the_migration_is_idempotent_and_keeps_owner_changes(l9b: dict[str, Any]) -> None:
    with psycopg.connect(l9b["dsn"], autocommit=True) as conn:
        conn.execute("UPDATE jobs.schedule SET enabled = true WHERE kind = 'listings.details'")
    apply_l9b_migration(l9b["dsn"])
    rows = schedule(l9b["dsn"])
    assert len(rows) == 3
    assert rows["listings.details"]["enabled"] is True
    assert one(l9b["dsn"], "SELECT count(*) FROM core.source WHERE slug = %s", jobs.OPENAPI_SOURCE_SLUG) == 1


# ------------------------------------------------------------------------------------------ disabled provider


async def _tick(worker_dsn: str) -> Any:
    pool = AsyncConnectionPool(worker_dsn, kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    app = make_app(worker_dsn)
    try:
        async with app.open_async():
            return await schedule_tick(pool, app)
    finally:
        await pool.close()


async def test_a_disabled_provider_starts_no_job(l9b: dict[str, Any]) -> None:
    dsn = l9b["dsn"]
    keys = (PROVIDER_KEY, OPENAPI_PROVIDER)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("UPDATE jobs.schedule SET enabled = true, next_due_at = NULL")
        conn.execute("UPDATE jobs.provider SET enabled = false WHERE key = ANY(%s)", (list(keys),))
    ids = {kind: row["id"] for kind, row in schedule(dsn).items()}

    tick = await _tick(l9b["worker"])
    assert tick.queued == []
    assert tick.skipped == {sid: "ProviderDisabled" for sid in ids.values()}
    assert one(dsn, "SELECT count(*) FROM jobs.procrastinate_jobs") == 0
    # The rows stay due. The scheduler checks them again at the next tick.
    assert all(row["next_due_at"] is None for row in schedule(dsn).values())

    # A run that starts in another way (for example a manual run) sends no request.
    mock = Recorder(lambda request: httpx.Response(500))
    async with worker_chain(l9b["worker"], mock) as (pool, egress):
        for job in jobs.LISTING_JOBS:
            result = await execute_run(pool, get_connector(job.connector), egress=egress)
            assert (result.outcome, result.requests_made) == ("blocked", 0), job.kind
    assert mock.requests == []
    assert one(dsn, "SELECT count(*) FROM jobs.request_log") == 0
    assert one(dsn, "SELECT count(*) FROM raw.record") == 0

    # Control: with the providers on, the same tick queues one job for each row.
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("UPDATE jobs.provider SET enabled = true WHERE key = ANY(%s)", (list(keys),))
    tick = await _tick(l9b["worker"])
    assert sorted(tick.queued) == sorted(ids.values())
    tasks = q(dsn, "SELECT args->>'connector' FROM jobs.procrastinate_jobs ORDER BY id")
    assert sorted(t[0] for t in tasks) == sorted(job.connector for job in jobs.LISTING_JOBS)


async def test_each_provider_gates_only_its_own_jobs(l9b: dict[str, Any]) -> None:
    """The paid jobs and the OpenAPI watch have separate providers. One provider off stops only its jobs."""
    dsn = l9b["dsn"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("UPDATE jobs.schedule SET enabled = true, next_due_at = NULL")
        conn.execute("UPDATE jobs.provider SET enabled = false WHERE key = %s", (PROVIDER_KEY,))
    ids = {kind: row["id"] for kind, row in schedule(dsn).items()}
    tick = await _tick(l9b["worker"])
    assert tick.queued == [ids["listings.openapi_watch"]]
    assert tick.skipped == {
        ids["listings.refresh"]: "ProviderDisabled",
        ids["listings.details"]: "ProviderDisabled",
    }

    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DELETE FROM jobs.procrastinate_jobs")
        conn.execute("UPDATE jobs.schedule SET next_due_at = NULL, last_run_at = NULL")
        conn.execute("UPDATE jobs.provider SET enabled = true WHERE key = %s", (PROVIDER_KEY,))
        conn.execute("UPDATE jobs.provider SET enabled = false WHERE key = %s", (OPENAPI_PROVIDER,))
    tick = await _tick(l9b["worker"])
    assert sorted(tick.queued) == sorted([ids["listings.refresh"], ids["listings.details"]])
    assert tick.skipped == {ids["listings.openapi_watch"]: "ProviderDisabled"}


async def test_the_rows_of_the_install_start_no_job(l9b: dict[str, Any]) -> None:
    """The provider is on, but each schedule row is off (install state). The scheduler queues nothing."""
    tick = await _tick(l9b["worker"])
    assert tick.queued == [] and tick.skipped == {}
    assert one(l9b["dsn"], "SELECT count(*) FROM jobs.procrastinate_jobs") == 0


# ------------------------------------------------------------------------------------------ refresh end step


def add_part(l9b: dict[str, Any]) -> None:
    with psycopg.connect(l9b["dsn"], autocommit=True) as conn:
        conn.execute(
            "INSERT INTO jobs.search_part (provider_key, area_id, kind, query, label) "
            "VALUES (%s, %s, 'polygon', %s, 'l9b-test-a')",
            (PROVIDER_KEY, l9b["slco"], Jsonb({"polygon": RING})),
        )


async def test_a_refresh_queues_details_and_keeps_the_daily_time(l9b: dict[str, Any]) -> None:
    dsn = l9b["dsn"]
    add_part(l9b)
    before = datetime.now(UTC)
    body = page(
        make_home("990900001", at=MIDVALE),
        make_home("990900002", at=MIDVALE),
        make_home("990900003", at=MIDVALE, listing_type=5),
    )
    mock = Recorder(search_handler(body))
    connector = jobs.ListingsRefreshConnector(api_key=ApiKey(FAKE_KEY))
    async with worker_chain(l9b["worker"], mock) as (pool, egress):
        result = await execute_run(pool, connector, egress=egress)
    assert (result.outcome, result.requests_made) == ("ok", 1)
    assert run_budget.run_credit_limit(result.run_id) == 4  # 1 part x 1.5, plus 2, rounded up.

    rows = dict(
        q(
            dsn,
            """
            SELECT x.external_id, l.detail_state FROM core.listing l
              JOIN core.listing_external_id x ON x.listing_id = l.id AND x.scheme = 'redfin'
             WHERE x.external_id LIKE %s
            """,
            "9909%",
        )
    )
    assert rows == {"990900001": "queued", "990900002": "queued", "990900003": "skipped"}
    assert connector.detail_queue is not None and connector.detail_queue.queued == 2

    after = datetime.now(UTC)
    rows_now = schedule(dsn)
    details_due = rows_now["listings.details"]["next_due_at"]
    assert details_due is not None and before - timedelta(seconds=5) <= details_due <= after
    refresh_due = rows_now["listings.refresh"]["next_due_at"]
    assert refresh_due == connector.next_refresh
    assert refresh_due.astimezone(DENVER).time() == time(4, 30)
    assert before < refresh_due <= after + timedelta(days=1)
    # The run used one credit through the budget layer of the worker.
    assert (
        one(
            dsn,
            "SELECT coalesce(sum(credits), 0) FROM jobs.provider_usage WHERE provider_key = %s",
            PROVIDER_KEY,
        )
        == 1
    )


async def test_a_refresh_with_no_new_listing_does_not_move_the_detail_job(l9b: dict[str, Any]) -> None:
    dsn = l9b["dsn"]
    add_part(l9b)
    later = datetime.now(UTC) + timedelta(minutes=40)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("UPDATE jobs.schedule SET next_due_at = %s WHERE kind = 'listings.details'", (later,))
    mock = Recorder(search_handler(page(make_home("990900011", at=MIDVALE, listing_type=5))))
    async with worker_chain(l9b["worker"], mock) as (pool, egress):
        result = await execute_run(
            pool, jobs.ListingsRefreshConnector(api_key=ApiKey(FAKE_KEY)), egress=egress
        )
    assert result.outcome == "ok"
    assert schedule(dsn)["listings.details"]["next_due_at"] == later


class FailingSink:
    async def apply(self, *args: Any) -> Any:
        raise RuntimeError("The test sink fails.")


async def test_a_failed_refresh_keeps_no_schedule_change(l9b: dict[str, Any]) -> None:
    dsn = l9b["dsn"]
    add_part(l9b)
    sinks._SINKS["listing"] = FailingSink()  # type: ignore[assignment]
    mock = Recorder(search_handler(page(make_home("990900021", at=MIDVALE))))
    async with worker_chain(l9b["worker"], mock) as (pool, egress):
        with pytest.raises(RunError):
            await execute_run(pool, jobs.ListingsRefreshConnector(api_key=ApiKey(FAKE_KEY)), egress=egress)
    assert len(mock.requests) == 1
    rows = schedule(dsn)
    assert rows["listings.refresh"]["next_due_at"] is None
    assert rows["listings.details"]["next_due_at"] is None


# ------------------------------------------------------------------------------------------ run budget


async def test_the_worker_egress_applies_the_run_credit_limit(l9b: dict[str, Any]) -> None:
    dsn = l9b["dsn"]
    run_a, run_b = new_run(dsn), new_run(dsn)
    run_budget.set_run_credit_limit(run_a, 2)
    mock = Recorder(lambda request: httpx.Response(200, json={}))
    url = "https://redfin.realtyapi.io/search/bylocation"
    async with worker_chain(l9b["worker"], mock) as (_pool, egress):
        for _ in range(2):
            await egress.request("GET", url, provider_key=PROVIDER_KEY, run_id=run_a)
        with pytest.raises(RunCreditLimitExceeded):
            await egress.request("GET", url, provider_key=PROVIDER_KEY, run_id=run_a)
        # Another run has its own count and no limit.
        for _ in range(3):
            await egress.request("GET", url, provider_key=PROVIDER_KEY, run_id=run_b)
        assert egress.run_client(run_a).run_credits == 2
        assert egress.run_client(run_b).run_credits == 3
    assert len(mock.requests) == 5
    assert one(dsn, "SELECT sum(credits) FROM jobs.provider_usage WHERE provider_key = %s", PROVIDER_KEY) == 5


async def test_the_budget_refuses_a_run_request_at_the_cap(l9b: dict[str, Any]) -> None:
    """The worker egress client reserves credits. A cap of 0 credits refuses the request before it leaves."""
    dsn = l9b["dsn"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE jobs.provider SET billing_mode = 'credits', credit_price_usd = 0.005, "
            "monthly_cap_usd = 0 WHERE key = %s",
            (PROVIDER_KEY,),
        )
    run_id = new_run(dsn)
    mock = Recorder(lambda request: httpx.Response(200, json={}))
    async with worker_chain(l9b["worker"], mock) as (_pool, egress):
        from scout.egress.budget import BudgetExceeded

        with pytest.raises(BudgetExceeded):
            await egress.request(
                "GET",
                "https://redfin.realtyapi.io/search/bylocation",
                provider_key=PROVIDER_KEY,
                run_id=run_id,
            )
    assert mock.requests == []
    assert q(dsn, "SELECT outcome FROM jobs.request_log WHERE run_id = %s", run_id) == [("budget",)]


async def test_the_openapi_file_counts_only_in_its_own_provider(l9b: dict[str, Any]) -> None:
    """The run budget has no free-request exception. The free provider counts its own requests.

    The counter of realtyapi-redfin counts no request of the OpenAPI file.
    """
    dsn = l9b["dsn"]
    run_id = new_run(dsn, jobs.OPENAPI_SOURCE_SLUG)
    mock = Recorder(lambda request: httpx.Response(200, json=OPENAPI))
    async with worker_chain(l9b["worker"], mock) as (_pool, egress):
        await egress.request("GET", jobs.OPENAPI_URL, provider_key=OPENAPI_PROVIDER, run_id=run_id)
        # A free provider is not paid. The money guard lets a request with no run id pass.
        await egress.request("GET", jobs.OPENAPI_URL, provider_key=OPENAPI_PROVIDER, run_id=None)
    assert len(mock.requests) == 2
    assert usage(dsn, OPENAPI_PROVIDER)[0] == 1
    assert one(dsn, "SELECT coalesce(sum(cost_usd), 0) FROM jobs.provider_usage") == 0
    assert usage(dsn, PROVIDER_KEY) == (0, 0)
    # The egress client writes a ledger row for each request.
    assert q(dsn, "SELECT provider_key, outcome FROM jobs.request_log ORDER BY id") == [
        (OPENAPI_PROVIDER, "ok"),
        (OPENAPI_PROVIDER, "ok"),
    ]


async def test_the_openapi_provider_allows_only_the_openapi_file(l9b: dict[str, Any]) -> None:
    """The path prefix of the free provider refuses each paid endpoint. No credit can leave through it."""
    dsn = l9b["dsn"]
    run_id = new_run(dsn, jobs.OPENAPI_SOURCE_SLUG)
    mock = Recorder(lambda request: httpx.Response(200, json={}))
    async with worker_chain(l9b["worker"], mock) as (_pool, egress):
        for url in (
            "https://redfin.realtyapi.io/search/bylocation",
            "https://redfin.realtyapi.io/detailsbyid",
            "https://realtor.realtyapi.io/openapi.json",
        ):
            with pytest.raises(EgressDenied):
                await egress.request("GET", url, provider_key=OPENAPI_PROVIDER, run_id=run_id)
    assert mock.requests == []


# ------------------------------------------------------------------------------------------ OpenAPI watch


async def test_the_openapi_watch_alerts_only_on_a_change(l9b: dict[str, Any]) -> None:
    dsn = l9b["dsn"]
    changed = {**OPENAPI, "paths": {"/detailsbyid": {}, "/search/bypolygon": {}}}
    results: list[str | None] = []
    sent: list[httpx.Request] = []
    for spec in (OPENAPI, OPENAPI, changed):
        mock = Recorder(openapi_handler(spec))
        connector = jobs.OpenApiWatchConnector()
        async with worker_chain(l9b["worker"], mock) as (pool, egress):
            result = await execute_run(pool, connector, egress=egress)
        assert (result.outcome, result.requests_made) == ("ok", 1)
        results.append(connector.result)
        sent.extend(mock.requests)
    assert results == ["baseline", "same", "changed"]
    assert all("x-realtyapi-key" not in r.headers for r in sent)
    assert [str(r.url) for r in sent] == [jobs.OPENAPI_URL] * 3

    source = one(dsn, "SELECT id FROM core.source WHERE slug = %s", jobs.OPENAPI_SOURCE_SLUG)
    assert one(dsn, "SELECT count(*) FROM raw.record WHERE source_id = %s", source) == 2
    notes = q(
        dsn, "SELECT kind, severity, link FROM ops.notification WHERE kind = %s", jobs.OPENAPI_ALERT_KIND
    )
    assert notes == [(jobs.OPENAPI_ALERT_KIND, "alert", "/jobs")]
    # The file costs no credit. The counter of realtyapi-redfin counts no request of the watch.
    assert usage(dsn, PROVIDER_KEY) == (0, 0)
    assert usage(dsn, OPENAPI_PROVIDER)[0] == 3
    assert q(
        dsn,
        "SELECT provider_key, count(*) FROM jobs.request_log WHERE host = 'redfin.realtyapi.io' GROUP BY 1",
    ) == [(OPENAPI_PROVIDER, 3)]


@pytest.mark.parametrize(("status", "openapi_paused"), [(401, False), (403, True), (429, True), (503, False)])
async def test_an_openapi_error_never_stops_the_paid_provider(
    l9b: dict[str, Any], status: int, openapi_paused: bool
) -> None:
    """Review finding of L9b: an error of the free GET must not pause or stop realtyapi-redfin.

    The W-01 block rule pauses only the provider openapi-realtyapi at HTTP 403 or 429.
    """
    dsn = l9b["dsn"]
    # Other tests can leave provider events. The test counts only the new events.
    events_sql = "SELECT count(*) FROM jobs.provider_event WHERE provider_key = %s"
    events_before = one(dsn, events_sql, PROVIDER_KEY)
    mock = Recorder(lambda request: httpx.Response(status, json={"message": "no"}))
    async with worker_chain(l9b["worker"], mock) as (pool, egress):
        try:
            result = await execute_run(pool, jobs.OpenApiWatchConnector(), egress=egress)
            outcome = result.outcome
        except RunError:
            outcome = "error"
    assert outcome != "ok"
    assert len(mock.requests) == 1
    assert provider_state(dsn, PROVIDER_KEY) == (True, False, 0)
    assert provider_state(dsn, OPENAPI_PROVIDER) == (True, openapi_paused, 1 if openapi_paused else 0)
    assert one(dsn, events_sql, PROVIDER_KEY) == events_before
    assert usage(dsn, PROVIDER_KEY) == (0, 0)


async def test_an_open_openapi_run_is_not_a_listing_run(l9b: dict[str, Any]) -> None:
    """The detail job waits for an open run of realtyapi-redfin. An open OpenAPI run does not count."""
    dsn = l9b["dsn"]
    detail_run = new_run(dsn)
    new_run(dsn, jobs.OPENAPI_SOURCE_SLUG)
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        assert await listing_run_open(conn, detail_run) is False
    new_run(dsn)
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        assert await listing_run_open(conn, detail_run) is True
