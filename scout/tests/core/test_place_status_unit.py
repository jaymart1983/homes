"""Unit tests of the open-status votes (work package AI-10). No database.

Checks:
- status_reason() follows the order of the generated column core.place.status (subsystem-area-intel.md 6.6).
  The database test test_ai_10_place_status_db.py compares both for each combination of votes.
- The status payload of the place card names the vote that decided the status.
- set_place_status() refuses a bad status, a bad origin and a bad user before it reads the database.
- The MCP server has no set_place_status tool (PLAN.md row AI-10 delta). The MCP path is send_to_scout.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from scout.core import place_status as ps

MCP_DIR = Path(__file__).resolve().parents[2] / "scout" / "mcp"


@pytest.mark.parametrize(
    ("votes", "status", "reason"),
    [
        ({}, "unknown", "no_vote"),
        ({"status_overture": "open"}, "open", "overture_open"),
        ({"status_overture": "temporarily_closed"}, "open", "overture_temporarily_closed"),
        ({"status_overture": "permanently_closed"}, "closed", "overture_closed"),
        ({"status_overture": "gone"}, "unknown", "overture_gone"),
        ({"status_osm": "open"}, "open", "osm_open"),
        ({"status_osm": "open", "status_overture": "gone"}, "open", "osm_open"),
        # The Current Fish & Oyster case: Overture says open, OSM has a lifecycle tag.
        ({"status_overture": "open", "status_osm": "closed"}, "closed", "osm_closed"),
        ({"status_overture": "open", "fsq_date_closed": date(2025, 11, 8)}, "closed", "foursquare_closed"),
        ({"status_overture": "permanently_closed", "status_osm": "open"}, "closed", "overture_closed"),
        # The person vote wins over each source.
        (
            {"status_user": "open", "status_osm": "closed", "status_overture": "permanently_closed"},
            "open",
            "person",
        ),
        ({"status_user": "closed", "status_overture": "open", "status_osm": "open"}, "closed", "person"),
    ],
)
def test_status_reason_order(votes: dict[str, Any], status: str, reason: str) -> None:
    got = ps.status_reason(votes)
    assert (got.status, got.reason) == (status, reason)
    assert got.text == ps.REASON_TEXT[reason].format(status=votes.get("status_user"))


def test_each_reason_has_a_text_with_no_semicolon() -> None:
    for text in ps.REASON_TEXT.values():
        assert text.endswith(".") and ";" not in text


def test_status_payload_names_the_votes() -> None:
    row = {
        "id": 7,
        "status": "closed",
        "status_user": "closed",
        "status_user_by": "user:3",
        "status_user_at": datetime(2026, 11, 15, 8, 0, tzinfo=UTC),
        "status_user_name": "Pat",
        "status_osm": "open",
        "status_osm_at": date(2026, 6, 1),
        "fsq_date_closed": None,
        "status_overture": "open",
        "status_overture_src": "Overture-signals",
        "status_overture_at": date(2026, 10, 13),
    }
    mine = ps.status_payload(row, viewer_user_id=3)
    assert mine["status"] == "closed" and mine["reason"] == "person"
    assert mine["votes"]["person"] == {
        "status": "closed",
        "by": "user:3",
        "by_name": "Pat",
        "by_me": True,
        "at": "2026-11-15T08:00:00+00:00",
    }
    assert mine["votes"]["osm"] == {"status": "open", "at": "2026-06-01"}
    assert mine["votes"]["overture"] == {"status": "open", "source": "Overture-signals", "at": "2026-10-13"}
    assert mine["votes"]["foursquare"] is None
    assert ps.status_payload(row, viewer_user_id=4)["votes"]["person"]["by_me"] is False


def test_actor_text() -> None:
    assert ps.user_actor(12) == "user:12"
    assert ps.actor_user_id("user:12") == 12
    assert ps.actor_user_id("ai:12:claude") is None
    assert ps.actor_user_id("connector:osm") is None
    assert ps.actor_user_id(None) is None
    for bad in (0, -1, True):
        with pytest.raises(ps.InvalidVote):
            ps.user_actor(bad)  # type: ignore[arg-type]


class _NoDb:
    """A connection double. Each use fails, so a test proves that the check runs first."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"The function used the database ({name}) before the input check.")


@pytest.mark.parametrize(
    ("place_id", "status", "kwargs", "error"),
    [
        (1, "gone", {"user_id": 1}, ps.InvalidVote),
        (1, "OPEN", {"user_id": 1}, ps.InvalidVote),
        (1, "closed", {"user_id": 1, "origin": "mcp"}, ps.InvalidVote),
        (1, "closed", {"user_id": 1, "origin": "parser"}, ps.InvalidVote),
        (1, "closed", {"user_id": 0}, ps.InvalidVote),
        (0, "closed", {"user_id": 1}, ps.PlaceNotFound),
    ],
)
def test_set_place_status_checks_the_input_first(
    place_id: int, status: str, kwargs: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error):
        asyncio.run(ps.set_place_status(_NoDb(), place_id, status, **kwargs))  # type: ignore[arg-type]


# A tool registration names the tool in a decorator, a name= argument or a def of the tool function.
_TOOL_DEF = re.compile(
    r"(name\s*=\s*[\"']set_place_status[\"']|def\s+set_place_status\b|@\w[\w.]*\.tool\([^)]*set_place_status)"
)


def test_the_mcp_server_has_no_set_place_status_tool() -> None:
    for path in MCP_DIR.rglob("*.py"):
        assert not _TOOL_DEF.search(path.read_text(encoding="utf-8")), path
