"""Database tests of the provider budget and counter (work package L2, check E-11).

Acceptance checks (subsystem-listings.md section 11, row L2):
1. Credits mode at 0.005 USD with a 50 USD cap refuses credit 10,001.
2. At 0.0065 USD it refuses credit 7,693.
3. PRO mode refuses credit 19,001.
4. A monthly_cap_usd of 500 is cut to the 50 USD code ceiling.
5. A credit_price_usd of 0.001 stops the provider start.
6. 20 parallel reservations against a limit of 10 give exactly 10.
7. A response that uses 3 credits corrects the counter.
E-11: a cap of 5 credits stops the sixth request before it leaves.

Each test connects as scout_worker. No test sends a network request.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest
from psycopg import AsyncConnection

from scout.egress import budget
from scout.egress.allowlist import EgressDenied
from scout.egress.budget import BudgetedClient, BudgetExceeded, ProviderSettingsInvalid
from scout.ingest.provider_state import GLOBAL_PAUSE_KEY
from scout.ingest.registry import get_connector
from scout.ingest.runner import execute_run
from tests.egress.conftest import HOST, PROVIDER
from tests.jobs import fakes

DENVER = ZoneInfo("America/Denver")
# A fixed time in the middle of a month, so no test crosses a day or a month by chance.
NOON = datetime(2026, 11, 16, 12, 0, tzinfo=DENVER)


def one(conn: psycopg.Connection, query: str, *args: object) -> Any:
    row = conn.execute(query, args).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return row[0]


def set_provider(conn: psycopg.Connection, key: str = PROVIDER, **values: object) -> None:
    cols = ", ".join(f"{name} = %s" for name in values)
    conn.execute(f"UPDATE jobs.provider SET {cols} WHERE key = %s", (*values.values(), key))  # type: ignore[arg-type]


def credits_mode(conn: psycopg.Connection, price: str, cap: str | None = "50", key: str = PROVIDER) -> None:
    set_provider(
        conn,
        key,
        billing_mode="credits",
        credit_price_usd=Decimal(price),
        monthly_cap_usd=None if cap is None else Decimal(cap),
    )


def pro_mode(conn: psycopg.Connection, cap: str = "50") -> None:
    set_provider(
        conn,
        billing_mode="pro",
        plan_fee_usd=Decimal("49"),
        plan_included=20_000,
        overage_price_usd=Decimal("0.004"),
        monthly_cap_usd=Decimal(cap),
    )


def preload(
    conn: psycopg.Connection, credits: int, *, day: str = "2026-11-10", requests: int | None = None
) -> None:
    """Write a usage row for an earlier day of the same month."""
    conn.execute(
        "INSERT INTO jobs.provider_usage (provider_key, day, requests, credits) VALUES (%s, %s, %s, %s)",
        (PROVIDER, day, credits if requests is None else requests, credits),
    )


async def wconn(db: dict[str, str]) -> AsyncConnection:
    return await AsyncConnection.connect(db["worker"], autocommit=True)


async def reserve(db: dict[str, str], key: str = PROVIDER, **kw: Any) -> budget.Reservation:
    kw.setdefault("at", NOON)
    async with await wconn(db) as conn:
        return await budget.reserve(conn, key, **kw)


async def refused(db: dict[str, str], **kw: Any) -> BudgetExceeded:
    with pytest.raises(BudgetExceeded) as info:
        await reserve(db, **kw)
    return info.value


def month_credits(conn: psycopg.Connection, key: str = PROVIDER) -> int:
    return int(
        one(conn, "SELECT coalesce(sum(credits), 0) FROM jobs.provider_usage WHERE provider_key = %s", key)
    )


# ---------------------------------------------------------------- acceptance checks 1 to 4


async def test_credits_mode_0_005_refuses_credit_10001(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    preload(superuser, 9_999)
    await reserve(db)  # credit 10,000
    exc = await refused(db)  # credit 10,001
    assert exc.limit == "monthly_cap"
    assert month_credits(superuser) == 10_000


async def test_credits_mode_0_0065_refuses_credit_7693(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.0065")
    preload(superuser, 7_691)
    await reserve(db)  # credit 7,692
    exc = await refused(db)  # credit 7,693
    assert exc.limit == "monthly_cap"
    assert month_credits(superuser) == 7_692


async def test_pro_mode_refuses_credit_19001(db: dict[str, str], superuser: psycopg.Connection) -> None:
    pro_mode(superuser)
    preload(superuser, 18_999)
    await reserve(db)  # credit 19,000
    exc = await refused(db)  # credit 19,001
    assert exc.limit == "monthly_cap"
    assert month_credits(superuser) == 19_000


async def test_cap_of_500_is_cut_to_the_code_ceiling(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005", cap="500")
    preload(superuser, 9_999)
    await reserve(db)  # credit 10,000 = 50 USD
    exc = await refused(db)  # credit 10,001 would pass 50 USD
    assert exc.limit == "code_ceiling"
    assert "50" in exc.reason


# ---------------------------------------------------------------- acceptance check 5


async def test_low_credit_price_stops_the_provider_start(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.001")
    async with await wconn(db) as conn:
        with pytest.raises(ProviderSettingsInvalid):
            await budget.check_provider_start(conn, PROVIDER, at=NOON)
    with pytest.raises(ProviderSettingsInvalid):
        await reserve(db, host=HOST)
    assert month_credits(superuser) == 0
    # The refusal writes one ledger row and one alert. The request did not leave.
    assert one(superuser, "SELECT count(*) FROM jobs.request_log WHERE outcome = 'budget'") == 1
    assert (
        one(superuser, "SELECT count(*) FROM ops.notification WHERE kind = 'provider.budget_settings'") == 1
    )


async def test_provider_start_check_returns_the_limits(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    async with await wconn(db) as conn:
        limits = await budget.check_provider_start(conn, PROVIDER)
    assert limits.monthly_credit_cap == 10_000


async def test_unknown_provider_is_refused(db: dict[str, str]) -> None:
    with pytest.raises(ProviderSettingsInvalid):
        await reserve(db, key="l2-missing")


# ---------------------------------------------------------------- acceptance check 6


async def test_20_parallel_reservations_against_a_limit_of_10(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005", cap="0.05")  # 10 credits
    conns = [await wconn(db) for _ in range(20)]
    try:
        results = await asyncio.gather(
            *(budget.reserve(c, PROVIDER, at=NOON) for c in conns), return_exceptions=True
        )
    finally:
        for c in conns:
            await c.close()
    granted = [r for r in results if isinstance(r, budget.Reservation)]
    denied = [r for r in results if isinstance(r, BudgetExceeded)]
    assert len(granted) == 10
    assert len(denied) == 10
    assert month_credits(superuser) == 10
    assert one(superuser, "SELECT refused FROM jobs.provider_usage WHERE provider_key = %s", PROVIDER) == 10


# ---------------------------------------------------------------- acceptance check 7


async def test_a_response_that_uses_3_credits_corrects_the_counter(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    first = await reserve(db)
    async with await wconn(db) as conn:
        s1 = await budget.settle(conn, first, credits_remaining=233)
    assert s1.credits_used == 1  # No earlier balance: the reservation stays.
    second = await reserve(db)
    assert month_credits(superuser) == 2
    async with await wconn(db) as conn:
        s2 = await budget.settle(conn, second, credits_remaining=230)
    assert s2.credits_used == 3
    assert s2.correction == 2
    assert month_credits(superuser) == 4
    row = superuser.execute(
        "SELECT credits, credit_corrections, vendor_balance, cost_usd FROM jobs.provider_usage"
        " WHERE provider_key = %s",
        (PROVIDER,),
    ).fetchone()
    assert row == (4, 2, 230, Decimal("0.0200"))


async def test_explicit_credit_use_corrects_the_counter(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    r = await reserve(db)
    async with await wconn(db) as conn:
        s = await budget.settle(conn, r, credits_used=3)
    assert s.correction == 2
    assert month_credits(superuser) == 3


async def test_a_balance_increase_keeps_the_reservation(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    # A plan renewal raises the balance. The counter keeps the reserved credit.
    credits_mode(superuser, "0.005")
    r1 = await reserve(db)
    async with await wconn(db) as conn:
        await budget.settle(conn, r1, credits_remaining=5)
    r2 = await reserve(db)
    async with await wconn(db) as conn:
        s = await budget.settle(conn, r2, credits_remaining=19_999)
    assert s.credits_used == 1
    assert month_credits(superuser) == 2


async def test_correction_counts_against_the_cap(db: dict[str, str], superuser: psycopg.Connection) -> None:
    credits_mode(superuser, "0.01", cap="0.05")  # 5 credits (monthly_cap_usd has 2 decimals)
    r = await reserve(db)
    async with await wconn(db) as conn:
        await budget.settle(conn, r, credits_used=5)
    exc = await refused(db)
    assert exc.limit == "monthly_cap"


async def test_correction_adds_the_run_cost(db: dict[str, str], superuser: psycopg.Connection) -> None:
    credits_mode(superuser, "0.005")
    run_id = one(superuser, "INSERT INTO jobs.run (kind, requested_by) VALUES ('pull', 'test') RETURNING id")
    r = await reserve(db, run_id=run_id)
    async with await wconn(db) as conn:
        await budget.settle(conn, r, credits_used=3)
    assert one(superuser, "SELECT cost_usd FROM jobs.run WHERE id = %s", run_id) == Decimal("0.0150")


async def test_release_returns_the_credit(db: dict[str, str], superuser: psycopg.Connection) -> None:
    credits_mode(superuser, "0.005")
    r = await reserve(db)
    async with await wconn(db) as conn:
        await budget.release(conn, r)
    row = superuser.execute(
        "SELECT requests, credits FROM jobs.provider_usage WHERE provider_key = %s", (PROVIDER,)
    ).fetchone()
    assert row == (0, 0)


# ---------------------------------------------------------------- daily limits, request limits, calendar


async def test_daily_credit_limit_refuses_and_the_next_day_resets_it(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    set_provider(superuser, daily_credit_limit=2)
    await reserve(db)
    await reserve(db)
    exc = await refused(db)
    assert exc.limit == "daily_credits"
    await reserve(db, at=datetime(2026, 11, 17, 0, 30, tzinfo=DENVER))


async def test_first_load_phase_uses_its_daily_limit(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    set_provider(superuser, daily_credit_limit=1, first_load_daily_credit_limit=3, budget_phase="first_load")
    for _ in range(3):
        await reserve(db)
    assert (await refused(db)).limit == "daily_credits"


async def test_day_and_month_use_denver_time(db: dict[str, str], superuser: psycopg.Connection) -> None:
    credits_mode(superuser, "0.01", cap="0.05")  # 5 credits (monthly_cap_usd has 2 decimals)
    preload(superuser, 4, day="2026-11-02")
    # 23:30 on 30 November in Denver is 1 December in UTC. It is still November for the counter.
    r = await reserve(db, at=datetime(2026, 11, 30, 23, 30, tzinfo=DENVER))
    assert str(r.day) == "2026-11-30"
    assert (await refused(db, at=datetime(2026, 11, 30, 23, 45, tzinfo=DENVER))).limit == "monthly_cap"
    # A new calendar month starts a new count.
    r = await reserve(db, at=datetime(2026, 12, 1, 0, 30, tzinfo=DENVER))
    assert str(r.day) == "2026-12-01"


async def test_request_limits_apply(db: dict[str, str], superuser: psycopg.Connection) -> None:
    set_provider(superuser, daily_request_budget=1)
    await reserve(db)
    assert (await refused(db)).limit == "daily_requests"
    set_provider(superuser, daily_request_budget=None, monthly_request_limit=1)
    assert (await refused(db)).limit == "monthly_requests"


async def test_free_provider_counts_requests(db: dict[str, str], superuser: psycopg.Connection) -> None:
    await reserve(db)
    await reserve(db)
    row = superuser.execute(
        "SELECT requests, credits, cost_usd FROM jobs.provider_usage WHERE provider_key = %s", (PROVIDER,)
    ).fetchone()
    assert row == (2, 2, Decimal("0"))


async def test_credits_per_request(db: dict[str, str], superuser: psycopg.Connection) -> None:
    credits_mode(superuser, "0.005", cap="0.1")  # 20 credits
    set_provider(superuser, credits_per_request=10)
    await reserve(db)
    await reserve(db)
    assert (await refused(db)).limit == "monthly_cap"
    assert month_credits(superuser) == 20


# ---------------------------------------------------------------- refusal records and alerts


async def test_refusal_writes_one_ledger_row_and_one_alert_each_month(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.01", cap="0.01")  # 1 credit
    await reserve(db, host=HOST)
    for _ in range(3):
        await refused(db, host=HOST)
    assert one(superuser, "SELECT count(*) FROM jobs.request_log WHERE outcome = 'budget'") == 3
    row = superuser.execute(
        "SELECT host, provider_key, method, status_code FROM jobs.request_log"
        " WHERE outcome = 'budget' LIMIT 1"
    ).fetchone()
    assert row == (HOST, PROVIDER, "GET", None)
    assert one(superuser, "SELECT count(*) FROM ops.notification WHERE kind = 'provider.budget'") == 1


async def test_usage_alerts_at_50_80_and_95_percent(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    set_provider(superuser, alert_target_credits=20)
    for _ in range(20):
        await reserve(db)
    levels = superuser.execute(
        "SELECT (refs->>'level')::int FROM ops.notification WHERE kind = 'provider.usage' ORDER BY 1"
    ).fetchall()
    assert [r[0] for r in levels] == [50, 80, 95]


# ---------------------------------------------------------------- manual refresh


async def test_manual_refresh_limit(db: dict[str, str], superuser: psycopg.Connection) -> None:
    async with await wconn(db) as conn:
        await budget.claim_manual_refresh(conn, PROVIDER, at=NOON)
        await budget.claim_manual_refresh(conn, PROVIDER, at=NOON)
        with pytest.raises(BudgetExceeded) as info:
            await budget.claim_manual_refresh(conn, PROVIDER, at=NOON)
        assert info.value.limit == "manual_refresh"
        await budget.claim_manual_refresh(conn, PROVIDER, at=datetime(2026, 11, 17, 9, 0, tzinfo=DENVER))


# ---------------------------------------------------------------- usage summary


async def test_read_usage(db: dict[str, str], superuser: psycopg.Connection) -> None:
    credits_mode(superuser, "0.005")
    preload(superuser, 100)
    r = await reserve(db)
    async with await wconn(db) as conn:
        await budget.settle(conn, r, credits_remaining=500)
        usage = await budget.read_usage(conn, PROVIDER, at=NOON)
    assert usage.credits_today == 1
    assert usage.credits_month == 101
    assert usage.spend_month_usd == Decimal("0.505")
    assert usage.monthly_credit_cap == 10_000
    assert usage.vendor_balance == 500


# ---------------------------------------------------------------- the budgeted client and E-11


class Recorder:
    """Egress double. It records each call and answers with a fixed response."""

    def __init__(
        self, response: fakes.FakeResponse | None = None, error: BaseException | None = None
    ) -> None:
        self.calls = 0
        self.response = response or fakes.FakeResponse(200, body={"items": []})
        self.error = error

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kw: Any
    ) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.response


async def test_e11_cap_of_5_credits_stops_the_sixth_request(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.01", cap="0.05")  # 5 credits (monthly_cap_usd has 2 decimals)
    inner = Recorder()
    pool = fakes.worker_pool(db["worker"])
    await pool.open(wait=True)
    try:
        client = BudgetedClient(pool, inner)
        for _ in range(5):
            await client.request("GET", f"https://{HOST}/x", provider_key=PROVIDER, run_id=None)
        with pytest.raises(BudgetExceeded):
            await client.request("GET", f"https://{HOST}/x", provider_key=PROVIDER, run_id=None)
    finally:
        await pool.close()
    assert inner.calls == 5
    assert month_credits(superuser) == 5
    assert one(superuser, "SELECT count(*) FROM jobs.request_log WHERE outcome = 'budget'") == 1


async def test_e11_run_ends_with_outcome_budget(db: dict[str, str], superuser: psycopg.Connection) -> None:
    """E-11 through the connector framework: the run result is budget, and 5 requests left."""
    credits_mode(superuser, "0.01", cap="0.05", key=fakes.PROVIDER)  # 5 credits
    superuser.execute("UPDATE jobs.provider SET enabled = true WHERE key = %s", (fakes.PROVIDER,))
    superuser.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    pool = fakes.worker_pool(db["worker"])
    await pool.open(wait=True)
    try:
        inner = fakes.FakeEgress(pool, [fakes.page({"id": 1, "value": 1})])
        result = await execute_run(
            pool, get_connector("w01-pages"), params={"pages": 6}, egress=BudgetedClient(pool, inner)
        )
    finally:
        await pool.close()
    assert result.outcome == "budget"
    assert len(inner.calls) == 5
    assert one(superuser, "SELECT outcome FROM jobs.run WHERE id = %s", result.run_id) == "budget"
    assert one(superuser, "SELECT count(*) FROM jobs.request_log WHERE outcome = 'ok'") == 5
    assert one(superuser, "SELECT count(*) FROM jobs.request_log WHERE outcome = 'budget'") == 1
    superuser.execute(
        "UPDATE jobs.provider SET billing_mode = 'free', credit_price_usd = NULL WHERE key = %s",
        (fakes.PROVIDER,),
    )


async def test_budgeted_client_corrects_from_the_header(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    responses = [fakes.FakeResponse(200, headers={"x-credits-remaining": v}) for v in ("100", "97")]
    pool = fakes.worker_pool(db["worker"])
    await pool.open(wait=True)
    try:
        for resp in responses:
            client = BudgetedClient(pool, Recorder(resp))
            await client.request("GET", f"https://{HOST}/x", provider_key=PROVIDER, run_id=None)
    finally:
        await pool.close()
    assert month_credits(superuser) == 4


async def test_budgeted_client_releases_a_refused_request(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    pool = fakes.worker_pool(db["worker"])
    await pool.open(wait=True)
    try:
        client = BudgetedClient(pool, Recorder(error=EgressDenied("Test refusal.")))
        with pytest.raises(EgressDenied):
            await client.request("GET", f"https://{HOST}/x", provider_key=PROVIDER, run_id=None)
        # A network error can happen after the request left. The reservation stays.
        client = BudgetedClient(pool, Recorder(error=ConnectionError("Test network error.")))
        with pytest.raises(ConnectionError):
            await client.request("GET", f"https://{HOST}/x", provider_key=PROVIDER, run_id=None)
    finally:
        await pool.close()
    assert month_credits(superuser) == 1


async def test_budgeted_client_run_credit_limit(db: dict[str, str], superuser: psycopg.Connection) -> None:
    credits_mode(superuser, "0.005")
    inner = Recorder()
    pool = fakes.worker_pool(db["worker"])
    await pool.open(wait=True)
    try:
        client = BudgetedClient(pool, inner, run_credit_limit=budget.search_run_credit_limit(1))  # 4
        for _ in range(4):
            await client.request("GET", f"https://{HOST}/x", provider_key=PROVIDER, run_id=None)
        with pytest.raises(budget.RunCreditLimitExceeded):
            await client.request("GET", f"https://{HOST}/x", provider_key=PROVIDER, run_id=None)
    finally:
        await pool.close()
    assert inner.calls == 4
    assert client.run_credits == 4


# ---------------------------------------------------------------- review fixes: a paid provider needs billing


async def test_realtyapi_provider_in_free_mode_is_refused_by_reserve(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    key = "realtyapi-redfin"
    set_provider(superuser, key, billing_mode="free", credit_price_usd=None, monthly_cap_usd=None)
    with pytest.raises(ProviderSettingsInvalid) as info:
        await reserve(db, key, host="redfin.realtyapi.io")
    assert "billing mode is free" in info.value.reason
    row = superuser.execute(
        "SELECT requests, credits, refused FROM jobs.provider_usage WHERE provider_key = %s", (key,)
    ).fetchone()
    assert row == (0, 0, 1)
    assert (
        one(superuser, "SELECT count(*) FROM ops.notification WHERE kind = 'provider.budget_settings'") == 1
    )


# ---------------------------------------------------------------- review fixes: vendor balance guard (pro)


async def settle_at(db: dict[str, str], r: budget.Reservation, remaining: int) -> budget.Settlement:
    async with await wconn(db) as conn:
        return await budget.settle(conn, r, credits_remaining=remaining)


async def test_pro_mode_stored_vendor_balance_of_1000_refuses_the_next_reservation(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    pro_mode(superuser)
    await settle_at(db, await reserve(db), 1_000)
    exc = await refused(db)
    assert exc.limit == "code_ceiling"
    assert "1000" in exc.reason
    assert month_credits(superuser) == 1


async def test_pro_mode_vendor_balance_above_the_margin_permits_the_reservation(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    pro_mode(superuser)
    await settle_at(db, await reserve(db), 1_001)
    r = await reserve(db)
    await settle_at(db, r, 1_000)
    assert (await refused(db)).limit == "code_ceiling"


async def test_pro_mode_guard_counts_open_reservations(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    pro_mode(superuser)
    await settle_at(db, await reserve(db), 1_005)
    for _ in range(5):
        await reserve(db)  # These requests wait for a response.
    assert (await refused(db)).limit == "code_ceiling"


async def test_pro_mode_guard_ignores_a_balance_older_than_the_maximum_age(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    # After a plan renewal no request leaves, so no new balance arrives.
    # An old balance must not block the provider forever.
    pro_mode(superuser)
    await settle_at(db, await reserve(db), 900)
    assert (await refused(db)).limit == "code_ceiling"
    superuser.execute(
        "UPDATE jobs.provider_usage SET vendor_balance_at = now() - %s WHERE vendor_balance_at IS NOT NULL",
        (budget.VENDOR_BALANCE_MAX_AGE + timedelta(minutes=5),),
    )
    await reserve(db)


async def test_pro_mode_guard_ignores_a_balance_of_an_earlier_billing_period(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    pro_mode(superuser)
    set_provider(superuser, billing_cycle_day=14)
    await settle_at(db, await reserve(db, at=datetime(2026, 11, 13, 12, 0, tzinfo=DENVER)), 900)
    assert (await refused(db, at=datetime(2026, 11, 13, 13, 0, tzinfo=DENVER))).limit == "code_ceiling"
    # 14 November starts a new plan cycle. The balance of 13 November is from the old cycle.
    await reserve(db, at=datetime(2026, 11, 14, 0, 30, tzinfo=DENVER))


async def test_a_plan_renewal_raises_the_stored_balance(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    pro_mode(superuser)
    await settle_at(db, await reserve(db), 900)
    assert (await refused(db)).limit == "code_ceiling"
    superuser.execute(
        "UPDATE jobs.provider_usage SET vendor_balance_at = now() - %s WHERE vendor_balance_at IS NOT NULL",
        (budget.VENDOR_BALANCE_MAX_AGE + timedelta(minutes=5),),
    )
    s = await settle_at(db, await reserve(db), 20_000)
    assert s.credits_used == 1 and s.vendor_balance == 20_000
    await reserve(db)
    async with await wconn(db) as conn:
        assert (await budget.read_usage(conn, PROVIDER, at=NOON)).vendor_balance == 20_000


async def test_a_small_purchase_raises_the_stored_balance_and_the_correction_continues(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    # Review fix: a rise of PRO_MARGIN_CREDITS or less with no overlapping request is a real rise.
    credits_mode(superuser, "0.005")
    await settle_at(db, await reserve(db), 40)
    # The owner buys 1000 credits. The next response shows 40 + 1000 - 1.
    s = await settle_at(db, await reserve(db), 1_039)
    assert (s.credits_used, s.correction) == (1, 0)
    async with await wconn(db) as conn:
        assert (await budget.read_usage(conn, PROVIDER, at=NOON)).vendor_balance == 1_039
    # The vendor now charges 2 credits for each request. The counter finds each one.
    s = await settle_at(db, await reserve(db), 1_037)
    assert (s.credits_used, s.correction) == (2, 1)
    s = await settle_at(db, await reserve(db), 1_035)
    assert (s.credits_used, s.correction) == (2, 1)
    assert month_credits(superuser) == 6


async def test_a_small_purchase_removes_the_failed_requests_of_the_old_balance(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    await settle_at(db, await reserve(db), 40)
    lost = await reserve(db)
    async with await wconn(db) as conn:
        await budget.abandon(conn, lost)
    await settle_at(db, await reserve(db), 538)
    assert one(superuser, "SELECT count(*) FROM jobs.provider_reservation") == 0
    # The failed request of the old balance does not hide a later use of 2 credits.
    s = await settle_at(db, await reserve(db), 536)
    assert (s.credits_used, s.correction) == (2, 1)


async def test_an_older_response_of_an_overlapping_request_does_not_raise_the_stored_balance(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    await settle_at(db, await reserve(db), 100)
    a = await reserve(db)
    b = await reserve(db)
    await settle_at(db, b, 98)
    # The response of A is older than the stored balance of B. The balance stays 98.
    await settle_at(db, a, 99)
    async with await wconn(db) as conn:
        assert (await budget.read_usage(conn, PROVIDER, at=NOON)).vendor_balance == 98


async def test_a_real_rise_during_an_overlap_is_stored_by_the_next_sequential_response(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    await settle_at(db, await reserve(db), 40)
    a = await reserve(db)
    b = await reserve(db)
    await settle_at(db, b, 39)
    # A purchase of 500 credits occurred before the response of A. The overlap hides it for now.
    await settle_at(db, a, 538)
    async with await wconn(db) as conn:
        assert (await budget.read_usage(conn, PROVIDER, at=NOON)).vendor_balance == 39
    await settle_at(db, await reserve(db), 537)
    async with await wconn(db) as conn:
        assert (await budget.read_usage(conn, PROVIDER, at=NOON)).vendor_balance == 537


# ---------------------------------------------------------------- review fixes: billing period


async def test_billing_cycle_day_sets_the_month_window(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.01", cap="0.05")  # 5 credits
    set_provider(superuser, billing_cycle_day=14)
    preload(superuser, 4, day="2026-11-13")  # The cycle before 14 November.
    for _ in range(5):
        await reserve(db)
    assert (await refused(db)).limit == "monthly_cap"
    # 1 December is in the same cycle. The calendar month does not reset the count.
    assert (await refused(db, at=datetime(2026, 12, 1, 0, 30, tzinfo=DENVER))).limit == "monthly_cap"
    await reserve(db, at=datetime(2026, 12, 14, 0, 30, tzinfo=DENVER))
    async with await wconn(db) as conn:
        usage = await budget.read_usage(conn, PROVIDER, at=NOON)
    assert (str(usage.period_start), str(usage.period_end)) == ("2026-11-14", "2026-12-14")
    assert usage.credits_month == 5


# ---------------------------------------------------------------- review fixes: open and failed requests


async def test_overlapping_settlements_in_reverse_order(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    await settle_at(db, await reserve(db), 100)
    a = await reserve(db)
    b = await reserve(db)
    # The vendor charged A (balance 99) and then B (balance 98). B settles first.
    sb = await settle_at(db, b, 98)
    sa = await settle_at(db, a, 99)
    assert (sb.credits_used, sb.correction) == (1, 0)
    assert (sa.credits_used, sa.correction) == (1, 0)
    sc = await settle_at(db, await reserve(db), 97)
    assert (sc.credits_used, sc.correction) == (1, 0)
    assert month_credits(superuser) == 4
    async with await wconn(db) as conn:
        assert (await budget.read_usage(conn, PROVIDER, at=NOON)).vendor_balance == 97
    assert one(superuser, "SELECT count(*) FROM jobs.provider_reservation") == 0


async def test_overlap_does_not_hide_a_request_that_costs_more(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    await settle_at(db, await reserve(db), 100)
    a = await reserve(db)
    b = await reserve(db)
    # B used 2 credits (balance 98) while A waited. The vendor charged A after that (balance 97).
    await settle_at(db, b, 98)
    sa = await settle_at(db, a, 97)
    assert sa.correction == 1
    assert month_credits(superuser) == 4  # 1 + 2 + 1: the vendor balance fell by 4 in all.


async def run_row(superuser: psycopg.Connection) -> int:
    return int(
        one(superuser, "INSERT INTO jobs.run (kind, requested_by) VALUES ('pull', 'test') RETURNING id")
    )


async def test_timeouts_then_a_response_give_no_correction_and_no_stop(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    run_id = await run_row(superuser)
    inner = Recorder(fakes.FakeResponse(200, headers={"x-credits-remaining": "100"}))
    pool = fakes.worker_pool(db["worker"])
    await pool.open(wait=True)
    try:
        client = BudgetedClient(pool, inner)
        url = f"https://{HOST}/x"
        await client.request("GET", url, provider_key=PROVIDER, run_id=run_id)
        # Three timeouts. The vendor charged each one (design 8.2 retries a timeout 3 times).
        inner.error = TimeoutError("Test timeout.")
        for _ in range(3):
            with pytest.raises(TimeoutError):
                await client.request("GET", url, provider_key=PROVIDER, run_id=run_id)
        inner.error = None
        inner.response = fakes.FakeResponse(200, headers={"x-credits-remaining": "96"})
        await client.request("GET", url, provider_key=PROVIDER, run_id=run_id)
    finally:
        await pool.close()
    assert client.balance_difference.get(run_id, 0) == 0
    assert client.run_credits == 5
    assert month_credits(superuser) == 5
    assert (
        one(superuser, "SELECT credit_corrections FROM jobs.provider_usage WHERE provider_key = %s", PROVIDER)
        == 0
    )
    assert one(superuser, "SELECT count(*) FROM jobs.provider_reservation") == 0
    assert one(superuser, "SELECT pause_reason IS NULL FROM jobs.provider WHERE key = %s", PROVIDER)


async def test_one_timeout_then_a_balance_drop_of_2_gives_correction_0(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    credits_mode(superuser, "0.005")
    await settle_at(db, await reserve(db), 100)
    lost = await reserve(db)
    async with await wconn(db) as conn:
        await budget.abandon(conn, lost)
    s = await settle_at(db, await reserve(db), 98)
    assert (s.credits_used, s.correction) == (1, 0)
    assert month_credits(superuser) == 3
