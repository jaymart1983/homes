"""The hard monthly cap of AiR (AIR-PLAN stream S3, "spend.py").

Rules (money guard, tests in tests/air/test_spend_unit.py and tests/app/test_air_spend_db.py):
1. The cap is the setting ai.monthly_cap_usd (default 100 USD). A bad value uses the default.
2. The spend of the cycle is the sum of ops.ai_usage.cost_usd of ALL features since the start of the
   billing cycle (budget.read_cycle, America/Denver). The open reservations count too.
3. Before each request, reserve() writes a high estimate: the prompt estimate plus the full max_tokens
   output (budget.estimate_attempt), plus 0.01 USD for each allowed web search. reserve() runs under one
   advisory lock. Two requests at the same time thus cannot both pass the last dollar.
4. reserve() raises CapReached when spent + reserved + estimate is more than the cap. No request is sent.
5. settle() writes the usage rows of the request and closes the reservation in one transaction.
   The usage rows replace the estimate. Web searches become one air_web row (usage.server_tool_use).
6. A reservation that nobody settles (a worker crash) stays for 15 minutes. Then the tick releases it.
7. An unknown model gets the Opus 5.5 price (budget.price_for). That is the highest known price row.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from psycopg import AsyncConnection

from scout.ai import budget

log = logging.getLogger("scout.air.spend")

SETTING_CAP = "ai.monthly_cap_usd"
DEFAULT_CAP_USD = Decimal(100)
FEATURES = ("air_chat", "air_summary", "air_research", "air_web")
#: Price of one web search: 10 USD for each 1,000 searches.
WEB_SEARCH_USD = Decimal("0.01")
#: High estimate of the tokens of one image block (an image of about 1.2 megapixels).
IMAGE_TOKENS = 1600
#: The tick releases an open reservation after this time.
RESERVATION_TTL_S = 15 * 60
# Advisory lock of the cap. High half "AiRC", low half 1.
_LOCK_KEY = (0x41695243 << 32) | 1
_CENT = Decimal("0.00001")


@dataclass(frozen=True)
class Spend:
    """The cap state (contract Spend of AIR-PLAN 3.5)."""

    cap_usd: Decimal
    spent_usd: Decimal
    reserved_usd: Decimal
    period_start: date
    resets_on: date

    @property
    def paused(self) -> bool:
        return self.spent_usd + self.reserved_usd >= self.cap_usd

    @property
    def left_usd(self) -> Decimal:
        return max(Decimal(0), self.cap_usd - self.spent_usd - self.reserved_usd)

    def allows(self, est_usd: Decimal) -> bool:
        """Return True when a request with this estimate keeps the total at or below the cap."""
        return self.spent_usd + self.reserved_usd + est_usd <= self.cap_usd

    def as_json(self) -> dict[str, Any]:
        return {
            "cap_usd": float(self.cap_usd),
            "spent_usd": float(self.spent_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "reserved_usd": float(self.reserved_usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "period_start": self.period_start.isoformat(),
            "resets_on": self.resets_on.isoformat(),
            "paused": self.paused,
        }


def money(value: Decimal) -> str:
    """Return a USD amount as text: "$100" for a whole number, else "$12.34"."""
    if value == value.to_integral_value():
        return f"${int(value)}"
    return f"${value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}"


def day_text(day: date) -> str:
    """Return a date as text, for example "December 1, 2026"."""
    return f"{day:%B} {day.day}, {day.year}"


def cap_text(spend: Spend) -> str:
    """Return the text that AiR shows when the cap is reached (AIR-PLAN S3, "Cap behaviour")."""
    limit, day = money(spend.cap_usd), day_text(spend.resets_on)
    return f"AiR reached the monthly limit of {limit}. It works again on {day}."


class CapReached(RuntimeError):
    """The monthly cap does not allow the request. No request was sent."""

    def __init__(self, spend: Spend, est_usd: Decimal = Decimal(0)) -> None:
        super().__init__(cap_text(spend))
        self.spend = spend
        self.est_usd = est_usd


# ---------------------------------------------------------------- estimates


def _count_images(messages: Any) -> int:
    count = 0
    for message in messages or []:
        content = message.get("content") if isinstance(message, Mapping) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, Mapping):
                continue
            if block.get("type") == "image":
                count += 1
            elif block.get("type") == "tool_result" and isinstance(block.get("content"), list):
                count += sum(
                    1 for b in block["content"] if isinstance(b, Mapping) and b.get("type") == "image"
                )
    return count


def _web_search_uses(tools: Any) -> int:
    uses = 0
    for tool in tools or []:
        if isinstance(tool, Mapping) and str(tool.get("type", "")).startswith("web_search"):
            uses += int(tool.get("max_uses") or 0)
    return uses


def estimate_usd(request: Mapping[str, Any]) -> Decimal:
    """Return a high cost estimate of one request in USD.

    The prompt estimate is one token for each 3 bytes of the JSON text, plus IMAGE_TOKENS for each image.
    The output is the full max_tokens. Each allowed web search adds WEB_SEARCH_USD.
    """
    model = str(request.get("model") or budget.UNKNOWN_MODEL_ROW)
    prompt = budget.estimate_prompt_tokens(request) + IMAGE_TOKENS * _count_images(request.get("messages"))
    attempt = budget.Attempt(
        model=model, input_tokens=prompt, output_tokens=int(request.get("max_tokens") or 0)
    )
    cost, _ = budget.cost_usd(attempt)
    return (cost + WEB_SEARCH_USD * _web_search_uses(request.get("tools"))).quantize(_CENT)


def web_searches(usage: Any) -> int:
    """Return the count of web searches of one response (usage.server_tool_use.web_search_requests)."""
    tool_use = (
        usage.get("server_tool_use")
        if isinstance(usage, Mapping)
        else getattr(usage, "server_tool_use", None)
    )
    if tool_use is None:
        return 0
    value = (
        tool_use.get("web_search_requests")
        if isinstance(tool_use, Mapping)
        else getattr(tool_use, "web_search_requests", None)
    )
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------- database


async def read_cap(conn: AsyncConnection) -> Decimal:
    """Return the cap in USD from the setting. A missing or bad value gives the default (100 USD)."""
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (SETTING_CAP,))
    row = await cur.fetchone()
    if row is None:
        return DEFAULT_CAP_USD
    try:
        value = Decimal(str(row[0]))
    except (InvalidOperation, ValueError):
        value = Decimal(-1)
    if not value.is_finite() or value < 0 or isinstance(row[0], bool):
        log.warning(
            "The setting %s is not a number of 0 or more. AiR uses %s USD.", SETTING_CAP, DEFAULT_CAP_USD
        )
        return DEFAULT_CAP_USD
    return value


async def cap_state(conn: AsyncConnection, now: datetime | None = None) -> Spend:
    """Return the cap, the spend of the cycle (all features) and the open reservations."""
    start, _ = await budget.read_cycle(conn, now)
    since = datetime.combine(start, time(0), budget.LOCAL_TZ)
    cur = await conn.execute(
        "SELECT (SELECT coalesce(sum(cost_usd), 0) FROM ops.ai_usage WHERE created_at >= %s),"
        "       (SELECT coalesce(sum(est_usd), 0) FROM ops.ai_reservation WHERE released_at IS NULL)",
        (since,),
    )
    row = await cur.fetchone()
    spent = Decimal(row[0]) if row else Decimal(0)
    reserved = Decimal(row[1]) if row else Decimal(0)
    return Spend(await read_cap(conn), spent, reserved, start, budget.next_cycle_start(start))


async def reserve(
    conn: AsyncConnection,
    feature: str,
    est_usd: Decimal,
    *,
    thread_id: int | None = None,
    run_id: int | None = None,
    now: datetime | None = None,
) -> int:
    """Write a reservation and return its id. Raise CapReached when the cap does not allow it."""
    if feature not in FEATURES:
        raise ValueError(f"The AiR feature {feature!r} is not known.")
    est = max(Decimal(0), Decimal(est_usd)).quantize(_CENT)
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
        state = await cap_state(conn, now)
        if not state.allows(est):
            raise CapReached(state, est)
        cur = await conn.execute(
            "INSERT INTO ops.ai_reservation (feature, est_usd, thread_id, run_id) VALUES (%s, %s, %s, %s)"
            " RETURNING id",
            (feature, est, thread_id, run_id),
        )
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


async def release(conn: AsyncConnection, reservation_id: int | None) -> None:
    """Close a reservation with no usage (the request did not leave)."""
    if reservation_id is None:
        return
    await conn.execute(
        "UPDATE ops.ai_reservation SET released_at = now() WHERE id = %s AND released_at IS NULL",
        (reservation_id,),
    )


async def settle(
    conn: AsyncConnection,
    reservation_id: int | None,
    feature: str,
    attempts: Sequence[budget.Attempt] | Iterable[budget.Attempt],
    *,
    effort: str | None = None,
    tool_rounds: int = 0,
    estimated: bool = False,
    web_search_count: int = 0,
    thread_id: int | None = None,
    run_id: int | None = None,
) -> Decimal:
    """Write the usage rows of one request and close its reservation. Return the cost in USD."""
    attempts = list(attempts)
    total = Decimal(0)
    async with conn.transaction():
        ids: list[int] = []
        if attempts:
            ids = await budget.record_usage(
                conn, feature, attempts, effort=effort, tool_rounds=tool_rounds, estimated=estimated
            )
            for a in attempts:
                total += budget.cost_usd(a)[0]
        if web_search_count > 0:
            web_cost = (WEB_SEARCH_USD * web_search_count).quantize(_CENT)
            cur = await conn.execute(
                "INSERT INTO ops.ai_usage (feature, model, attempt, effort, input_tokens, cache_write_tokens,"
                " cache_read_tokens, output_tokens, tool_rounds, cost_usd, price_known)"
                " VALUES ('air_web', 'web_search', 1, NULL, 0, 0, 0, %s, %s, %s, true) RETURNING id",
                (0, min(tool_rounds, 32767), web_cost),
            )
            row = await cur.fetchone()
            if row is not None:
                ids.append(int(row[0]))
            total += web_cost
        if ids and (thread_id is not None or run_id is not None):
            await conn.execute(
                "UPDATE ops.ai_usage SET thread_id = %s, run_id = %s WHERE id = ANY(%s)",
                (thread_id, run_id, ids),
            )
        await release(conn, reservation_id)
        if run_id is not None and total:
            await conn.execute(
                "UPDATE core.air_run SET spent_usd = spent_usd + %s, updated_at = now() WHERE id = %s",
                (total, run_id),
            )
    return total


async def release_stale(conn: AsyncConnection, older_than_s: int = RESERVATION_TTL_S) -> int:
    """Release each reservation older than the limit. Return the count. The tick calls this."""
    cur = await conn.execute(
        "UPDATE ops.ai_reservation SET released_at = now()"
        " WHERE released_at IS NULL AND created_at < now() - make_interval(secs => %s)",
        (older_than_s,),
    )
    return cur.rowcount or 0
