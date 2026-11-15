"""CH-6 unit tests with no database: instructions, tool list, annotations, prompts, location, client kind.

Covered checks of PLAN.md 13.4 (row CH-6):
- The instructions text is the text of PLAN.md 7.6, has rules 5 to 8, has no "@scout save this" rule,
  and is under 2,000 characters.
- No note write tool is on /mcp: no save_scouting_note, no write_note (test of the tool list).
- The three MCP prompts exist. save_what_we_learned and report_new_data call send_to_scout.
- Client kind comes from the token, never from client_name.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from scout.auth import client_kind as ck
from scout.auth import oauth_config as cfg
from scout.auth.oauth_store import Caller
from scout.core import plan_notes as pn
from scout.mcp import instructions as mi
from scout.mcp import prompts as mp
from scout.mcp import server as mcp_server
from scout.mcp.tools import plan as plan_tools
from scout.mcp.tools.base import Location

PLAN = Path(__file__).resolve().parents[3] / "docs" / "rebuild" / "PLAN.md"

# Tools that must never be on /mcp (PLAN.md 7.2, owner MCP decision of 2026-11-14).
FORBIDDEN_TOOLS = {
    "save_scouting_note",
    "write_note",
    "submit_to_scout",
    "save_note",
    "start_cloud_job",
    "request_research",
    "request_listing_report",
    "request_area_report",
    "add_place",
    "add_event",
    "update_record",
    "hide_record",
    "merge_records",
}
WRITE_TOOLS = {"send_to_scout"}
CH6_TOOLS = {"get_scout_context", "search_scouting_notes"}


def _server_tools():
    return asyncio.run(mcp_server.build_server().list_tools())


def _wire(tool) -> dict:
    """Return the tool as the client sees it (camelCase names)."""
    return tool.model_dump(by_alias=True, exclude_none=True)


# Instructions -----------------------------------------------------------------------------------------


def test_instructions_are_the_plan_text() -> None:
    if not PLAN.exists():
        pytest.skip("docs/rebuild/PLAN.md is not in this tree.")
    text = PLAN.read_text(encoding="utf-8")
    section = text.split("### 7.6 Automatic use", 1)[1]
    block = re.search(r"```text\n(.*?)\n```", section, re.S)
    assert block is not None
    assert mi.INSTRUCTIONS == block.group(1)


def test_instructions_rules_and_limit() -> None:
    text = mi.INSTRUCTIONS
    assert len(text) < 2000
    assert mcp_server.INSTRUCTIONS == text
    assert mcp_server.build_server().instructions == text
    rules = re.findall(r"^(\d+)\. ", text, re.M)
    assert rules == [str(i) for i in range(1, 13)]
    rule = {int(m.group(1)): m.group(2) for m in re.finditer(r"^(\d+)\. (.*)$", text, re.M)}
    assert '"@scout" means that the request must use Scout' in rule[5]
    assert "does not limit web search" in rule[5]
    assert "from Scout and which come from the web" in rule[6]
    assert "send_to_scout" in rule[7] and "From time to time" in rule[7]
    assert "send_to_scout at once" in rule[8] and "sources" in rule[8]
    assert "get_scout_context first" in rule[1]
    assert "save this" not in text.lower()
    assert "save_scouting_note" not in text
    assert "write_note" not in text


# Tool list --------------------------------------------------------------------------------------------


def test_tool_list_has_no_note_write_tool() -> None:
    names = {t.name for t in _server_tools()}
    assert CH6_TOOLS <= names
    assert not names & FORBIDDEN_TOOLS


def test_each_tool_except_send_to_scout_is_read_only() -> None:
    for tool in _server_tools():
        if tool.name in WRITE_TOOLS:
            continue
        wire = _wire(tool)
        assert wire["annotations"]["readOnlyHint"] is True, tool.name
        assert wire["annotations"]["openWorldHint"] is False, tool.name


def test_no_tool_has_a_question_argument() -> None:
    for tool in _server_tools():
        assert "question" not in _wire(tool)["inputSchema"].get("properties", {}), tool.name


def test_ch6_tool_descriptions_and_titles() -> None:
    tools = {t.name: t for t in _server_tools()}
    for name in CH6_TOOLS:
        tool = tools[name]
        desc = tool.description or ""
        assert desc.startswith("Use when:"), name
        assert desc.index("Use when:") < desc.index("Do not use when:") < desc.index("Returns:"), name
        assert "location" in desc.lower() and "radius_m" in desc, name
        assert tool.title, name
        wire = _wire(tool)
        assert wire["annotations"]["destructiveHint"] is False
        assert "location" in wire["inputSchema"]["properties"], name
    assert "Call this first" in (tools["get_scout_context"].description or "")


def test_topic_keys_match_the_service() -> None:
    assert get_args(plan_tools.TopicKey) == pn.TOPIC_KEYS
    assert get_args(plan_tools.EntityType) == pn.ENTITY_TYPES


# Prompts ----------------------------------------------------------------------------------------------


def test_three_prompts_exist() -> None:
    prompts = asyncio.run(mcp_server.build_server().list_prompts())
    assert sorted(p.name for p in prompts) == sorted(mp.PROMPT_NAMES)
    for p in prompts:
        assert p.description and p.title
        assert all(not a.required for a in p.arguments or [])


def _render(name: str, args: dict | None = None) -> str:
    result = asyncio.run(mcp_server.build_server().get_prompt(name, args or {}))
    texts = [m.content.text for m in result.messages]  # type: ignore[union-attr]
    assert len(texts) == 1 and result.messages[0].role == "user"
    return texts[0]


def test_scout_start_calls_the_context_tool() -> None:
    text = _render(mp.SCOUT_START, {"subject": "Millcreek schools"})
    assert "get_scout_context" in text
    assert '"Millcreek schools"' in text
    assert "send_to_scout" not in text
    assert "get_scout_context" in _render(mp.SCOUT_START)


@pytest.mark.parametrize(
    ("name", "args", "hint"),
    [
        (mp.SAVE_WHAT_WE_LEARNED, {}, "periodic"),
        (mp.SAVE_WHAT_WE_LEARNED, {"focus": "the yard"}, "periodic"),
        (mp.REPORT_NEW_DATA, {}, "data_change"),
        (mp.REPORT_NEW_DATA, {"what": "The price of 1234 E Example Ave is 650,000 USD now."}, "data_change"),
    ],
)
def test_summary_prompts_call_send_to_scout_once(name: str, args: dict, hint: str) -> None:
    text = _render(name, args)
    assert "Call send_to_scout one time now" in text
    assert f'kind_hint to "{hint}"' in text
    assert "sources" in text
    assert "Do not tell me that Scout data changed" in text
    for bad in FORBIDDEN_TOOLS:
        assert bad not in text
    for value in args.values():
        assert value in text


def test_prompt_argument_is_one_short_line() -> None:
    text = mp.report_new_data_text("line one\nline two\x00" + "x" * 1000)
    line = next(ln for ln in text.splitlines() if ln.startswith("The new data"))
    assert "line one line two" in line
    assert len(line) < mp.MAX_ARGUMENT_CHARS + 40


# Location ---------------------------------------------------------------------------------------------


def test_location_point_and_area_forms() -> None:
    assert plan_tools._point(Location(lat=40.7, lon=-111.9)) == (40.7, -111.9)
    assert plan_tools._point(Location(area="Millcreek")) is None
    assert plan_tools._point(None) is None
    for bad in ({}, {"lat": 40.7}, {"area": "Millcreek", "radius_m": 100}, {"lat": 91, "lon": 0}):
        with pytest.raises(ValidationError):
            Location(**bad)


# Client kind ------------------------------------------------------------------------------------------


def _caller(kind: str, user_id: int = 2) -> Caller:
    return Caller(
        token_id=1,
        user_id=user_id,
        username="anna",
        display_name="Anna",
        role="member",
        client_row_id=5,
        client_kind=kind,
        scopes=("scout:read", "scout:write"),
    )


def test_client_kind_rules_ignore_client_name() -> None:
    assert ck.client_kind_for("https://claude.ai/oauth/mcp-oauth-client-metadata", []) == "claude"
    assert ck.client_kind_for("x", ["https://claude.ai/api/mcp/auth_callback"]) == "claude"
    google = cfg.GOOGLE_REDIRECT_PREFIX + "r/user_bound_custom-mcp-1"
    assert ck.client_kind_for("scout-gemini-abc", [google]) == "gemini"
    assert ck.client_kind_for("Claude", ["https://example.org/callback"]) == "mcp_other"


def test_note_actor_comes_from_the_token() -> None:
    actor = ck.actor_for_caller(_caller("gemini"))
    assert (actor.user_id, actor.client, actor.ai, actor.channel) == (2, "gemini", True, "mcp")
    assert actor.text == "ai:2:gemini"
    assert ck.actor_for_caller(_caller("claude")).text == "ai:2:claude"
    assert ck.submission_client("mcp_other") == "mcp_other"
    assert ck.submission_client("something_new") == "mcp_other"
    with pytest.raises(ck.ClientKindError):
        ck.actor_for_caller(_caller("agent"))
    parser = ck.actor_for_submission(1, "claude")
    assert (parser.text, parser.channel) == ("ai:1:claude", "parser")
