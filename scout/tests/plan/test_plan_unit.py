"""Unit tests of the Scouting plan service (work package CH-0). These tests need no database.

They cover the score rules of subsystem-shared-chat.md 5a.5, the summary_line format and the size limit.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from scout.core import plan_context as pc
from scout.core import plan_notes as pn

NOW = datetime(2026, 11, 14, 18, 0, tzinfo=UTC)
ME = 1
OTHER = 2


def facts(**kw) -> pc.MatchFacts:
    base = {"note_id": 1, "author_user_id": OTHER, "created_at": NOW - timedelta(days=1), "topics": ()}
    base.update(kw)
    return pc.MatchFacts(**base)


def test_school_match_from_the_other_person_scores_85() -> None:
    # Fixture 1 of CH-0: area link to a city (70) and a school match (75). The highest wins. +10 other person.
    f = facts(area_links=(("Millcreek", "city"),), school_match="Oakwood Elementary")
    score, reasons = pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=(), subject_type="listing")
    assert score == 85
    assert any("Oakwood Elementary" in r for r in reasons)


def test_area_link_only_from_the_other_person_scores_80() -> None:
    # Fixture 2 of CH-0: no schools value on the listing.
    f = facts(area_links=(("Millcreek", "city"),))
    score, _ = pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=(), subject_type="listing")
    assert score == 80


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("neighborhood", 80),
        ("district", 80),
        ("city", 70),
        ("township", 70),
        ("group", 60),
        ("county", 50),
        ("region", 50),
    ],
)
def test_area_kind_scores(kind: str, value: int) -> None:
    f = facts(author_user_id=ME, area_links=(("A", kind),))
    score, _ = pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=(), subject_type="listing")
    assert score == value


def test_the_best_area_wins() -> None:
    f = facts(author_user_id=ME, area_links=(("County", "county"), ("Hood", "neighborhood")))
    score, _ = pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=(), subject_type="listing")
    assert score == 80


def test_direct_link_and_topic_bonus() -> None:
    f = facts(direct_link=True, topics=("schools",))
    score, _ = pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=("schools",), subject_type="area")
    assert score == 100 + 20 + 10


def test_topic_bonus_needs_a_requested_topic() -> None:
    f = facts(author_user_id=ME, direct_link=True, topics=("schools",))
    score, _ = pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=("price",), subject_type="area")
    assert score == 100


def test_point_score_falls_from_60_to_30_over_one_mile() -> None:
    near = facts(author_user_id=ME, point_distance_m=0.0)
    mid = facts(author_user_id=ME, point_distance_m=pc.METERS_PER_MILE / 2)
    far = facts(author_user_id=ME, point_distance_m=pc.METERS_PER_MILE)
    s = [
        pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=(), subject_type="point")[0]
        for f in (near, mid, far)
    ]
    assert s == [60, 45, 30]


def test_near_record_scores_40() -> None:
    f = facts(author_user_id=ME, near_record=("listing", "2 Test St", 300.0))
    score, _ = pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=(), subject_type="listing")
    assert score == 40


def test_topic_only_scores_40() -> None:
    f = facts(author_user_id=ME, topic_only=True, topics=("schools",))
    score, _ = pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=("schools",), subject_type=None)
    assert score == 40


def test_old_note_loses_10() -> None:
    f = facts(direct_link=True, created_at=NOW - timedelta(days=91))
    score, _ = pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=(), subject_type="listing")
    assert score == 100 + 10 - 10


def test_no_match_scores_none() -> None:
    f = facts()
    score, _ = pc.score_note(f, viewer_id=ME, now=NOW, requested_topics=(), subject_type="listing")
    assert score is None


SUMMARY_LINE = re.compile(
    r"^(?P<name>[^()]+) \((?P<client>[^,]+), (?P<date>\d{4}-\d{2}-\d{2})\) (?P<rest>.+)$"
)


def test_summary_line_format_of_section_5a5() -> None:
    line = pn.summary_line(
        person="Anna",
        client="gemini",
        created_at=datetime(2026, 11, 14, 20, 0, tzinfo=UTC),
        kind="opinion",
        stance="likes",
        link_name="Millcreek",
        title="Oakwood Elementary is very good",
    )
    assert line == "Anna (Gemini, 2026-11-14) likes Millcreek: Oakwood Elementary is very good"
    assert SUMMARY_LINE.match(line)


def test_summary_line_uses_the_denver_date() -> None:
    # 2026-11-15 03:00 UTC is 2026-11-14 20:00 in Denver.
    line = pn.summary_line(
        person="Jason",
        client="scout_chat",
        created_at=datetime(2026, 11, 15, 3, 0, tzinfo=UTC),
        kind="criterion",
        stance=None,
        link_name=None,
        title="a basement for the workshop",
    )
    assert line == "Jason (Scout chat, 2026-11-14) criterion: a basement for the workshop"


@pytest.mark.parametrize(
    ("kind", "stance", "link", "expected"),
    [
        ("opinion", "dislikes", "Sandy", "dislikes Sandy: T"),
        ("opinion", "mixed", "Sandy", "has mixed views on Sandy: T"),
        ("opinion", None, "Sandy", "notes on Sandy: T"),
        ("opinion", None, None, "notes: T"),
        ("fact", None, "Sandy", "fact about Sandy: T"),
        ("decision", None, "Sandy", "decided on Sandy: T"),
        ("question", None, None, "question: T"),
        ("session_summary", None, "Sandy", "summary about Sandy: T"),
        ("feedback", None, "1 Main St", "feedback on 1 Main St: T"),
    ],
)
def test_summary_line_verbs(kind: str, stance: str | None, link: str | None, expected: str) -> None:
    line = pn.summary_line(
        person="P", client="ui", created_at=NOW, kind=kind, stance=stance, link_name=link, title="T"
    )
    assert line == f"P (Scout app, 2026-11-14) {expected}"


def test_unknown_client_key_shows_the_key() -> None:
    line = pn.summary_line(
        person="P",
        client="mcp_other",
        created_at=NOW,
        kind="opinion",
        stance="likes",
        link_name="X",
        title="T",
    )
    assert line.startswith("P (other AI client, 2026-11-14)")
    line = pn.summary_line(
        person="P", client="new_ai", created_at=NOW, kind="opinion", stance="likes", link_name="X", title="T"
    )
    assert line.startswith("P (new_ai, 2026-11-14)")


def test_actor_text() -> None:
    assert pn.Actor(user_id=2, client="gemini", ai=True, channel="mcp").text == "ai:2:gemini"
    assert pn.Actor(user_id=1).text == "user:1"
    assert pn.Actor(user_id=1, client="scout_chat").text == "user:1"


def test_origin_comes_from_the_actor() -> None:
    assert pn.origin_for(pn.Actor(user_id=2, client="gemini", ai=True, channel="mcp"), None) == "ai_saved"
    assert pn.origin_for(pn.Actor(user_id=1), None) == "typed"
    assert pn.origin_for(pn.Actor(user_id=1, client="scout_chat"), "reply text") == "pinned_message"


def test_note_input_validation() -> None:
    with pytest.raises(pn.PlanNoteError) as e:
        pn.validate_input(pn.NoteInput(title=" "))
    assert e.value.code == "invalid"
    with pytest.raises(pn.PlanNoteError) as e:
        pn.validate_input(pn.NoteInput(title="x", kind="rumor"))
    assert e.value.code == "invalid"
    with pytest.raises(pn.PlanNoteError) as e:
        pn.validate_input(pn.NoteInput(title="x", links=[pn.LinkRef("listing", i) for i in range(13)]))
    assert e.value.code == "too_many_links"
    with pytest.raises(pn.PlanNoteError) as e:
        pn.validate_input(pn.NoteInput(title="x", sources=[{"url": "http://example.org"}]))
    assert e.value.code == "invalid"
    with pytest.raises(pn.PlanNoteError) as e:
        pn.validate_input(pn.NoteInput(title="x", point=(91.0, 0.0)))
    assert e.value.code == "invalid"
    pn.validate_input(
        pn.NoteInput(title="x", topics=["schools", "schools"], sources=[{"url": "https://a.org"}])
    )


def test_topic_keys_match_the_migration() -> None:
    from pathlib import Path

    migration = next((Path(__file__).resolve().parents[2] / "db" / "migrations").glob("*_ch0_*.sql"))
    text = migration.read_text()
    for key in pn.TOPIC_KEYS:
        assert f"('{key}'," in text, f"The topic {key} is not in the CH-0 migration."
    assert len(pn.TOPIC_KEYS) == 20


def test_fit_size_cuts_text_then_drops_notes() -> None:
    note = {"note_id": 1, "summary_line": "x" * 100, "note_text": "y" * 1000, "score": 50}
    result = {
        "subject": None,
        "notes_from_other_person": [dict(note, note_id=i) for i in range(6)],
        "notes_from_you": [dict(note, note_id=10 + i, score=40) for i in range(6)],
        "household_criteria": [],
        "disagreements": [],
    }
    fitted = pc.fit_size(result, max_bytes=8000)
    assert len(pc.dumps(fitted).encode()) <= 8000
    kept = fitted["notes_from_other_person"] + fitted["notes_from_you"]
    assert kept, "The fit step must keep the best notes."
    assert all(len(n["note_text"]) <= pc.SHORT_TEXT + 1 for n in kept)
