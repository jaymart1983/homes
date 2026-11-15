"""CH-4 unit test of the Anthropic adapter with the real SDK on a mock transport. No request leaves.

The transport returns one buffered server-sent-event body, as the egress client does.
The test proves that the SDK accepts each field of the chat request, that the text events arrive in
order, and that a streamed tool input is read as a JSON object.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import anthropic
import httpx2

from scout.ai import chat_provider as cp
from scout.ai import claude_chat as cc
from scout.ai import tool_adapter as ta
from scout.jobs.tasks import build_blueprint


def sse(*events: dict[str, Any]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def stream_body(model: str) -> bytes:
    usage = {
        "input_tokens": 12,
        "output_tokens": 1,
        "cache_read_input_tokens": 9000,
        "cache_creation_input_tokens": 0,
    }
    message = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": usage,
    }
    return sse(
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Anna, "}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "one moment."}},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {"type": "tool_use", "id": "toolu_9", "name": "list_areas", "input": {}},
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": '{"kind": "ci'},
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": 'ty", "limit": 0}'},
        },
        {"type": "content_block_stop", "index": 1},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use", "stop_sequence": None},
            "usage": {"output_tokens": 31},
        },
        {"type": "message_stop"},
    )


def test_adapter_streams_with_the_real_sdk_on_a_buffered_transport() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=stream_body("claude-sonnet-5-5")
        )

    async def go() -> tuple[cp.RoundResult, list[str]]:
        client = anthropic.AsyncAnthropic(
            api_key="test-key-not-real",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
        )
        tools = await ta.ChatTools.create()
        pieces: list[str] = []

        async def on_text(piece: str) -> None:
            pieces.append(piece)

        turn = cp.TurnInput(
            model=cc.MODEL,
            system=cc.system_prompt("Jason", "Anna"),
            tools=tools.specs,
            user_text=cc.render_user_turn([], "<now>2026-11-14 18:02 MT</now>"),
        )
        try:
            return await cc.ClaudeChatProvider(client).open(turn).send([], on_text), pieces
        finally:
            await client.close()

    result, pieces = asyncio.run(go())
    assert pieces == ["Anna, ", "one moment."]
    assert result.stop == cp.STOP_TOOLS and result.text == "Anna, one moment."
    assert result.tool_calls == [cp.ToolCall("toolu_9", "list_areas", {"kind": "city", "limit": 0})]
    assert result.attempts[0].cache_read == 9000 and result.attempts[0].output_tokens == 31
    assert result.model == "claude-sonnet-5-5"

    assert len(seen) == 1
    request = seen[0]
    assert request.url.host == "api.anthropic.com" and request.url.path == "/v1/messages"
    assert "server-side-fallback-2026-07-01" in request.headers["anthropic-beta"]
    body = json.loads(request.content)
    assert body["stream"] is True
    assert body["model"] == "claude-sonnet-5-5" and body["fallbacks"] == "default"
    assert body["output_config"] == {"effort": "low"} and body["tool_choice"] == {"type": "auto"}
    assert body["cache_control"] == {"type": "ephemeral"}
    assert body["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert "inference_geo" not in body and "thinking" not in body
    assert len(body["tools"]) == len(body["tools"]) <= 20
    assert all(t["strict"] is True and t["eager_input_streaming"] is True for t in body["tools"])
    # The API key is in a header only. It is never in the body.
    assert "test-key-not-real" not in request.content.decode()


def test_the_worker_blueprint_has_the_chat_turn_task() -> None:
    names = set(build_blueprint().tasks)
    assert "chat.turn" in names


def test_the_card_routes_exist() -> None:
    from scout.api import chat_cards

    paths = sorted(route.path for route in chat_cards.router.routes)
    assert paths == [
        "/api/threads/{thread_id}/messages/{message_id}/card/accept",
        "/api/threads/{thread_id}/messages/{message_id}/card/dismiss",
    ]
