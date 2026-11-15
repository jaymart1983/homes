"""Cost control of the shared chat (PLAN.md section 8.1, subsystem-shared-chat.md sections 4.1 and 8, CH-5).

The AI turn of the worker (CH-4) calls this module. The rules:
1. Cap: 50 USD list cost for each billing cycle, 20 USD while route B is active (scout/ai/budget.py).
2. Below 80 percent of the cap, a reply uses Sonnet 5.5 (mode normal).
3. From 80 percent of the cap, a reply uses Haiku 5.5 (mode budget).
4. At 100 percent of the cap, Scout sends no request (mode paused). The chat continues without the AI.
5. Scout writes 150 AI replies or fewer each day (America/Denver) for both persons together.
6. While purchased credit exists (setting ai.purchased_credit_active), the chat uses Haiku 5.5 only.
   Scout refuses each other model. Route B of the agents is paused.
7. The chat requests only Sonnet 5.5 and Haiku 5.5. Scout never requests Opus.
8. A Haiku request with a prompt above 100,000 tokens is cut or refused before the send.
   In rounds 2 to 4 of a turn, the real usage of the last round is a lower limit (floor_tokens).
   The byte estimate alone can be too low for dense JSON or text that is not English.
9. A bad setting value fails closed: it counts as true.

How CH-4 uses it:
    gate = await chat_budget.require_turn(conn)           # before each AI turn. Raises ChatPaused.
    request = chat_budget.prepare_request(gate, request, floor_tokens=floor)  # before each request.
    ...send the request, then write the rows with budget.record_usage(conn, "chat", attempts)...
A turn that passes the cap during the turn finishes. So the tool loop of one turn keeps its gate.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection

from scout.ai import budget

log = logging.getLogger("scout.ai.chat_budget")

CAP_GROUP = "chat"
CHAT_MODEL = budget.SONNET_5_5
BUDGET_MODEL = budget.HAIKU_5_5
#: The models that the chat can request. A summary uses Haiku 5.5 in each mode.
CHAT_MODELS = frozenset({CHAT_MODEL, BUDGET_MODEL})
BUDGET_MODE_SHARE = Decimal("0.8")
DAILY_REPLY_LIMIT = 150

SETTING_PURCHASED = "ai.purchased_credit_active"
SETTING_ROUTE_B_PAUSED = "agents.route_b_paused"

# One lock key for the turn gate. Two turns that start at the same time then count each other.
_GATE_LOCK_KEY = 0x5C0A7C45

Mode = Literal["normal", "budget", "paused"]
Reason = Literal["cap", "daily_limit"]


@dataclass(frozen=True)
class ChatGate:
    """The decision for one AI turn."""

    mode: Mode
    model: str | None
    reason: Reason | None
    cap: budget.CapState
    replies_today: int
    purchased_credit: bool
    resume_on: date | None

    @property
    def allowed(self) -> bool:
        return self.mode != "paused"

    @property
    def notice(self) -> str | None:
        """Short UI text of the state. None in the normal mode."""
        if self.reason == "cap":
            return f"AI paused until {self.resume_on.isoformat()}." if self.resume_on else "AI paused."
        if self.reason == "daily_limit":
            return "AI paused until tomorrow."
        if self.mode == "budget":
            return "Budget mode: replies use Haiku."
        return None


class ChatPaused(RuntimeError):
    """The chat cap or the daily limit stops the AI. No request was sent."""

    def __init__(self, gate: ChatGate) -> None:
        if gate.reason == "daily_limit":
            text = (
                f"Scout wrote {gate.replies_today} AI replies today. The limit is {DAILY_REPLY_LIMIT}. "
                "Scout sends no chat request until tomorrow."
            )
        else:
            text = (
                f"The chat cap of {gate.cap.cap_usd} USD is used up ({gate.cap.spent_usd} USD since "
                f"{gate.cap.cycle_start.isoformat()}). Scout sends no chat request until the next cycle."
            )
        super().__init__(text)
        self.gate = gate


class ModelRefused(RuntimeError):
    """The request names a model that the chat cannot use now. No request was sent."""


# ---------------------------------------------------------------- pure functions


def flag_value(value: Any) -> bool:
    """Return the value of a true or false setting. A missing value is False. A bad value is True."""
    if value is None or value is False:
        return False
    return True


def decide(cap: budget.CapState, replies_today: int, purchased_credit: bool, today: date) -> ChatGate:
    """Return the decision for the next AI turn.

    today is the local date (America/Denver). The cap stop has priority over the daily stop.
    """
    if cap.spent_usd >= cap.cap_usd:
        resume = budget.next_cycle_start(cap.cycle_start)
        return ChatGate("paused", None, "cap", cap, replies_today, purchased_credit, resume)
    if replies_today >= DAILY_REPLY_LIMIT:
        resume = today + timedelta(days=1)
        return ChatGate("paused", None, "daily_limit", cap, replies_today, purchased_credit, resume)
    if purchased_credit or cap.spent_usd >= cap.cap_usd * BUDGET_MODE_SHARE:
        return ChatGate("budget", BUDGET_MODEL, None, cap, replies_today, purchased_credit, None)
    return ChatGate("normal", CHAT_MODEL, None, cap, replies_today, purchased_credit, None)


def require_allowed(gate: ChatGate) -> ChatGate:
    """Return the gate. Raise ChatPaused when the gate does not allow a turn."""
    if not gate.allowed:
        raise ChatPaused(gate)
    return gate


def check_request(gate: ChatGate, request: Mapping[str, Any], *, floor_tokens: int = 0) -> None:
    """Check one request against the gate of its turn. Call this before each send.

    Raise ChatPaused for a paused gate. Raise ModelRefused for a model that the gate does not allow.
    Raise budget.HaikuPromptTooLarge for a Haiku prompt above 100,000 tokens.
    """
    _check_model(gate, request)
    budget.guard_haiku_request(request, floor_tokens=floor_tokens)


def _check_model(gate: ChatGate, request: Mapping[str, Any]) -> None:
    """Raise ChatPaused for a paused gate. Raise ModelRefused for a model that the gate does not allow."""
    require_allowed(gate)
    model = request.get("model")
    if model not in CHAT_MODELS:
        raise ModelRefused(
            f"The chat cannot request the model {str(model)[:80]!r}. "
            f"It uses {CHAT_MODEL} and {BUDGET_MODEL} only."
        )
    if model != BUDGET_MODEL and gate.model == BUDGET_MODEL:
        cause = "Purchased credit is active" if gate.purchased_credit else "The chat is in budget mode"
        raise ModelRefused(
            f"{cause}. The chat can request {BUDGET_MODEL} only. Scout did not send the request."
        )


def prepare_request(gate: ChatGate, request: Mapping[str, Any], *, floor_tokens: int = 0) -> dict[str, Any]:
    """Return the request that Scout can send. Cut a Haiku request that is too large, or refuse it.

    floor_tokens is a known lower limit of the prompt size. In the tool loop, the session gives the
    prompt tokens plus the output tokens of the last round of the turn (claude_chat.ClaudeChatSession).
    The gate check comes first. A paused gate or a refused model thus never starts a cut.
    """
    _check_model(gate, request)
    out = budget.cut_haiku_request(request, floor_tokens=floor_tokens)
    if out.get("messages") is request.get("messages"):
        budget.guard_haiku_request(out, floor_tokens=floor_tokens)
    else:
        # The cut used the scaled estimate. The floor counts the removed messages, so it does not apply.
        budget.guard_haiku_request(out)
    return out


# ---------------------------------------------------------------- database


async def _setting(conn: AsyncConnection, key: str) -> Any:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (key,))
    row = await cur.fetchone()
    return row[0] if row else None


async def _flag(conn: AsyncConnection, key: str) -> bool:
    raw = await _setting(conn, key)
    if raw is not None and not isinstance(raw, bool):
        log.warning("The setting %s is not true or false. Scout uses the value true.", key)
    return flag_value(raw)


async def purchased_credit_active(conn: AsyncConnection) -> bool:
    """Return True while the Console organization holds purchased credit (owner setting)."""
    return await _flag(conn, SETTING_PURCHASED)


async def route_b_paused(conn: AsyncConnection) -> bool:
    """Return True when route B of the agents must not run.

    Purchased credit always pauses route B. The pause stays until the owner turns it off.
    """
    return await _flag(conn, SETTING_ROUTE_B_PAUSED) or await purchased_credit_active(conn)


def _local(now: datetime | None) -> datetime:
    return (now or datetime.now(budget.LOCAL_TZ)).astimezone(budget.LOCAL_TZ)


async def replies_today(conn: AsyncConnection, now: datetime | None = None) -> int:
    """Return the count of AI replies of the local day. A reply is an AI text message in each state."""
    day_start = datetime.combine(_local(now).date(), time(0), budget.LOCAL_TZ)
    cur = await conn.execute(
        "SELECT count(*) FROM core.chat_message"
        " WHERE author_kind = 'ai' AND kind = 'text' AND created_at >= %s AND created_at < %s",
        (day_start, datetime.combine(day_start.date() + timedelta(days=1), time(0), budget.LOCAL_TZ)),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def chat_gate(conn: AsyncConnection, now: datetime | None = None, *, lock: bool = False) -> ChatGate:
    """Return the decision for the next AI turn.

    lock=True takes a transaction lock first. Use it in the transaction that inserts the AI message of
    the turn. Two turns in two threads then cannot both pass the daily limit.
    """
    if lock:
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", (_GATE_LOCK_KEY,))
    cap = await budget.cap_state(conn, CAP_GROUP, now)
    count = await replies_today(conn, now)
    purchased = await purchased_credit_active(conn)
    return decide(cap, count, purchased, _local(now).date())


async def require_turn(conn: AsyncConnection, now: datetime | None = None, *, lock: bool = False) -> ChatGate:
    """Return the gate of the next AI turn. Raise ChatPaused when Scout must not start the turn."""
    return require_allowed(await chat_gate(conn, now, lock=lock))
