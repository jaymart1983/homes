"""The Scout AI submission parser (PLAN.md section 7.4, work package SUB-01).

One request for each submission:
- model claude-sonnet-5-5, effort low, adaptive thinking (the default of the model),
- one tool propose_changes with a strict schema, tool_choice auto (Sonnet 5.5 refuses a forced tool),
  at most one tool call,
- the server-side fallback "default" for a refusal (beta server-side-fallback-2026-07-01),
- a frozen system text (prompts/parser_system.md) with a cache breakpoint.

The submission text goes into an escaped <untrusted_submission> block. The block is JSON text in which
each "<", ">" and "&" is written as a \\u escape. So no text of the submission can close the block.

The Claude API permits at most 16 parameters with a union type in the strict schemas of one request.
So only the enum, number and boolean fields are nullable. A text field is a plain string, and an empty
string means "not set". ParsedItem changes an empty string to None.

The parser only proposes. Code decides each item (scout.core.submission_handlers).
The schema has no delete, hide, merge, auth, ops or setting action.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from importlib import resources
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from scout.ai.budget import SONNET_5_5, Attempt, attempts_from_usage

MODEL = SONNET_5_5
EFFORT = "low"
# 25 items with 26 keys each need about 6,000 output tokens, and adaptive thinking uses the same limit.
# The request is not streamed. 16,000 is the highest value that stays in the HTTP timeout of the SDK.
MAX_TOKENS = 16000
TOOL_NAME = "propose_changes"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_ITEMS = 25

ACTIONS = (
    "add_event",
    "add_place",
    "place_status_vote",
    "field_correction",
    "note",
    "note_correction",
    "mark",
    "needs_research",
    "no_change",
)
TARGET_TYPES = ("listing", "place", "event", "area", "note")
LINK_TYPES = ("area", "listing", "place", "event")
CONFIDENCE = ("low", "medium", "high")
NOTE_KINDS = ("opinion", "fact", "decision", "question", "criterion", "feedback")
STANCES = ("likes", "dislikes", "mixed", "neutral")
TOPICS = (
    "schools",
    "commute",
    "safety",
    "noise",
    "price",
    "taxes",
    "hoa",
    "walkability",
    "food_drink",
    "outdoors",
    "transit",
    "healthcare",
    "shopping",
    "weather",
    "neighbors",
    "house_layout",
    "house_condition",
    "yard",
    "views",
    "other",
)
MARKS = ("favorite", "not_for_us", "visited", "want_to_go", "rating")
FIELD_NAMES = (
    "price",
    "status",
    "beds",
    "baths",
    "sqft",
    "lot_sqft",
    "year_built",
    "property_type",
    "hoa_fee",
    "open_house_at",
    "name",
    "website",
    "phone",
    "opening_hours",
    "address",
    "category",
    "title",
    "starts_at",
    "ends_at",
    "url",
    "venue",
)
STATUS_VALUES = ("open", "closed")


# ---------------------------------------------------------------- tool schema


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


def _enum(values: tuple[str, ...]) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def _object(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


# A text field with no union type. An empty string means "not set" (TEXT_FIELDS).
_TEXT: dict[str, Any] = {"type": "string"}
TEXT_FIELDS = ("title", "body", "field_value", "starts_at", "ends_at", "category", "venue", "address", "url")

_LINK = _object({"type": _enum(LINK_TYPES), "id": {"type": "integer"}})

_ITEM = _object(
    {
        "action": _enum(ACTIONS),
        "target_type": _nullable(_enum(TARGET_TYPES)),
        "target_id": _nullable({"type": "integer"}),
        "confidence": _enum(CONFIDENCE),
        "source_index": _nullable({"type": "integer"}),
        "reason": {"type": "string"},
        "note_kind": _nullable(_enum(NOTE_KINDS)),
        "stance": _nullable(_enum(STANCES)),
        "title": _TEXT,
        "body": _TEXT,
        "topics": {"type": "array", "items": _enum(TOPICS)},
        "links": {"type": "array", "items": _LINK},
        "field_name": _nullable(_enum(FIELD_NAMES)),
        "field_value": _TEXT,
        "mark": _nullable(_enum(MARKS)),
        "mark_value": _nullable({"type": "boolean"}),
        "rating": _nullable({"type": "integer"}),
        "starts_at": _TEXT,
        "ends_at": _TEXT,
        "category": _TEXT,
        "venue": _TEXT,
        "address": _TEXT,
        "lat": _nullable({"type": "number"}),
        "lon": _nullable({"type": "number"}),
        "url": _TEXT,
        "status": _nullable(_enum(STATUS_VALUES)),
    }
)

INPUT_SCHEMA = _object(
    {
        "summary_title": {"type": "string"},
        "summary_stance": _nullable(_enum(STANCES)),
        "summary_topics": {"type": "array", "items": _enum(TOPICS)},
        "summary_links": {"type": "array", "items": _LINK},
        "items": {"type": "array", "items": _ITEM},
    }
)

TOOL_DESCRIPTION = (
    "Propose the notes, marks, additions and corrections of one conversation summary. "
    "Scout code decides each item. Call this tool exactly one time."
)


def tool_definition() -> dict[str, Any]:
    return {
        "name": TOOL_NAME,
        "description": TOOL_DESCRIPTION,
        "input_schema": INPUT_SCHEMA,
        "strict": True,
    }


@cache
def system_prompt() -> str:
    """Return the frozen system text. It never changes between requests, so the cache stays warm."""
    return (
        resources.files("scout.ai").joinpath("prompts/parser_system.md").read_text(encoding="utf-8").strip()
    )


# ---------------------------------------------------------------- untrusted block


def escape_untrusted(value: Any) -> str:
    """Return JSON text in which no character can open or close a tag.

    json.dumps escapes quotes and control characters. This function also writes "<", ">" and "&" as
    \\u escapes. A forged "</untrusted_submission>" thus stays inside the data block as escaped text.
    """
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


@dataclass
class SubmissionInput:
    """The parts of a submission that the parser sees. The person and the client come from the token."""

    submission_id: int
    person: str
    client: str
    summary: str
    sources: list[dict[str, Any]]
    about: list[dict[str, Any]]
    location: dict[str, Any] | None
    kind_hint: str | None
    created_at: datetime


def build_user_message(
    sub: SubmissionInput,
    candidates: list[dict[str, Any]],
    notes: list[dict[str, Any]],
    *,
    now: datetime,
) -> str:
    """Return the text of the one user turn.

    The trusted header comes from code. The candidate records and the candidate notes hold data from
    the database, and note text can come from an AI client. So each block is escaped JSON too.
    """
    data = {
        "summary": sub.summary,
        "sources": [{"index": i, **s} for i, s in enumerate(sub.sources)],
        "about": sub.about,
        "location": sub.location,
        "kind_hint": sub.kind_hint,
    }
    header = (
        f"Submission {sub.submission_id} from {sub.person} through {sub.client}, "
        f"sent at {sub.created_at.isoformat()}. The time now is {now.isoformat()}.\n"
        "Read the data below and call propose_changes one time."
    )
    return (
        f"{header}\n\n"
        f"<candidate_records>\n{escape_untrusted(candidates)}\n</candidate_records>\n\n"
        f"<candidate_notes>\n{escape_untrusted(notes)}\n</candidate_notes>\n\n"
        f"<untrusted_submission>\n{escape_untrusted(data)}\n</untrusted_submission>"
    )


def build_request(user_text: str) -> dict[str, Any]:
    """Return the keyword arguments of client.beta.messages.create()."""
    return {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": [{"type": "text", "text": system_prompt(), "cache_control": {"type": "ephemeral"}}],
        "tools": [tool_definition()],
        "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
        "output_config": {"effort": EFFORT},
        "fallbacks": "default",
        "betas": [FALLBACK_BETA],
        "messages": [{"role": "user", "content": user_text}],
    }


# ---------------------------------------------------------------- output


class LinkOut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: str
    id: int


class ParsedItem(BaseModel):
    """One proposed item. The values are untrusted. Code checks each value again (decide())."""

    model_config = ConfigDict(extra="ignore")

    action: str
    target_type: str | None = None
    target_id: int | None = None
    confidence: str = "low"
    source_index: int | None = None
    reason: str = ""
    note_kind: str | None = None
    stance: str | None = None
    title: str | None = None
    body: str | None = None
    topics: list[str] = Field(default_factory=list)
    links: list[LinkOut] = Field(default_factory=list)
    field_name: str | None = None
    field_value: str | None = None
    mark: str | None = None
    mark_value: bool | None = None
    rating: int | None = None
    starts_at: str | None = None
    ends_at: str | None = None
    category: str | None = None
    venue: str | None = None
    address: str | None = None
    lat: float | None = None
    lon: float | None = None
    url: str | None = None
    status: str | None = None

    @field_validator(*TEXT_FIELDS, mode="before")
    @classmethod
    def _empty_text_is_not_set(cls, value: Any) -> Any:
        """Change an empty string to None. The schema has no null for a text field."""
        if isinstance(value, str) and not value.strip():
            return None
        return value


class ParserOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    summary_title: str = ""
    summary_stance: str | None = None
    summary_topics: list[str] = Field(default_factory=list)
    summary_links: list[LinkOut] = Field(default_factory=list)
    items: list[dict[str, Any]] = Field(default_factory=list)


@dataclass
class ParseResult:
    """Result of one parser request.

    outcome: ok, refusal, no_tool_call, invalid_output or max_tokens.
    items holds a ParsedItem, or None for an item that does not validate (code refuses it).
    """

    outcome: str
    attempts: list[Attempt]
    model: str | None = None
    output: ParserOutput | None = None
    items: list[ParsedItem | None] = field(default_factory=list)
    raw_input: dict[str, Any] | None = None


def _get(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def read_response(message: Any) -> ParseResult:
    """Check the stop reason first, then read the one propose_changes call."""
    attempts = attempts_from_usage(
        _get(message, "usage"), request_model=MODEL, response_model=_get(message, "model")
    )
    model = _get(message, "model")
    stop = _get(message, "stop_reason")
    if stop == "refusal":
        return ParseResult("refusal", attempts, model)
    if stop == "max_tokens":
        return ParseResult("max_tokens", attempts, model)
    calls = [
        b
        for b in (_get(message, "content") or [])
        if _get(b, "type") == "tool_use" and _get(b, "name") == TOOL_NAME
    ]
    if len(calls) != 1:
        return ParseResult("no_tool_call", attempts, model)
    raw = _get(calls[0], "input")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return ParseResult("invalid_output", attempts, model)
    if not isinstance(raw, dict):
        return ParseResult("invalid_output", attempts, model)
    try:
        output = ParserOutput.model_validate(raw)
    except ValidationError:
        return ParseResult("invalid_output", attempts, model, raw_input=raw)
    items: list[ParsedItem | None] = []
    for entry in output.items[:MAX_ITEMS]:
        try:
            items.append(ParsedItem.model_validate(entry))
        except ValidationError:
            items.append(None)
    return ParseResult("ok", attempts, model, output, items, raw)


async def run(client: Any, user_text: str) -> ParseResult:
    """Send one parser request with the client (an AsyncAnthropic from scout.egress.claude_api)."""
    message = await client.beta.messages.create(**build_request(user_text))
    return read_response(message)
