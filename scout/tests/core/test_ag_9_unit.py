"""AG-9 unit tests (no database). PLAN.md section 13.7 row AG-9, subsystem-ai-agents.md section 8.

Covered rules:
- The research status line has exactly the five texts of section 8.3.
- A queued job that waits for the next Monday shows "Research waits for the weekly limit".
- An evidence photo is found by photo_key after a reorder. A gone or unknown photo gives "removed".
- A web source is a link only when the stored flag, the URL rules and the allowlist of today all agree.
- A portal URL never becomes a link.
- The report sections come in the fixed order. An empty section stays in the list.
- A refs key maps to its panel.
- The score of a weak match that a person takes uses the rule of section 6.5.
- The session link accepts only an https URL on claude.ai.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from scout.core import agent_rules as rules
from scout.core import candidates as cand
from scout.jobs import agents_fire

NOW = datetime(2026, 11, 18, 18, 0, tzinfo=UTC)
DOMAINS = ("slc.gov", "ksl.com")


def _job(state: str, **over: object) -> dict:
    base = {"id": 7, "state": state, "not_before": NOW - timedelta(minutes=1), "origin": "favorite"}
    base.update(over)
    return base


# Research status ----------------------------------------------------------------------------------


def test_status_texts_are_the_five_design_texts() -> None:
    assert set(cand.RESEARCH_TEXT.values()) == {
        "Research queued",
        "Research running",
        "Research ready",
        "Research waits for the weekly limit",
        "Research failed",
    }


@pytest.mark.parametrize(
    ("state", "code"),
    [
        ("queued", "queued"),
        ("fired", "running"),
        ("claimed", "running"),
        ("done", "ready"),
        ("failed", "failed"),
    ],
)
def test_status_of_each_job_state(state: str, code: str) -> None:
    out = cand.research_status(_job(state), has_report=state == "done", now=NOW)
    assert out is not None
    assert out["code"] == code and out["text"] == cand.RESEARCH_TEXT[code] and out["job_id"] == 7


def test_status_weekly_limit_only_for_the_next_monday() -> None:
    monday = agents_fire.next_monday(NOW)
    out = cand.research_status(_job("queued", not_before=monday), has_report=False, now=NOW)
    assert out is not None and out["code"] == "weekly_limit"
    assert out["text"] == "Research waits for the weekly limit"
    # A wait of 10 minutes (the favorite delay) or a retry wait is a normal queue state.
    later = cand.research_status(
        _job("queued", not_before=NOW + timedelta(hours=20)), has_report=False, now=NOW
    )
    assert later is not None and later["code"] == "queued"


def test_status_with_no_job() -> None:
    assert cand.research_status(None, has_report=False, now=NOW) is None
    ready = cand.research_status(None, has_report=True, now=NOW)
    assert ready is not None and ready["code"] == "ready" and ready["job_id"] is None


def test_status_cancelled_job() -> None:
    assert cand.research_status(_job("cancelled"), has_report=False, now=NOW) is None
    old = cand.research_status(_job("cancelled"), has_report=True, now=NOW)
    assert old is not None and old["code"] == "ready"


def test_status_open_job_with_an_older_report_keeps_the_report_flag() -> None:
    out = cand.research_status(_job("claimed"), has_report=True, now=NOW)
    assert out is not None and out["code"] == "running" and out["report_ready"] is True


# Evidence -----------------------------------------------------------------------------------------


def test_evidence_follows_the_photo_key_after_a_reorder() -> None:
    photos = {"abc_1_0": (4, False), "abc_2_0": (0, False)}
    out = cand.evidence_view([{"photo_key": "abc_1_0", "seq": 1, "region": "left half"}], photos)
    assert out == [
        {
            "photo_key": "abc_1_0",
            "status": "ok",
            "seq": 4,
            "seq_at_review": 1,
            "region": "left half",
            "box": None,
        }
    ]


def test_evidence_gone_or_unknown_photo_is_removed() -> None:
    photos = {"abc_1_0": (4, True)}
    out = cand.evidence_view([{"photo_key": "abc_1_0", "seq": 1}, {"photo_key": "zzz_9_9", "seq": 2}], photos)
    assert [e["status"] for e in out] == ["removed", "removed"]
    assert [e["seq"] for e in out] == [None, None]
    assert cand.all_removed(out) is True
    assert cand.all_removed([]) is False
    assert (
        cand.all_removed(cand.evidence_view([{"photo_key": "k_1_1", "seq": 0}], {"k_1_1": (0, False)}))
        is False
    )


def test_evidence_box_and_bad_values() -> None:
    box = {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4}
    out = cand.evidence_view(
        [{"photo_key": "k_1_1", "seq": 0, "region": box}, "junk", {"seq": 3}, {"photo_key": 5}],
        {"k_1_1": (2, False)},
    )
    assert len(out) == 1 and out[0]["box"] == box and out[0]["region"] is None
    # A box with a value outside 0 to 1 is dropped. The photo stays.
    bad = cand.evidence_view(
        [{"photo_key": "k_1_1", "seq": 0, "region": {"x": 5, "y": 0, "w": 1, "h": 1}}], {}
    )
    assert bad[0]["box"] is None
    assert cand.evidence_view(None, {}) == []


# Sources ------------------------------------------------------------------------------------------


def _web(url: str, **over: object) -> dict:
    base = {"key": "n1", "section": "news", "type": "web", "text": "t", "url": url, "accessed": "2026-11-15"}
    base.update(over)
    return base


def test_allowlisted_source_is_a_link() -> None:
    out = cand.source_view(_web("https://www.slc.gov/planning/agenda", unverified_source=False), DOMAINS)
    assert out == {
        "url": "https://www.slc.gov/planning/agenda",
        "host": "www.slc.gov",
        "accessed": "2026-11-15",
        "link": True,
        "unverified": False,
    }


def test_unverified_flag_wins_over_the_allowlist() -> None:
    out = cand.source_view(_web("https://www.slc.gov/x", unverified_source=True), DOMAINS)
    assert out is not None and out["link"] is False and out["unverified"] is True


def test_missing_flag_counts_as_unverified() -> None:
    out = cand.source_view(_web("https://www.slc.gov/x"), DOMAINS)
    assert out is not None and out["link"] is False and out["unverified"] is True


def test_domain_removed_from_the_allowlist_is_no_link() -> None:
    out = cand.source_view(_web("https://boisedev.com/a", unverified_source=False), DOMAINS)
    assert out is not None and out["link"] is False and out["unverified"] is True


@pytest.mark.parametrize(
    "url",
    [
        "http://www.slc.gov/x",
        "javascript:alert(1)",
        "https://user@slc.gov/x",
        "https://www.redfin.com/UT/home/1",
        "https://photos.zillowstatic.com/fp/a.jpg",
        "https://slc.gov.evil.example/x",
        "",
    ],
)
def test_bad_urls_are_never_links(url: str) -> None:
    out = cand.source_view(_web(url, unverified_source=False), DOMAINS)
    assert out is None or out["link"] is False


def test_portal_url_is_not_returned_at_all() -> None:
    assert (
        cand.source_view(_web("https://www.redfin.com/UT/home/1", unverified_source=False), DOMAINS) is None
    )
    assert cand.source_view({"key": "a", "type": "text", "text": "t"}, DOMAINS) is None


# Sections and refs ----------------------------------------------------------------------------------


def test_sections_fixed_order_and_empty_sections() -> None:
    items = [
        {"key": "q1", "section": "questions", "type": "question", "text": "Ask the roof age."},
        {"key": "s1", "section": "summary", "type": "text", "text": "Good light."},
        {
            "key": "p1",
            "section": "photos",
            "type": "photo",
            "text": "Stain.",
            "photo_keys": ["k_1_1", "g_1_1"],
        },
        {
            "key": "i1",
            "section": "street",
            "type": "interpretation",
            "text": "Flood.",
            "refs": ["flood.zone"],
        },
        {"key": "x1", "section": "not_a_section", "type": "text", "text": "Dropped."},
        "junk",
    ]
    out = cand.report_sections(
        items,
        feedback={"p1": "wrong"},
        wrong_counts={"p1": 2},
        photos={"k_1_1": (3, False), "g_1_1": (1, True)},
        domains=DOMAINS,
    )
    assert [s["section"] for s in out] == [name for name, _ in cand.SECTION_TITLES]
    assert [s["section"] for s in out] == [
        "summary", "photos", "listing_text", "street", "news", "hoa", "schools", "noise", "questions",
        "gaps", "sources",
    ]  # fmt: skip
    by = {s["section"]: s for s in out}
    assert by["hoa"]["items"] == [] and by["hoa"]["title"] == "HOA"
    photo = by["photos"]["items"][0]
    assert photo["my_feedback"] == "wrong" and photo["wrong_count"] == 2
    assert photo["photos"] == [
        {"photo_key": "k_1_1", "status": "ok", "seq": 3},
        {"photo_key": "g_1_1", "status": "removed", "seq": None},
    ]
    assert by["street"]["items"][0]["refs"] == [{"key": "flood.zone", "panel": "flood", "label": "Flood"}]
    assert by["summary"]["items"][0]["source"] is None
    assert sum(len(s["items"]) for s in out) == 4


def test_ref_view_labels() -> None:
    assert cand.ref_view("tax.2025") == {"key": "tax.2025", "panel": "tax", "label": "Taxes"}
    assert cand.ref_view("unknown_group.value")["label"] == "Unknown group"


# Score, share and session link ----------------------------------------------------------------------


def test_score_from_uses_the_rule_and_skips_missing_verdicts() -> None:
    crit = [
        rules.RuleCriterion(1, "must", 4),
        rules.RuleCriterion(2, "nice", 3),
        rules.RuleCriterion(3, "nice", 5),
    ]
    verdicts = {1: rules.Verdict(1, "yes", "high"), 2: rules.Verdict(2, "unclear", "low")}
    # 4 for the yes, 1.5 for the unclear. The half point rounds up. Criterion 3 has no finding.
    assert cand.score_from(crit, verdicts) == 6
    assert cand.score_from(crit, {}) == 0


def test_wrong_share() -> None:
    assert cand.wrong_share(0, 0) is None
    assert cand.wrong_share(8, 2) == 0.25
    assert cand.wrong_share(3, 5) == 1.0


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://claude.ai/code/session_01abc", True),
        ("https://claude.ai.evil.example/code/x", False),
        ("http://claude.ai/code/x", False),
        ("https://user@claude.ai/code/x", False),
        ("https://www.redfin.com/x", False),
        (None, False),
    ],
)
def test_session_link(url: str | None, ok: bool) -> None:
    assert cand.session_link(url) is ok


def test_card_label_is_fixed() -> None:
    assert cand.CARD_LABEL == "AI finding. Check the photo."
    assert cand.REPORT_LABEL == "AI research. Check each item before you act."
