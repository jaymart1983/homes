"""Database tests for scout.ai.budget.record_usage(): the price of a dated model id and the
unknown-model notice (one notice for each model and billing cycle)."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import psycopg

from scout.ai import budget


def _q(db: dict, query: str, *params: Any) -> list[tuple]:
    with psycopg.connect(db["dsn"]) as conn:
        return conn.execute(query, params).fetchall()  # type: ignore[arg-type]


async def _record(db: dict, model: str, times: int = 1) -> None:
    async with await psycopg.AsyncConnection.connect(db["worker"], autocommit=True) as conn:
        for _ in range(times):
            await budget.record_usage(
                conn, "parser", [budget.Attempt(model, input_tokens=1_000_000, output_tokens=0)]
            )


NOTICES = "SELECT refs->>'model', count(*) FROM ops.notification WHERE kind = 'ai.unknown_model' GROUP BY 1"


def test_dated_model_id_is_a_known_price_and_gives_no_notice(db: dict) -> None:
    asyncio.run(_record(db, "claude-sonnet-5-5-20260915"))
    rows = _q(db, "SELECT model, cost_usd, price_known FROM ops.ai_usage")
    assert rows == [("claude-sonnet-5-5-20260915", Decimal("2.00000"), True)]
    assert _q(db, NOTICES) == []


def test_unknown_model_gives_one_notice_for_each_model_and_cycle(db: dict) -> None:
    asyncio.run(_record(db, "claude-new-x", times=3))
    asyncio.run(_record(db, "claude-new-x-20260915", times=2))
    asyncio.run(_record(db, "claude-new-y"))
    usage = _q(db, "SELECT count(*), bool_or(price_known), sum(cost_usd) FROM ops.ai_usage")
    assert usage == [(6, False, Decimal("24.00000"))]
    assert sorted(_q(db, NOTICES)) == [("claude-new-x", 1), ("claude-new-y", 1)]

    # A notice of an earlier billing cycle does not stop the notice of this cycle.
    _q(db, "UPDATE ops.notification SET created_at = now() - interval '70 days' WHERE true RETURNING id")
    asyncio.run(_record(db, "claude-new-x"))
    assert sorted(_q(db, NOTICES)) == [("claude-new-x", 2), ("claude-new-y", 1)]
