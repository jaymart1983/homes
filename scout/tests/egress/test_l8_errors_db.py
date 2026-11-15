"""Database tests of the error stop rules and the alerts (work package L8).

The chain of each test: RealtyAPI client (L4) -> GatedHttp (switches and error rules) -> BudgetedClient
(budget and balance rule) -> EgressHttpClient (deny list, allowlist, gap, ledger) -> httpx.MockTransport.
The run tests use the real framework, the listing sink (L6) and the reconcile (L7).
No test sends a request to the network. Each test connects as scout_worker.

Acceptance checks (subsystem-listings.md section 11, row L8, and PLAN.md section 13.3, row L8):
- Simulated 401, 402, 429 and 500 responses give the actions of section 8.2 (also 403, 400, timeouts,
  5 failures in sequence, 3 pauses in 7 days, a part with zero rows).
- The pause survives a worker restart (E-12).
- A balance difference of 3 credits stops the provider after that response.
- E-5: a ledger row to a portal host that left disables all providers and alerts at once.
- E-6: each host of a request that left is in the host list of its provider. The expected hosts
  img.scoutguide.net (class photo) and the Web Push hosts pass.

The tests run only when SCOUT_TEST_PG_URL is set (scout/ops/ci/egress.sh).
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors import realtyapi_redfin as r
from scout.connectors.realtyapi_redfin_client import (
    PROVIDER_KEY,
    ApiKey,
    RealtyApiHttpError,
    RealtyApiRedfinClient,
)
from scout.connectors.search_parts import SearchPart
from scout.egress.budget import BudgetedClient
from scout.egress.http import EgressHttpClient, EgressTimeout
from scout.ingest import errors
from scout.ingest.errors import ProviderErrorPause, ProviderStopped, RunStopped
from scout.ingest.gate import GatedHttp
from scout.ingest.provider_state import ProviderBlocked, ProviderDisabled
from scout.ingest.runner import RunError, execute_run
from scout.jobs import alerts
from tests.connectors.test_realtyapi_redfin import page
from tests.egress.test_l5_redfin_db import chain as run_chain
from tests.egress.test_l7_reconcile_db import (  # noqa: F401 - l7 is a fixture.
    POLYGON_TOKENS,
    add_parts,
    homes,
    l7,
    listing,
    part_id,
    pid,
    q,
    run_areas,
)
from tests.jobs import fakes

SCOUT_DIR = Path(__file__).resolve().parents[2]
FIXTURES = SCOUT_DIR / "tests" / "fixtures" / "redfin_synthetic"
FAKE_KEY = "fake-realtyapi-key-L8db-" + "7d41a9c3"
RING = [[-111.95, 40.40], [-111.80, 40.40], [-111.80, 40.50], [-111.95, 40.50], [-111.95, 40.40]]

L8_SQL = f"""
DELETE FROM jobs.provider_event;
DELETE FROM jobs.egress_host;
DELETE FROM ops.outbox;
DELETE FROM ops.push_subscription;
UPDATE ops.setting SET value = 'false', updated_by = 'l8-test' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL, pause_reason = NULL,
       block_count = 0, failure_seq = 0
 WHERE key = '{PROVIDER_KEY}';
"""

PROBE = """
import asyncio, os
import psycopg
from scout.ingest.provider_state import SendRefused, check_can_send

async def main():
    conn = await psycopg.AsyncConnection.connect(os.environ["L8_CHILD_DSN"], autocommit=True)
    try:
        await check_can_send(conn, os.environ["L8_CHILD_PROVIDER"])
    except SendRefused as exc:
        print(type(exc).__name__)
        return
    finally:
        await conn.close()
    print("ok")

asyncio.run(main())
"""


# ------------------------------------------------------------------------------------------ helpers


@pytest.fixture
def l8(db: dict[str, str]) -> Iterator[dict[str, str]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(L8_SQL)  # type: ignore[arg-type]
    yield db


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace the wait of the retries. The list records each wait."""
    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(errors, "sleep", fake_sleep)
    return waits


Step = tuple[int, Mapping[str, str]] | Exception


class Script:
    """The mock RealtyAPI host. Each request takes the next step. A step is (status, headers) or an error.

    A 200 step returns the synthetic search page. The last step repeats.
    """

    def __init__(self, steps: Sequence[Step]) -> None:
        self.steps = list(steps)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.steps[min(len(self.requests), len(self.steps)) - 1]
        if isinstance(step, Exception):
            raise step
        status, headers = step
        content = (FIXTURES / "search_page.json").read_bytes() if status == 200 else b'{"message":"x"}'
        return httpx.Response(
            status, content=content, headers={"content-type": "application/json", **headers}
        )


def ok(remaining: int | None = None) -> Step:
    return (200, {} if remaining is None else {"x-credits-remaining": str(remaining)})


@asynccontextmanager
async def gate(dsn: str, script: Script) -> AsyncIterator[tuple[AsyncConnectionPool, RealtyApiRedfinClient]]:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=6, open=False)
    await pool.open(wait=True, timeout=30)
    inner = EgressHttpClient(pool, transport=httpx.MockTransport(script))
    try:
        http = GatedHttp(pool, provider_key=PROVIDER_KEY, run_id=None, client=BudgetedClient(pool, inner))
        yield pool, RealtyApiRedfinClient(http, ApiKey(FAKE_KEY))
    finally:
        await inner.aclose()
        await pool.close()


def part() -> SearchPart:
    return SearchPart(1, PROVIDER_KEY, 1, "polygon", {"polygon": RING})


def provider(dsn: str, key: str = PROVIDER_KEY) -> dict[str, Any]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        cur.execute(
            "SELECT enabled, paused_until, paused_until - now() AS left, pause_reason, "
            "paused_until > now() AS paused FROM jobs.provider WHERE key = %s",
            (key,),
        )
        row = cur.fetchone()
    assert row is not None
    return row


def failure_seq(dsn: str, key: str = PROVIDER_KEY) -> int:
    return int(q(dsn, "SELECT failure_seq FROM jobs.provider WHERE key = %s", key)[0][0])


def events(dsn: str) -> list[dict[str, Any]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        cur.execute("SELECT * FROM jobs.provider_event ORDER BY id")
        return cur.fetchall()


def notes(dsn: str) -> list[dict[str, Any]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.cursor(row_factory=psycopg.rows.dict_row)
        cur.execute("SELECT kind, severity, title, body, user_id, refs FROM ops.notification ORDER BY id")
        return cur.fetchall()


def ex(dsn: str, statement: str, *args: Any) -> None:
    """Run one statement that returns no rows."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(statement, args)  # type: ignore[arg-type]


def ledger_outcomes(dsn: str) -> list[tuple[str, int | None]]:
    return [
        (row[0], row[1]) for row in q(dsn, "SELECT outcome, status_code FROM jobs.request_log ORDER BY id")
    ]


def probe(dsn: str, key: str = PROVIDER_KEY) -> str:
    """Start a new Python process (a worker restart) and ask it if the provider can send."""
    env = dict(os.environ, L8_CHILD_DSN=dsn, L8_CHILD_PROVIDER=key)
    out = subprocess.run(
        [sys.executable, "-c", PROBE],
        cwd=SCOUT_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return out.stdout.strip().splitlines()[-1]


# ------------------------------------------------------------------------------------------ section 8.2


@pytest.mark.parametrize(
    ("status", "kind", "words"),
    [
        (401, "provider.stopped", "key"),
        (403, "provider.stopped", "key"),
        (402, "provider.no_credits", "no credits"),
    ],
)
async def test_401_402_403_stop_the_provider_with_no_retry(
    l8: dict[str, str], sleeps: list[float], status: int, kind: str, words: str
) -> None:
    script = Script([(status, {})])
    async with gate(l8["worker"], script) as (_, client):
        with pytest.raises(ProviderStopped) as info:
            await client.search(part())
        assert info.value.outcome == "blocked"
        # The provider is disabled: the next request does not leave.
        with pytest.raises(ProviderDisabled):
            await client.search(part())
    assert len(script.requests) == 1 and sleeps == []
    state = provider(l8["dsn"])
    assert state["enabled"] is False and "Stopped" in state["pause_reason"]
    ev = events(l8["dsn"])
    assert [(e["kind"], e["reason_code"], e["status_code"]) for e in ev] == [
        ("stop", "no_credits" if status == 402 else "auth", status)
    ]
    found = [n for n in notes(l8["dsn"]) if n["kind"] == kind]
    assert len(found) == 1 and found[0]["severity"] == "alert" and found[0]["user_id"] is None
    assert words in found[0]["title"]
    assert FAKE_KEY not in json.dumps([str(n) for n in notes(l8["dsn"])] + [str(e) for e in ev])


async def test_429_retries_two_times_then_pauses_for_one_hour_and_the_pause_survives_a_restart(
    l8: dict[str, str], sleeps: list[float]
) -> None:
    """Design section 8.2 and check E-12."""
    script = Script([(429, {"Retry-After": "3"}), (429, {"Retry-After": "4"}), (429, {"Retry-After": "5"})])
    async with gate(l8["worker"], script) as (_, client):
        with pytest.raises(ProviderBlocked):
            await client.search(part())
    assert len(script.requests) == 3 and sleeps == [3, 4]
    state = provider(l8["dsn"])
    assert state["enabled"] is True and state["paused"] is True
    assert timedelta(minutes=59) < state["left"] <= timedelta(hours=1)
    assert ledger_outcomes(l8["dsn"]) == [("http_error", 429)] * 3
    ev = events(l8["dsn"])
    assert [(e["kind"], e["reason_code"], e["status_code"]) for e in ev] == [("pause", "rate_limit", 429)]
    paused = [n for n in notes(l8["dsn"]) if n["kind"] == "provider.paused"]
    assert len(paused) == 1 and paused[0]["severity"] == "warning"

    # A worker restart: a new process reads the pause from Postgres and refuses to send.
    assert probe(l8["worker"]) == "ProviderPaused"

    # After the pause time the provider sends again.
    ex(
        l8["dsn"],
        "UPDATE jobs.provider SET paused_until = now() - interval '1 second' WHERE key = %s",
        PROVIDER_KEY,
    )
    assert probe(l8["worker"]) == "ok"
    script2 = Script([ok()])
    async with gate(l8["worker"], script2) as (_, client):
        result = await client.search(part())
    assert len(result.rows) == 12


async def test_429_then_200_returns_the_page_after_one_wait(l8: dict[str, str], sleeps: list[float]) -> None:
    script = Script([(429, {"Retry-After": "2"}), ok()])
    async with gate(l8["worker"], script) as (_, client):
        result = await client.search(part())
    assert len(result.rows) == 12 and sleeps == [2]
    assert provider(l8["dsn"])["paused"] is not True and events(l8["dsn"]) == []


async def test_500_retries_three_times_with_longer_waits(l8: dict[str, str], sleeps: list[float]) -> None:
    script = Script([(500, {})])
    async with gate(l8["worker"], script) as (_, client):
        with pytest.raises(RealtyApiHttpError) as info:
            await client.search(part())
    assert info.value.category == "server"
    assert len(script.requests) == 4 and sleeps == [10, 60, 300]
    state = provider(l8["dsn"])
    assert state["enabled"] is True and state["paused"] is not True
    # The request used all its retries: a "failure" event and an alert at once (design section 8.4).
    ev = events(l8["dsn"])
    assert [(e["kind"], e["reason_code"], e["status_code"]) for e in ev] == [
        ("failure", "request_server", 500)
    ]
    assert ev[0]["detail"]["attempts"] == 4 and ev[0]["detail"]["path"] == "/search/bypolygon"
    found = [n for n in notes(l8["dsn"]) if n["kind"] == "provider.request_failed"]
    assert len(found) == 1 and found[0]["severity"] == "alert" and "4 attempts" in found[0]["body"]
    # The sequence count is in Postgres. The next run continues from 4.
    assert failure_seq(l8["dsn"]) == 4

    # Retries that recover. The test starts a new sequence, else the first 503 is the fifth failure.
    ex(l8["dsn"], "UPDATE jobs.provider SET failure_seq = 0 WHERE key = %s", PROVIDER_KEY)
    sleeps.clear()
    script = Script([(503, {}), (502, {}), ok()])
    async with gate(l8["worker"], script) as (_, client):
        result = await client.search(part())
    assert len(result.rows) == 12 and sleeps == [10, 60]
    assert failure_seq(l8["dsn"]) == 0


async def test_a_timeout_is_retried_like_a_server_error(l8: dict[str, str], sleeps: list[float]) -> None:
    script = Script([httpx.ReadTimeout("slow"), ok()])
    async with gate(l8["worker"], script) as (_, client):
        result = await client.search(part())
    assert len(result.rows) == 12 and sleeps == [10]
    assert ledger_outcomes(l8["dsn"]) == [("timeout", None), ("ok", 200)]

    sleeps.clear()
    script = Script([httpx.ConnectError("down")])
    async with gate(l8["worker"], script) as (_, client):
        with pytest.raises(Exception) as info:
            await client.search(part())
    assert errors.is_network_error(info.value) and not isinstance(info.value, EgressTimeout)
    assert len(script.requests) == 4 and sleeps == [10, 60, 300]


async def test_five_failures_in_sequence_pause_the_provider_until_the_next_day(
    l8: dict[str, str], sleeps: list[float]
) -> None:
    script = Script([(500, {})])
    async with gate(l8["worker"], script) as (_, client):
        with pytest.raises(RealtyApiHttpError):
            await client.search(part())
        with pytest.raises(ProviderErrorPause):
            await client.search(part())
    assert len(script.requests) == 5
    state = provider(l8["dsn"])
    next_day = q(
        l8["dsn"],
        "SELECT (date_trunc('day', now() AT TIME ZONE 'America/Denver') + interval '1 day') "
        "AT TIME ZONE 'America/Denver'",
    )[0][0]
    assert state["enabled"] is True and state["paused_until"] == next_day
    ev = events(l8["dsn"])
    assert [(e["kind"], e["reason_code"]) for e in ev] == [
        ("failure", "request_server"),
        ("pause", "failures_sequence"),
    ]
    assert ev[1]["detail"]["in_sequence"] == 5
    paused = [n for n in notes(l8["dsn"]) if n["kind"] == "provider.paused"]
    assert len(paused) == 1 and paused[0]["severity"] == "alert"
    assert probe(l8["worker"]) == "ProviderPaused"
    # The pause starts a new sequence. The next day gets 5 new failures.
    assert failure_seq(l8["dsn"]) == 0


async def test_five_failures_in_sequence_over_two_runs_pause_the_provider_until_the_next_day(
    l7: dict[str, Any],  # noqa: F811
    sleeps: list[float],
) -> None:
    """Review finding: a run stops at the first request that fails after its retries (4 attempts).

    The sequence count must thus continue in the next run. Each run has a new GatedHttp and a new guard.
    """
    dsn = l7["dsn"]
    ex(dsn, "DELETE FROM jobs.provider_event")
    ex(dsn, "UPDATE jobs.provider SET failure_seq = 0 WHERE key = %s", PROVIDER_KEY)
    add_parts(l7, "a")
    requests: list[httpx.Request] = []

    def always_500(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500, json={"message": "x"})

    async def one_run() -> Any:
        async with run_chain(l7["worker"], always_500) as (pool, budgeted):
            return await execute_run(
                pool, r.RealtyApiRedfinConnector(api_key=ApiKey(FAKE_KEY)), egress=budgeted
            )

    # Run 1: 4 attempts, then the run ends with outcome "error". The owner gets an alert at once.
    with pytest.raises(RunError) as info:
        await one_run()
    first = info.value.result
    assert first.outcome == "error" and len(requests) == 4 and sleeps == [10, 60, 300]
    assert failure_seq(dsn) == 4 and provider(dsn)["paused"] is not True
    ev = events(dsn)
    assert [(e["kind"], e["reason_code"], e["run_id"]) for e in ev] == [
        ("failure", "request_server", first.run_id)
    ]
    found = [n for n in notes(dsn) if n["kind"] == "provider.request_failed"]
    assert len(found) == 1 and found[0]["severity"] == "alert"
    assert found[0]["refs"]["run_id"] == first.run_id

    # Run 2: the first attempt is the fifth failure in sequence. The provider pauses until the next day.
    second = await one_run()
    assert second.outcome == "blocked" and len(requests) == 5
    next_day = q(
        dsn,
        "SELECT (date_trunc('day', now() AT TIME ZONE 'America/Denver') + interval '1 day') "
        "AT TIME ZONE 'America/Denver'",
    )[0][0]
    state = provider(dsn)
    assert state["enabled"] is True and state["paused_until"] == next_day
    ev = events(dsn)
    assert [(e["kind"], e["reason_code"], e["run_id"]) for e in ev] == [
        ("failure", "request_server", first.run_id),
        ("pause", "failures_sequence", second.run_id),
    ]
    assert ev[1]["detail"]["in_sequence"] == 5
    paused = [n for n in notes(dsn) if n["kind"] == "provider.paused"]
    assert len(paused) == 1 and paused[0]["severity"] == "alert"
    assert probe(l7["worker"]) == "ProviderPaused"


async def test_400_records_the_parameters_with_no_retry_and_the_fifth_stops_the_run(
    l8: dict[str, str], sleeps: list[float]
) -> None:
    script = Script([(400, {})])
    async with gate(l8["worker"], script) as (_, client):
        for _ in range(4):
            with pytest.raises(RealtyApiHttpError) as info:
                await client.search(part())
            assert info.value.category == "bad_request"
        with pytest.raises(RunStopped):
            await client.search(part())
    assert len(script.requests) == 5 and sleeps == []
    state = provider(l8["dsn"])
    assert state["enabled"] is True and state["paused"] is not True
    ev = events(l8["dsn"])
    assert [e["kind"] for e in ev] == ["bad_request"] * 5 + ["run_stop"]
    detail = ev[0]["detail"]
    assert detail["path"] == "/search/bypolygon" and detail["method"] == "GET"
    assert detail["params"]["polygon"].startswith("-111.95 40.4,")
    assert detail["params"]["searchType"] == "For_Sale"
    assert FAKE_KEY not in json.dumps([e["detail"] for e in ev])
    stopped = [n for n in notes(l8["dsn"]) if n["kind"] == "provider.run_stopped"]
    assert len(stopped) == 1 and stopped[0]["severity"] == "alert"


async def test_three_pauses_in_seven_days_disable_the_provider(
    l8: dict[str, str], sleeps: list[float]
) -> None:
    for n in (1, 2, 3):
        ex(l8["dsn"], "UPDATE jobs.provider SET paused_until = NULL WHERE key = %s", PROVIDER_KEY)
        script = Script([(429, {"Retry-After": "1"})])
        async with gate(l8["worker"], script) as (_, client):
            with pytest.raises(ProviderStopped if n == 3 else ProviderBlocked):
                await client.search(part())
        assert provider(l8["dsn"])["enabled"] is (n < 3)
    ev = events(l8["dsn"])
    assert [(e["kind"], e["reason_code"]) for e in ev] == [("pause", "rate_limit")] * 3 + [
        ("disable", "pause_limit")
    ]
    disabled = [n for n in notes(l8["dsn"]) if n["kind"] == "provider.disabled"]
    assert len(disabled) == 1 and disabled[0]["severity"] == "alert"
    assert probe(l8["worker"]) == "ProviderDisabled"

    # The owner enables the provider again. The pause count starts again.
    ex(l8["dsn"], "UPDATE jobs.provider SET enabled = true, paused_until = NULL WHERE key = %s", PROVIDER_KEY)
    script = Script([(429, {"Retry-After": "1"})])
    async with gate(l8["worker"], script) as (_, client):
        with pytest.raises(ProviderBlocked):
            await client.search(part())
    assert provider(l8["dsn"])["enabled"] is True


async def test_an_old_pause_outside_seven_days_does_not_count(
    l8: dict[str, str], sleeps: list[float]
) -> None:
    ex(
        l8["dsn"],
        "INSERT INTO jobs.provider_event (at, provider_key, kind, reason_code) "
        "VALUES (now() - interval '8 days', %s, 'pause', 'rate_limit'), "
        "(now() - interval '2 days', %s, 'pause', 'rate_limit')",
        PROVIDER_KEY,
        PROVIDER_KEY,
    )
    script = Script([(429, {"Retry-After": "1"})])
    async with gate(l8["worker"], script) as (_, client):
        with pytest.raises(ProviderBlocked):
            await client.search(part())
    assert provider(l8["dsn"])["enabled"] is True


# ------------------------------------------------------------------------------- section 8.1, rule 4


async def test_a_balance_difference_of_3_credits_stops_the_provider_after_that_response(
    l8: dict[str, str], sleeps: list[float]
) -> None:
    # Response 1 sets the balance. Response 2: the balance fell by 4 for 1 reserved credit (difference 3).
    script = Script([ok(1000), ok(996), ok(995)])
    async with gate(l8["worker"], script) as (_, client):
        await client.search(part())
        with pytest.raises(ProviderStopped) as info:
            await client.search(part())
        assert info.value.reason_code == "balance_mismatch"
        with pytest.raises(ProviderDisabled):
            await client.search(part())
    assert len(script.requests) == 2
    assert provider(l8["dsn"])["enabled"] is False
    ev = events(l8["dsn"])
    assert [(e["kind"], e["reason_code"]) for e in ev] == [("stop", "balance_mismatch")]
    assert ev[0]["detail"] == {"difference": 3, "limit": 2, "vendor_balance": 996}
    found = [n for n in notes(l8["dsn"]) if n["kind"] == "provider.balance_mismatch"]
    assert len(found) == 1 and found[0]["severity"] == "alert" and "3 credits" in found[0]["body"]


async def test_the_balance_rule_adds_the_differences_of_a_run(
    l8: dict[str, str], sleeps: list[float]
) -> None:
    # Each response costs 2 credits for 1 reserved credit. The sum passes 2 at the fourth response.
    script = Script([ok(1000), ok(998), ok(996), ok(994)])
    async with gate(l8["worker"], script) as (_, client):
        for _ in range(3):
            await client.search(part())
        with pytest.raises(ProviderStopped):
            await client.search(part())
    assert len(script.requests) == 4 and provider(l8["dsn"])["enabled"] is False


async def test_a_balance_difference_of_2_credits_does_not_stop(
    l8: dict[str, str], sleeps: list[float]
) -> None:
    # A difference of 2, then a plan renewal (the balance rises). The counter keeps the reservation.
    script = Script([ok(1000), ok(997), ok(20000), ok(19999)])
    async with gate(l8["worker"], script) as (_, client):
        for _ in range(4):
            await client.search(part())
    assert provider(l8["dsn"])["enabled"] is True and events(l8["dsn"]) == []


class Held:
    """Egress double for the balance rule. Each request takes the next balance. A held request waits."""

    def __init__(self, balances: Sequence[int], hold: int | None = None) -> None:
        self.balances = list(balances)
        self.calls = 0
        self.hold = hold
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kw: Any
    ) -> fakes.FakeResponse:
        call = self.calls
        self.calls += 1
        if call == self.hold:
            self.started.set()
            await self.release.wait()
        return fakes.FakeResponse(200, headers={"x-credits-remaining": str(self.balances[call])})


async def test_two_overlapping_runs_that_settle_out_of_order_do_not_stop_the_provider(
    l8: dict[str, str], sleeps: list[float]
) -> None:
    """Review finding: an older response must not raise the stored vendor balance.

    The stored balance is 1000. Request A (balance 999) leaves first. Request B (balance 998) of a second
    run settles first. Then A settles, then request C (balance 997). The vendor used 3 credits.
    """
    url = "https://redfin.realtyapi.io/search/bypolygon"
    pool = await pool_of(l8["worker"])
    run_a = Held([1000, 999, 997], hold=1)
    run_b = Held([998])
    client_a, client_b = BudgetedClient(pool, run_a), BudgetedClient(pool, run_b)
    try:
        await client_a.request("GET", url, provider_key=PROVIDER_KEY, run_id=None)
        task_a = asyncio.create_task(client_a.request("GET", url, provider_key=PROVIDER_KEY, run_id=None))
        await asyncio.wait_for(run_a.started.wait(), 10)
        await client_b.request("GET", url, provider_key=PROVIDER_KEY, run_id=None)
        run_a.release.set()
        await asyncio.wait_for(task_a, 10)
        await client_a.request("GET", url, provider_key=PROVIDER_KEY, run_id=None)
    finally:
        await pool.close()
    assert provider(l8["dsn"])["enabled"] is True and events(l8["dsn"]) == []
    total = sum(client_a.balance_difference.values()) + sum(client_b.balance_difference.values())
    assert abs(total) <= errors.BALANCE_DIFF_LIMIT
    # The counter holds the 4 credits of the 4 requests. The stored balance is the newest, 997.
    assert q(
        l8["dsn"],
        "SELECT sum(credits), min(vendor_balance) FROM jobs.provider_usage WHERE provider_key = %s",
        PROVIDER_KEY,
    ) == [(4, 997)]


# ------------------------------------------------------------------------------- runs of the connector


class PartScript:
    """The mock RealtyAPI host for a run. Each part takes the next step: (status, body)."""

    def __init__(self, routes: Mapping[str, Sequence[tuple[int, Any]]]) -> None:
        self.routes = {key: list(steps) for key, steps in routes.items()}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        polygon = request.url.params.get("polygon", "")
        key = next(k for k, token in POLYGON_TOKENS.items() if polygon.startswith(token))
        status, body = self.routes[key].pop(0)
        return httpx.Response(status, json=body)


async def run_parts(l7: dict[str, Any], routes: Mapping[str, Sequence[tuple[int, Any]]]) -> Any:  # noqa: F811
    script = PartScript(routes)
    async with run_chain(l7["worker"], script) as (pool, budgeted):
        return await execute_run(pool, r.RealtyApiRedfinConnector(api_key=ApiKey(FAKE_KEY)), egress=budgeted)


async def test_a_part_with_400_is_skipped_and_its_area_is_not_complete(
    l7: dict[str, Any],  # noqa: F811
    sleeps: list[float],
) -> None:
    ex(l7["dsn"], "DELETE FROM jobs.provider_event")
    add_parts(l7, "a", "b")
    result = await run_parts(l7, {"a": [(200, page(*homes(30, 3)))], "b": [(400, {"message": "bad"})]})
    assert result.outcome == "ok" and not result.complete_pull
    area = run_areas(l7["dsn"], result.run_id)["ut-salt-lake-county"]
    assert area["reasons"] == ["part_missing"] and area["misses"] == 0
    assert listing(l7["dsn"], pid(30, 0))["status"] == "active"
    ev = events(l7["dsn"])
    assert [(e["kind"], e["status_code"]) for e in ev] == [("bad_request", 400)]
    assert ev[0]["run_id"] == result.run_id and ev[0]["detail"]["params"]["polygon"].startswith(
        "-111.95 40.66,"
    )
    assert sleeps == []


async def test_a_part_with_zero_rows_that_had_rows_counts_as_a_failure(
    l7: dict[str, Any],  # noqa: F811
    sleeps: list[float],
) -> None:
    ex(l7["dsn"], "DELETE FROM jobs.provider_event")
    add_parts(l7, "a")
    first = await run_parts(l7, {"a": [(200, page(*homes(31, 4)))]})
    assert first.complete_pull
    assert q(l7["dsn"], "SELECT last_rows FROM jobs.search_part WHERE id = %s", part_id(l7["dsn"], "a")) == [
        (4,)
    ]

    second = await run_parts(l7, {"a": [(200, page())]})
    assert second.outcome == "ok" and not second.complete_pull
    ev = events(l7["dsn"])
    assert [(e["kind"], e["reason_code"], e["run_id"]) for e in ev] == [
        ("failure", "empty_part", second.run_id)
    ]
    # No listing changes: the area is not complete, so no row gets a miss.
    assert all(listing(l7["dsn"], pid(31, n))["miss_count"] == 0 for n in range(4))
    assert "part_count_change" in run_areas(l7["dsn"], second.run_id)["ut-salt-lake-county"]["reasons"]


async def test_a_schema_failure_alerts_at_once_and_the_run_keeps_only_the_raw_response(
    l7: dict[str, Any],  # noqa: F811
    sleeps: list[float],
) -> None:
    ex(l7["dsn"], "DELETE FROM jobs.provider_event")
    add_parts(l7, "a")
    body = {"message": "Success", "nextPage": False}
    with pytest.raises(RunError) as info:
        await run_parts(l7, {"a": [(200, body)]})
    assert info.value.result.outcome == "error"
    assert "SearchSchemaFailure" in (info.value.result.error or "")
    ev = events(l7["dsn"])
    assert [(e["kind"], e["reason_code"]) for e in ev] == [("failure", "schema_failure")]
    found = [n for n in notes(l7["dsn"]) if n["kind"] == "provider.schema_failure"]
    assert len(found) == 1 and found[0]["severity"] == "alert"
    run_id = info.value.result.run_id
    # Design section 8.3, rule 5: the run keeps the raw response of the paid request.
    part = part_id(l7["dsn"], "a")
    kept = q(l7["dsn"], "SELECT external_id, payload FROM raw.record WHERE last_run_id = %s", run_id)
    assert [k[0] for k in kept] == [f"redfin:schema-failure:{part}:p1"]
    assert kept[0][1]["response"] == body
    assert q(l7["dsn"], "SELECT records_seen FROM jobs.run WHERE id = %s", run_id) == [(1,)]
    assert run_areas(l7["dsn"], run_id) == {}


async def test_a_page_with_many_bad_rows_keeps_each_raw_row_and_writes_no_listing(
    l7: dict[str, Any],  # noqa: F811
    sleeps: list[float],
) -> None:
    ex(l7["dsn"], "DELETE FROM jobs.provider_event")
    add_parts(l7, "a")
    rows = homes(32, 10)
    for n in range(3):
        del rows[n]["addressInfo"]["centroid"]
    listings_before = q(l7["dsn"], "SELECT count(*) FROM core.listing")
    with pytest.raises(RunError) as info:
        await run_parts(l7, {"a": [(200, page(*rows))]})
    run_id = info.value.result.run_id
    assert info.value.result.outcome == "error"
    assert isinstance(info.value.__cause__, r.SearchSchemaFailure)
    kept = q(
        l7["dsn"],
        "SELECT external_id, parse_status FROM raw.record WHERE last_run_id = %s ORDER BY external_id",
        run_id,
    )
    assert [k[0] for k in kept] == [f"redfin:{pid(32, n)}" for n in range(10)]
    assert {k[1] for k in kept} == {"skipped"}  # No row was parsed. A reprocess run reads them.
    assert q(l7["dsn"], "SELECT count(*) FROM core.listing") == listings_before
    assert [(e["kind"], e["reason_code"]) for e in events(l7["dsn"])] == [("failure", "schema_failure")]

    # After a model fix, the next run reads the same rows and writes the listings.
    for n in range(3):
        rows[n] = homes(32, 10)[n]
    result = await run_parts(l7, {"a": [(200, page(*rows))]})
    assert result.outcome == "ok"
    assert all(listing(l7["dsn"], pid(32, n))["status"] == "active" for n in range(10))


# ------------------------------------------------------------------------------------------ E-5 and E-6


def log_row(dsn: str, host: str, provider_key: str | None, outcome: str, status: int | None = 200) -> None:
    ex(
        dsn,
        "INSERT INTO jobs.request_log (container, provider_key, host, method, status_code, outcome) "
        "VALUES ('worker', %s, %s, 'GET', %s, %s)",
        provider_key,
        host,
        status if outcome not in ("denied", "budget", "paused") else None,
        outcome,
    )


async def pool_of(dsn: str) -> AsyncConnectionPool:
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    return pool


async def test_e6_expected_hosts_pass_and_an_unknown_host_alerts(l8: dict[str, str]) -> None:
    dsn = l8["dsn"]
    log_row(dsn, "img.scoutguide.net", "img-proxy-keep", "ok")
    log_row(dsn, "fcm.googleapis.com", "web-push", "ok", 201)
    log_row(dsn, "web.push.apple.com", "web-push", "http_error", 410)
    log_row(dsn, "updates.push.services.mozilla.com", "web-push", "ok", 201)
    log_row(dsn, "redfin.realtyapi.io", PROVIDER_KEY, "ok")
    log_row(dsn, "redfin.realtyapi.io", PROVIDER_KEY, "sent", None)
    # A refused request never left. It can hold any host.
    log_row(dsn, "api.l8.invalid", None, "denied")
    pool = await pool_of(l8["worker"])
    try:
        report = await alerts.ledger_check(pool)
        assert report.e5_pass and report.e6_pass and report.unknown_hosts == []
        assert [n["kind"] for n in notes(dsn)] == []

        log_row(dsn, "other.l8.invalid", "web-push", "ok")
        log_row(dsn, "api.l8.invalid", None, "timeout", None)
        report = await alerts.ledger_check(pool)
        assert not report.e6_pass and report.e5_pass
        assert {(h.host, h.provider_key) for h in report.unknown_hosts} == {
            ("other.l8.invalid", "web-push"),
            ("api.l8.invalid", None),
        }
        found = [n for n in notes(dsn) if n["kind"] == "egress.unknown_host"]
        assert len(found) == 1 and found[0]["severity"] == "alert"
        # A second check on the same day writes no second alert.
        await alerts.ledger_check(pool)
        assert len([n for n in notes(dsn) if n["kind"] == "egress.unknown_host"]) == 1
    finally:
        await pool.close()
    assert provider(dsn, "web-push")["enabled"] is False  # The install default. E-6 changes no provider.


async def test_e5_a_refused_portal_request_writes_a_warning_only(l8: dict[str, str]) -> None:
    dsn = l8["dsn"]
    log_row(dsn, "www.redfin.com", None, "denied")
    log_row(dsn, "ssl.cdn-redfin.com", "img-proxy-keep", "budget")
    pool = await pool_of(l8["worker"])
    try:
        report = await alerts.ledger_check(pool)
    finally:
        await pool.close()
    assert report.e5_pass and len(report.portal_refused) == 2 and report.disabled == []
    found = [n for n in notes(dsn) if n["kind"] == "egress.portal_denied"]
    assert len(found) == 1 and found[0]["severity"] == "warning"
    assert "redfin" not in found[0]["body"] and "redfin" not in found[0]["title"]
    assert provider(dsn)["enabled"] is True


async def test_e5_a_portal_request_that_left_disables_all_providers_at_once(l8: dict[str, str]) -> None:
    dsn = l8["dsn"]
    ex(dsn, USERS_SQL)
    owner = q(dsn, "SELECT id FROM auth.app_user WHERE username = 'l8-owner'")[0][0]
    ex(dsn, "UPDATE jobs.provider SET enabled = true WHERE key IN ('web-push', 'img-proxy-keep')")
    log_row(dsn, "ssl.cdn-redfin.com", "img-proxy-keep", "ok")
    pool = await pool_of(l8["worker"])
    try:
        report = await alerts.ledger_check(pool)
        assert not report.e5_pass and report.portal_left[0].host == "ssl.cdn-redfin.com"
        assert set(report.disabled) >= {PROVIDER_KEY, "img-proxy-keep"}
        # Review finding: the Web Push provider (class push) stays enabled, so the E-5 alert gets its push.
        assert "web-push" not in report.disabled
        assert q(dsn, "SELECT key FROM jobs.provider WHERE enabled") == [("web-push",)]
        found = [n for n in notes(dsn) if n["kind"] == "egress.portal_sent"]
        assert len(found) == 1 and found[0]["severity"] == "alert"
        assert "cdn-redfin" not in found[0]["body"]
        kinds = {(e["provider_key"], e["kind"], e["reason_code"]) for e in events(dsn)}
        assert (None, "disable", "portal_sent") in kinds and (PROVIDER_KEY, "disable", "portal_sent") in kinds
        assert probe(l8["worker"]) == "ProviderDisabled"
        assert probe(l8["worker"], "web-push") == "ok"
        # The push of the E-5 alert goes to the outbox of the admin. The Web Push provider can send it.
        # The E-6 alert of the same row gets a push too.
        assert await alerts.push_alerts(pool) == 2
        assert (owner, "A request to a listing portal left the worker") in q(
            dsn, "SELECT user_id, payload->>'title' FROM ops.outbox"
        )

        # The owner finds the cause and enables a provider again. The same old row does not disable it again.
        ex(dsn, "UPDATE jobs.provider SET enabled = true WHERE key = %s", PROVIDER_KEY)
        again = await alerts.ledger_check(pool)
        assert not again.e5_pass and again.disabled == []
        assert provider(dsn)["enabled"] is True

        # A new portal row disables all providers again.
        log_row(dsn, "www.zillow.com", PROVIDER_KEY, "http_error", 403)
        third = await alerts.ledger_check(pool)
        assert third.disabled == [PROVIDER_KEY] and provider(dsn)["enabled"] is False
    finally:
        await pool.close()


async def test_e5_a_portal_row_of_the_web_push_provider_disables_it_too(l8: dict[str, str]) -> None:
    dsn = l8["dsn"]
    ex(dsn, "UPDATE jobs.provider SET enabled = true WHERE key IN ('web-push', 'img-proxy-keep')")
    log_row(dsn, "www.redfin.com", "web-push", "ok")
    pool = await pool_of(l8["worker"])
    try:
        report = await alerts.ledger_check(pool)
    finally:
        await pool.close()
    assert set(report.disabled) >= {PROVIDER_KEY, "web-push", "img-proxy-keep"}
    assert q(dsn, "SELECT count(*) FROM jobs.provider WHERE enabled") == [(0,)]


# ------------------------------------------------------------------------------- push, runway, summary


USERS_SQL = """
INSERT INTO auth.app_user (username, display_name, role)
VALUES ('l8-owner', 'Owner', 'admin'), ('l8-wife', 'Wife', 'member')
ON CONFLICT (username) DO NOTHING;
INSERT INTO ops.push_subscription (user_id, platform, endpoint, p256dh, auth_secret, device_label)
SELECT id, 'web', 'https://fcm.googleapis.com/fcm/send/l8-' || username, 'p', 'a', username
  FROM auth.app_user WHERE username IN ('l8-owner', 'l8-wife');
"""


async def test_alerts_and_warnings_get_one_push_to_each_admin_only(l8: dict[str, str]) -> None:
    dsn = l8["dsn"]
    ex(dsn, USERS_SQL)
    owner = q(dsn, "SELECT id FROM auth.app_user WHERE username = 'l8-owner'")[0][0]
    pool = await pool_of(l8["worker"])
    try:
        async with pool.connection() as conn:
            await errors.alert(conn, "provider.paused", "alert", "Provider x is paused", "Text.", {"t": 1})
            await errors.alert(conn, "provider.usage", "warning", "Use 50 percent", "Text.", {"t": 2})
            await errors.alert(conn, "provider.daily_summary", "info", "Summary", "Text.", {"t": 3})
            await conn.execute(
                "INSERT INTO ops.notification (user_id, kind, severity, title) "
                "VALUES (%s, 'x.y', 'alert', 'Own')",
                (owner,),
            )
            assert owner in await alerts.admin_user_ids(conn)
        assert await alerts.push_alerts(pool) == 2
        assert await alerts.push_alerts(pool) == 0
    finally:
        await pool.close()
    rows = q(
        dsn,
        "SELECT o.user_id, o.payload->>'title', o.payload->>'url', o.dedupe_key "
        "FROM ops.outbox o ORDER BY o.id",
    )
    assert [(row[0], row[1], row[2]) for row in rows] == [
        (owner, "Provider x is paused", "/jobs"),
        (owner, "Use 50 percent", "/jobs"),
    ]
    assert all(row[3].startswith("alert:") for row in rows)


async def test_balance_runway_and_daily_summary(l8: dict[str, str]) -> None:
    dsn = l8["dsn"]
    ex(
        dsn,
        "UPDATE jobs.provider SET billing_mode = 'credits', credit_price_usd = 0.005 WHERE key = %s",
        PROVIDER_KEY,
    )
    ex(
        dsn,
        """
        INSERT INTO jobs.provider_usage (provider_key, day, requests, credits, vendor_balance,
                                         vendor_balance_at)
        SELECT %s, ((now() AT TIME ZONE 'America/Denver')::date - n), 100, 100,
               CASE WHEN n = 1 THEN 500 END, CASE WHEN n = 1 THEN now() - interval '1 day' END
          FROM generate_series(1, 7) AS n
        """,
        PROVIDER_KEY,
    )
    pool = await pool_of(l8["worker"])
    try:
        assert await alerts.balance_runway(pool) == [PROVIDER_KEY]
        assert await alerts.balance_runway(pool) == []
        assert await alerts.daily_summary(pool) == [PROVIDER_KEY]
        assert await alerts.daily_summary(pool) == []
        await alerts.AlertTick()(pool)
    finally:
        await pool.close()
    found = {n["kind"]: n for n in notes(dsn)}
    low = found["provider.balance_low"]
    assert low["severity"] == "warning" and "5.0 days" in low["title"] and "500 credits" in low["body"]
    summary = found["provider.daily_summary"]
    assert (
        summary["severity"] == "info"
        and "Credits on" in summary["body"]
        and "Vendor balance: 500" in summary["body"]
    )
