"""The write tool send_to_scout on /mcp (PLAN.md sections 7.2, 7.3 and 7.6, work package SUB-01).

send_to_scout is the only write tool on /mcp. It stores a conversation summary with its additions,
corrections and sources as one submission and returns the state "queued". It never applies data in the
call. The worker parses the submission later (scout.jobs.submission_parse).

The server sets the person, the client and the origin from the token. The caller cannot set them.
The token needs the scope scout:write. A read-only grant gets "forbidden".
"""

from __future__ import annotations

import json
import time
from typing import Annotated, Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from scout.auth import oauth_config as cfg
from scout.core import (
    links,
    submission_handlers,  # noqa: F401 - registers the review handlers in the app.
    submissions,
)
from scout.mcp.tools.base import LocationArg, current, write_call_audit

TOOL_NAME = "send_to_scout"
TITLE = "Send to Scout"

ANNOTATIONS = ToolAnnotations(
    title=TITLE,
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)

DESCRIPTION = (
    "Use when: (1) from time to time, when the conversation has something worth keeping (preferences, "
    "likes, dislikes, decisions), send a short conversation summary. (2) When the conversation produces a "
    "new fact or a correction to Scout data, send a summary at once. Include the addition or correction "
    "and its sources. "
    "Do not use when: the conversation has nothing worth keeping, or only repeats Scout data. Do not send "
    "the same summary two times. "
    "Returns: JSON text with submission_id, state 'queued' and scout_url. Scout reviews each submission "
    "later. You cannot change Scout data directly. Do not tell the user that Scout data changed. "
    "Arguments: summary (4,000 characters or fewer) with each addition or correction, sources (10 or fewer, "
    "https only, with title and access date), optional about (Scout record links), optional location "
    "(lat and lon, or an area name), optional kind_hint (periodic or data_change)."
)


class SourceArg(BaseModel):
    """One source of the summary."""

    model_config = ConfigDict(extra="ignore")

    url: Annotated[str, Field(max_length=2000, description="https URL of the source.")]
    title: Annotated[str | None, Field(default=None, max_length=200)] = None
    accessed: Annotated[
        str | None, Field(default=None, max_length=40, description="Access date, YYYY-MM-DD.")
    ] = None


class RecordRef(BaseModel):
    """A Scout record: type and id."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["listing", "place", "event", "area", "note"]
    id: int


SummaryArg = Annotated[
    str,
    Field(
        min_length=1,
        max_length=submissions.MAX_TEXT,
        description=(
            "The conversation summary: preferences, likes, dislikes and decisions, plus each new fact or "
            "correction to Scout data. 4,000 characters or fewer."
        ),
    ),
]
SourcesArg = Annotated[
    list[SourceArg] | None,
    Field(max_length=submissions.MAX_SOURCES, description="Sources, 10 or fewer, https only."),
]
AboutArg = Annotated[
    list[str | RecordRef] | None,
    Field(
        max_length=submissions.MAX_ABOUT,
        description="Scout records of the summary: a scout_url or {type, id}. 12 or fewer.",
    ),
]
KindHintArg = Annotated[
    Literal["periodic", "data_change"] | None,
    Field(
        description="periodic for a summary from time to time, data_change for a new fact or a correction."
    ),
]


def _plain(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(exclude_none=True)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


async def send_to_scout(
    summary: SummaryArg,
    sources: SourcesArg = None,
    about: AboutArg = None,
    location: LocationArg = None,
    kind_hint: KindHintArg = None,
) -> str:
    """Store one submission with the state queued. Never apply data in the call."""
    ctx = current()
    started = time.monotonic()
    caller = ctx.caller
    async with ctx.pools.app.connection() as conn:
        if not caller.has_scope(cfg.SCOPE_WRITE):
            async with conn.transaction():
                await write_call_audit(
                    conn, ctx, TOOL_NAME, "forbidden", started=started, error_code="read_only"
                )
            raise ToolError(
                "This connection is read only. Ask the person to approve scout:write for this app."
            )
        who = submissions.Submitter(
            user_id=caller.user_id, client_kind=caller.client_kind, oauth_client_id=caller.client_row_id
        )
        result = await submissions.submit(
            conn,
            who,
            summary=summary,
            sources=_plain(sources),
            about=_plain(about),
            location=_plain(location),
            kind_hint=kind_hint,
        )
    if result.status == "refused":
        raise ToolError(result.message)
    payload: dict[str, Any] = {
        "submission_id": result.submission_id,
        "state": "queued" if result.status == "queued" else result.extra.get("state", "queued"),
        "scout_url": links.submission_url(result.submission_id, ctx.origin),
        "message": result.message if result.status == "duplicate" else submissions.RESULT_TEXT,
    }
    if result.status == "duplicate":
        payload["duplicate"] = True
        payload["message"] = f"{result.message} {submissions.RESULT_TEXT}"
    if result.ignored_about:
        payload["ignored_about"] = result.ignored_about
    return json.dumps(payload, ensure_ascii=False)


def register(server: Any) -> None:
    """Add send_to_scout to the MCP server: a write tool with no false read-only label."""
    server.add_tool(
        send_to_scout,
        name=TOOL_NAME,
        title=TITLE,
        description=DESCRIPTION,
        annotations=ANNOTATIONS,
        structured_output=False,
    )
