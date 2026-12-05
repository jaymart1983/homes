"""AG-2 unit tests: input checks of the criteria service, suggestion refs, and no MCP write tool.

PLAN.md section 13.7 row AG-2. The database tests are in tests/app/test_ag_2_criteria_db.py.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from scout.core import criteria, review

GOOD = {
    "key": "living_room_large_windows",
    "label": "Big living-room windows",
    "definition": "The main living room has windows that cover about half of one wall or more.",
    "importance": "must",
    "weight": 4,
    "where_visible": "interior",
    "not_evidence": "Bonus rooms, basement rooms, bedrooms.",
    "keywords": ["wall of windows", "floor-to-ceiling"],
    "photo_tags": ["Living"],
}


def test_new_criterion_accepts_the_design_example() -> None:
    c = criteria.parse_new(GOOD)
    assert c.key == "living_room_large_windows"
    assert c.weight == 4 and c.sort == 100


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("key", "Living Room"),
        ("key", "1abc"),
        ("key", "a" * 61),
        ("label", ""),
        ("label", "x" * 61),
        ("definition", "x" * 401),
        ("importance", "maybe"),
        ("weight", 0),
        ("weight", 6),
        ("weight", "3"),
        ("where_visible", "roof"),
        ("not_evidence", "x" * 401),
        ("keywords", ["x"] * 0 + [f"k{i}" for i in range(21)]),
        ("keywords", ["x" * 61]),
        ("photo_tags", ["x" * 41]),
        ("label", "bad\x00text"),
    ],
)
def test_new_criterion_refuses_a_bad_value(field: str, value: object) -> None:
    with pytest.raises(criteria.CriteriaInputError):
        criteria.parse_new({**GOOD, field: value})


def test_new_criterion_refuses_an_unknown_field() -> None:
    with pytest.raises(criteria.CriteriaInputError, match="active|extra|not valid"):
        criteria.parse_new({**GOOD, "active": True})
    with pytest.raises(criteria.CriteriaInputError):
        criteria.parse_new({**GOOD, "saved_search_id": 9})


def test_new_criterion_cleans_lists_and_empty_text() -> None:
    c = criteria.parse_new({**GOOD, "keywords": ["Vaulted", " vaulted ", "light"], "not_evidence": "  "})
    assert c.keywords == ["Vaulted", "light"]
    assert c.not_evidence is None


def test_patch_rules() -> None:
    p = criteria.parse_patch({"label": "New label", "not_evidence": None})
    assert p.values() == {"label": "New label", "not_evidence": None}
    with pytest.raises(criteria.CriteriaInputError, match="key"):
        criteria.parse_patch({"key": "other_key"})
    with pytest.raises(criteria.CriteriaInputError, match="no field"):
        criteria.parse_patch({})
    with pytest.raises(criteria.CriteriaInputError):
        criteria.parse_patch({"weight": 9})
    with pytest.raises(criteria.CriteriaInputError, match="cannot be empty"):
        criteria.parse_patch({"label": None}).values()


def test_suggestion_refs() -> None:
    sid, action, cid, value = criteria.check_suggestion(
        {"saved_search_id": 4, "action": "add", "criterion": GOOD}
    )
    assert (sid, action, cid) == (4, "add", None)
    assert isinstance(value, criteria.CriterionNew)
    _, _, cid, value = criteria.check_suggestion(
        {"saved_search_id": 4, "action": "change", "criterion_id": 11, "criterion": {"weight": 2}}
    )
    assert cid == 11 and isinstance(value, criteria.CriterionPatch)
    assert (
        criteria.check_suggestion({"saved_search_id": 4, "action": "remove", "criterion_id": 11})[3] is None
    )
    for bad in (
        {"saved_search_id": 0, "action": "add", "criterion": GOOD},
        {"saved_search_id": True, "action": "add", "criterion": GOOD},
        {"saved_search_id": 4, "action": "delete", "criterion_id": 11},
        {"saved_search_id": 4, "action": "change", "criterion": {"weight": 2}},
        {"saved_search_id": 4, "action": "add", "criterion_id": 3, "criterion": GOOD},
        {"saved_search_id": 4, "action": "remove", "criterion_id": 11, "criterion": {"weight": 2}},
        {"saved_search_id": 4, "action": "add", "criterion": "make it nice"},
    ):
        with pytest.raises(criteria.CriteriaInputError):
            criteria.check_suggestion(bad)


def test_suggestion_summary_has_no_ai_text() -> None:
    text = criteria._suggestion_summary(4, "add", None)
    assert GOOD["label"] not in text
    assert "saved search 4" in text


def test_review_handler_is_registered_for_the_kind() -> None:
    assert "criterion_suggestion" in review.KINDS
    assert "criterion_suggestion" in review.handler_keys()


def test_mcp_has_no_criteria_write_tool() -> None:
    """PLAN.md section 13.7 row AG-2: UI only. No MCP write tool. send_to_scout carries criteria requests."""
    from scout.mcp import server as mcp_server

    tools = asyncio.run(mcp_server.build_server().list_tools())
    names = {t.name for t in tools}
    assert "save_screen_criterion" not in names
    for t in tools:
        if "criteri" in t.name:
            wire = t.annotations.model_dump(by_alias=True, exclude_none=True) if t.annotations else {}
            assert wire.get("readOnlyHint") is True, f"The MCP tool {t.name} must be read-only."
    mcp_dir = Path(criteria.__file__).resolve().parents[1] / "mcp"
    assert not (mcp_dir / "tools" / "criteria.py").exists()
    from scout.mcp.tools import read_tools

    # The deny list of the read tools names the write tool. That entry blocks the tool, so it is permitted.
    assert "save_screen_criterion" in read_tools.FORBIDDEN_TOOLS
    for path in mcp_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name == "read_tools.py":
            text = text.replace('"save_screen_criterion",', "", 1)
        assert "save_screen_criterion" not in text, path
