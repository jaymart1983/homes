"""MCP prompts of the couple endpoint /mcp (work package CH-6, PLAN.md section 7.6, item 5).

- scout_start: start a home-search conversation. It asks the AI to call get_scout_context first.
- save_what_we_learned: one send_to_scout call with the conversation summary (instruction rule 7).
- report_new_data: one send_to_scout call with the addition or correction and its sources
  (instruction rule 8).

A prompt only gives text to the AI client. A prompt never reads or writes Scout data.
The person selects a prompt in the client. Prompt support in Gemini is not verified.
The prompt arguments are the words of the person. Scout does not store them.
"""

from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from pydantic import Field

SCOUT_START = "scout_start"
SAVE_WHAT_WE_LEARNED = "save_what_we_learned"
REPORT_NEW_DATA = "report_new_data"
PROMPT_NAMES = (SCOUT_START, SAVE_WHAT_WE_LEARNED, REPORT_NEW_DATA)

CONTEXT_TOOL = "get_scout_context"
SEND_TOOL = "send_to_scout"
MAX_ARGUMENT_CHARS = 300


def _clean(value: str | None) -> str:
    """Return the argument as one short line. Remove control characters."""
    if not value:
        return ""
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    return text[:MAX_ARGUMENT_CHARS]


def scout_start_text(subject: str | None = None) -> str:
    """Return the text of the prompt scout_start."""
    about = _clean(subject)
    lines = [
        "Use Scout, our home-search database, in this conversation.",
        f"First, call {CONTEXT_TOOL}"
        + (
            f' for this subject: "{about}".'
            if about
            else " for the area, home, place or topic that I ask about."
        ),
        "Send my location (lat and lon) or the area name when you know it.",
        "Tell me about each note from the other person, with the name and the reason.",
        "Tell me when we disagree.",
        "Give the scout_url of each record that you name.",
        "Tell me which facts come from Scout and which come from the web.",
        f"Call {CONTEXT_TOOL} again when the subject changes.",
    ]
    return "\n".join(lines)


def save_what_we_learned_text(focus: str | None = None) -> str:
    """Return the text of the prompt save_what_we_learned. It asks for exactly one send_to_scout call."""
    extra = _clean(focus)
    lines = [
        f"Call {SEND_TOOL} one time now with a short summary of this conversation.",
        "Include each preference, like, dislike, decision and open question that is worth keeping.",
        "Give the name of each area, home or place, with its scout_url when you know it.",
        "Put each web source in sources: an https URL, a title and the access date.",
        'Set kind_hint to "periodic".',
    ]
    if extra:
        lines.append(f'Give special attention to this: "{extra}".')
    lines += [
        f"Do not call another write tool. Scout has only {SEND_TOOL}.",
        "After the call, tell me that Scout reviews the summary. Do not tell me that Scout data changed.",
    ]
    return "\n".join(lines)


def report_new_data_text(what: str | None = None) -> str:
    """Return the text of the prompt report_new_data. It asks for exactly one send_to_scout call."""
    item = _clean(what)
    lines = [
        f"Call {SEND_TOOL} one time now to report new data or a correction to Scout data.",
        (
            f'The new data or correction: "{item}".'
            if item
            else "Use the new fact or correction from this conversation."
        ),
        "In the summary, state the addition or correction, the record that it is about, "
        "and the old value if you know it.",
        "Put the record links in about. Use the scout_url or the record id when you know it.",
        "Put each source in sources: an https URL, a title and the access date. A correction needs a source.",
        'Set kind_hint to "data_change".',
        f"Do not call another write tool. Scout has only {SEND_TOOL}.",
        "After the call, tell me that Scout reviews the report. Do not tell me that Scout data changed.",
    ]
    return "\n".join(lines)


def register(server: MCPServer) -> None:
    """Add the three prompts to the MCP server."""

    @server.prompt(
        name=SCOUT_START,
        title="Start with Scout",
        description=(
            "Start a home-search conversation with Scout. The AI calls get_scout_context first and tells you "
            "about the notes of the other person."
        ),
    )
    def scout_start(
        subject: Annotated[
            str | None,
            Field(description="Optional. An area name, an address, a place name or a topic such as schools."),
        ] = None,
    ) -> str:
        return scout_start_text(subject)

    @server.prompt(
        name=SAVE_WHAT_WE_LEARNED,
        title="Save what we learned",
        description=(
            "Send one short summary of this conversation to Scout with send_to_scout: preferences, likes, "
            "dislikes and decisions. Scout reviews it."
        ),
    )
    def save_what_we_learned(
        focus: Annotated[
            str | None, Field(description="Optional. A part of the conversation to stress.")
        ] = None,
    ) -> str:
        return save_what_we_learned_text(focus)

    @server.prompt(
        name=REPORT_NEW_DATA,
        title="Report new data",
        description=(
            "Send a new fact or a correction to Scout data with its sources, with one send_to_scout call. "
            "Scout reviews it."
        ),
    )
    def report_new_data(
        what: Annotated[
            str | None,
            Field(
                description=(
                    "Optional. The new fact or the correction, for example a wrong price or a closed place."
                )
            ),
        ] = None,
    ) -> str:
        return report_new_data_text(what)
