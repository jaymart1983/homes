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
8. Round 4 (a false "cap reached" at 1.32 USD of 25 USD): the prompt estimate does not count base64 data
   or encrypted web results by their bytes. A base64 document counts by its decoded size, an encrypted
   search result by a sixth of its length. The estimate is never more than the context window. A big
   request gets its real prompt size from count_tokens (request_estimate). When a step costs more than
   the money left, the text says so. It does not say that the monthly limit is reached.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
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
#: The context window of the AiR models (Opus 5.5, Sonnet 5.5, Haiku 5.5). A prompt is never larger.
CONTEXT_TOKENS = 1_000_000
#: Above this prompt estimate, request_estimate asks count_tokens for the real size.
BIG_PROMPT_TOKENS = 50_000
#: A base64 document (a PDF from web_fetch) counts one token for each DOCUMENT_BYTES_PER_TOKEN decoded
#: bytes, and DOCUMENT_MIN_TOKENS or more. A PDF page is about 1,500 to 3,000 tokens and 30 to 100 KB.
DOCUMENT_BYTES_PER_TOKEN = 20
DOCUMENT_MIN_TOKENS = 3000
#: Encrypted web search content counts one token for each ENCRYPTED_CHARS_PER_TOKEN characters.
ENCRYPTED_CHARS_PER_TOKEN = 6
_ENCRYPTED_KEYS = ("encrypted_content", "encrypted_index")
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


def _cents(value: Decimal) -> str:
    return f"${Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}"


def step_text(spend: Spend, est_usd: Decimal) -> str:
    """Return the text of one step that costs more than the money left. The monthly limit is not reached."""
    return f"This step needs about {_cents(est_usd)}, and {_cents(spend.left_usd)} is left this month."


def live_line(spend: Spend) -> str:
    """Return the live spend line of a turn. The model trusts it over old messages and events."""
    line = (
        f"Spend this month: {_cents(spend.spent_usd)} of {money(spend.cap_usd)}."
        f" Left: {_cents(spend.left_usd)}. Resets on {day_text(spend.resets_on)}."
    )
    return line + (" The monthly limit is reached." if spend.paused else "")


class CapReached(RuntimeError):
    """The money guard does not allow the request. No request was sent."""

    def __init__(self, spend: Spend, est_usd: Decimal = Decimal(0)) -> None:
        self.spend = spend
        self.est_usd = est_usd
        super().__init__(self.text)

    @property
    def text(self) -> str:
        """The monthly limit text when the cap is reached, else the text of a step that costs too much."""
        return cap_text(self.spend) if self.spend.paused else step_text(self.spend, self.est_usd)


def run_stop_text(exc: CapReached) -> str:
    """Return the end text of a research run that stopped at the money guard."""
    if exc.spend.paused:
        return cap_text(exc.spend)
    return (
        f"This research step stopped: its cost estimate (about {_cents(exc.est_usd)}) was above the money"
        f" left ({_cents(exc.spend.left_usd)}). Ask again to retry."
    )


# ---------------------------------------------------------------- estimates


def _light(value: Any, extra: list[int]) -> Any:
    """Return a copy with no base64 data and no encrypted text. Add their token estimate to extra[0].

    An image block counts IMAGE_TOKENS. A base64 document counts its decoded size. Encrypted web search
    content counts a sixth of its length.
    """
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        kind = value.get("type")
        if kind == "image":
            extra[0] += IMAGE_TOKENS
        for key, item in value.items():
            if key in _ENCRYPTED_KEYS and isinstance(item, str):
                extra[0] += math.ceil(len(item) / ENCRYPTED_CHARS_PER_TOKEN)
                out[key] = ""
            elif key == "source" and isinstance(item, Mapping) and item.get("type") == "base64":
                data = item.get("data")
                if kind != "image" and isinstance(data, str):
                    decoded = len(data) * 3 // 4
                    extra[0] += max(DOCUMENT_MIN_TOKENS, math.ceil(decoded / DOCUMENT_BYTES_PER_TOKEN))
                out[key] = {k: v for k, v in item.items() if k != "data"}
            else:
                out[key] = _light(item, extra)
        return out
    if isinstance(value, list | tuple):
        return [_light(item, extra) for item in value]
    return value


def estimate_prompt_tokens(request: Mapping[str, Any]) -> int:
    """Return a high estimate of the prompt tokens, CONTEXT_TOKENS or fewer."""
    extra = [0]
    light = {k: _light(v, extra) for k, v in request.items() if k in ("system", "tools", "messages")}
    return min(CONTEXT_TOKENS, budget.estimate_prompt_tokens(light) + extra[0])


def needs_count(request: Mapping[str, Any]) -> bool:
    """Return True when the prompt estimate is big enough to ask count_tokens for the real size."""
    return estimate_prompt_tokens(request) > BIG_PROMPT_TOKENS


def _web_search_uses(tools: Any) -> int:
    uses = 0
    for tool in tools or []:
        if isinstance(tool, Mapping) and str(tool.get("type", "")).startswith("web_search"):
            uses += int(tool.get("max_uses") or 0)
    return uses


def estimate_usd(request: Mapping[str, Any], prompt_tokens: int | None = None) -> Decimal:
    """Return a high cost estimate of one request in USD.

    prompt_tokens: the counted prompt (count_tokens). None: estimate_prompt_tokens, one token for each
    3 bytes of the JSON text with no base64 data, plus the images, documents and encrypted web results.
    The prompt is CONTEXT_TOKENS or fewer. The output is the full max_tokens. Each allowed web search adds
    WEB_SEARCH_USD.
    """
    model = str(request.get("model") or budget.UNKNOWN_MODEL_ROW)
    if prompt_tokens is None:
        prompt = estimate_prompt_tokens(request)
    else:
        prompt = min(CONTEXT_TOKENS, max(0, int(prompt_tokens)))
    attempt = budget.Attempt(
        model=model, input_tokens=prompt, output_tokens=int(request.get("max_tokens") or 0)
    )
    cost, _ = budget.cost_usd(attempt)
    return (cost + WEB_SEARCH_USD * _web_search_uses(request.get("tools"))).quantize(_CENT)


Counter = Callable[[Mapping[str, Any]], Awaitable[int]]


async def request_estimate(request: Mapping[str, Any], count: Counter | None = None) -> Decimal:
    """Return the cost estimate of a request. A big request asks count for the real prompt size.

    A failed count uses the local estimate. count is free (the count_tokens endpoint).
    """
    if count is not None and needs_count(request):
        try:
            return estimate_usd(request, prompt_tokens=await count(request))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the local estimate is the fallback.
            log.warning(
                "count_tokens failed (%s). The cap check uses the local estimate.", type(exc).__name__
            )
    return estimate_usd(request)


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
