"""Cost and caps of the Scout AI features (PLAN.md section 8.1, subsystem-shared-chat.md sections 4.5 and 8).

Rules:
1. Each Claude API attempt writes one ops.ai_usage row. The cost comes from the price row of the model of
   that attempt. A server-side fallback attempt with another model writes a second row.
2. The price lookup ignores a date suffix of the model id (for example claude-sonnet-5-5-20260915).
   An unknown model uses the Opus 5.5 price row (the highest known row). The row gets price_known = false.
   Scout also writes one admin notice for each unknown model and billing cycle.
3. Each cap counts the rows of its own features from the start of the billing cycle (setting
   ai.billing_cycle_day, America/Denver). The cycle start is that day of the month at 00:00.
4. Caps (USD list cost of each billing cycle, the second value applies while route B is active):
   - parser: 10 (6). Features parser and parser_summary.
   - journal: 5 (4), reserved. Feature journal.
   - chat: 50 (20). Features chat and chat_summary (work package CH-5).
   Each cap counts only the rows of its own features. So the parser cannot use the reserved journal cap,
   and a used parser cap or chat cap cannot stop the journal.
5. A feature checks its cap before each request. It never starts a request above the cap.
   A request that passes the cap during the request finishes.
6. A request that can be billed but gives no usage (a timeout or a lost connection after the send) writes
   one estimated row (estimate_attempt). The row has price_known = false and the model of the request.
   Its cost is the prompt estimate plus the full max_tokens output. So the cap counts the request.

Prices are USD for each million tokens (research/shared-ai-chat.md, verification claim 6).
Cache writes: 1.25 times the input price for the 5-minute TTL, 2 times for the 1-hour TTL.
Haiku 5.5: a prompt over 100,000 tokens (cache reads and cache writes included) uses the long row.

7. Haiku prompt guard (CH-5, PLAN.md section 8.1): Scout sends no Haiku request with a prompt above
   100,000 tokens. guard_haiku_request() refuses such a request. cut_haiku_request() removes the oldest
   messages first and refuses the request when the cut is not possible. The call function of
   scout/ai/client.py runs the guard before each send.
8. A bad value of the setting ai.route_b_active counts as true. The lower caps then apply (fail closed).
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

log = logging.getLogger("scout.ai.budget")

LOCAL_TZ = ZoneInfo("America/Denver")
MILLION = Decimal(1_000_000)
HAIKU_LONG_PROMPT = 100_000

SETTING_CYCLE_DAY = "ai.billing_cycle_day"
SETTING_ROUTE_B = "ai.route_b_active"


@dataclass(frozen=True)
class Price:
    """USD for each million tokens."""

    input: Decimal
    output: Decimal
    cache_read: Decimal

    @property
    def cache_write_5m(self) -> Decimal:
        return self.input * Decimal("1.25")

    @property
    def cache_write_1h(self) -> Decimal:
        return self.input * 2


def _p(i: str, o: str, r: str) -> Price:
    return Price(Decimal(i), Decimal(o), Decimal(r))


OPUS_5_5 = "claude-opus-5-5"
SONNET_5_5 = "claude-sonnet-5-5"
HAIKU_5_5 = "claude-haiku-5-5"

PRICES: dict[str, Price] = {
    OPUS_5_5: _p("4", "20", "0.20"),
    SONNET_5_5: _p("2", "10", "0.10"),
    HAIKU_5_5: _p("0.10", "0.50", "0.01"),
    # A server-side fallback of Sonnet 5.5 can use Sonnet 5 (claude-api reference).
    "claude-sonnet-5": _p("2", "10", "0.20"),
}
HAIKU_LONG = _p("0.50", "2.50", "0.05")
UNKNOWN_MODEL_ROW = OPUS_5_5

FEATURES = frozenset(
    {
        "chat",
        "chat_summary",
        "parser",
        "parser_summary",
        "journal",
        # AiR (AIR-PLAN stream S3). The AiR monthly cap (scout.air.spend) counts the rows of all features.
        "air_chat",
        "air_summary",
        "air_research",
        "air_web",
    }
)


@dataclass(frozen=True)
class Cap:
    """One cap: the features that it counts, and the USD value without and with route B."""

    features: tuple[str, ...]
    usd: Decimal
    usd_route_b: Decimal


CAPS: dict[str, Cap] = {
    "parser": Cap(("parser", "parser_summary"), Decimal("10"), Decimal("6")),
    "journal": Cap(("journal",), Decimal("5"), Decimal("4")),
    "chat": Cap(("chat", "chat_summary"), Decimal("50"), Decimal("20")),
}


class CapReached(RuntimeError):
    """The cap of the feature is used up for this billing cycle. No request was sent."""

    def __init__(self, state: CapState) -> None:
        super().__init__(
            f"The {state.group} cap of {state.cap_usd} USD is used up ({state.spent_usd} USD since "
            f"{state.cycle_start.isoformat()}). Scout sends no {state.group} request until the next cycle."
        )
        self.state = state


@dataclass(frozen=True)
class CapState:
    group: str
    cap_usd: Decimal
    spent_usd: Decimal
    cycle_start: date
    route_b_active: bool

    @property
    def allowed(self) -> bool:
        return self.spent_usd < self.cap_usd

    @property
    def left_usd(self) -> Decimal:
        return max(Decimal(0), self.cap_usd - self.spent_usd)


@dataclass(frozen=True)
class Attempt:
    """Token use of one model attempt."""

    model: str
    input_tokens: int
    output_tokens: int
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cache_read: int = 0
    attempt: int = 1

    @property
    def prompt_tokens(self) -> int:
        return self.input_tokens + self.cache_write_5m + self.cache_write_1h + self.cache_read


# ---------------------------------------------------------------- pure functions


_DATE_SUFFIX = re.compile(r"-\d{8}$")


def normalize_model(model: str) -> str:
    """Return the model id without a date suffix (-YYYYMMDD). A response can give a dated id."""
    return _DATE_SUFFIX.sub("", model)


def price_for(model: str, prompt_tokens: int = 0) -> tuple[Price, bool]:
    """Return the price row of a model and True when the model is known.

    The lookup ignores a date suffix of the model id. An unknown model gets the Opus 5.5 row and False.
    """
    model = normalize_model(model)
    if model == HAIKU_5_5 and prompt_tokens > HAIKU_LONG_PROMPT:
        return HAIKU_LONG, True
    row = PRICES.get(model)
    if row is None:
        return PRICES[UNKNOWN_MODEL_ROW], False
    return row, True


def cost_usd(a: Attempt) -> tuple[Decimal, bool]:
    """Return the list cost of one attempt in USD (5 decimals) and True when the price is known."""
    row, known = price_for(a.model, a.prompt_tokens)
    total = (
        Decimal(a.input_tokens) * row.input
        + Decimal(a.output_tokens) * row.output
        + Decimal(a.cache_write_5m) * row.cache_write_5m
        + Decimal(a.cache_write_1h) * row.cache_write_1h
        + Decimal(a.cache_read) * row.cache_read
    ) / MILLION
    return total.quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP), known


# A token is about 4 characters of English text. 3 characters for each token gives a high estimate.
ESTIMATE_CHARS_PER_TOKEN = 3


def estimate_attempt(model: str, request_chars: int, max_tokens: int) -> Attempt:
    """Return a high estimate of one attempt that gave no usage.

    request_chars is the length of the request body (system prompt, tools and messages).
    The output is the full max_tokens value.
    """
    return Attempt(
        model=model,
        input_tokens=max(1, math.ceil(max(0, request_chars) / ESTIMATE_CHARS_PER_TOKEN)),
        output_tokens=max(0, max_tokens),
    )


def cycle_start(today: date, cycle_day: int) -> date:
    """Return the first day of the billing cycle that holds today.

    cycle_day is 1 to 28. A value out of range uses 1.
    """
    day = cycle_day if 1 <= cycle_day <= 28 else 1
    if today.day >= day:
        return today.replace(day=day)
    first = today.replace(day=1)
    prev = first - timedelta(days=1)
    return prev.replace(day=day)


def next_cycle_start(start: date) -> date:
    """Return the first day of the billing cycle after the cycle that starts on the given day."""
    # A cycle has 28 to 31 days and its day is 28 or lower. So 32 days later is in the next cycle.
    return cycle_start(start + timedelta(days=32), start.day)


def cap_for(group: str, route_b_active: bool) -> Decimal:
    cap = CAPS[group]
    return cap.usd_route_b if route_b_active else cap.usd


def group_of(feature: str) -> str | None:
    """Return the cap group of a feature, or None when no cap counts the feature yet."""
    for name, cap in CAPS.items():
        if feature in cap.features:
            return name
    return None


def _field(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _cache_split(usage: Any) -> tuple[int, int]:
    """Return (5-minute writes, 1-hour writes). Without a breakdown, all writes count as 5-minute writes."""
    detail = _field(usage, "cache_creation")
    if detail is not None:
        five = int(_field(detail, "ephemeral_5m_input_tokens") or 0)
        hour = int(_field(detail, "ephemeral_1h_input_tokens") or 0)
        return five, hour
    return int(_field(usage, "cache_creation_input_tokens") or 0), 0


def attempts_from_usage(usage: Any, *, request_model: str, response_model: str | None) -> list[Attempt]:
    """Split the usage of one response into attempts.

    With a server-side fallback, usage.iterations has one entry for each model attempt.
    Entries of type "message" and "fallback_message" become attempts. Without iterations, the
    top-level usage is one attempt of the response model.
    """
    iterations = _field(usage, "iterations") or []
    out: list[Attempt] = []
    for entry in iterations:
        kind = _field(entry, "type")
        if kind not in ("message", "fallback_message"):
            continue
        five, hour = _cache_split(entry)
        out.append(
            Attempt(
                model=str(_field(entry, "model") or request_model),
                input_tokens=int(_field(entry, "input_tokens") or 0),
                output_tokens=int(_field(entry, "output_tokens") or 0),
                cache_write_5m=five,
                cache_write_1h=hour,
                cache_read=int(_field(entry, "cache_read_input_tokens") or 0),
                attempt=len(out) + 1,
            )
        )
    if out:
        return out
    five, hour = _cache_split(usage)
    return [
        Attempt(
            model=str(response_model or request_model),
            input_tokens=int(_field(usage, "input_tokens") or 0),
            output_tokens=int(_field(usage, "output_tokens") or 0),
            cache_write_5m=five,
            cache_write_1h=hour,
            cache_read=int(_field(usage, "cache_read_input_tokens") or 0),
        )
    ]


# ---------------------------------------------------------------- Haiku prompt guard


class HaikuPromptTooLarge(RuntimeError):
    """A Haiku request has a prompt above 100,000 tokens. No request was sent."""

    def __init__(self, prompt_tokens: int) -> None:
        super().__init__(
            f"The Haiku prompt has about {prompt_tokens} tokens. The limit is {HAIKU_LONG_PROMPT} tokens, "
            "because a larger prompt costs 5 times more. Scout did not send the request."
        )
        self.prompt_tokens = prompt_tokens


def is_haiku(model: Any) -> bool:
    """Return True for each Haiku model name, also with a date suffix."""
    return isinstance(model, str) and "haiku" in model.lower()


# The parts of a request that the API counts as prompt tokens.
_PROMPT_PARTS = ("system", "tools", "messages")


def _plain(obj: Any) -> Any:
    """Return the JSON form of an SDK object (for example a thinking block of the tool loop)."""
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        return dump()
    return str(obj)


def estimate_prompt_tokens(request: Mapping[str, Any]) -> int:
    """Return a high estimate of the prompt tokens of a request.

    The estimate is one token for each 3 bytes of the JSON text of system, tools and messages.
    The API counts all of them as input: new input, cache reads and cache writes.
    """
    size = 0
    for part in _PROMPT_PARTS:
        value = request.get(part)
        if value:
            text = json.dumps(value, default=_plain, ensure_ascii=False, separators=(",", ":"))
            size += len(text.encode("utf-8", "replace"))
    return math.ceil(size / ESTIMATE_CHARS_PER_TOKEN)


def guard_haiku_request(request: Mapping[str, Any], *, floor_tokens: int = 0) -> None:
    """Raise HaikuPromptTooLarge when a Haiku request has a prompt above 100,000 tokens.

    floor_tokens is a known lower limit of the prompt size. In a tool loop, give the prompt tokens of
    the last response of the turn (input plus cache reads plus cache writes). Other models pass.
    """
    if not is_haiku(request.get("model")):
        return
    tokens = max(estimate_prompt_tokens(request), int(floor_tokens))
    if tokens > HAIKU_LONG_PROMPT:
        raise HaikuPromptTooLarge(tokens)


def _starts_a_turn(message: Any) -> bool:
    """Return True for a user message with no tool result. A request can start with such a message."""
    if _field(message, "role") != "user":
        return False
    content = _field(message, "content")
    if isinstance(content, str) or content is None:
        return True
    return all(_field(block, "type") != "tool_result" for block in content)


def cut_haiku_request(request: Mapping[str, Any], *, floor_tokens: int = 0) -> dict[str, Any]:
    """Return a request that passes the Haiku prompt guard. Remove the oldest messages if necessary.

    The cut keeps the newest messages. The first kept message is a user message with no tool result, so
    each kept tool result still has its tool call. The function does not change the given request.
    floor_tokens is a known lower limit of the prompt size (see guard_haiku_request). When the floor is
    above the estimate, the cut multiplies the estimate of each trial by floor / estimate.
    Raise HaikuPromptTooLarge when no cut gives a request below the limit. A cut changes the start of the
    history, so the prompt cache of the thread starts again.
    """
    out = dict(request)
    if not is_haiku(out.get("model")):
        return out
    estimate = estimate_prompt_tokens(out)
    tokens = max(estimate, int(floor_tokens))
    if tokens <= HAIKU_LONG_PROMPT:
        return out
    if estimate <= 0:
        raise HaikuPromptTooLarge(tokens)
    scale = tokens / estimate
    messages = list(out.get("messages") or [])
    for first in range(1, len(messages)):
        if not _starts_a_turn(messages[first]):
            continue
        trial = dict(out, messages=messages[first:])
        if math.ceil(estimate_prompt_tokens(trial) * scale) <= HAIKU_LONG_PROMPT:
            log.warning(
                "The Haiku prompt had about %s tokens. Scout removed the %s oldest messages.", tokens, first
            )
            return trial
    raise HaikuPromptTooLarge(tokens)


# ---------------------------------------------------------------- database


async def _setting(conn: AsyncConnection, key: str) -> Any:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (key,))
    row = await cur.fetchone()
    return row[0] if row else None


async def read_cycle(conn: AsyncConnection, now: datetime | None = None) -> tuple[date, bool]:
    """Return the start day of the current billing cycle and True while route B is active."""
    raw_day = await _setting(conn, SETTING_CYCLE_DAY)
    try:
        day = int(raw_day) if raw_day is not None else 1
    except (TypeError, ValueError):
        day = 1
    raw_route_b = await _setting(conn, SETTING_ROUTE_B)
    if raw_route_b is not None and not isinstance(raw_route_b, bool):
        log.warning(
            "The setting %s is not true or false. Scout uses the lower route B caps.", SETTING_ROUTE_B
        )
    # A missing row means that route B is off. A bad value counts as on (fail closed).
    route_b = raw_route_b is not None and raw_route_b is not False
    today = (now or datetime.now(LOCAL_TZ)).astimezone(LOCAL_TZ).date()
    return cycle_start(today, day), route_b


async def cap_state(conn: AsyncConnection, group: str, now: datetime | None = None) -> CapState:
    """Return the cap, the spend of the cycle and the cycle start of one cap group."""
    if group not in CAPS:
        raise ValueError(f"The cap group {group!r} is not known.")
    start, route_b = await read_cycle(conn, now)
    since = datetime.combine(start, time(0), LOCAL_TZ)
    cur = await conn.execute(
        "SELECT coalesce(sum(cost_usd), 0) FROM ops.ai_usage WHERE feature = ANY(%s) AND created_at >= %s",
        (list(CAPS[group].features), since),
    )
    row = await cur.fetchone()
    spent = Decimal(row[0]) if row else Decimal(0)
    return CapState(group, cap_for(group, route_b), spent, start, route_b)


async def require_room(conn: AsyncConnection, group: str, now: datetime | None = None) -> CapState:
    """Return the cap state. Raise CapReached when the cap is used up. Call this before each request."""
    state = await cap_state(conn, group, now)
    if not state.allowed:
        raise CapReached(state)
    return state


async def record_usage(
    conn: AsyncConnection,
    feature: str,
    attempts: Sequence[Attempt] | Iterable[Attempt],
    *,
    effort: str | None = None,
    tool_rounds: int = 0,
    estimated: bool = False,
) -> list[int]:
    """Write one ops.ai_usage row for each attempt. Return the row ids in attempt order.

    An unknown model also writes one admin notice (ops.notification with no user). Scout writes the
    notice one time for each model and billing cycle, not one time for each request.
    estimated=True marks an estimate from estimate_attempt(): the row gets price_known = false.
    """
    if feature not in FEATURES:
        raise ValueError(f"The AI feature {feature!r} is not known.")
    ids: list[int] = []
    cycle_since: datetime | None = None
    for a in attempts:
        cost, known = cost_usd(a)
        if estimated:
            log.warning(
                "The %s request gave no usage. Scout wrote an estimated cost of %s USD for the model %r.",
                feature,
                cost,
                a.model,
            )
        cur = await conn.execute(
            """
            INSERT INTO ops.ai_usage (feature, model, attempt, effort, input_tokens, cache_write_tokens,
                                      cache_read_tokens, output_tokens, tool_rounds, cost_usd, price_known)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                feature,
                a.model,
                a.attempt,
                effort,
                a.input_tokens,
                a.cache_write_5m + a.cache_write_1h,
                a.cache_read,
                a.output_tokens,
                tool_rounds,
                cost,
                known and not estimated,
            ),
        )
        row = await cur.fetchone()
        assert row is not None
        ids.append(int(row[0]))
        if not known:
            log.warning("The model %r has no price row. Scout used the Opus 5.5 row.", a.model)
            if cycle_since is None:
                start, _ = await read_cycle(conn)
                cycle_since = datetime.combine(start, time(0), LOCAL_TZ)
            name = normalize_model(a.model)[:80]
            await conn.execute(
                "INSERT INTO ops.notification (user_id, kind, severity, title, body, refs)"
                " SELECT NULL, 'ai.unknown_model', 'warning', %s, %s, jsonb_build_object('model', %s::text)"
                " WHERE NOT EXISTS (SELECT 1 FROM ops.notification WHERE kind = 'ai.unknown_model'"
                " AND refs->>'model' = %s AND created_at >= %s)",
                (
                    "Unknown AI model price",
                    f"A {feature} request used the model {name}. Scout has no price row for it. "
                    "Scout counts the Opus 5.5 price for each request of this model. "
                    "Add the price row in scout/scout/ai/budget.py.",
                    name,
                    name,
                    cycle_since,
                ),
            )
    return ids
