"""CH-2 unit tests of the thread service helpers (no database)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from scout.core.chat import threads as th


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("@scout is it near a train station?", True),
        ("What do you think, @Scout?", True),
        ("@SCOUT", True),
        ("hey @scout's view", True),
        ("(@scout) please", True),
        ("No mention here", False),
        ("Mail me@scout.com", False),
        ("We went @scouting today", False),
        ("scout without the at sign", False),
        ("@@scout", False),
        ("@scout-bot", False),
    ],
)
def test_mention_detection(body: str, expected: bool) -> None:
    assert th.asks_scout(body) is expected


def test_answer_rule() -> None:
    assert th.wants_ai_turn("mention", True) is True
    assert th.wants_ai_turn("mention", False) is False
    assert th.wants_ai_turn("every", False) is True
    assert th.wants_ai_turn("every", True) is True
    assert th.wants_ai_turn("off", True) is False
    assert th.wants_ai_turn("off", False) is False


def test_pin_title_uses_the_first_line_and_cuts_to_120() -> None:
    assert th.pin_title("## Millcreek summary\nMore text") == "Millcreek summary"
    assert th.pin_title("\n\n  - **Schools** are good  \nnext") == "Schools** are good"
    assert th.pin_title("1. First point\n2. Second") == "First point"
    assert th.pin_title("   \n---\n") == "Pinned message"
    long = "word " * 3000  # 15,000 characters on one line
    title = th.pin_title(long)
    assert 1 <= len(title) <= 120
    assert title == title.strip()


def test_clean_title() -> None:
    assert th.clean_title("  Millcreek   homes ") == "Millcreek homes"
    with pytest.raises(th.ChatError):
        th.clean_title("   ")
    with pytest.raises(th.ChatError):
        th.clean_title("x" * 81)


def test_person_body_limits() -> None:
    assert th.check_person_body("ok") == "ok"
    with pytest.raises(th.ChatError):
        th.check_person_body("  \n ")
    th.check_person_body("x" * 8000)
    with pytest.raises(th.ChatError):
        th.check_person_body("x" * 8001)


def test_normalize_refs() -> None:
    refs = [
        {"entity_type": "listing", "entity_id": 4},
        {"entity_type": "listing", "entity_id": 4},
        {"entity_type": "area", "entity_id": 2},
    ]
    assert th.normalize_refs(refs) == [
        {"entity_type": "listing", "entity_id": 4},
        {"entity_type": "area", "entity_id": 2},
    ]
    with pytest.raises(th.ChatError):
        th.normalize_refs([{"entity_type": "photo", "entity_id": 1}])
    with pytest.raises(th.ChatError):
        th.normalize_refs([{"entity_type": "area", "entity_id": True}])
    with pytest.raises(th.ChatError):
        th.normalize_refs([{"entity_type": "area", "entity_id": n} for n in range(1, 14)])


def test_cursor_round_trip() -> None:
    at = datetime(2026, 11, 14, 18, 2, tzinfo=UTC)
    assert th.decode_cursor(th.encode_cursor(at, 42)) == (at, 42)
    with pytest.raises(th.ChatError):
        th.decode_cursor("not a cursor")
