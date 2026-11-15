"""JRN-02 unit tests: the profile tools on /mcp, the input checks, the link forms and the evidence ids."""

from __future__ import annotations

import asyncio
import json

import pytest

from scout.core import criteria, links, profile
from scout.mcp import server as mcp_server
from scout.mcp.tools import preferences as pref_tools
from scout.mcp.tools import read_tools

ORIGIN = "https://app.scoutguide.net"
NAMES = ("get_preference_profile", "get_journal")


@pytest.fixture(scope="module")
def tools() -> dict:
    return {t.name: t for t in asyncio.run(mcp_server.build_server().list_tools())}


def test_profile_tools_are_read_tools_on_mcp(tools: dict) -> None:
    assert set(NAMES) == set(pref_tools.TOOL_NAMES)
    assert set(NAMES) <= read_tools.PHASE_5_READ_TOOLS
    for name in NAMES:
        tool = tools[name]
        wire = tool.annotations.model_dump(by_alias=True, exclude_none=True)
        assert wire["readOnlyHint"] is True, name
        assert wire["openWorldHint"] is False, name
        assert wire["destructiveHint"] is False, name
        assert tool.title and wire.get("title"), name
        text = tool.description or ""
        assert text.startswith("Use when:"), name
        assert "Do not use when:" in text and "Returns:" in text, name
        assert "location" in text, name


def test_profile_tools_have_no_question_and_no_write_argument(tools: dict) -> None:
    for name in NAMES:
        props = tools[name].input_schema.get("properties", {})
        assert "question" not in props, name
        assert "location" in props, name
        assert not {"statement", "locked", "status", "polarity"} & set(props), name
        # The schema is inline. Some AI clients do not follow $ref.
        assert "$ref" not in json.dumps(tools[name].input_schema), name


def test_no_tool_on_mcp_changes_the_profile(tools: dict) -> None:
    for name in tools:
        if name == "send_to_scout":
            continue
        for word in ("preference", "profile", "journal"):
            if word in name:
                assert name in NAMES, name
    assert not set(tools) & read_tools.FORBIDDEN_TOOLS


def test_clean_statement() -> None:
    assert profile.clean_statement("  A   large\nyard ") == "A large yard"
    assert len(profile.clean_statement("x" * 200)) == 200
    for bad in ("", "   ", "x" * 201, "bad\x00text", None, 12):
        with pytest.raises(profile.ProfileError) as err:
            profile.clean_statement(bad)
        assert err.value.code == "invalid"


def test_polarity_and_strength_checks() -> None:
    assert profile.check_polarity("avoid") == "avoid"
    assert profile.check_strength(3) == 3
    for bad in ("loves", None, 1):
        with pytest.raises(profile.ProfileError):
            profile.check_polarity(bad)
    for bad in (0, 4, True, "2", 1.5):
        with pytest.raises(profile.ProfileError):
            profile.check_strength(bad)


def test_parse_evidence_id() -> None:
    assert profile.parse_evidence_id("note:12") == ("note", 12)
    assert profile.parse_evidence_id("submission:7") == ("submission", 7)
    assert profile.parse_evidence_id("mark:3") == ("mark", 3)
    assert profile.parse_evidence_id("entry:1") == ("entry", 1)
    for bad in ("note:0", "note:-1", "note:1x", "listing:5", "note:", " note:1", 5, None, "note:1\n"):
        assert profile.parse_evidence_id(bad) is None, bad


def test_criterion_key_is_a_valid_key() -> None:
    for label, item_id in (
        ("A basement for the workshop", 7),
        ("3-car garage!", 12),
        ("   ", 5),
        ("É" * 80, 2**40),
        ("x" * 200, 9),
    ):
        key = profile.criterion_key(label, item_id)
        assert key.endswith(f"_p{item_id}") or len(key) == 60, key
        new = criteria.parse_new(
            {"key": key, "label": "L", "definition": "D", "importance": "nice", "where_visible": "any"}
        )
        assert new.key == key
    assert profile.criterion_key("A basement", 7) == "a_basement_p7"


def test_journal_and_profile_links() -> None:
    assert links.journal_url(origin=ORIGIN) == f"{ORIGIN}/plan/journal"
    assert links.journal_url(12, ORIGIN) == f"{ORIGIN}/plan/journal?entry=12"
    assert links.profile_url(ORIGIN) == f"{ORIGIN}/plan/profile"
    assert links.app_path(links.journal_url(12, ORIGIN)) == "/plan/journal?entry=12"
    with pytest.raises(links.LinkError):
        links.journal_url(0, ORIGIN)


def test_profile_changes_counts_come_from_the_stats() -> None:
    stats = {"profile": {"added": [1, 2], "strengthened": [3], "conflicts": [], "skipped": {"locked": 1}}}
    assert profile._profile_changes(stats) == {
        "added": 2,
        "strengthened": 1,
        "weakened": 0,
        "superseded": 0,
        "conflicts": 0,
    }
    assert set(profile._profile_changes(None).values()) == {0}
    assert set(profile._profile_changes({"profile": "bad"}).values()) == {0}
