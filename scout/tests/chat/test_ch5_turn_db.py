"""CH-5 tests against a real database: a full AI turn of the worker through the chat gate.

Set SCOUT_TEST_PG_URL, see conftest.py. scout/ops/ci/chat-db-tests.sh runs this module.
The provider is the real Anthropic adapter (claude_chat.ClaudeChatProvider) with the real money guard of
chat_turn._turn. The client is a script. No request leaves the computer.

Checks (subsystem-shared-chat.md row CH-5, PLAN.md section 13.7 row CH-5):
- At 100 percent of the cap no request is sent. The thread shows "AI paused until <date>".
- At 80 percent of the cap the turn uses claude-haiku-5-5.
- With purchased credit a Sonnet request is refused before the send.
- After 150 AI replies of the day the turn is skipped with the reason paused.
- In round 2, the usage of round 1 is the floor of the Haiku guard. A real prompt above 100,000 tokens
  is not sent, also when the byte estimate is small.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.ai import budget, chat_budget, claude_chat
from scout.ai import chat_provider as cp
from scout.jobs import chat_turn

ORIGIN = "https://app.scoutguide.net"
HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"


# ---------------------------------------------------------------- the scripted client


class _Stream:
    def __init__(self, message: dict[str, Any]) -> None:
        self._message = message

    async def __aenter__(self) -> _Stream:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    def __aiter__(self) -> _Stream:
        return self

    async def __anext__(self) -> Any:
        raise StopAsyncIteration

    async def get_final_message(self) -> dict[str, Any]:
        return self._message


class ScriptClient:
    """A stand-in for AsyncAnthropic. Each client.beta.messages.stream() call returns the next message.

    The client records each request that reaches it. A request that the money guard refuses never arrives.
    """

    def __init__(self, *script: dict[str, Any]) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.beta = self
        self.messages = self

    def stream(self, **request: Any) -> _Stream:
        self.requests.append(request)
        if not self.script:
            raise AssertionError("The script has no more responses.")
        return _Stream(self.script.pop(0))


def end_message(model: str, text: str = "Anna, here it is.") -> dict[str, Any]:
    return {
        "model": model,
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 100, "output_tokens": 10},
    }


def tool_message(model: str, prompt_tokens: int, output_tokens: int) -> dict[str, Any]:
    return {
        "model": model,
        "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": "toolu_1", "name": "list_areas", "input": {}}],
        "usage": {
            "input_tokens": 1_000,
            "cache_read_input_tokens": prompt_tokens - 1_000,
            "cache_creation_input_tokens": 0,
            "output_tokens": output_tokens,
        },
    }


class ForceModel(claude_chat.ClaudeChatProvider):
    """A provider with a bug: it opens each session with the given model, not the model of the gate."""

    def __init__(self, client: Any, prepare: Any, model: str) -> None:
        super().__init__(client, prepare)
        self._model = model

    def open(self, turn: cp.TurnInput) -> claude_chat.ClaudeChatSession:
        return super().open(replace(turn, model=self._model))


def factory(client: ScriptClient, *, force_model: str | None = None) -> Any:
    """Return a provider factory. chat_turn._turn gives it the real money guard (prepare)."""
    seen: dict[str, Any] = {}

    @asynccontextmanager
    async def make(pool: Any, prepare: Any) -> AsyncIterator[claude_chat.ClaudeChatProvider]:
        assert prepare is not None, "chat_turn must give the money guard to the provider."
        seen["prepare"] = prepare
        if force_model:
            yield ForceModel(client, prepare, force_model)
        else:
            yield claude_chat.ClaudeChatProvider(client, prepare)

    make.seen = seen  # type: ignore[attr-defined]
    return make


def run_turn(db: dict, thread_id: int, client: ScriptClient, **kw: Any) -> dict[str, Any]:
    async def main() -> dict[str, Any]:
        pool = AsyncConnectionPool(
            db["worker"], min_size=1, max_size=4, kwargs={"autocommit": True}, open=False
        )
        await pool.open(wait=True, timeout=30)
        try:
            return await chat_turn.run_turn(
                pool,
                thread_id,
                provider_factory=kw.pop("provider_factory", factory(client)),
                origin=ORIGIN,
                **kw,
            )
        finally:
            await pool.close()

    return asyncio.run(main())


# ---------------------------------------------------------------- database helpers


@pytest.fixture
def su(chat_db: dict) -> Iterator[Any]:
    """A superuser connection. The test leaves no usage row, no setting change and no reply count."""
    with psycopg.connect(chat_db["dsn"], autocommit=True, row_factory=dict_row) as conn:
        base = conn.execute("SELECT coalesce(max(id), 0) AS id FROM ops.ai_usage").fetchone()["id"]
        settings = {
            r["key"]: r["value"]
            for r in conn.execute(
                "SELECT key, value FROM ops.setting WHERE key = ANY(%s)",
                (["ai.purchased_credit_active", "ai.billing_cycle_day", "ai.route_b_active"],),
            ).fetchall()
        }
        try:
            yield conn
        finally:
            conn.execute("DELETE FROM ops.ai_usage WHERE id > %s", (base,))
            for key, value in settings.items():
                conn.execute("UPDATE ops.setting SET value = %s WHERE key = %s", (Jsonb(value), key))


def new_thread(su: Any, user_id: int, title: str = "CH-5 test") -> int:
    row = su.execute(
        "INSERT INTO core.chat_thread (title, created_by, ai_mode) VALUES (%s, %s, 'mention') RETURNING id",
        (title, user_id),
    ).fetchone()
    return int(row["id"])


def ask(su: Any, thread_id: int, user_id: int, body: str = "@scout what about the Millcreek one?") -> int:
    row = su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, kind, body, asks_ai)"
        " VALUES (%s, 'person', %s, 'text', %s, true) RETURNING id",
        (thread_id, user_id, body),
    ).fetchone()
    return int(row["id"])


def spend(su: Any, usd: str) -> None:
    """Write one chat usage row of usd now. The fixture removes it."""
    su.execute(
        "INSERT INTO ops.ai_usage (feature, model, input_tokens, cache_write_tokens, cache_read_tokens,"
        " output_tokens, cost_usd) VALUES ('chat', %s, 0, 0, 0, 0, %s)",
        (SONNET, Decimal(usd)),
    )


def setting(su: Any, key: str, value: Any) -> None:
    cur = su.execute("UPDATE ops.setting SET value = %s WHERE key = %s", (Jsonb(value), key))
    assert cur.rowcount == 1, f"The setting {key} must exist."


def thread_messages(su: Any, thread_id: int) -> list[dict[str, Any]]:
    return su.execute(
        "SELECT id, author_kind, kind, body, state, model FROM core.chat_message"
        " WHERE thread_id = %s ORDER BY id",
        (thread_id,),
    ).fetchall()


def chat_spend(su: Any) -> Decimal:
    return su.execute(
        "SELECT coalesce(sum(cost_usd), 0) AS s FROM ops.ai_usage WHERE feature = 'chat'"
    ).fetchone()["s"]


# ---------------------------------------------------------------- the tests


def test_at_100_percent_no_request_is_sent_and_the_thread_shows_the_pause(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["anna"])
    ask(su, thread, ids["anna"])
    spend(su, "50")
    client = ScriptClient(end_message(SONNET))

    out = run_turn(chat_db, thread, client)

    assert out == {"thread_id": thread, "skipped": "paused"}
    assert client.requests == []
    rows = thread_messages(su, thread)
    assert not [r for r in rows if r["author_kind"] == "ai"], "A paused gate writes no AI message."
    notes = [r["body"] for r in rows if r["kind"] == "system"]
    assert len(notes) == 1 and re.fullmatch(r"AI paused until \d{4}-\d{2}-\d{2}\.", notes[0]), notes


def test_at_80_percent_the_turn_uses_haiku(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["anna"])
    ask(su, thread, ids["anna"])
    spend(su, "40")
    assert Decimal("40") <= chat_spend(su) < Decimal("50")
    client = ScriptClient(end_message(HAIKU))

    out = run_turn(chat_db, thread, client)

    assert out["state"] == "done" and out["model"] == HAIKU
    assert len(client.requests) == 1
    request = client.requests[0]
    assert request["model"] == HAIKU
    assert "fallbacks" not in request, "A Haiku request has no fallbacks field."
    reply = next(r for r in thread_messages(su, thread) if r["author_kind"] == "ai")
    assert reply["model"] == HAIKU and reply["state"] == "done"
    turn_model = su.execute(
        "SELECT model FROM core.chat_turn WHERE ai_message_id = %s", (reply["id"],)
    ).fetchone()["model"]
    assert turn_model == HAIKU


def test_below_80_percent_the_turn_uses_sonnet(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    thread = new_thread(su, ids["jason"])
    ask(su, thread, ids["jason"])
    assert chat_spend(su) < Decimal("40")
    client = ScriptClient(end_message(SONNET))

    out = run_turn(chat_db, thread, client)

    assert out["state"] == "done"
    assert [r["model"] for r in client.requests] == [SONNET]


def test_purchased_credit_refuses_a_sonnet_request(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    setting(su, "ai.purchased_credit_active", True)

    # The normal path: the gate gives Haiku, and the request uses Haiku.
    thread = new_thread(su, ids["anna"])
    ask(su, thread, ids["anna"])
    client = ScriptClient(end_message(HAIKU))
    out = run_turn(chat_db, thread, client)
    assert out["state"] == "done"
    assert [r["model"] for r in client.requests] == [HAIKU]

    # A bug opens the session with Sonnet. The money guard refuses the request before the send.
    thread2 = new_thread(su, ids["anna"])
    ask(su, thread2, ids["anna"])
    client2 = ScriptClient(end_message(SONNET))
    out2 = run_turn(chat_db, thread2, client2, provider_factory=factory(client2, force_model=SONNET))
    assert client2.requests == []
    assert out2["state"] == "failed" and out2["rounds"] == 0
    reply = next(r for r in thread_messages(su, thread2) if r["author_kind"] == "ai")
    assert reply["state"] == "failed"
    assert "Purchased credit is active" in reply["body"]
    usage = su.execute(
        "SELECT count(*) AS n FROM ops.ai_usage WHERE message_id = %s", (reply["id"],)
    ).fetchone()
    assert usage["n"] == 0, "A refused request writes no usage row."


def test_the_money_guard_refuses_sonnet_in_budget_mode(chat_db: dict, su: Any) -> None:
    # The same bug in budget mode (80 percent): a Sonnet request is refused.
    ids = chat_db["ids"]
    spend(su, "41")
    thread = new_thread(su, ids["jason"])
    ask(su, thread, ids["jason"])
    client = ScriptClient(end_message(SONNET))
    out = run_turn(chat_db, thread, client, provider_factory=factory(client, force_model=SONNET))
    assert client.requests == [] and out["state"] == "failed"


def test_after_150_replies_of_the_day_the_turn_is_skipped(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    other = new_thread(su, ids["jason"], "CH-5 replies of the day")
    su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, kind, body, state, model)"
        " SELECT %s, 'ai', 'text', 'Reply ' || g, 'done', %s FROM generate_series(1, %s) g",
        (other, SONNET, chat_budget.DAILY_REPLY_LIMIT),
    )
    thread = new_thread(su, ids["anna"])
    ask(su, thread, ids["anna"])
    client = ScriptClient(end_message(SONNET))

    try:
        out = run_turn(chat_db, thread, client)
    finally:
        # Later tests of the session must not count these replies.
        su.execute("DELETE FROM core.chat_message WHERE thread_id = %s", (other,))

    assert out == {"thread_id": thread, "skipped": "paused"}
    assert client.requests == []
    notes = [r["body"] for r in thread_messages(su, thread) if r["kind"] == "system"]
    assert notes == ["AI paused until tomorrow."]


def test_round_2_uses_the_usage_of_round_1_as_the_haiku_floor(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    spend(su, "40")
    thread = new_thread(su, ids["anna"])
    ask(su, thread, ids["anna"])
    # Round 1 reports 99,000 prompt tokens and 1,500 output tokens. The round-2 prompt is thus above 100,000.
    client = ScriptClient(tool_message(HAIKU, 99_000, 1_500), end_message(HAIKU))

    out = run_turn(chat_db, thread, client)

    assert len(client.requests) == 1, "Scout must not send the round-2 request."
    assert budget.estimate_prompt_tokens(client.requests[0]) < budget.HAIKU_LONG_PROMPT
    assert out["state"] == "failed" and out["rounds"] == 1
    reply = next(r for r in thread_messages(su, thread) if r["author_kind"] == "ai")
    assert reply["state"] == "failed" and "The limit is 100000 tokens" in reply["body"]


def test_round_2_below_the_floor_limit_is_sent(chat_db: dict, su: Any) -> None:
    ids = chat_db["ids"]
    spend(su, "40")
    thread = new_thread(su, ids["anna"])
    ask(su, thread, ids["anna"])
    client = ScriptClient(tool_message(HAIKU, 90_000, 1_500), end_message(HAIKU, "Anna, two areas."))

    out = run_turn(chat_db, thread, client)

    assert [r["model"] for r in client.requests] == [HAIKU, HAIKU]
    assert out["state"] == "done" and out["rounds"] == 2
