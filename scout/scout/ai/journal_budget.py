"""AI cost rows and caps of each billing cycle (PLAN.md section 8.1, subsystem-shared-chat.md 4.5 and 8).

Work package JRN-01 adds this module with the journal cap. The merge of rebuild/phase-2 moved it here from
budget.py, because SUB-01 wrote a different budget.py. Both modules write the same ops.ai_usage rows.
TODO: Merge this module into scout/ai/budget.py and use one API.

Rules:
1. Each Claude API attempt writes one ops.ai_usage row. The cost comes from the price row of the model of
   that attempt. A server-side fallback attempt with another model writes a second row (attempt 2).
2. An unknown model uses the Opus 5.5 price row and gets price_known = false.
3. A Haiku 5.5 prompt over 100,000 tokens (cache reads and cache writes included) costs 5 times more.
4. Each cap counts its own features only. The parser cap cannot use the reserved journal cap.
5. The caps count by the billing cycle. The setting ai.billing_cycle_day (1 to 28) gives the first day of
   each cycle in America/Denver. The setting ai.route_b_active selects the lower caps.
6. A request starts only when the spent cost plus the estimate of the request stays at or below the cap.
7. A bad setting value fails closed: a bad route B value counts as active (the lower caps apply).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

log = logging.getLogger(__name__)

LOCAL_TZ = ZoneInfo("America/Denver")
FEATURES = frozenset({"chat", "chat_summary", "parser", "parser_summary", "journal"})

CYCLE_DAY_KEY = "ai.billing_cycle_day"
ROUTE_B_KEY = "ai.route_b_active"

MILLION = Decimal(1_000_000)
HAIKU_LONG_PROMPT_TOKENS = 100_000
HAIKU_LONG_PROMPT_FACTOR = Decimal(5)
# A rough token count of a text for the estimate: 3 characters for each token (a high count).
CHARS_PER_TOKEN = 3


@dataclass(frozen=True)
class PriceRow:
    """List prices in USD for each million tokens (research/shared-ai-chat.md, verification item 6)."""

    input: Decimal
    output: Decimal
    cache_write_5m: Decimal
    cache_write_1h: Decimal
    cache_read: Decimal


def _row(inp: str, out: str, read: str) -> PriceRow:
    i = Decimal(inp)
    # Cache writes: 1.25 times the input price for the 5-minute TTL, 2 times for the 1-hour TTL.
    return PriceRow(i, Decimal(out), i * Decimal("1.25"), i * 2, Decimal(read))


PRICES: dict[str, PriceRow] = {
    "claude-opus-5-5": _row("4", "20", "0.20"),
    "claude-sonnet-5-5": _row("2", "10", "0.10"),
    "claude-sonnet-5": _row("2", "10", "0.20"),
    "claude-haiku-5-5": _row("0.10", "0.50", "0.01"),
}
FALLBACK_PRICE_MODEL = "claude-opus-5-5"


@dataclass(frozen=True)
class Cap:
    """One cap: the features that it counts, and its limits in USD."""

    key: str
    features: frozenset[str]
    normal_usd: Decimal
    route_b_usd: Decimal


CAPS: dict[str, Cap] = {
    "chat": Cap("chat", frozenset({"chat", "chat_summary"}), Decimal(50), Decimal(20)),
    "journal": Cap("journal", frozenset({"journal"}), Decimal(5), Decimal(4)),
    "parser": Cap("parser", frozenset({"parser", "parser_summary"}), Decimal(10), Decimal(6)),
}


class CapReached(Exception):
    """The cap of the feature does not allow the request. No request was sent."""

    def __init__(self, status: CapStatus, estimate: Decimal) -> None:
        super().__init__(
            f"The {status.cap.key} cap is {status.limit} USD for the cycle from "
            f"{status.cycle_start.date().isoformat()}. Spent: {status.spent} USD. "
            f"The request estimate is {estimate} USD. The request did not start."
        )
        self.status = status
        self.estimate = estimate


@dataclass(frozen=True)
class UsageCounts:
    """Token counts of one attempt."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0

    @property
    def cache_write_tokens(self) -> int:
        return self.cache_write_5m_tokens + self.cache_write_1h_tokens

    @property
    def prompt_tokens(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens


@dataclass(frozen=True)
class Attempt:
    """One billed attempt of a response: the model and its token counts."""

    model: str
    counts: UsageCounts


@dataclass(frozen=True)
class UsageRecord:
    id: int
    model: str
    attempt: int
    cost_usd: Decimal
    price_known: bool


@dataclass(frozen=True)
class CapStatus:
    cap: Cap
    limit: Decimal
    spent: Decimal
    cycle_start: datetime
    route_b_active: bool

    @property
    def remaining(self) -> Decimal:
        return max(Decimal(0), self.limit - self.spent)


# Prices --------------------------------------------------------------------------------------------------


def price_row(model: str) -> tuple[PriceRow, bool]:
    """Return the price row of a model and True. Return the Opus 5.5 row and False for an unknown model."""
    name = (model or "").strip().lower()
    if name in PRICES:
        return PRICES[name], True
    # A response can name a model with a date suffix, for example claude-sonnet-5-5-20261101.
    for key in sorted(PRICES, key=len, reverse=True):
        if name.startswith(key + "-") and name[len(key) + 1 :].isdigit():
            return PRICES[key], True
    return PRICES[FALLBACK_PRICE_MODEL], False


def cost_usd(model: str, counts: UsageCounts) -> tuple[Decimal, bool]:
    """Return the list cost of one attempt in USD (5 decimals) and price_known."""
    row, known = price_row(model)
    total = (
        Decimal(counts.input_tokens) * row.input
        + Decimal(counts.output_tokens) * row.output
        + Decimal(counts.cache_read_tokens) * row.cache_read
        + Decimal(counts.cache_write_5m_tokens) * row.cache_write_5m
        + Decimal(counts.cache_write_1h_tokens) * row.cache_write_1h
    ) / MILLION
    if row is PRICES["claude-haiku-5-5"] and counts.prompt_tokens > HAIKU_LONG_PROMPT_TOKENS:
        total *= HAIKU_LONG_PROMPT_FACTOR
    return total.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP), known


def estimate_usd(models: Iterable[str], prompt_chars: int, max_output_tokens: int) -> Decimal:
    """Return a high estimate of one request: the most expensive model of the list, all input new."""
    tokens_in = prompt_chars // CHARS_PER_TOKEN + 1
    best = Decimal(0)
    for model in models:
        cost, _ = cost_usd(model, UsageCounts(input_tokens=tokens_in, output_tokens=max_output_tokens))
        best = max(best, cost)
    return best


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _int(value: Any) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def _counts(usage: Any) -> UsageCounts:
    write_total = _int(_get(usage, "cache_creation_input_tokens"))
    detail = _get(usage, "cache_creation")
    write_1h = _int(_get(detail, "ephemeral_1h_input_tokens")) if detail is not None else 0
    write_1h = min(write_1h, write_total)
    return UsageCounts(
        input_tokens=_int(_get(usage, "input_tokens")),
        output_tokens=_int(_get(usage, "output_tokens")),
        cache_read_tokens=_int(_get(usage, "cache_read_input_tokens")),
        cache_write_5m_tokens=write_total - write_1h,
        cache_write_1h_tokens=write_1h,
    )


def attempts_of(message: Any) -> list[Attempt]:
    """Return the billed attempts of a response, in order.

    A response with usage.iterations (server-side fallback or a server tool loop) gives one attempt for
    each "message" or "fallback_message" entry. Other responses give one attempt from the top-level usage.
    """
    usage = _get(message, "usage")
    top_model = str(_get(message, "model") or "")
    if usage is None:
        return [Attempt(top_model, UsageCounts())]
    out: list[Attempt] = []
    for entry in _get(usage, "iterations") or []:
        if _get(entry, "type") not in ("message", "fallback_message"):
            continue
        out.append(Attempt(str(_get(entry, "model") or top_model), _counts(entry)))
    return out or [Attempt(top_model, _counts(usage))]


# Settings and cycle --------------------------------------------------------------------------------------


async def _setting(conn: AsyncConnection, key: str) -> Any:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (key,))
    row = await cur.fetchone()
    if row is None:
        return None
    value = row[0]
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


async def read_cycle_day(conn: AsyncConnection) -> int:
    """Return the setting ai.billing_cycle_day. A missing or bad value gives 1."""
    value = await _setting(conn, CYCLE_DAY_KEY)
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 28:
        return value
    if value is not None:
        log.warning("The setting %s is not a number from 1 to 28. Scout uses day 1.", CYCLE_DAY_KEY)
    return 1


async def read_route_b_active(conn: AsyncConnection) -> bool:
    """Return the setting ai.route_b_active. A missing value gives False. A bad value gives True."""
    value = await _setting(conn, ROUTE_B_KEY)
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    log.warning("The setting %s is not true or false. Scout uses the lower route B caps.", ROUTE_B_KEY)
    return True


def cycle_start(now: datetime, day: int) -> datetime:
    """Return the start of the billing cycle that holds now: 00:00 local time on the cycle day."""
    if now.tzinfo is None:
        raise ValueError("now must have a time zone.")
    local = now.astimezone(LOCAL_TZ)
    year, month = local.year, local.month
    if local.day < day:
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return datetime(year, month, day, tzinfo=LOCAL_TZ)


async def spent_usd(conn: AsyncConnection, features: Iterable[str], since: datetime) -> Decimal:
    cur = await conn.execute(
        "SELECT coalesce(sum(cost_usd), 0) FROM ops.ai_usage WHERE feature = ANY(%s) AND created_at >= %s",
        (sorted(features), since),
    )
    row = await cur.fetchone()
    return Decimal(row[0] if row else 0)


async def cap_status(conn: AsyncConnection, cap_key: str, *, now: datetime | None = None) -> CapStatus:
    """Return the limit and the spent cost of a cap in the current billing cycle."""
    cap = CAPS[cap_key]
    now = now or datetime.now(UTC)
    start = cycle_start(now, await read_cycle_day(conn))
    route_b = await read_route_b_active(conn)
    limit = cap.route_b_usd if route_b else cap.normal_usd
    return CapStatus(cap, limit, await spent_usd(conn, cap.features, start), start, route_b)


async def require_room(
    conn: AsyncConnection, cap_key: str, estimate: Decimal, *, now: datetime | None = None
) -> CapStatus:
    """Raise CapReached when the spent cost plus the estimate is above the cap. Else return the status."""
    status = await cap_status(conn, cap_key, now=now)
    if status.spent + estimate > status.limit:
        raise CapReached(status, estimate)
    return status


# Usage rows ----------------------------------------------------------------------------------------------


async def record_usage(
    conn: AsyncConnection,
    feature: str,
    model: str,
    counts: UsageCounts,
    *,
    attempt: int = 1,
    effort: str | None = None,
    message_id: int | None = None,
    tool_rounds: int = 0,
) -> UsageRecord:
    """Write one ops.ai_usage row. Return its id and cost."""
    if feature not in FEATURES:
        raise ValueError(f"The AI feature {feature!r} is not known.")
    cost, known = cost_usd(model, counts)
    model_text = (model or "unknown")[:120]
    cur = await conn.execute(
        """
        INSERT INTO ops.ai_usage (feature, message_id, model, attempt, effort, input_tokens,
                                  cache_write_tokens, cache_read_tokens, output_tokens, tool_rounds, cost_usd,
                                  price_known)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            feature,
            message_id,
            model_text,
            attempt,
            effort,
            counts.input_tokens,
            counts.cache_write_tokens,
            counts.cache_read_tokens,
            counts.output_tokens,
            tool_rounds,
            cost,
            known,
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    if not known:
        log.warning("The model %r has no price row. Scout counted the Opus 5.5 price.", model_text)
    return UsageRecord(int(row[0]), model_text, attempt, cost, known)


async def record_message_usage(
    conn: AsyncConnection, feature: str, message: Any, *, effort: str | None = None
) -> list[UsageRecord]:
    """Write one ops.ai_usage row for each billed attempt of a response. The last row is the served one."""
    out = []
    for n, att in enumerate(attempts_of(message), start=1):
        out.append(
            await record_usage(conn, feature, att.model, att.counts, attempt=min(n, 32767), effort=effort)
        )
    return out


def next_cycle_start(now: datetime, day: int) -> datetime:
    """Return the start of the next billing cycle."""
    start = cycle_start(now, day)
    probe = (start + timedelta(days=32)).replace(day=1)
    return datetime(probe.year, probe.month, day, tzinfo=LOCAL_TZ)
