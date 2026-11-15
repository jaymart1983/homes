"""The model interface of the shared chat (subsystem-shared-chat.md section 4.1, work package CH-4).

The AI turn of the worker (scout.jobs.chat_turn) knows no vendor. It gives a TurnInput to a ChatProvider
and gets a ChatSession. Each send() of the session is one request of the tool loop.
Release 1 has one adapter: scout.ai.claude_chat (Anthropic). A second adapter needs an owner approval.

Rules for each adapter:
1. The adapter keeps the vendor state of the tool loop, for example thinking blocks. The worker never
   reads or changes that state.
2. The adapter sends the history in the order of TurnInput. It never changes an earlier turn.
3. The adapter reports each model attempt as a scout.ai.budget.Attempt. The worker writes the usage rows.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from scout.ai.budget import Attempt

OnText = Callable[[str], Awaitable[None]]

# Stop values of one round.
STOP_END = "end"
STOP_TOOLS = "tools"
STOP_REFUSAL = "refusal"
STOP_MAX_TOKENS = "max_tokens"
STOP_OTHER = "other"


@dataclass(frozen=True)
class ToolSpec:
    """One tool that the model can call. input_schema is a JSON Schema object."""

    name: str
    description: str
    input_schema: Mapping[str, Any]


@dataclass(frozen=True)
class HistoryTurn:
    """One earlier turn: the user text as sent, and the text of the AI reply (None when no reply exists)."""

    user_text: str
    assistant_text: str | None = None


@dataclass(frozen=True)
class TurnInput:
    """All inputs of one AI turn.

    system and tools are frozen for a thread and a model. summary, history and user_text follow in this order.
    """

    model: str
    system: str
    tools: Sequence[ToolSpec]
    user_text: str
    history: Sequence[HistoryTurn] = ()
    summary: str | None = None
    max_tokens: int = 4000


@dataclass(frozen=True)
class ToolCall:
    """One tool call of the model. input is None when the input is not a JSON object."""

    id: str
    name: str
    input: dict[str, Any] | None


@dataclass(frozen=True)
class ToolResult:
    """The result of one tool call. content is JSON text."""

    call_id: str
    content: str
    is_error: bool = False


@dataclass
class RoundResult:
    """Result of one request.

    stop: end, tools, refusal, max_tokens or other.
    text: the visible text of this round.
    attempts: one entry for each model attempt (a server-side fallback gives two).
    model: the model that served the round.
    """

    stop: str
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    attempts: list[Attempt] = field(default_factory=list)
    model: str | None = None
    refusal_category: str | None = None


class ChatSession(Protocol):
    """The tool loop of one AI turn."""

    async def send(
        self, results: Sequence[ToolResult], on_text: OnText, *, last_round: bool = False
    ) -> RoundResult:
        """Send one request. results holds the tool results of the round before (empty for round 1).

        on_text gets each piece of visible text in order. last_round tells the model to call no tool.
        """
        ...

    def request_chars(self) -> int:
        """Return the size of the next request body in characters. The worker uses it for a cost estimate."""
        ...


class ChatProvider(Protocol):
    """A model vendor of the chat."""

    name: str

    def open(self, turn: TurnInput) -> ChatSession: ...

    async def summarize(self, system: str, text: str, *, max_tokens: int) -> RoundResult:
        """Send one request with no tool to the summary model. Return the summary in text."""
        ...
