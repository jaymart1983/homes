"""Money and rate guards of the mortgage rate providers and the rate job (migration 1370).

The tests run only with SCOUT_TEST_PG_URL (scout/ops/ci/egress.sh). Each request goes to an httpx
MockTransport. No test sends a request to the network.

Checks:
- The provider rows cfpb-rates and freddie-pmms: off after install, class open_data, exact host and path
  prefix, a gap of 5 s and a daily request budget. They are free, so the no-run money guard does not apply
  to them.
- The egress client refuses another path or host of the providers before DNS. A disabled provider sends
  nothing.
- The daily_request_budget of the provider row refuses the request after the budget (BudgetedClient).
- The job cap mortgage.rates_daily_cap stops the job before the provider budget.
- The job stores the CFPB median. With a CFPB failure it falls back to the PMMS file.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.core import mortgage_rates as mr
from scout.egress.allowlist import EgressDenied
from scout.egress.budget import BudgetedClient, BudgetExceeded
from scout.egress.http import _PAID_SQL, PAID_KEY_PREFIX, EgressHttpClient
from scout.ingest.provider_state import ProviderDisabled
from scout.jobs import mortgage_rates as job

MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "1370_mortgage.sql"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "mortgage"
TODAY = date(2026, 11, 18)

SETUP_SQL = """
DELETE FROM jobs.egress_host;
DELETE FROM jobs.provider_usage;
DELETE FROM core.mortgage_rate;
UPDATE ops.setting SET value = 'false' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, block_count = 0,
       daily_request_budget = 24
 WHERE key IN ('cfpb-rates', 'freddie-pmms');
INSERT INTO ops.setting (key, value, updated_by) VALUES ('mortgage.rates_daily_cap', '6', 'test')
  ON CONFLICT (key) DO UPDATE SET value = '6';
UPDATE jobs.run r SET started_at = now() - interval '3 days' FROM core.source s
 WHERE r.source_id = s.id AND s.slug = 'mortgage-rates';
"""


@pytest.fixture
def rates_db(db: dict[str, str]) -> dict[str, str]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(SETUP_SQL)  # type: ignore[arg-type]
    return db


def _up() -> str:
    return MIGRATION.read_text(encoding="utf-8").split("-- migrate:down", 1)[0]


@asynccontextmanager
async def egress(dsn: str, handler: Callable[[httpx.Request], httpx.Response]) -> AsyncIterator[Any]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    client = EgressHttpClient(pool, transport=httpx.MockTransport(handler))
    try:
        yield pool, client
    finally:
        await client.aclose()
        await pool.close()


def test_migration_rows_are_off_free_and_narrow() -> None:
    up = _up()
    assert re.search(
        r"\('cfpb-rates', '[^']+', false, 'open_data',\s+ARRAY\['www.consumerfinance.gov'\], "
        r"ARRAY\['/oah-api/rates/rate-checker'\], 5000, 24\)",
        up,
    )
    assert re.search(
        r"\('freddie-pmms', '[^']+', false, 'open_data',\s+ARRAY\['www.freddiemac.com'\], "
        r"ARRAY\['/pmms/docs/PMMS_history.csv'\], 5000, 4\)",
        up,
    )
    assert "billing_mode" not in up and "cost_per_request_usd" not in up
    assert "('mortgage.rates_daily_cap', '6'::jsonb" in up


def test_providers_are_not_paid(rates_db: dict[str, str], superuser: psycopg.Connection) -> None:
    for key in (mr.CFPB_PROVIDER, mr.PMMS_PROVIDER):
        assert not key.startswith(PAID_KEY_PREFIX)
        row = superuser.execute(_PAID_SQL, (PAID_KEY_PREFIX, key)).fetchone()
        assert row == (False,), key
        hosts = superuser.execute(
            "SELECT egress_class, hosts FROM jobs.provider WHERE key = %s", (key,)
        ).fetchone()
        assert hosts is not None and hosts[0] == "open_data" and len(hosts[1]) == 1


async def test_egress_refuses_other_paths_hosts_and_a_disabled_provider(
    rates_db: dict[str, str], superuser: psycopg.Connection
) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(200, json={"data": {"6.5": 1}})

    async with egress(rates_db["worker"], handler) as (_, client):
        for url in (
            "https://www.consumerfinance.gov/owning-a-home/",
            "https://www.consumerfinance.gov/oah-api/county/",
            "https://api.consumerfinance.gov/oah-api/rates/rate-checker/",
        ):
            with pytest.raises(EgressDenied):
                await client.request("GET", url, provider_key=mr.CFPB_PROVIDER)
        with pytest.raises(EgressDenied):
            await client.request("GET", "https://www.freddiemac.com/pmms/", provider_key=mr.PMMS_PROVIDER)
        assert sent == []
        r = await client.request("GET", mr.CFPB_URL, provider_key=mr.CFPB_PROVIDER, params=[("state", "UT")])
        assert r.status_code == 200 and len(sent) == 1
        superuser.execute("UPDATE jobs.provider SET enabled = false WHERE key = %s", (mr.CFPB_PROVIDER,))
        with pytest.raises(ProviderDisabled):
            await client.request("GET", mr.CFPB_URL, provider_key=mr.CFPB_PROVIDER)
        assert len(sent) == 1


async def test_daily_request_budget_refuses_the_next_request(
    rates_db: dict[str, str], superuser: psycopg.Connection
) -> None:
    superuser.execute("UPDATE jobs.provider SET daily_request_budget = 2 WHERE key = %s", (mr.CFPB_PROVIDER,))
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        return httpx.Response(200, json={"data": {"6.5": 1}})

    async with egress(rates_db["worker"], handler) as (pool, inner):
        client = BudgetedClient(pool, inner)
        for _ in range(2):
            await client.request("GET", mr.CFPB_URL, provider_key=mr.CFPB_PROVIDER, run_id=None)
        with pytest.raises(BudgetExceeded) as info:
            await client.request("GET", mr.CFPB_URL, provider_key=mr.CFPB_PROVIDER, run_id=None)
        assert info.value.limit == "daily_requests"
    assert len(sent) == 2


async def _run(
    dsn: str, handler: Callable[[httpx.Request], httpx.Response]
) -> tuple[job.JobResult, list[dict]]:
    async with egress(dsn, handler) as (pool, client):
        async with pool.connection() as conn:
            run_id = await job._start_run(conn)
        res = await job.run_job(pool, job.gated_factory(pool, client, run_id), run_id=run_id, today=TODAY)
        await job._finish(pool, res, "ok")
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT source, query_key, loan_type, term_years, median_rate::float FROM core.mortgage_rate"
                " ORDER BY source, query_key"
            )
            rows = [
                dict(zip(("source", "key", "type", "term", "rate"), r, strict=True))
                for r in await cur.fetchall()
            ]
    return res, rows


async def test_job_stores_the_cfpb_median(rates_db: dict[str, str]) -> None:
    paths: list[str] = []
    body = (FIXTURES / "cfpb_rate_checker.json").read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.host)
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    res, rows = await _run(rates_db["worker"], handler)
    assert res.sent == 2 and res.stored == 2 and res.errors == []
    assert paths == ["www.consumerfinance.gov", "www.consumerfinance.gov"]
    assert rows == [
        {
            "source": "cfpb",
            "key": "cfpb:conventional:30:740:80",
            "type": "conventional",
            "term": 30,
            "rate": 6.5,
        },
        {"source": "cfpb", "key": "cfpb:jumbo:30:740:80", "type": "jumbo", "term": 30, "rate": 6.5},
    ]


async def test_job_falls_back_to_pmms_after_a_cfpb_404(rates_db: dict[str, str]) -> None:
    hosts: list[str] = []
    csv = (FIXTURES / "PMMS_history_tail.csv").read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "www.consumerfinance.gov":
            return httpx.Response(404, text="<!DOCTYPE html><html>Not found</html>")
        return httpx.Response(200, content=csv, headers={"content-type": "text/csv"})

    res, rows = await _run(rates_db["worker"], handler)
    # One CFPB failure stops CFPB for the run. One PMMS request follows.
    assert hosts == ["www.consumerfinance.gov", "www.freddiemac.com"]
    assert res.errors == ["cfpb: RateSourceError"]
    assert rows == [
        {"source": "pmms", "key": "pmms:15", "type": "any", "term": 15, "rate": 6.45},
        {"source": "pmms", "key": "pmms:30", "type": "any", "term": 30, "rate": 7.11},
    ]


async def test_job_cap_stops_before_the_provider_budget(
    rates_db: dict[str, str], superuser: psycopg.Connection
) -> None:
    superuser.execute("UPDATE ops.setting SET value = '1' WHERE key = 'mortgage.rates_daily_cap'")
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(200, content=(FIXTURES / "cfpb_rate_checker.json").read_bytes())

    res, _ = await _run(rates_db["worker"], handler)
    assert hosts == ["www.consumerfinance.gov"] and res.sent == 1
    # The run counted its request. A second run in the same 24 hours sends nothing.
    res, _ = await _run(rates_db["worker"], handler)
    assert res.sent == 0 and hosts == ["www.consumerfinance.gov"]


async def test_tick_queues_only_when_due_and_a_provider_is_on(
    rates_db: dict[str, str], superuser: psycopg.Connection
) -> None:
    pool = AsyncConnectionPool(
        rates_db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=2, open=False
    )
    await pool.open(wait=True)
    try:
        superuser.execute("DELETE FROM jobs.procrastinate_jobs WHERE task_name = %s", (job.TASK,))
        superuser.execute(
            "UPDATE jobs.provider SET enabled = false WHERE key IN ('cfpb-rates', 'freddie-pmms')"
        )
        assert await job.tick(pool) is False
        superuser.execute("UPDATE jobs.provider SET enabled = true WHERE key = 'freddie-pmms'")
        assert await job.tick(pool) is True
        assert await job.tick(pool) is False  # A queued run waits.
        superuser.execute("DELETE FROM jobs.procrastinate_jobs WHERE task_name = %s", (job.TASK,))
        async with pool.connection() as conn:
            await job._start_run(conn)
        assert await job.tick(pool) is False  # The last run started now. The interval is 24 hours.
    finally:
        await pool.close()


def test_settings_bounds() -> None:
    s = job.settings_from({job.SETTING_DAILY_CAP: 500, job.SETTING_INTERVAL: 1})
    assert s == job.JobSettings(interval_hours=24, daily_cap=6)
    assert job.settings_from({job.SETTING_DAILY_CAP: 0, job.SETTING_INTERVAL: 6}).daily_cap == 0
