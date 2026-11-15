"""CH-9 unit tests with no database: disagreement pairs, pin features, error codes of the Plan API."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from scout.api.plan import error_status
from scout.core import plan_map
from scout.core.plan_notes import PlanNoteError

T0 = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def row(nid: int, author: int, stance: str | None, person: str, day: int = 0) -> dict:
    return {
        "id": nid,
        "author_user_id": author,
        "stance": stance,
        "person": person,
        "created_at": T0.replace(day=10 + day),
    }


MILLCREEK = {"type": "area", "id": 7, "name": "Millcreek"}
SANDY = {"type": "area", "id": 8, "name": "Sandy"}


def test_disagreement_needs_two_persons_with_opposite_stances_on_one_link() -> None:
    rows = [
        row(1, 1, "dislikes", "Jason", 2),
        row(2, 2, "likes", "Anna", 1),
        row(3, 2, "likes", "Anna", 3),
        # Same person on both sides of Sandy: no disagreement.
        row(4, 1, "likes", "Jason"),
        row(5, 1, "dislikes", "Jason"),
        # Mixed and neutral stances never count.
        row(6, 2, "mixed", "Anna"),
    ]
    links = {1: [MILLCREEK], 2: [MILLCREEK], 3: [MILLCREEK], 4: [SANDY], 5: [SANDY], 6: [SANDY]}
    pairs = plan_map.find_disagreements(rows, links)
    assert len(pairs) == 1
    pair = pairs[0]
    assert pair["link"] == MILLCREEK
    # Newest first on each side.
    assert pair["likes_note_ids"] == [3, 2]
    assert pair["dislikes_note_ids"] == [1]
    assert pair["summary"] == "Anna likes Millcreek. Jason dislikes Millcreek."


def test_disagreement_list_is_sorted_by_newest_note() -> None:
    rows = [
        row(1, 1, "dislikes", "Jason", 1),
        row(2, 2, "likes", "Anna", 1),
        row(3, 1, "likes", "Jason", 5),
        row(4, 2, "dislikes", "Anna", 4),
    ]
    links = {1: [MILLCREEK], 2: [MILLCREEK], 3: [SANDY], 4: [SANDY]}
    pairs = plan_map.find_disagreements(rows, links)
    assert [p["link"]["name"] for p in pairs] == ["Sandy", "Millcreek"]


def test_note_with_no_link_is_never_a_disagreement() -> None:
    rows = [row(1, 1, "dislikes", "Jason"), row(2, 2, "likes", "Anna")]
    assert plan_map.find_disagreements(rows, {}) == []


def test_pin_feature_has_text_fields_only_and_a_point() -> None:
    feature = plan_map.pin_feature(
        {
            "note_id": 311,
            "title": "Oakwood Elementary is very good",
            "person": "Anna",
            "author_user_id": 2,
            "client": "gemini",
            "origin": "ai_saved",
            "kind": "opinion",
            "stance": "likes",
            "local_date": date(2026, 11, 14),
            "pin_source": "area",
            "pin_name": "Millcreek",
            "lon": -111.85,
            "lat": 40.69,
            "link_count": 1,
        }
    )
    assert feature["type"] == "Feature"
    assert feature["id"] == 311
    assert feature["geometry"] == {"type": "Point", "coordinates": [-111.85, 40.69]}
    props = feature["properties"]
    assert props["note_id"] == 311
    assert props["client_label"] == "Gemini"
    assert props["date"] == "2026-11-14"
    assert props["ai_saved"] is True
    assert props["pin_source"] == "area"
    assert props["pin_name"] == "Millcreek"
    # A pin carries no URL field.
    assert not any("url" in k for k in props)


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("invalid", 400),
        ("unknown_topic", 400),
        ("link_not_found", 400),
        ("link_unclear", 400),
        ("too_many_links", 400),
        ("area_not_found", 400),
        ("not_author", 403),
        ("note_not_found", 404),
        ("not_active", 409),
        ("immutable", 409),
        ("daily_limit", 429),
    ],
)
def test_error_codes_map_to_http_status(code: str, status: int) -> None:
    assert error_status(PlanNoteError(code, "text")) == status
