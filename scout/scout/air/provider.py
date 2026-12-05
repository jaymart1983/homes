"""The Messages API requests of AiR and of the researchers (AIR-PLAN stream S3, "provider.py").

Request rules (checked against the claude-api reference of 2026-11):
1. Order: tools, then the frozen system text, then the messages. The tools and the system text are
   byte-identical for each request of a mode and a model. The system text has one cache breakpoint
   (1-hour TTL). The history uses automatic caching (top-level cache_control, 5-minute TTL).
2. Chat: claude-sonnet-5-5, output_config.effort "low" ("medium" after start_research), max_tokens 4000.
   Researchers: claude-opus-5-5 with effort "high" set explicitly (the Opus 5.5 default is "medium").
3. No thinking field: both models run adaptive thinking. thinking "disabled" returns 400 on both.
4. tool_choice "auto". A forced tool choice returns 400 on both models. Each Scout tool has strict true.
5. Refusal: fallbacks "default" with the beta server-side-fallback-2026-07-01. The stop reason is read
   before the content.
6. pause_turn (a long server tool loop): the session sends the response back with no new user text.
7. Inside one turn, the content blocks of a response go back with no change (thinking blocks stay valid).
   An earlier turn goes back as text only.
8. Text of a person goes into a <message> wrapper with escaped text. A body cannot forge a wrapper.
9. No inference_geo. It multiplies each price by 1.1.

The SDK client comes from scout.egress.claude_api (CI check E-2). This module imports no HTTP library.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from scout.ai import budget

CHAT_MODEL = budget.SONNET_5_5
RESEARCH_MODEL = budget.OPUS_5_5
SUMMARY_MODEL = budget.HAIKU_5_5
CHAT_EFFORT = "low"
CHAT_EFFORT_RESEARCH = "medium"
RESEARCH_EFFORT = "high"
SUMMARY_EFFORT = "low"
CHAT_MAX_TOKENS = 4000
SUMMARY_MAX_TOKENS = 1500
FALLBACK_BETA = "server-side-fallback-2026-07-01"
#: Models with a server-side fallback for a refusal. Haiku 5.5 has none.
FALLBACK_MODELS = frozenset({budget.SONNET_5_5, budget.OPUS_5_5})
LOCAL_TZ = ZoneInfo("America/Denver")

STOP_END = "end"
STOP_TOOLS = "tools"
STOP_REFUSAL = "refusal"
STOP_MAX_TOKENS = "max_tokens"
STOP_PAUSE = "pause"
STOP_OTHER = "other"

OnText = Callable[[str], Awaitable[None]]


# ---------------------------------------------------------------- text


def escape_text(text: str) -> str:
    """Return the text with "&", "<" and ">" as entities. The result can open or close no tag."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def escape_attr(text: str) -> str:
    return escape_text(" ".join(text.split())).replace('"', "&quot;")


def json_line(value: Any) -> str:
    """Return one line of JSON text in which no character can open or close a tag."""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(", ", ": "))
    return text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def local_time(at: datetime) -> str:
    return at.astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M") + " MT"


def render_message(author: str, sent: datetime, body: str, *, message_id: int) -> str:
    return (
        f'<message author="{escape_attr(author or "A user")}" sent="{local_time(sent)}"'
        f' id="{int(message_id)}">'
        f"{escape_text(body)}</message>"
    )


def render_event(sent: datetime, body: str, *, message_id: int) -> str:
    return f'<scout_event sent="{local_time(sent)}" id="{int(message_id)}">{escape_text(body)}</scout_event>'


def render_scope(scope_context: Mapping[str, Any]) -> str:
    return f"<map_scope>{json_line(scope_context)}</map_scope>"


def render_summary(summary: str) -> str:
    return f"<thread_summary>\n{escape_text(summary)}\n</thread_summary>"


def render_file(file: Mapping[str, Any]) -> str:
    head = json_line({"file_id": file.get("id"), "title": file.get("title"), "kind": file.get("kind")})
    body = escape_text(str(file.get("body_md") or "")[:20000])
    return f"<current_file>{head}\n{body}\n</current_file>"


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def merge_turns(parts: Sequence[tuple[str, str]]) -> list[dict[str, Any]]:
    """Return the messages. Two texts of the same role in a row become one message with two blocks.

    The list starts with a user message: a leading assistant text is dropped.
    """
    messages: list[dict[str, Any]] = []
    for role, text in parts:
        if not text or not text.strip():
            continue
        if not messages and role != "user":
            continue
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].append(text_block(text))
        else:
            messages.append({"role": role, "content": [text_block(text)]})
    return messages


# ---------------------------------------------------------------- request


@dataclass(frozen=True)
class Turn:
    """Inputs of one request loop: model, frozen system text, tools and the first messages."""

    model: str
    system: str
    tools: Sequence[Mapping[str, Any]]
    messages: Sequence[Mapping[str, Any]]
    effort: str
    max_tokens: int
    output_format: Mapping[str, Any] | None = None


def build_request(
    turn: Turn, messages: Sequence[Mapping[str, Any]], *, effort: str | None = None
) -> dict[str, Any]:
    """Return the keyword arguments of client.beta.messages.stream() for one round."""
    output_config: dict[str, Any] = {"effort": effort or turn.effort}
    if turn.output_format is not None:
        output_config["format"] = dict(turn.output_format)
    request: dict[str, Any] = {
        "model": turn.model,
        "max_tokens": turn.max_tokens,
        "system": [
            {"type": "text", "text": turn.system, "cache_control": {"type": "ephemeral", "ttl": "1h"}}
        ],
        "output_config": output_config,
        "cache_control": {"type": "ephemeral"},
        "messages": list(messages),
    }
    if turn.tools:
        request["tools"] = [dict(t) for t in turn.tools]
        request["tool_choice"] = {"type": "auto"}
    if budget.normalize_model(turn.model) in FALLBACK_MODELS:
        request["fallbacks"] = "default"
        request["betas"] = [FALLBACK_BETA]
    return request


# ---------------------------------------------------------------- response


def _get(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)


def _plain(block: Any) -> Any:
    dump = getattr(block, "model_dump", None)
    if callable(dump):
        return dump(exclude_none=True)
    return block


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any] | None


@dataclass
class Round:
    """Result of one request. stop: end, tools, refusal, max_tokens, pause or other."""

    stop: str
    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    attempts: list[budget.Attempt] = field(default_factory=list)
    web_searches: int = 0
    model: str | None = None
    refusal_category: str | None = None
    content: Any = None
    #: Cost of the request in USD. The caller sets it after settle().
    cost: Decimal = Decimal(0)


def read_round(message: Any, request_model: str) -> Round:
    """Read one response. Check the stop reason before the content."""
    from scout.air.spend import web_searches

    model = _get(message, "model")
    usage = _get(message, "usage")
    attempts = budget.attempts_from_usage(usage, request_model=request_model, response_model=model)
    searches = web_searches(usage) if usage is not None else 0
    stop = _get(message, "stop_reason")
    content = _get(message, "content") or []
    if stop == "refusal":
        details = _get(message, "stop_details")
        category = _get(details, "category") if details is not None else None
        return Round(
            STOP_REFUSAL,
            attempts=attempts,
            web_searches=searches,
            model=model,
            refusal_category=str(category)[:40] if category else None,
            content=content,
        )
    texts: list[str] = []
    calls: list[ToolCall] = []
    for block in content:
        kind = _get(block, "type")
        if kind == "text":
            texts.append(str(_get(block, "text") or ""))
        elif kind == "tool_use":
            raw = _get(block, "input")
            calls.append(
                ToolCall(
                    str(_get(block, "id")),
                    str(_get(block, "name")),
                    dict(raw) if isinstance(raw, Mapping) else None,
                )
            )
    text = "".join(texts)
    result = Round(STOP_OTHER, text, [], attempts, searches, model, content=content)
    if stop == "max_tokens":
        result.stop = STOP_MAX_TOKENS
    elif stop == "tool_use" and calls:
        result.stop, result.calls = STOP_TOOLS, calls
    elif stop == "pause_turn":
        result.stop = STOP_PAUSE
    elif stop in ("end_turn", "stop_sequence"):
        result.stop = STOP_END
    return result


# ---------------------------------------------------------------- session


async def stream_once(client: Any, request: Mapping[str, Any], on_text: OnText | None) -> Any:
    """Send one streamed request. Give each piece of visible text to on_text. Return the final message."""
    async with client.beta.messages.stream(**dict(request)) as stream:
        async for event in stream:
            if on_text is not None and getattr(event, "type", None) == "text":
                await on_text(event.text)
        return await stream.get_final_message()


class Session:
    """The request loop of one AiR turn or one researcher step. It keeps the content blocks of the loop."""

    def __init__(self, client: Any, turn: Turn) -> None:
        self._client = client
        self.turn = turn
        self.messages: list[dict[str, Any]] = [dict(m) for m in turn.messages]
        self.effort = turn.effort
        self.requests_sent = 0

    def request(self) -> dict[str, Any]:
        return build_request(self.turn, self.messages, effort=self.effort)

    def request_chars(self) -> int:
        return len(json.dumps(self.request(), ensure_ascii=False, default=str))

    def add_results(
        self, last: Round, results: Sequence[Mapping[str, Any]], *, note: str | None = None
    ) -> None:
        """Queue the assistant content of the last round and the tool results for the next request."""
        blocks = [dict(r) for r in results]
        if note:
            blocks.append(text_block(note))
        self.messages = [
            *self.messages,
            {"role": "assistant", "content": list(last.content)},
            {"role": "user", "content": blocks},
        ]

    def add_pause(self, last: Round) -> None:
        """Queue the assistant content of a paused round. The API continues the server tool loop."""
        self.messages = [*self.messages, {"role": "assistant", "content": list(last.content)}]

    async def send(self, on_text: OnText | None = None) -> Round:
        request = self.request()
        self.requests_sent += 1
        message = await stream_once(self._client, request, on_text)
        return read_round(message, self.turn.model)

    async def count_tokens(self, request: Mapping[str, Any]) -> int:
        """Return the input tokens of a request (count_tokens endpoint, no cost)."""
        return await count_tokens(self._client, request)


async def count_tokens(client: Any, request: Mapping[str, Any]) -> int:
    """Return the input tokens of a request (count_tokens endpoint, no cost)."""
    keys = ("model", "system", "tools", "messages")
    body = {k: request[k] for k in keys if k in request}
    result = await client.beta.messages.count_tokens(**body)
    return int(_get(result, "input_tokens") or 0)


def build_summary_request(system: str, text: str) -> dict[str, Any]:
    """Return the request of one thread summary: Haiku 5.5, effort low, no tool, no fallback."""
    return {
        "model": SUMMARY_MODEL,
        "max_tokens": SUMMARY_MAX_TOKENS,
        "system": [{"type": "text", "text": system}],
        "output_config": {"effort": SUMMARY_EFFORT},
        "messages": [{"role": "user", "content": [text_block(text)]}],
    }
