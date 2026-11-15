"""CH-7 unit tests of the cloud job bridge of the chat (no database).

PLAN.md section 13.7 row CH-7: start_cloud_job exists only as a chat proposal card that a person taps.
It is not on /mcp (section 7.2, owner MCP decision of 2026-11-14). The card texts follow
subsystem-shared-chat.md section 5b.3.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

import scout
from scout.core.chat import cloud_jobs as cj
from scout.core.chat.threads import ChatError
from scout.mcp import agent_server
from scout.mcp import server as mcp_server


def test_mcp_tool_list_has_no_start_cloud_job() -> None:
    names = {t.name for t in asyncio.run(mcp_server.build_server().list_tools())}
    assert names, "The /mcp server has no tool."
    assert "start_cloud_job" not in names
    assert not {n for n in names if "cloud_job" in n}


def test_agent_mcp_tool_list_has_no_start_cloud_job() -> None:
    names = {t.name for t in asyncio.run(agent_server.build_agent_server().list_tools())}
    assert names and "start_cloud_job" not in names


def test_no_mcp_module_uses_the_bridge() -> None:
    """No module of scout.mcp imports the chat bridge. The tool cannot reach /mcp by an import."""
    root = Path(scout.__file__).parent / "mcp"
    assert not (root / "tools" / "cloud_jobs.py").exists()
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "chat.cloud_jobs" not in text and "chat import cloud_jobs" not in text, path


def job(state: str, **extra: object) -> dict:
    return {
        "state": state,
        "kind": "favorite_research",
        "origin": "chat",
        "attempts": 0,
        "error": None,
        **extra,
    }


@pytest.mark.parametrize(
    ("row", "weekly", "text", "msg_state"),
    [
        (job("queued"), False, "Queued", "pending"),
        (job("queued"), True, "Waits for the weekly research limit until Monday", "pending"),
        (job("queued", kind="candidate_screen"), True, "Queued", "pending"),
        (job("queued", attempts=1), True, "Waiting for plan limit", "pending"),
        (job("fired"), False, "Starting in the cloud", "pending"),
        (job("claimed"), False, "Running", "pending"),
        (job("done"), False, "Done", "done"),
        (job("cancelled"), False, "Cancelled", "stopped"),
        (job("failed", error="The lease ended. Details."), False, "Failed: The lease ended.", "failed"),
        (job("failed"), False, "Failed: No reason is recorded.", "failed"),
    ],
)
def test_card_text_of_each_state(row: dict, weekly: bool, text: str, msg_state: str) -> None:
    assert cj.card_text(row, weekly_limit_used=weekly) == text
    assert cj.message_state(row["state"]) == msg_state


def test_card_buttons() -> None:
    assert cj.card_buttons(job("queued"), "pending") == [cj.BUTTON_CANCEL]
    # A job of the schedule or of a favorite has no Cancel in the chat. A job after a fire has none.
    assert cj.card_buttons(job("queued", origin="favorite"), "pending") == []
    assert cj.card_buttons(job("queued", attempts=1), "pending") == []
    assert cj.card_buttons(job("fired"), "pending") == []
    assert cj.card_buttons(job("claimed"), "pending") == []
    assert cj.card_buttons(job("failed"), "failed") == [cj.BUTTON_RETRY]
    assert cj.card_buttons(job("failed"), "stopped") == []
    assert cj.card_buttons(job("done"), "done") == []


def test_reason_and_error_are_one_short_line() -> None:
    assert cj.clean_reason("  Anna\nasked\x00 for  it. ") == "Anna asked for it."
    assert len(cj.clean_reason("x" * 900)) == cj.REASON_MAX
    assert cj.clean_reason(None) == ""
    assert len(cj.short_error("y" * 900)) == cj.SHORT_ERROR_MAX
    assert "\n" not in cj.short_error("One.\nTwo.")


def test_card_texts() -> None:
    text = cj.research_card_text("1234 E Example Ave", "Jason's", False)
    assert text == (
        "Start house research for 1234 E Example Ave? It runs in the cloud on Jason's Claude plan. "
        "Result in a few minutes to about 40 minutes (estimate)."
    )
    assert cj.research_card_text("A", "the owner's", True).endswith(
        "Waits for the weekly research limit until Monday."
    )
    assert cj.scan_card_text(12, "SLC 4 bed", "Jason's") == (
        "Scan up to 12 listings today for 'SLC 4 bed'? It runs in the cloud on Jason's Claude plan."
    )
    assert cj.scan_card_text(1, None, "Jason's").startswith(
        "Scan up to 1 listing today for all AI-screened searches?"
    )


def test_arguments() -> None:
    assert cj._check_args("house_research", 5, 9) == ("house_research", 5, None)
    assert cj._check_args("candidate_scan", 5, 9) == ("candidate_scan", None, 9)
    assert cj._check_args("candidate_scan", None, None) == ("candidate_scan", None, None)
    for bad in (("house_research", None, None), ("x", 1, None), ("house_research", "1", None)):
        with pytest.raises(ChatError):
            cj._check_args(*bad)
    with pytest.raises(ChatError):
        cj._check_args("candidate_scan", None, 0)
