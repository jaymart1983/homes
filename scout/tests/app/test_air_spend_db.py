"""Money guard of AiR against a real database (AIR-PLAN S3, written first).

Checks: the cap blocks at 100 USD; open reservations count; two reservations at the same time cannot both
pass the last dollars; settle replaces the reservation with the usage rows; an unknown model is priced at
Opus 5.5; the cycle rolls over; the tick releases an old reservation.
Set SCOUT_TEST_PG_URL (tests/app/conftest.py). scout/ops/ci/app-db-tests.sh runs this module.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest

from scout.ai import budget
from scout.air import spend
from tests.air import dbutil
from tests.app.conftest import ROLE_PASSWORD, apply_migrations

DENVER = ZoneInfo("America/Denver")
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=DENVER)


@pytest.fixture(scope="module")
def adb() -> Iterator[dict[str, Any]]:
    with dbutil.air_database("airs", apply_migrations, ROLE_PASSWORD) as data:
        yield data


@pytest.fixture
def worker(adb: dict[str, Any]) -> str:
    dbutil.clean(adb["dsn"])
    return adb["worker"]


def run(dsn: str, fn: Callable[[psycopg.AsyncConnection], Awaitable[Any]]) -> Any:
    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            return await fn(conn)

    return asyncio.run(main())


def test_the_cap_is_100_usd(adb: dict[str, Any], worker: str) -> None:
    state = run(worker, lambda c: spend.cap_state(c, NOW))
    assert state.cap_usd == Decimal(100)
    assert state.spent_usd == 0 and not state.paused


def test_cap_blocks_at_100(adb: dict[str, Any], worker: str) -> None:
    dbutil.add_spend(adb["dsn"], "99.95", at=NOW)
    rid = run(worker, lambda c: spend.reserve(c, "air_chat", Decimal("0.05"), now=NOW))
    assert rid > 0
    with pytest.raises(spend.CapReached) as err:
        run(worker, lambda c: spend.reserve(c, "air_chat", Decimal("0.01"), now=NOW))
    assert "monthly limit of $100" in str(err.value)
    assert err.value.spend.paused


def test_all_features_count(adb: dict[str, Any], worker: str) -> None:
    dbutil.add_spend(adb["dsn"], "60", feature="chat", at=NOW)
    dbutil.add_spend(adb["dsn"], "40", feature="air_research", at=NOW)
    with pytest.raises(spend.CapReached):
        run(worker, lambda c: spend.reserve(c, "air_chat", Decimal("0.01"), now=NOW))


def test_reservations_count(adb: dict[str, Any], worker: str) -> None:
    run(worker, lambda c: spend.reserve(c, "air_research", Decimal("70"), now=NOW))
    state = run(worker, lambda c: spend.cap_state(c, NOW))
    assert state.reserved_usd == Decimal("70")
    with pytest.raises(spend.CapReached):
        run(worker, lambda c: spend.reserve(c, "air_research", Decimal("30.01"), now=NOW))
    run(worker, lambda c: spend.reserve(c, "air_chat", Decimal("30"), now=NOW))


def test_concurrent_reserves_under_the_lock(adb: dict[str, Any], worker: str) -> None:
    dbutil.add_spend(adb["dsn"], "90", at=NOW)

    async def main() -> list[Any]:
        async def one() -> Any:
            async with await psycopg.AsyncConnection.connect(worker, autocommit=True) as conn:
                try:
                    return await spend.reserve(conn, "air_chat", Decimal("6"), now=NOW)
                except spend.CapReached as exc:
                    return exc

        return await asyncio.gather(*(one() for _ in range(4)))

    results = asyncio.run(main())
    passed = [r for r in results if isinstance(r, int)]
    assert len(passed) == 1
    state = run(worker, lambda c: spend.cap_state(c, NOW))
    assert state.spent_usd + state.reserved_usd <= state.cap_usd


def test_settle_replaces_the_reservation(adb: dict[str, Any], worker: str) -> None:
    rid = run(worker, lambda c: spend.reserve(c, "air_chat", Decimal("5"), now=NOW))
    attempt = budget.Attempt(budget.SONNET_5_5, input_tokens=100_000, output_tokens=1000)

    cost = run(
        worker,
        lambda c: spend.settle(
            c, rid, "air_chat", [attempt], effort="low", tool_rounds=1, web_search_count=2
        ),
    )
    assert cost == Decimal("0.21") + Decimal("0.02")
    state = run(worker, lambda c: spend.cap_state(c))
    assert state.reserved_usd == 0
    with psycopg.connect(adb["dsn"]) as conn:
        rows = conn.execute("SELECT feature, model, cost_usd FROM ops.ai_usage ORDER BY id").fetchall()
        released = conn.execute(
            "SELECT released_at IS NOT NULL FROM ops.ai_reservation WHERE id = %s", (rid,)
        )
        assert released.fetchone()[0]
    assert [(f, m) for f, m, _ in rows] == [("air_chat", "claude-sonnet-5-5"), ("air_web", "web_search")]
    assert rows[1][2] == Decimal("0.02")


def test_unknown_model_is_priced_at_opus(adb: dict[str, Any], worker: str) -> None:
    rid = run(worker, lambda c: spend.reserve(c, "air_research", Decimal("1")))
    attempt = budget.Attempt("claude-future-9", input_tokens=1_000_000, output_tokens=0)
    cost = run(worker, lambda c: spend.settle(c, rid, "air_research", [attempt]))
    assert cost == Decimal("4")  # The Opus 5.5 input price.
    with psycopg.connect(adb["dsn"]) as conn:
        known = conn.execute(
            "SELECT price_known FROM ops.ai_usage WHERE model = 'claude-future-9'"
        ).fetchone()
    assert known[0] is False


def test_cycle_rollover(adb: dict[str, Any], worker: str) -> None:
    dbutil.add_spend(adb["dsn"], "100", at=datetime(2026, 10, 31, 23, 0, tzinfo=DENVER))
    state = run(worker, lambda c: spend.cap_state(c, NOW))
    assert state.spent_usd == 0 and not state.paused
    assert state.period_start.isoformat() == "2026-11-01"
    assert state.resets_on.isoformat() == "2026-12-01"
    late = datetime(2026, 10, 31, 12, 0, tzinfo=DENVER)
    assert run(worker, lambda c: spend.cap_state(c, late)).paused


def test_bad_cap_setting_uses_100(adb: dict[str, Any], worker: str) -> None:
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        conn.execute("UPDATE ops.setting SET value = '\"lots\"'::jsonb WHERE key = 'ai.monthly_cap_usd'")
    assert run(worker, lambda c: spend.read_cap(c)) == Decimal(100)


def test_tick_releases_old_reservations(adb: dict[str, Any], worker: str) -> None:
    rid = run(worker, lambda c: spend.reserve(c, "air_chat", Decimal("50")))
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE ops.ai_reservation SET created_at = now() - interval '20 minutes' WHERE id = %s", (rid,)
        )
    assert run(worker, lambda c: spend.release_stale(c)) == 1
    assert run(worker, lambda c: spend.cap_state(c)).reserved_usd == 0


def test_app_role_can_read_but_not_reserve(adb: dict[str, Any], worker: str) -> None:
    run(adb["app"], lambda c: spend.cap_state(c))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        run(adb["app"], lambda c: spend.reserve(c, "air_chat", Decimal("1")))
