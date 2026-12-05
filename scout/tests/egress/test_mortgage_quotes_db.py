"""Money and rate guards of the "Get rates" sources (migration 1372, scout.jobs.mortgage_rates.run_quotes).

The tests run only with SCOUT_TEST_PG_URL (scout/ops/ci/egress.sh). Each request goes to an httpx
MockTransport.
No test sends a request to the network.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx
import psycopg
import pytest

from scout.core import mortgage_quotes as mq
from scout.egress.allowlist import EgressDenied
from scout.egress.http import _PAID_SQL, PAID_KEY_PREFIX
from scout.jobs import mortgage_rates as job
from tests.egress.test_mortgage_rates_db import egress

MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "1372_mortgage_quotes.sql"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "mortgage"
TODAY = date(2026, 11, 18)
PROVIDERS = ("macu-rates", "pennymac-rates", "afcu-rates", "fred-api", "freddie-pmms")

SETUP_SQL = """
DELETE FROM jobs.egress_host;
DELETE FROM jobs.provider_usage;
DELETE FROM core.mortgage_quote;
DELETE FROM core.mortgage_quote_source;
DELETE FROM core.mortgage_rate;
UPDATE ops.setting SET value = 'false' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, block_count = 0,
       daily_request_budget = 12
 WHERE key IN ('macu-rates', 'pennymac-rates', 'afcu-rates', 'fred-api', 'freddie-pmms');
"""


@pytest.fixture
def quotes_db(db: dict[str, str]) -> dict[str, str]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(SETUP_SQL)  # type: ignore[arg-type]
    return db


def test_migration_rows_are_off_and_narrow() -> None:
    up = MIGRATION.read_text(encoding="utf-8").split("-- migrate:down", 1)[0]
    for key, host, path in (
        ("macu-rates", "www.macu.com", "/rates/home"),
        ("pennymac-rates", "www.pennymac.com", "/conventional-home-loans"),
        ("afcu-rates", "www.americafirst.com", "/rates/loan-rates.html"),
        ("fred-api", "api.stlouisfed.org", "/fred/series/observations"),
    ):
        assert re.search(
            rf"\('{key}', '[^']+', false, 'open_data',\s+"
            rf"ARRAY\['{re.escape(host)}'\], ARRAY\['{re.escape(path)}'\]",
            up,
        ), key
    assert "billing_mode" not in up


def test_providers_are_free(quotes_db: dict[str, str], superuser: psycopg.Connection) -> None:
    for key in PROVIDERS:
        assert not key.startswith(PAID_KEY_PREFIX)
        assert superuser.execute(_PAID_SQL, (PAID_KEY_PREFIX, key)).fetchone() == (False,), key


async def test_egress_refuses_other_paths_and_hosts(quotes_db: dict[str, str]) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(200, text="ok")

    async with egress(quotes_db["worker"], handler) as (_, client):
        for url, key in (
            ("https://www.macu.com/loans", "macu-rates"),
            ("https://macu.com/rates/home", "macu-rates"),
            ("https://www.pennymac.com/login", "pennymac-rates"),
            ("https://www.americafirst.com/rates/other.html", "afcu-rates"),
            ("https://api.stlouisfed.org/fred/series", "fred-api"),
            ("https://www.zillow.com/rates/home", "macu-rates"),
        ):
            with pytest.raises(EgressDenied):
                await client.request("GET", url, provider_key=key)
    assert sent == []


def _handler(
    calls: list[httpx.Request], *, pennymac_status: int = 200
) -> Callable[[httpx.Request], httpx.Response]:
    pages = {
        "www.macu.com": (FIXTURES / "macu_rates_home.html").read_text(encoding="utf-8"),
        "www.pennymac.com": (FIXTURES / "pennymac_conventional.html").read_text(encoding="utf-8"),
        "www.americafirst.com": (FIXTURES / "afcu_loan_rates.html").read_text(encoding="utf-8"),
        "api.stlouisfed.org": (FIXTURES / "fred_observations.json").read_text(encoding="utf-8"),
        "www.freddiemac.com": (FIXTURES / "PMMS_history_tail.csv").read_text(encoding="utf-8"),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        host = request.url.host
        if host == "www.pennymac.com" and pennymac_status != 200:
            return httpx.Response(pennymac_status, text="no")
        return httpx.Response(200, text=pages[host])

    return handler


async def _run(
    dsn: str, handler: Callable[[httpx.Request], httpx.Response], env: dict[str, str]
) -> dict[str, str]:
    async with egress(dsn, handler) as (pool, client):
        async with pool.connection() as conn:
            run_id = await job._start_run(conn, requested_by=job.QUOTES_REQUESTED_BY)
        return await job.run_quotes(pool, job.gated_factory(pool, client, run_id), today=TODAY, env=env)


async def test_get_rates_stores_each_source_and_fred_needs_a_key(
    quotes_db: dict[str, str], superuser: psycopg.Connection
) -> None:
    calls: list[httpx.Request] = []
    out = await _run(quotes_db["worker"], _handler(calls, pennymac_status=500), {})
    assert out == {"macu": "ok", "pennymac": "error", "afcu": "ok", "fred": "needs_key", "pmms": "ok"}
    assert [r.url.host for r in calls] == [
        "www.macu.com",
        "www.pennymac.com",
        "www.americafirst.com",
        "www.freddiemac.com",
    ]
    rows = superuser.execute(
        "SELECT source, count(*) FROM core.mortgage_quote GROUP BY source ORDER BY source"
    ).fetchall()
    assert [r[0] for r in rows] == ["afcu", "macu", "pmms"]
    status = dict(superuser.execute("SELECT source, outcome FROM core.mortgage_quote_source").fetchall())
    assert status == {"macu": "ok", "pennymac": "error", "afcu": "ok", "fred": "needs_key", "pmms": "ok"}


async def test_fred_with_a_key_sends_the_series_of_our_band(
    quotes_db: dict[str, str], superuser: psycopg.Connection
) -> None:
    superuser.execute(
        "UPDATE jobs.provider SET enabled = false WHERE key IN ('macu-rates', 'pennymac-rates', 'afcu-rates')"
    )
    calls: list[httpx.Request] = []
    out = await _run(quotes_db["worker"], _handler(calls), {mq.FRED_KEY_ENV: "b" * 32})
    assert out["fred"] == "ok" and out["macu"] == "off"
    fred = next(r for r in calls if r.url.host == "api.stlouisfed.org")
    assert fred.url.params["series_id"] == "OBMMIC30YFLVLE80FGE740" and fred.url.params["api_key"] == "b" * 32
    row = superuser.execute(
        "SELECT rate_pct::float, as_of::text FROM core.mortgage_quote WHERE source = 'fred'"
    ).fetchone()
    assert row == (7.227, "2026-11-17")


async def test_provider_budget_stops_a_source(
    quotes_db: dict[str, str], superuser: psycopg.Connection
) -> None:
    superuser.execute("UPDATE jobs.provider SET daily_request_budget = 0 WHERE key = 'macu-rates'")
    calls: list[httpx.Request] = []
    out = await _run(quotes_db["worker"], _handler(calls), {})
    assert out["macu"] == "error" and "www.macu.com" not in [r.url.host for r in calls]
