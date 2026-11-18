"""Unit tests of the full data review of AiR (scout.air.review). No test sends a request."""

from __future__ import annotations

import json
from decimal import Decimal

from scout.ai import budget
from scout.air import review

STATS = {
    "total": 423,
    "price": {"known": 420, "min": 310000, "p25": 520000, "median": 685000, "p75": 890000, "max": 2400000},
    "sqft": {"known": 410, "min": 900, "p25": 2000, "median": 2650, "p75": 3400, "max": 7000},
    "median_price_per_sqft": 262,
    "beds": {"3": 88, "4": 150, "6+": 40},
    "by_city": [{"city": "South Jordan", "count": 210, "median_price": 720000}],
}


def test_summary_comes_from_the_stats_of_all_listings() -> None:
    text = review.summary_md(STATS, reviewing=423)
    assert text.startswith("**423 listings** · median **$685k** · $310k–$2.40M")
    assert "2,650 sq ft" in text and "$262/sq ft" in text
    assert "South Jordan 210 ($720k)" in text
    assert "first" not in text
    assert text.endswith(review.DETAILS_HEADING)
    assert "first 400 of 423" in review.summary_md(STATS, reviewing=400)


def test_sections_and_the_bottom_line() -> None:
    facts = {1: {"price": 400000}, 2: {"price": 450000}}
    head = review.section_head(1, 25, [1, 2], facts)
    assert head == "**Listings 1–25** · $400k–$450k"
    assert review.section_md(head, [], facts).endswith("nothing stands out.")
    assert review.section_md(head, None, facts).endswith("the review failed.")
    picks = [
        {"listing_id": 2, "label": "caution", "note": "HOA $600."},
        {"listing_id": 1, "label": "good_value", "note": "Cheap."},
    ]
    lines = review.section_md(head, picks, facts).splitlines()
    assert lines[1].startswith("- Good value: [[listing:1]]") and lines[2].startswith(
        "- Caution: [[listing:2]]"
    )
    body = review.with_bottom_line("Summary\n\n## Details\nA", "Best: [[listing:1]].")
    assert body == "Summary\n\n## Bottom line\nBest: [[listing:1]].\n\n## Details\nA"
    assert review.with_bottom_line("Edited", "X").endswith("## Bottom line\nX")


def test_parse_picks_keeps_only_valid_picks_of_the_batch() -> None:
    raw = json.dumps(
        {
            "picks": [
                {"listing_id": 1, "label": "standout", "note": "Big lot [[listing:9]]."},
                {"listing_id": 9, "label": "standout", "note": "Not in the batch."},
                {"listing_id": 1, "label": "caution", "note": "Repeat."},
                {"listing_id": 2, "label": "bogus", "note": "Bad label."},
            ]
        }
    )
    assert review.parse_picks(raw, {1, 2}) == [
        {"listing_id": 1, "label": "standout", "note": "Big lot listing:9."}
    ]
    assert review.parse_picks("not json", {1}) is None


def test_estimate_grows_with_the_listings() -> None:
    small = review.estimate(25, model=budget.OPUS_5_5)
    big = review.estimate(500, model=budget.OPUS_5_5)
    assert Decimal(0) < small < big < Decimal(10)
