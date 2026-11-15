"""Unit tests of the mark rules (work package UI-01). No database.

The database tests of the same rules are in tests/app/test_ui01_db.py.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from scout.core import marks
from scout.core.marks import MarkChange, MarkRefused, planned_values


@pytest.mark.parametrize("entity_type", ["place", "event", "area", "news_item"])
def test_a_rating_on_a_record_that_is_not_a_listing_is_refused(entity_type: str) -> None:
    with pytest.raises(MarkRefused, match="listing only"):
        planned_values(entity_type, MarkChange(rating=4))


@pytest.mark.parametrize("entity_type", ["place", "event"])
def test_a_rating_clear_on_a_place_or_an_event_is_refused(entity_type: str) -> None:
    with pytest.raises(MarkRefused):
        planned_values(entity_type, MarkChange(clear_rating=True))


def test_a_rating_on_a_listing_is_accepted() -> None:
    assert planned_values("listing", MarkChange(rating=5)) == {"rating": 5}
    assert planned_values("listing", MarkChange(clear_rating=True)) == {"rating": None}


def test_a_favorite_on_a_place_is_accepted() -> None:
    assert planned_values("place", MarkChange(is_favorite=True)) == {"is_favorite": True, "dismissed": False}


def test_an_unknown_entity_type_is_refused() -> None:
    with pytest.raises(MarkRefused, match="type"):
        planned_values("parcel", MarkChange(visited=True))


def test_favorite_clears_not_for_us_and_not_for_us_clears_favorite() -> None:
    assert planned_values("listing", MarkChange(is_favorite=True)) == {
        "is_favorite": True,
        "dismissed": False,
    }
    assert planned_values("listing", MarkChange(dismissed=True)) == {"dismissed": True, "is_favorite": False}
    # A false value changes only its own field.
    assert planned_values("listing", MarkChange(is_favorite=False)) == {"is_favorite": False}


def test_favorite_and_not_for_us_together_are_refused() -> None:
    with pytest.raises(ValidationError):
        MarkChange(is_favorite=True, dismissed=True)


def test_an_empty_change_is_refused() -> None:
    with pytest.raises(ValidationError):
        MarkChange()


@pytest.mark.parametrize("rating", [0, 6, "5", 4.5, True])
def test_a_rating_outside_1_to_5_or_not_an_integer_is_refused(rating: object) -> None:
    with pytest.raises(ValidationError):
        MarkChange(rating=rating)  # type: ignore[arg-type]


def test_rating_and_clear_rating_together_are_refused() -> None:
    with pytest.raises(ValidationError):
        MarkChange(rating=3, clear_rating=True)


def test_an_unknown_field_is_refused() -> None:
    with pytest.raises(ValidationError):
        MarkChange.model_validate({"visited": True, "body": "text"})


def test_actor_text_for_each_channel() -> None:
    assert marks.actor_text(4, "ui") == "user:4"
    assert marks.actor_text(4, "claude") == "ai:4:claude"
    assert marks.actor_text(4, "scout_parser") == "ai:4:scout_parser"
    with pytest.raises(MarkRefused):
        marks.actor_text(4, "email")
