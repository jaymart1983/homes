"""M10 unit tests: an item of a submission with the tag "mail" never applies with no review.

Design subsystem-mail.md 10.3, control 10. The path is: mail text, AI client, send_to_scout, parser.
The decision is code. The parser output cannot change it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from scout.ai import parser as P
from scout.core import submission_handlers as H

NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
LATER = "2026-12-01T18:00:00-07:00"


def item(**kw: Any) -> P.ParsedItem:
    base: dict[str, Any] = {"action": "note", "confidence": "high", "reason": "test"}
    base.update(kw)
    return P.ParsedItem.model_validate(base)


def facts(**kw: Any) -> H.Facts:
    base: dict[str, Any] = {"submitter_id": 1, "now": NOW, "from_mail": True}
    base.update(kw)
    return H.Facts(**base)


AUTO_CASES = [
    (item(title="We like big yards"), {}, "important_change"),
    (
        item(action="note_correction", target_type="note", target_id=5, title="New text"),
        {"target_known": True, "note_author_id": 1, "note_active": True},
        "important_change",
    ),
    (
        item(action="mark", target_type="listing", target_id=1, mark="favorite", mark_value=True),
        {"target_known": True},
        "important_change",
    ),
    (
        item(
            action="field_correction", target_type="listing", target_id=1, field_name="beds", field_value="3"
        ),
        {"target_known": True, "source_ok": True, "current_value": 4, "value": 3},
        "important_change",
    ),
    (
        item(action="add_event", title="Market", starts_at=LATER, lat=40.7, lon=-111.9),
        {"source_ok": True, "in_collection_area": True},
        "unreviewed_record",
    ),
    (
        item(action="add_place", title="Cafe", lat=40.7, lon=-111.9),
        {"in_collection_area": True},
        "unreviewed_record",
    ),
]


@pytest.mark.parametrize(("it", "kw", "kind"), AUTO_CASES)
def test_each_auto_item_of_a_mail_submission_goes_to_review(it: P.ParsedItem, kw: dict, kind: str) -> None:
    # The same item applies with no review when the submission has no mail tag.
    assert H.decide(it, facts(from_mail=False, **kw)) == H.Decision("auto", "applied")
    assert H.decide(it, facts(**kw)) == H.Decision("review", "mail_source", kind)


def test_mail_tag_does_not_change_a_refusal_a_review_or_no_change() -> None:
    assert H.decide(item(title="  "), facts()) == H.Decision("refused", "invalid_note")
    assert H.decide(item(action="no_change"), facts()) == H.Decision("auto", "no_change")
    vote = item(action="place_status_vote", target_type="place", target_id=1, status="closed")
    for from_mail in (False, True):
        assert H.decide(vote, facts(target_known=True, from_mail=from_mail)).code == "status_vote"
    assert H.decide(None, facts()).decision == "refused"
