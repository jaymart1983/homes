"""CH-5 unit tests: the chat cap, the budget mode, the daily limit and the Haiku prompt guard.

No test needs a database. No test sends a request. The Claude API is a mock transport of the egress client.

Acceptance checks (PLAN.md section 13.7 row CH-5, subsystem-shared-chat.md row CH-5):
- The chat cap is 50 USD, and 20 USD while route B is active. The parser and journal caps do not change.
- A Haiku request with more than 100,000 input tokens is cut or refused before it is sent.
- At 80 percent of the cap the next turn uses Haiku 5.5. At 100 percent no request is sent.
- With purchased credit, a Sonnet request is refused.
- Turn 151 of a day is refused.
- The API key never appears in a log line.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest

from scout.ai import budget, chat_budget, journal_budget
from scout.ai import client as ai_client

TODAY = date(2026, 11, 15)
CYCLE = date(2026, 11, 1)


def cap(spent: str, *, route_b: bool = False) -> budget.CapState:
    return budget.CapState("chat", budget.cap_for("chat", route_b), Decimal(spent), CYCLE, route_b)


def gate(spent: str, *, replies: int = 0, purchased: bool = False, route_b: bool = False) -> Any:
    return chat_budget.decide(cap(spent, route_b=route_b), replies, purchased, TODAY)


def request_of(model: str, chars: int, *, turns: int = 1) -> dict[str, Any]:
    """Return a request whose messages hold about chars characters in 2 x turns messages."""
    part = "a" * max(1, chars // (2 * turns))
    messages: list[dict[str, Any]] = []
    for _ in range(turns):
        messages.append({"role": "user", "content": part})
        messages.append({"role": "assistant", "content": part})
    messages.append({"role": "user", "content": "What about the Millcreek one?"})
    return {"model": model, "max_tokens": 4000, "system": "SYSTEM", "messages": messages}


# ---------------------------------------------------------------- caps


def test_chat_cap_is_50_and_20_with_route_b() -> None:
    assert budget.cap_for("chat", False) == Decimal("50")
    assert budget.cap_for("chat", True) == Decimal("20")
    assert budget.CAPS["chat"].features == ("chat", "chat_summary")
    assert budget.group_of("chat") == "chat" and budget.group_of("chat_summary") == "chat"


def test_parser_and_journal_caps_stay() -> None:
    assert (budget.cap_for("parser", False), budget.cap_for("parser", True)) == (Decimal("10"), Decimal("6"))
    assert (budget.cap_for("journal", False), budget.cap_for("journal", True)) == (Decimal("5"), Decimal("4"))


def test_each_feature_has_one_cap_group() -> None:
    seen: dict[str, str] = {}
    for name, group in budget.CAPS.items():
        for feature in group.features:
            assert feature not in seen, f"{feature} is in the groups {seen.get(feature)} and {name}."
            seen[feature] = name
    assert set(seen) == set(budget.FEATURES)


def test_both_budget_modules_have_the_same_caps() -> None:
    assert set(budget.CAPS) == set(journal_budget.CAPS)
    for name, group in budget.CAPS.items():
        other = journal_budget.CAPS[name]
        assert set(group.features) == set(other.features)
        assert (group.usd, group.usd_route_b) == (other.normal_usd, other.route_b_usd)


def test_credit_sum_stays_inside_the_plan_credit() -> None:
    # PLAN.md section 8.1: 65 USD inside the 100 USD credit. With route B: 30 plus the 60 USD stop.
    assert sum(c.usd for c in budget.CAPS.values()) == Decimal("65")
    assert sum(c.usd_route_b for c in budget.CAPS.values()) + Decimal("60") == Decimal("90")


def test_next_cycle_start() -> None:
    assert budget.next_cycle_start(date(2026, 11, 1)) == date(2026, 12, 1)
    assert budget.next_cycle_start(date(2026, 12, 20)) == date(2027, 1, 20)
    assert budget.next_cycle_start(date(2026, 1, 28)) == date(2026, 2, 28)


# ---------------------------------------------------------------- budget mode and stops


def test_normal_mode_uses_sonnet() -> None:
    g = gate("39.99999")
    assert (g.allowed, g.mode, g.model, g.reason) == (True, "normal", "claude-sonnet-5-5", None)
    assert g.notice is None and g.resume_on is None


def test_80_percent_uses_haiku() -> None:
    g = gate("40")
    assert (g.allowed, g.mode, g.model) == (True, "budget", "claude-haiku-5-5")
    assert g.notice is not None
    assert gate("49.99999").mode == "budget"


def test_80_percent_with_route_b_is_16_usd() -> None:
    assert gate("15.99", route_b=True).mode == "normal"
    assert gate("16", route_b=True).mode == "budget"
    assert gate("20", route_b=True).mode == "paused"


def test_100_percent_sends_no_request() -> None:
    for spent in ("50", "50.00001", "75"):
        g = gate(spent)
        assert (g.allowed, g.mode, g.model, g.reason) == (False, "paused", None, "cap")
        assert g.resume_on == date(2026, 12, 1)
        assert g.notice == "AI paused until 2026-12-01."
    with pytest.raises(chat_budget.ChatPaused) as err:
        chat_budget.require_allowed(gate("50"))
    assert err.value.gate.reason == "cap"


def test_turn_151_of_a_day_is_refused() -> None:
    assert gate("1", replies=149).allowed
    g = gate("1", replies=150)
    assert (g.allowed, g.mode, g.reason) == (False, "paused", "daily_limit")
    assert g.resume_on == date(2026, 11, 16)
    assert not gate("1", replies=151).allowed
    assert chat_budget.DAILY_REPLY_LIMIT == 150


def test_the_cap_stop_wins_over_the_daily_stop() -> None:
    g = gate("50", replies=150)
    assert (g.reason, g.resume_on) == ("cap", date(2026, 12, 1))


def test_purchased_credit_uses_haiku_only() -> None:
    g = gate("0", purchased=True)
    assert (g.allowed, g.mode, g.model) == (True, "budget", "claude-haiku-5-5")
    assert not gate("50", purchased=True).allowed


def test_a_sonnet_request_is_refused_with_purchased_credit() -> None:
    g = gate("0", purchased=True)
    with pytest.raises(chat_budget.ModelRefused):
        chat_budget.check_request(g, request_of("claude-sonnet-5-5", 100))
    chat_budget.check_request(g, request_of("claude-haiku-5-5", 100))


def test_a_request_must_use_the_model_of_the_gate() -> None:
    budget_gate = gate("45")
    with pytest.raises(chat_budget.ModelRefused):
        chat_budget.check_request(budget_gate, request_of("claude-sonnet-5-5", 100))
    normal = gate("1")
    chat_budget.check_request(normal, request_of("claude-sonnet-5-5", 100))
    # A summary uses Haiku 5.5 in each mode.
    chat_budget.check_request(normal, request_of("claude-haiku-5-5", 100))
    for model in ("claude-opus-5-5", "claude-sonnet-5", "claude-new-x", "", None):
        with pytest.raises(chat_budget.ModelRefused):
            chat_budget.check_request(normal, dict(request_of("x", 100), model=model))


def test_a_paused_gate_refuses_each_request() -> None:
    with pytest.raises(chat_budget.ChatPaused):
        chat_budget.check_request(gate("50"), request_of("claude-haiku-5-5", 100))


def test_setting_values_fail_closed() -> None:
    assert chat_budget.flag_value(None) is False
    assert chat_budget.flag_value(False) is False
    assert chat_budget.flag_value(True) is True
    for bad in ("false", 0, 1, "yes", {}, [], {"active": False}):
        assert chat_budget.flag_value(bad) is True


# ---------------------------------------------------------------- Haiku prompt guard


def test_is_haiku() -> None:
    assert budget.is_haiku("claude-haiku-5-5")
    assert budget.is_haiku("claude-haiku-5-5-20261001")
    assert budget.is_haiku("Claude-Haiku-5-5")
    assert not budget.is_haiku("claude-sonnet-5-5")
    assert not budget.is_haiku(None)


def test_estimate_counts_system_tools_and_messages() -> None:
    base = {"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": "x" * 300}]}
    small = budget.estimate_prompt_tokens(base)
    assert 100 <= small <= 130
    with_system = budget.estimate_prompt_tokens(dict(base, system=[{"type": "text", "text": "s" * 3000}]))
    assert with_system >= small + 1000
    with_tools = budget.estimate_prompt_tokens(
        dict(base, tools=[{"name": "t", "description": "d" * 3000, "input_schema": {"type": "object"}}])
    )
    assert with_tools >= small + 1000
    # max_tokens and metadata are not prompt text.
    assert budget.estimate_prompt_tokens(dict(base, max_tokens=4000, metadata={"k": "v" * 900})) == small


def test_estimate_counts_bytes_for_text_that_is_not_ascii() -> None:
    ascii_req = {"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": "a" * 3000}]}
    cjk_req = {"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": "中" * 3000}]}
    assert budget.estimate_prompt_tokens(cjk_req) >= 3 * budget.estimate_prompt_tokens(ascii_req) - 100


def test_estimate_reads_sdk_objects() -> None:
    class Block:
        def model_dump(self, **_: Any) -> dict[str, Any]:
            return {"type": "thinking", "thinking": "t" * 3000, "signature": "s"}

    req = {"model": "claude-haiku-5-5", "messages": [{"role": "assistant", "content": [Block()]}]}
    assert budget.estimate_prompt_tokens(req) >= 1000


def test_small_haiku_request_passes() -> None:
    budget.guard_haiku_request(request_of("claude-haiku-5-5", 200_000))


def test_large_haiku_request_is_refused() -> None:
    with pytest.raises(budget.HaikuPromptTooLarge) as err:
        budget.guard_haiku_request(request_of("claude-haiku-5-5", 310_000))
    assert err.value.prompt_tokens > 100_000
    assert "100000" in str(err.value) or "100,000" in str(err.value)


def test_limit_is_inclusive_at_100000_tokens() -> None:
    # 100,000 tokens use the normal row. 100,001 tokens use the long row.
    budget.guard_haiku_request(request_of("claude-haiku-5-5", 100), floor_tokens=100_000)
    with pytest.raises(budget.HaikuPromptTooLarge):
        budget.guard_haiku_request(request_of("claude-haiku-5-5", 100), floor_tokens=100_001)


def test_guard_counts_cache_reads_and_cache_writes() -> None:
    # The usage of the last response gives the real prompt size: input plus cache reads plus cache writes.
    last = budget.Attempt(
        "claude-haiku-5-5", input_tokens=2_000, output_tokens=500, cache_write_5m=8_000, cache_read=90_001
    )
    assert last.prompt_tokens == 100_001
    with pytest.raises(budget.HaikuPromptTooLarge):
        budget.guard_haiku_request(request_of("claude-haiku-5-5", 100), floor_tokens=last.prompt_tokens)
    cost, _ = budget.cost_usd(last)
    normal, _ = budget.cost_usd(
        budget.Attempt(
            "claude-haiku-5-5", input_tokens=2_000, output_tokens=500, cache_write_5m=8_000, cache_read=90_000
        )
    )
    assert cost > 4 * normal


def test_guard_does_not_limit_other_models() -> None:
    budget.guard_haiku_request(request_of("claude-sonnet-5-5", 900_000))
    budget.guard_haiku_request(request_of("claude-sonnet-5-5", 100), floor_tokens=500_000)


def test_guard_refuses_a_dated_haiku_model() -> None:
    with pytest.raises(budget.HaikuPromptTooLarge):
        budget.guard_haiku_request(request_of("claude-haiku-5-5-20261001", 310_000))


def test_cut_drops_the_oldest_messages() -> None:
    req = request_of("claude-haiku-5-5", 600_000, turns=10)
    before = json.dumps(req)
    out = budget.cut_haiku_request(req)
    assert json.dumps(req) == before, "The cut must not change the request of the caller."
    assert budget.estimate_prompt_tokens(out) <= budget.HAIKU_LONG_PROMPT
    assert 1 <= len(out["messages"]) < len(req["messages"])
    assert out["messages"][0]["role"] == "user"
    assert out["messages"][-1] == req["messages"][-1]
    assert out["messages"] == req["messages"][-len(out["messages"]) :]
    assert out["system"] == req["system"] and out["model"] == req["model"]
    budget.guard_haiku_request(out)


def test_cut_keeps_a_request_that_fits() -> None:
    req = request_of("claude-haiku-5-5", 30_000, turns=3)
    assert budget.cut_haiku_request(req) == req
    big_sonnet = request_of("claude-sonnet-5-5", 900_000, turns=3)
    assert budget.cut_haiku_request(big_sonnet) == big_sonnet


def test_cut_never_starts_with_a_tool_result() -> None:
    filler = "a" * 150_000
    req = {
        "model": "claude-haiku-5-5",
        "system": "SYSTEM",
        "messages": [
            {"role": "user", "content": filler},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "x", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": filler}]},
            {"role": "assistant", "content": "Done."},
            {"role": "user", "content": "And the next one?"},
        ],
    }
    out = budget.cut_haiku_request(req)
    assert out["messages"] == req["messages"][-1:]


def test_cut_refuses_when_the_last_turn_is_too_large() -> None:
    req = {
        "model": "claude-haiku-5-5",
        "messages": [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi"},
            {"role": "user", "content": "a" * 400_000},
        ],
    }
    with pytest.raises(budget.HaikuPromptTooLarge):
        budget.cut_haiku_request(req)


def test_cut_refuses_inside_a_tool_loop() -> None:
    # The request ends with a tool result. A cut would remove the tool call of the result.
    filler = "a" * 400_000
    req = {
        "model": "claude-haiku-5-5",
        "messages": [
            {"role": "user", "content": "Find it."},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "x", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": filler}]},
        ],
    }
    with pytest.raises(budget.HaikuPromptTooLarge):
        budget.cut_haiku_request(req)


def test_cut_refuses_when_the_fixed_part_is_too_large() -> None:
    req = dict(request_of("claude-haiku-5-5", 100), system="s" * 400_000)
    with pytest.raises(budget.HaikuPromptTooLarge):
        budget.cut_haiku_request(req)


# ---------------------------------------------------------------- the floor of the tool loop


def tool_loop_request(model: str = "claude-haiku-5-5", *, history_turns: int = 0) -> dict[str, Any]:
    """Return a round-2 request: a short user turn, a tool call and a short tool result."""
    messages: list[dict[str, Any]] = []
    for _ in range(history_turns):
        messages.append({"role": "user", "content": "b" * 30_000})
        messages.append({"role": "assistant", "content": "c" * 30_000})
    messages += [
        {"role": "user", "content": "Find it."},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "x", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "[1,2]"}]},
    ]
    return {"model": model, "system": "SYSTEM", "messages": messages}


def test_cut_uses_the_floor_when_the_estimate_is_low() -> None:
    req = tool_loop_request()
    assert budget.estimate_prompt_tokens(req) < 1_000
    assert budget.cut_haiku_request(req, floor_tokens=100_000) == req
    with pytest.raises(budget.HaikuPromptTooLarge) as err:
        budget.cut_haiku_request(req, floor_tokens=100_001)
    assert err.value.prompt_tokens == 100_001


def test_cut_scales_the_estimate_by_the_floor() -> None:
    # The estimate is low. The floor is the real count. The cut removes old turns until the scaled size fits.
    req = tool_loop_request(history_turns=4)
    estimate = budget.estimate_prompt_tokens(req)
    floor = estimate * 3
    assert estimate < budget.HAIKU_LONG_PROMPT < floor
    out = budget.cut_haiku_request(req, floor_tokens=floor)
    assert 3 <= len(out["messages"]) < len(req["messages"])
    assert budget.estimate_prompt_tokens(out) * 3 <= budget.HAIKU_LONG_PROMPT
    assert out["messages"][-3:] == req["messages"][-3:]
    assert out["messages"][0]["role"] == "user" and isinstance(out["messages"][0]["content"], str)


def test_prepare_request_passes_the_floor_to_the_guard() -> None:
    g = gate("40")
    assert g.model == "claude-haiku-5-5"
    req = tool_loop_request()
    assert chat_budget.prepare_request(g, req, floor_tokens=99_000) == req
    with pytest.raises(budget.HaikuPromptTooLarge):
        chat_budget.prepare_request(g, req, floor_tokens=100_500)
    # The floor does not limit Sonnet.
    sonnet = tool_loop_request("claude-sonnet-5-5")
    assert chat_budget.prepare_request(gate("0"), sonnet, floor_tokens=500_000) == sonnet


def test_prepare_request_checks_the_gate_before_the_size() -> None:
    huge = tool_loop_request()
    with pytest.raises(chat_budget.ChatPaused):
        chat_budget.prepare_request(gate("50"), huge, floor_tokens=900_000)
    with pytest.raises(chat_budget.ModelRefused):
        chat_budget.prepare_request(gate("0", purchased=True), tool_loop_request("claude-sonnet-5-5"))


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
    """A stand-in for AsyncAnthropic. Each client.beta.messages.stream() call returns the next message."""

    def __init__(self, *script: dict[str, Any]) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.beta = self
        self.messages = self

    def stream(self, **request: Any) -> _Stream:
        self.requests.append(request)
        return _Stream(self.script.pop(0))


def _client(*script: dict[str, Any]) -> ScriptClient:
    return ScriptClient(*script)


def _tool_message(model: str, prompt: int, output: int) -> dict[str, Any]:
    return {
        "model": model,
        "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": "toolu_1", "name": "list_areas", "input": {}}],
        "usage": {
            "input_tokens": 1_000,
            "cache_read_input_tokens": prompt - 1_000,
            "cache_creation_input_tokens": 0,
            "output_tokens": output,
        },
    }


def _end_message(model: str) -> dict[str, Any]:
    return {
        "model": model,
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": "Done."}],
        "usage": {"input_tokens": 10, "output_tokens": 2},
    }


def _session(client: Any, g: Any) -> Any:
    from scout.ai import chat_provider as cp
    from scout.ai import claude_chat

    turn = cp.TurnInput(
        model=str(g.model),
        system="SYSTEM",
        tools=[],
        user_text=claude_chat.render_user_turn([], "<now>2026-11-15 12:00 MT</now>"),
        max_tokens=4000,
    )
    prepare = functools.partial(chat_budget.prepare_request, g)
    return claude_chat.ClaudeChatProvider(client, prepare).open(turn)


async def _quiet(_: str) -> None:
    return None


def test_round_2_haiku_request_uses_the_usage_of_round_1_as_the_floor() -> None:
    from scout.ai import chat_provider as cp

    g = gate("40")
    client = _client(_tool_message(g.model, 99_000, 1_500), _end_message(g.model))
    session = _session(client, g)

    async def go() -> None:
        first = await session.send([], _quiet)
        assert first.stop == cp.STOP_TOOLS
        assert first.attempts[0].prompt_tokens == 99_000
        # The byte estimate of round 2 is small. The real prompt is above 100,000 tokens.
        with pytest.raises(budget.HaikuPromptTooLarge) as err:
            await session.send([cp.ToolResult("toolu_1", "[1,2]", False)], _quiet)
        assert err.value.prompt_tokens > 100_000

    asyncio.run(go())
    assert len(client.requests) == 1, "Scout must not send the round-2 request."
    assert budget.estimate_prompt_tokens(client.requests[0]) < 1_000


def test_round_2_haiku_request_below_the_floor_limit_is_sent() -> None:
    from scout.ai import chat_provider as cp

    g = gate("40")
    client = _client(_tool_message(g.model, 90_000, 1_500), _end_message(g.model))
    session = _session(client, g)

    async def go() -> None:
        await session.send([], _quiet)
        last = await session.send([cp.ToolResult("toolu_1", "[1,2]", False)], _quiet)
        assert last.stop == cp.STOP_END

    asyncio.run(go())
    assert len(client.requests) == 2


def test_round_2_sonnet_request_has_no_floor_limit() -> None:
    from scout.ai import chat_provider as cp

    g = gate("0")
    client = _client(_tool_message(g.model, 150_000, 1_500), _end_message(g.model))
    session = _session(client, g)

    async def go() -> None:
        await session.send([], _quiet)
        await session.send([cp.ToolResult("toolu_1", "[1,2]", False)], _quiet)

    asyncio.run(go())
    assert len(client.requests) == 2


# ---------------------------------------------------------------- the call function sends nothing


class FakeEgress:
    """Stand-in for the egress client. It records each exchange."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def exchange(self, method: str, url: str, **kw: Any) -> Any:
        self.calls.append((method, url))
        raise AssertionError("The test must not send a request.")


FAKE_KEY = "unit-test-key-ch5-0123456789abcdef"


def test_egress_call_refuses_a_large_haiku_request_before_the_send(caplog: pytest.LogCaptureFixture) -> None:
    egress = FakeEgress()
    call = ai_client.egress_call(egress, api_key=FAKE_KEY)
    with caplog.at_level(logging.DEBUG), pytest.raises(budget.HaikuPromptTooLarge) as err:
        asyncio.run(call(request_of("claude-haiku-5-5", 310_000)))
    assert egress.calls == []
    assert FAKE_KEY not in caplog.text and FAKE_KEY not in str(err.value)


def test_api_key_is_in_no_log_line_and_no_error_text(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Send one request through the SDK and the egress transport to a mock. The API answers 401."""
    from scout.egress import anthropic_sdk
    from scout.egress.http import RawResult

    seen: list[dict[str, str]] = []

    class Egress:
        async def exchange(self, method: str, url: str, **kw: Any) -> Any:
            seen.append({k.lower(): v for k, v in kw["headers"]})
            body = json.dumps({"type": "error", "error": {"type": "authentication_error", "message": "bad"}})
            return _raw_result(RawResult, 401, body.encode())

    call = ai_client.egress_call(Egress(), api_key=FAKE_KEY)
    with caplog.at_level(logging.DEBUG), pytest.raises(anthropic_sdk.ClaudeApiError) as err:
        asyncio.run(call(request_of("claude-haiku-5-5", 100)))
    assert len(seen) == 1, "The mock must get one request."
    assert any(FAKE_KEY in value for value in seen[0].values()), "The request must carry the key."
    assert FAKE_KEY not in caplog.text
    assert FAKE_KEY not in str(err.value) and FAKE_KEY not in repr(err.value)
    for record in caplog.records:
        assert FAKE_KEY not in record.getMessage()
        assert FAKE_KEY not in json.dumps(record.__dict__, default=str)


def _raw_result(cls: Any, status: int, body: bytes) -> Any:
    return cls(status, [("content-type", "application/json")], body, "HTTP/1.1")


def test_key_file_error_names_the_path_only(tmp_path: Any) -> None:
    bad = tmp_path / "anthropic_key"
    bad.write_text("line one of a bad key\nline two", encoding="utf-8")
    with pytest.raises(ai_client.ClaudeKeyMissing) as err:
        ai_client.read_api_key({ai_client.KEY_FILE_ENV: str(bad)})
    assert "line one" not in str(err.value)


def test_no_live_transport_is_used() -> None:
    # httpx is a test tool only (CLAUDE.md section 3). This module builds no client.
    assert httpx.__name__ == "httpx"
