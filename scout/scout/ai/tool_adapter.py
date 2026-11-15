"""The tools of the chat AI (subsystem-shared-chat.md section 4.6, work package CH-4).

The chat uses the tool functions and the Pydantic models of the MCP registry (scout.mcp). This adapter
builds the tool definitions of the model from that registry and runs a tool call in the worker.
No call goes through the public /mcp URL. The adapter never changes the /mcp tool list.

Read tools (CHAT_READ_TOOLS) run immediately. They are an allowlist. The chat gets no thread tool, no
free SQL (query_data, describe_data), no mail tool, no web tool and no send_to_scout.

Card tools write a proposal card only (scout.core.chat.proposals, and start_cloud_job of CH-7).

Strict schemas. Each tool has "strict": true. The API limits for all strict tools of one request are
20 tools, 24 optional parameters and 16 parameters with a union type (Anthropic page "Structured
outputs", section "Schema complexity limits", read on 2026-11-15). The MCP schemas have more optional
and nullable parameters than these limits. So strict_schema() changes each schema:
- each property is required, and no property has a union type,
- an empty text "", the number 0 and an empty list [] mean "no value",
- limits such as minimum, maxLength and pattern are removed. The Pydantic model of the tool still checks them.
decode_args() removes the empty values before the tool runs. The tool then validates the arguments.

Each read tool call writes one ops.mcp_call row with the client kind scout_chat (migration 0970).

Record chips: collect_refs() returns the records of a tool result. The reply can show a chip only for a
record that a tool of the same turn returned.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from psycopg_pool import AsyncConnectionPool

from scout.ai.chat_provider import ToolSpec
from scout.core import plan_notes as pn
from scout.core.chat import proposals

log = logging.getLogger(__name__)

# The order is the order in the request. Do not sort it at run time: the prompt cache needs a fixed order.
CHAT_READ_TOOLS: tuple[str, ...] = (
    "get_scout_context",
    "search_scouting_notes",
    "get_preference_profile",
    "search_listings",
    "search_places",
    "search_events",
    "get_record",
    "nearby",
    "list_areas",
    "get_overview",
    "list_marks",
    "list_candidates",
    "get_research_report",
    "get_job_status",
)
# Tools of the MCP registry that the chat must never get (section 4.6).
NEVER_IN_CHAT = frozenset(
    {"list_threads", "get_thread", "query_data", "describe_data", "send_to_scout", "get_submission_status"}
)
START_CLOUD_JOB = "start_cloud_job"
CARD_TOOL_NAMES: tuple[str, ...] = (*proposals.CARD_TOOLS, START_CLOUD_JOB)
# The chat model gets no photo link. The reply can show no image (section 9.1).
DROPPED_ARGS = frozenset({"include_photos"})
MAX_STRICT_TOOLS = 20
MAX_RESULT_CHARS = 50_000
CHAT_CLIENT_KIND = "scout_chat"
REF_TYPES = ("listing", "place", "event", "area")
EMPTY_HINT = 'Send "" for no value.'
ZERO_HINT = "Send 0 for no value."

assert not NEVER_IN_CHAT & set(CHAT_READ_TOOLS)  # noqa: S101 - a build-time check of two constants.


# ---------------------------------------------------------------- strict schema


def _resolve(node: Mapping[str, Any], defs: Mapping[str, Any]) -> dict[str, Any]:
    """Return the node with a $ref replaced and a nullable or mixed union reduced to one type."""
    out = dict(node)
    ref = out.pop("$ref", None)
    if isinstance(ref, str):
        target = defs.get(ref.rsplit("/", 1)[-1])
        if not isinstance(target, Mapping):
            raise ValueError(f"The schema reference {ref!r} does not resolve.")
        out = {**_resolve(target, defs), **{k: v for k, v in out.items() if k in ("description",)}}
    variants = out.pop("anyOf", None) or out.pop("oneOf", None)
    if variants:
        real = [_resolve(v, defs) for v in variants if v.get("type") != "null"]
        types = {v.get("type") for v in real}
        if len(real) == 1:
            chosen = real[0]
        elif types == {"integer", "string"}:
            # An id or a name. The model sends text. decode_args() makes a number from digits.
            chosen = {"type": "string", "x-int-or-text": True}
        else:
            raise ValueError("The adapter cannot make a strict schema for this union type.")
        out = {**chosen, **{k: v for k, v in out.items() if k in ("description", "default")}}
    if isinstance(out.get("type"), list):
        kinds = [t for t in out["type"] if t != "null"]
        if len(kinds) != 1:
            raise ValueError("The adapter cannot make a strict schema for this type list.")
        out["type"] = kinds[0]
    return out


def _describe(node: Mapping[str, Any], hint: str | None, default: Any) -> str:
    parts = [str(node.get("description") or "").strip()]
    if default not in (None, "", [], {}, False):
        parts.append(f"Default: {default}.")
    if hint:
        parts.append(hint)
    return " ".join(p for p in parts if p)


def _strict(node: Mapping[str, Any], defs: Mapping[str, Any], optional: bool) -> dict[str, Any]:
    src = _resolve(node, defs)
    kind = src.get("type")
    default = src.get("default")
    out: dict[str, Any] = {"type": kind}
    hint: str | None = None
    if kind == "object":
        props = {k: v for k, v in (src.get("properties") or {}).items() if k not in DROPPED_ARGS}
        required = set(src.get("required") or [])
        out["properties"] = {k: _strict(v, defs, k not in required) for k, v in props.items()}
        out["required"] = list(props)
        out["additionalProperties"] = False
        if optional:
            hint = "Send the empty value in each field for no value."
    elif kind == "array":
        out["items"] = _strict(src.get("items") or {"type": "string"}, defs, False)
        if optional:
            hint = "Send [] for no value."
    elif kind == "string":
        if "enum" in src:
            values = [v for v in src["enum"] if isinstance(v, str)]
            if optional and default is None and "" not in values:
                values.append("")
                hint = EMPTY_HINT
            out["enum"] = values
        elif optional:
            hint = EMPTY_HINT
        if src.get("format") == "date-time":
            hint = ((hint or "") + " Use an ISO 8601 time, for example 2026-11-14T18:00:00-07:00.").strip()
    elif kind in ("integer", "number"):
        if optional:
            hint = ZERO_HINT
    elif kind == "boolean":
        pass
    else:
        raise ValueError(f"The adapter cannot make a strict schema for the type {kind!r}.")
    text = _describe(src, hint, default)
    if text:
        out["description"] = text
    return out


def strict_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Return a strict input schema: each property required, no union type, no limit keyword."""
    defs = schema.get("$defs") or schema.get("definitions") or {}
    root = {k: v for k, v in schema.items() if k not in ("$defs", "definitions", "title", "description")}
    out = _strict(root, defs, False)
    out.pop("description", None)
    return out


def _is_empty(value: Any) -> bool:
    return value is None or (not isinstance(value, bool) and value in ("", 0, 0.0, [], {}))


def _decode(node: Mapping[str, Any], defs: Mapping[str, Any], value: Any) -> Any:
    src = _resolve(node, defs)
    kind = src.get("type")
    if kind == "object" and isinstance(value, Mapping):
        required = set(src.get("required") or [])
        out: dict[str, Any] = {}
        for key, sub in (src.get("properties") or {}).items():
            if key in DROPPED_ARGS or key not in value:
                continue
            item = _decode(sub, defs, value[key])
            if key not in required and _is_empty(item):
                continue
            out[key] = item
        return out
    if kind == "array" and isinstance(value, list):
        items = src.get("items") or {}
        return [_decode(items, defs, v) for v in value]
    if src.get("x-int-or-text") and isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return value


def decode_args(schema: Mapping[str, Any], value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return the arguments for the tool function: no empty optional value, no unknown key."""
    defs = schema.get("$defs") or schema.get("definitions") or {}
    root = {k: v for k, v in schema.items() if k not in ("$defs", "definitions")}
    out = _decode(root, defs, dict(value or {}))
    return out if isinstance(out, dict) else {}


def count_schema(schema: Mapping[str, Any]) -> tuple[int, int]:
    """Return (optional parameters, parameters with a union type) of a strict schema. Tests use it."""
    optional = union = 0

    def walk(node: Any) -> None:
        nonlocal optional, union
        if not isinstance(node, Mapping):
            return
        if "anyOf" in node or "oneOf" in node or isinstance(node.get("type"), list):
            union += 1
        props = node.get("properties")
        if isinstance(props, Mapping):
            optional += len(set(props) - set(node.get("required") or []))
            for sub in props.values():
                walk(sub)
        walk(node.get("items"))
        for sub in node.get("anyOf") or []:
            walk(sub)

    walk(schema)
    return optional, union


# ---------------------------------------------------------------- card tool definitions


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _text(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _enum(values: Sequence[str], description: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values), "description": description}


_LINK = _obj(
    {"type": _enum(REF_TYPES, "Record type."), "id": {"type": "integer", "description": "Record id."}}
)
_TOPICS = {
    "type": "array",
    "items": {"type": "string", "enum": list(pn.TOPIC_KEYS)},
    "description": "Topic keys. Send [] for none.",
}

CARD_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        proposals.WRITE_NOTE,
        "Propose one note for the Scouting plan of the couple, or one mark on a record, or both. "
        "This tool only puts a card in the thread. A person must tap Save. Use it when a person asks "
        "to remember a preference, a decision, a concern or a fact, or asks to mark a record.",
        _obj(
            {
                "title": _text(
                    'The note in one short sentence, 120 characters or fewer. Send "" for a mark only.'
                ),
                "body": _text('More detail, 1000 characters or fewer. Send "" for none.'),
                "kind": _enum(proposals.NOTE_CHAT_KINDS, "Kind of the note."),
                "stance": _enum(("likes", "dislikes", "mixed", "neutral", ""), 'Stance. Send "" for none.'),
                "topics": _TOPICS,
                "links": {
                    "type": "array",
                    "items": _LINK,
                    "description": "The records of the note. Use ids from a tool result.",
                },
                "subject_kind": _enum(
                    ("school", "street", "employer", "other", ""),
                    'Kind of a subject that is not a Scout record, for example a school. Send "" for none.',
                ),
                "subject_name": _text(
                    'Name of that subject, for example "Oakwood Elementary". Send "" for none.'
                ),
                "mark": _enum((*proposals.MARKS, ""), 'A mark for the person who taps. Send "" for no mark.'),
                "mark_type": _enum(
                    (*proposals.MARK_TYPES, ""), 'Record type of the mark. Send "" for no mark.'
                ),
                "mark_id": {"type": "integer", "description": "Record id of the mark. Send 0 for no mark."},
            }
        ),
    ),
    ToolSpec(
        proposals.PIN_MESSAGE,
        "Propose to pin one message of this thread to the Scouting plan. This tool only puts a card in "
        "the thread. A person must tap Pin. Use it when a person asks to keep a reply.",
        _obj(
            {
                "message_id": {
                    "type": "integer",
                    "description": (
                        "Id of a finished message of this thread. Take it from the id of a <message> or "
                        "<scout_event> block, or from <recent_replies>. Never guess it."
                    ),
                },
                "title": _text('Title of the pin, 120 characters or fewer. Send "" for the first line.'),
                "note": _text('A short note for the pin. Send "" for none.'),
                "topics": _TOPICS,
            }
        ),
    ),
    ToolSpec(
        proposals.REQUEST_AREA_REPORT,
        "Propose the area report of one listing: permits on the house, activity nearby and parcel data. "
        "This tool only puts a card in the thread. A person must tap Request.",
        _obj(
            {
                "listing_id": {"type": "integer", "description": "Listing id from a tool result."},
                "reason": _text("One sentence for the card."),
            }
        ),
    ),
    ToolSpec(
        proposals.PROPOSE_DATA_CHANGE,
        "Propose an addition or a correction of Scout data, for example a wrong price, a closed place or "
        "a new event. This tool only puts a card in the thread. A person must tap Send. Scout AI then "
        "reviews the change. It does not change data immediately.",
        _obj(
            {
                "summary": _text(
                    "What to add or correct, with the new value and the reason, in plain sentences."
                ),
                "about": {"type": "array", "items": _LINK, "description": "The records of the change."},
                "source_urls": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "https URLs that a person gave as the source. Send [] for none.",
                },
            }
        ),
    ),
    ToolSpec(
        START_CLOUD_JOB,
        "Propose a cloud job: research on one house, or a scan for new candidates. This tool only puts a "
        "card in the thread. A person must tap Start. The job uses the Claude plan of the owner and takes "
        "minutes. The result arrives in this thread later. Use it only when a person asks for it.",
        _obj(
            {
                "kind": _enum(("house_research", "candidate_scan"), "Job kind."),
                "listing_id": {
                    "type": "integer",
                    "description": "Listing for house_research. Send 0 for a scan.",
                },
                "search_id": {
                    "type": "integer",
                    "description": "Saved search for candidate_scan. Send 0 for all AI-screened searches.",
                },
                "reason": _text("One sentence for the card."),
            }
        ),
    ),
)


# ---------------------------------------------------------------- result helpers


def collect_refs(payload: Any, limit: int = 400) -> set[tuple[str, int]]:
    """Return the records (type, id) that a tool result holds."""
    found: set[tuple[str, int]] = set()

    def is_id(value: Any) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    def walk(node: Any) -> None:
        if len(found) >= limit:
            return
        if isinstance(node, Mapping):
            if node.get("type") in REF_TYPES and is_id(node.get("id")):
                found.add((node["type"], node["id"]))
            if node.get("entity_type") in REF_TYPES and is_id(node.get("entity_id")):
                found.add((node["entity_type"], node["entity_id"]))
            for kind in REF_TYPES:
                if is_id(node.get(f"{kind}_id")):
                    found.add((kind, node[f"{kind}_id"]))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload)
    return found


def has_untrusted(payload: Any) -> bool:
    """Return True when the result holds a field whose name starts with untrusted_."""
    if isinstance(payload, Mapping):
        return any(str(k).startswith("untrusted_") or has_untrusted(v) for k, v in payload.items())
    if isinstance(payload, list):
        return any(has_untrusted(v) for v in payload)
    return False


def error_json(code: str, message: str) -> str:
    return json.dumps({"status": "error", "code": code, "message": message}, ensure_ascii=False)


# ---------------------------------------------------------------- the tool set


@dataclass(frozen=True)
class ChatCaller:
    """The person of an AI turn: the person who asked."""

    user_id: int
    username: str
    display_name: str
    role: str


@dataclass
class ToolOutcome:
    content: str
    is_error: bool = False
    refs: set[tuple[str, int]] = field(default_factory=set)
    untrusted: bool = False
    card: bool = False


class ChatTools:
    """The tool definitions of the chat and the function that runs one tool call."""

    def __init__(
        self, server: Any, schemas: Mapping[str, Mapping[str, Any]], specs: Sequence[ToolSpec]
    ) -> None:
        self._server = server
        self._schemas = dict(schemas)
        self.specs: tuple[ToolSpec, ...] = tuple(specs)
        self.read_names = frozenset(self._schemas)
        self.card_names = frozenset(CARD_TOOL_NAMES)

    @classmethod
    async def create(cls, server: Any = None) -> ChatTools:
        """Build the tool set from the MCP registry. The result is equal for each call in one build."""
        if server is None:
            from scout.mcp.server import build_server

            server = build_server()
        listed = {tool.name: tool for tool in await server.list_tools()}
        schemas: dict[str, Mapping[str, Any]] = {}
        specs: list[ToolSpec] = []
        for name in CHAT_READ_TOOLS:
            tool = listed.get(name)
            if tool is None:
                # A package that is not in this build. The tool comes with its package.
                continue
            schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
            schemas[name] = schema
            specs.append(ToolSpec(name, str(tool.description or ""), strict_schema(schema)))
        specs.extend(CARD_SPECS)
        if len(specs) > MAX_STRICT_TOOLS:
            raise RuntimeError(
                f"The chat has {len(specs)} strict tools. The API limit is {MAX_STRICT_TOOLS}."
            )
        return cls(server, schemas, specs)

    async def run_read(
        self,
        pool: AsyncConnectionPool,
        caller: ChatCaller,
        origin: str,
        name: str,
        raw: Mapping[str, Any] | None,
    ) -> ToolOutcome:
        """Run one read tool as the person who asked. The tool validates its arguments."""
        from mcp.server.mcpserver.exceptions import ToolError

        from scout.auth.oauth_store import Caller
        from scout.mcp.tools.base import RequestContext, request_var

        schema = self._schemas.get(name)
        if schema is None:
            return ToolOutcome(error_json("unknown_tool", "This tool does not exist."), True)
        if raw is None:
            return ToolOutcome(error_json("invalid_json", "The tool input is not a JSON object."), True)
        args = decode_args(schema, raw)
        ctx = RequestContext(
            caller=Caller(
                token_id=0,
                user_id=caller.user_id,
                username=caller.username,
                display_name=caller.display_name,
                role=caller.role,
                client_row_id=None,  # type: ignore[arg-type] - the chat has no OAuth client.
                client_kind=CHAT_CLIENT_KIND,
                scopes=("scout:read",),
            ),
            pools=SimpleNamespace(app=pool, explorer=None, readonly=None),  # type: ignore[arg-type]
            settings=SimpleNamespace(public_origin=origin),  # type: ignore[arg-type]
        )
        token = request_var.set(ctx)
        try:
            result = await self._server.call_tool(name, args)
        except ToolError as exc:
            return ToolOutcome(error_json("tool_error", str(exc)[:500]), True)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one failed tool must not end the turn.
            log.exception("The chat tool %s failed.", name)
            return ToolOutcome(error_json("internal", "The Scout tool failed. Answer without it."), True)
        finally:
            request_var.reset(token)
        text = "".join(getattr(block, "text", "") or "" for block in getattr(result, "content", None) or [])
        failed = bool(getattr(result, "is_error", False) or getattr(result, "isError", False))
        if failed:
            return ToolOutcome(error_json("tool_error", text[:500]), True)
        if len(text) > MAX_RESULT_CHARS:
            return ToolOutcome(error_json("too_large", "The result is too large. Ask for fewer rows."), True)
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        return ToolOutcome(text, False, collect_refs(payload), has_untrusted(payload))


_cached: ChatTools | None = None


async def default_tools() -> ChatTools:
    """Return the tool set of this process. It is built one time, so each turn sends the same tools."""
    global _cached
    if _cached is None:
        # Two first calls at the same time build two equal sets. The last one stays.
        _cached = await ChatTools.create()
    return _cached
