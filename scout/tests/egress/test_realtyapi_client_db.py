"""Database tests of the RealtyAPI Redfin client with the real egress chain (work package L4).

The chain of a run: GatedHttp (switches) -> BudgetedClient (budget) -> EgressHttpClient (deny list,
allowlist, gap, ledger) -> httpx.MockTransport. No test sends a request to the network.
The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh). Each test connects as scout_worker.

Checks:
- The client uses scout.egress: each request writes one jobs.request_log row for redfin.realtyapi.io.
- The key goes only in the header x-realtyapi-key. No ledger row and no log line holds it.
- The budget counter reads x-credits-remaining and corrects the credit count.
- A disabled provider sends no request.
- A page with 3 percent bad rows ends the run with outcome "error" and writes no raw row.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors.models_redfin import SearchSchemaFailure
from scout.connectors.realtyapi_redfin_client import (
    PROVIDER_KEY,
    SOURCE_SLUG,
    ApiKey,
    ListingRef,
    RealtyApiRedfinClient,
)
from scout.connectors.search_parts import SearchPart
from scout.egress.budget import BudgetedClient
from scout.egress.http import EgressHttpClient
from scout.ingest.connector import Connector, RawItem
from scout.ingest.gate import GatedHttp
from scout.ingest.provider_state import ProviderDisabled
from scout.ingest.runner import RunError, execute_run

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "redfin_synthetic"
FAKE_KEY = "fake-realtyapi-key-L4db-" + "5c2e8f0b"
RING = [[-111.95, 40.40], [-111.80, 40.40], [-111.80, 40.50], [-111.95, 40.50], [-111.95, 40.40]]

L4_SQL = f"""
DELETE FROM jobs.egress_host;
UPDATE ops.setting SET value = 'false', updated_by = 'l4-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, pause_reason = NULL
 WHERE key = '{PROVIDER_KEY}';
INSERT INTO core.source (slug, name, kind, provider_key)
VALUES ('{SOURCE_SLUG}', 'RealtyAPI Redfin (L4 test)', 'api', '{PROVIDER_KEY}')
ON CONFLICT (slug) DO NOTHING;
"""


@pytest.fixture
def l4(db: dict[str, str]) -> Iterator[dict[str, str]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(L4_SQL)  # type: ignore[arg-type]
    yield db


class Mock:
    """The mock RealtyAPI host. It returns one fixture for each request, in order."""

    def __init__(self, bodies: Sequence[bytes], remaining: Sequence[int]) -> None:
        self.bodies = list(bodies)
        self.remaining = list(remaining)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        i = len(self.requests)
        self.requests.append(request)
        return httpx.Response(
            200,
            content=self.bodies[i],
            headers={
                "content-type": "application/json",
                "x-credits-limit": "20000",
                "x-credits-remaining": str(self.remaining[i]),
            },
        )


@asynccontextmanager
async def chain(dsn: str, mock: Mock) -> AsyncIterator[tuple[AsyncConnectionPool, BudgetedClient]]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=6, open=False)
    await pool.open(wait=True, timeout=30)
    inner = EgressHttpClient(pool, transport=httpx.MockTransport(mock))
    try:
        yield pool, BudgetedClient(pool, inner)
    finally:
        await inner.aclose()
        await pool.close()


def part() -> SearchPart:
    return SearchPart(1, PROVIDER_KEY, 1, "polygon", {"polygon": RING})


def body(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def ledger(dsn: str) -> list[dict[str, Any]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        cur.execute("SELECT * FROM jobs.request_log ORDER BY id")
        return cur.fetchall()


def usage(dsn: str) -> tuple[Any, ...] | None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(
            "SELECT sum(requests), sum(credits), max(vendor_balance) FROM jobs.provider_usage "
            "WHERE provider_key = %s",
            (PROVIDER_KEY,),
        ).fetchone()


async def test_search_and_detail_go_through_scout_egress(
    l4: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "httpcore", "scout"):
        caplog.set_level(logging.DEBUG, logger=name)
    mock = Mock([body("search_page.json"), body("detail.json")], [19876, 19873])
    async with chain(l4["worker"], mock) as (pool, budgeted):
        http = GatedHttp(pool, provider_key=PROVIDER_KEY, run_id=None, client=budgeted)
        client = RealtyApiRedfinClient(http, ApiKey(FAKE_KEY))
        page = await client.search(part())
        record = await client.detail(ListingRef("990000001", "880000001"))
    assert len(page.rows) == 12 and page.usage.credits_remaining == 19876
    assert record.details.insurance_estimate == 1200 and record.usage.credits_remaining == 19873

    first, second = mock.requests
    assert first.url.host == "redfin.realtyapi.io" and first.url.path == "/search/bypolygon"
    assert first.url.params["polygon"].startswith("-111.95 40.4,")
    assert first.url.params["status"] == "Active_ComingSoon_UnderContract"
    assert second.url.path == "/detailsbyid"
    assert dict(second.url.params) == {"property_id": "990000001", "listing_id": "880000001"}
    for request in mock.requests:
        assert request.headers["x-realtyapi-key"] == FAKE_KEY
        assert FAKE_KEY not in str(request.url)
        assert "cookie" not in request.headers

    rows = ledger(l4["dsn"])
    assert [(r["host"], r["provider_key"], r["outcome"], r["status_code"]) for r in rows] == [
        ("redfin.realtyapi.io", PROVIDER_KEY, "ok", 200),
        ("redfin.realtyapi.io", PROVIDER_KEY, "ok", 200),
    ]
    for row in rows:
        assert FAKE_KEY not in repr(row)
    # Request 1 had no earlier balance: the reservation of 1 credit stays.
    # Request 2: the balance fell by 3, so the counter books 3 credits.
    assert usage(l4["dsn"]) == (2, 4, 19873)
    assert caplog.records
    assert FAKE_KEY not in caplog.text


async def test_a_disabled_provider_sends_no_request(
    l4: dict[str, str], superuser: psycopg.Connection
) -> None:
    superuser.execute("UPDATE jobs.provider SET enabled = false WHERE key = %s", (PROVIDER_KEY,))
    mock = Mock([body("search_page.json")], [100])
    async with chain(l4["worker"], mock) as (pool, budgeted):
        http = GatedHttp(pool, provider_key=PROVIDER_KEY, run_id=None, client=budgeted)
        with pytest.raises(ProviderDisabled):
            await RealtyApiRedfinClient(http, ApiKey(FAKE_KEY)).search(part())
    assert mock.requests == []
    assert usage(l4["dsn"]) == (None, None, None)


class _L4TestConnector(Connector):
    """A minimal connector for the test. fetch() returns one raw item for each valid row."""

    key = "l4-test-realtyapi-redfin"
    source_slug = SOURCE_SLUG
    provider_key = PROVIDER_KEY

    async def fetch(self, ctx: Any, request: Any) -> list[RawItem]:
        client = RealtyApiRedfinClient(ctx.http, ApiKey(FAKE_KEY))
        page = await client.search(part())
        return [RawItem(external_id=r.external_id, payload=dict(r.payload)) for r in page.rows]

    def normalize(self, raw: RawItem) -> list[Any]:
        return []


def raw_count(dsn: str) -> int:
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute("SELECT count(*) FROM raw.record").fetchone()
    assert row is not None
    return int(row[0])


async def test_a_page_with_3_percent_bad_rows_writes_no_rows(l4: dict[str, str]) -> None:
    mock = Mock([body("search_page_3pct_bad.json")], [500])
    async with chain(l4["worker"], mock) as (pool, budgeted):
        with pytest.raises(RunError) as info:
            await execute_run(pool, _L4TestConnector(), egress=budgeted)
    assert info.value.result.outcome == "error"
    assert "SearchSchemaFailure" in (info.value.result.error or "")
    assert isinstance(info.value.__cause__, SearchSchemaFailure)
    assert raw_count(l4["dsn"]) == 0
    assert [r["outcome"] for r in ledger(l4["dsn"])] == ["ok"]  # The request left and is in the ledger.


async def test_a_good_page_writes_one_raw_row_for_each_valid_row(l4: dict[str, str]) -> None:
    mock = Mock([body("search_page_2pct_bad.json")], [500])
    async with chain(l4["worker"], mock) as (pool, budgeted):
        result = await execute_run(pool, _L4TestConnector(), egress=budgeted)
    assert result.outcome == "ok" and result.requests_made == 1
    assert raw_count(l4["dsn"]) == 98
    with psycopg.connect(l4["dsn"], autocommit=True) as conn:
        row = conn.execute("SELECT payload FROM raw.record WHERE external_id = 'redfin:990000100'").fetchone()
    assert row is not None and row[0]["propertyId"] == "990000100"
    assert FAKE_KEY not in json.dumps(row[0])
