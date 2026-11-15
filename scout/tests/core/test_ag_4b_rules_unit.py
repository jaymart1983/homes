"""AG-4b unit tests of scout.core.agent_rules (no database).

Acceptance checks (PLAN.md section 13.7 row AG-4b, subsystem-ai-agents.md section 12):
- A table test maps each combination of verdicts to exactly one result of section 6.4.
- The verify list never has more than the cap.
- A reason over 25 words is refused.
- A portal URL, a web item without a URL and an interpretation item without refs are refused.
  A non-allowlisted domain gets unverified_source = true.
"""

from __future__ import annotations

import itertools
import json
from datetime import date
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from scout.core import agent_rules as r

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "agent"
VERDICTS = ("yes", "no", "unclear", "not_shown")
CONFIDENCES = ("high", "medium", "low")
PAIRS = list(itertools.product(VERDICTS, CONFIDENCES))


def _expected(importances: tuple[str, ...], weights: tuple[int, ...], combo, no_photos: bool) -> str:
    """Reference table of section 6.4, written apart from the module code."""

    def word(v: str, c: str) -> str:
        if v == "no" and (c == "low" or no_photos):
            return "unclear"
        return v

    half = 0
    for (v, c), w in zip(combo, weights, strict=True):
        w2 = word(v, c)
        if w2 == "yes" and c in ("high", "medium"):
            half += 2 * w
        elif w2 in ("yes", "unclear"):
            half += w
    musts = [word(v, c) for (v, c), imp in zip(combo, importances, strict=True) if imp == "must"]
    if musts:
        if "no" in musts:
            return "weak"
        if "not_shown" in musts:
            return "not_shown"
        return "match"
    return "match" if half > 0 else "low_score"


SHAPES = [
    ("must",),
    ("nice",),
    ("must", "must"),
    ("must", "nice"),
    ("nice", "nice"),
]


@pytest.mark.parametrize("importances", SHAPES)
@pytest.mark.parametrize("no_photos", [False, True])
def test_table_each_combination_gives_exactly_one_result(
    importances: tuple[str, ...], no_photos: bool
) -> None:
    weights = tuple(range(1, len(importances) + 1))
    criteria = [
        r.RuleCriterion(i + 1, imp, w) for i, (imp, w) in enumerate(zip(importances, weights, strict=True))
    ]
    seen: dict[str, int] = {}
    for combo in itertools.product(PAIRS, repeat=len(importances)):
        verdicts = {i + 1: r.Verdict(i + 1, v, c) for i, (v, c) in enumerate(combo)}
        out = r.code_rule(criteria, verdicts, no_photos=no_photos)
        assert out.result in r.RESULTS
        assert out.result == _expected(importances, weights, combo, no_photos), combo
        assert out.to_verify == (out.result == "match")
        seen[out.result] = seen.get(out.result, 0) + 1
    total = len(PAIRS) ** len(importances)
    assert sum(seen.values()) == total
    if "must" in importances:
        assert "low_score" not in seen
        if not no_photos:
            assert {"weak", "not_shown", "match"} <= set(seen)
        else:
            # Without photos a "no" never gives "weak" (section 6.9).
            assert "weak" not in seen
    else:
        assert set(seen) <= {"match", "low_score"}
        assert "weak" not in seen and "not_shown" not in seen


ONE_MUST = [
    # verdict, confidence, result
    ("yes", "high", "match"),
    ("yes", "medium", "match"),
    ("yes", "low", "match"),
    ("no", "high", "weak"),
    ("no", "medium", "weak"),
    ("no", "low", "match"),
    ("unclear", "high", "match"),
    ("unclear", "low", "match"),
    ("not_shown", "high", "not_shown"),
    ("not_shown", "low", "not_shown"),
]


@pytest.mark.parametrize(("verdict", "confidence", "result"), ONE_MUST)
def test_one_must_criterion_table(verdict: str, confidence: str, result: str) -> None:
    c = [r.RuleCriterion(1, "must", 3)]
    assert r.code_rule(c, {1: r.Verdict(1, verdict, confidence)}).result == result


def test_rule_order_no_before_not_shown() -> None:
    c = [r.RuleCriterion(1, "must", 3), r.RuleCriterion(2, "must", 3)]
    v = {1: r.Verdict(1, "not_shown", "high"), 2: r.Verdict(2, "no", "high")}
    assert r.code_rule(c, v).result == "weak"


def test_score_rule() -> None:
    c = [r.RuleCriterion(1, "nice", 4), r.RuleCriterion(2, "nice", 3), r.RuleCriterion(3, "nice", 5)]
    v = {
        1: r.Verdict(1, "yes", "high"),
        2: r.Verdict(2, "unclear", "medium"),
        3: r.Verdict(3, "no", "high"),
    }
    out = r.code_rule(c, v)
    assert out.score_half == 8 + 3 and out.score == 6 and out.result == "match"
    # One unclear of weight 1 is 0.5. The score is above 0. The stored score rounds up.
    out = r.code_rule([r.RuleCriterion(1, "nice", 1)], {1: r.Verdict(1, "unclear", "low")})
    assert out.result == "match" and out.score == 1
    out = r.code_rule([r.RuleCriterion(1, "nice", 1)], {1: r.Verdict(1, "not_shown", "high")})
    assert out.result == "low_score" and out.score == 0


def test_missing_verdict_is_an_error() -> None:
    with pytest.raises(ValueError):
        r.code_rule([r.RuleCriterion(1, "must", 3)], {})


# Verify cap -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("cap", [6, 8, 10])
@pytest.mark.parametrize("used", [0, 3, 8, 12])
def test_verify_list_never_exceeds_the_cap(cap: int, used: int) -> None:
    entries = [r.VerifyEntry(i, i % 7, date(2026, 11, 1 + i % 20)) for i in range(1, 41)]
    kept, over = r.select_verify(entries, cap=cap, used=used)
    assert len(kept) + used <= max(cap, used)
    assert len(kept) == max(0, min(40, cap - used))
    assert sorted(kept + over) == list(range(1, 41))
    # The kept listings have the highest scores.
    if kept and over:
        assert min(e.score_half for e in entries if e.listing_id in kept) >= max(
            e.score_half for e in entries if e.listing_id in over
        )


def test_verify_sort_score_then_list_date() -> None:
    entries = [
        r.VerifyEntry(1, 4, date(2026, 11, 1)),
        r.VerifyEntry(2, 4, date(2026, 11, 9)),
        r.VerifyEntry(3, 6, None),
        r.VerifyEntry(4, 4, None),
    ]
    kept, over = r.select_verify(entries, cap=2)
    assert kept == [3, 2] and over == [1, 4]


# Inputs -----------------------------------------------------------------------------------------------


def finding(**over) -> dict:
    base = {
        "criterion_id": 1,
        "stage": "screen",
        "model": "claude-haiku-5-5",
        "verdict": "yes",
        "confidence": "high",
        "evidence": [{"photo_key": "2196291_11_4", "seq": 11}],
        "reason": "Large windows cover most of the living room wall.",
        "source": "photo",
    }
    base.update(over)
    return base


def test_reason_over_25_words_is_refused() -> None:
    long = " ".join(["word"] * 26)
    with pytest.raises(r.AgentError) as exc:
        r.parse_model(r.Finding, finding(reason=long))
    assert exc.value.code == "validation_failed"
    assert any("reason" in d for d in exc.value.details)
    assert r.parse_model(r.Finding, finding(reason=" ".join(["word"] * 25)))


def test_yes_without_photo_needs_a_quote() -> None:
    with pytest.raises(r.AgentError):
        r.parse_model(r.Finding, finding(evidence=[], source="photo"))
    with pytest.raises(r.AgentError):
        r.parse_model(r.Finding, finding(evidence=[], source="code"))
    ok = r.parse_model(
        r.Finding, finding(evidence=[], source="text", reason='The text says "wall of windows".')
    )
    assert ok.source == "text"
    assert r.parse_model(r.Finding, finding(evidence=[], verdict="unclear"))


def test_bad_model_and_photo_key_are_refused() -> None:
    for bad in (finding(model="claude-fable-5"), finding(evidence=[{"photo_key": "../x", "seq": 1}])):
        with pytest.raises(r.AgentError):
            r.parse_model(r.Finding, bad)


def test_error_object_validates_against_contract() -> None:
    codes = json.loads((CONTRACT / "error_codes.json").read_text())
    assert set(r.ERROR_CODES) == {c["code"] for c in codes["codes"]}
    validator = Draft202012Validator(codes["error_object"], format_checker=FormatChecker())
    err = r.AgentError("rate_limited", "x" * 400, details=["d" * 300] * 60, retry_after_s=99999)
    validator.validate(err.as_object())
    with pytest.raises(ValueError):
        r.AgentError("bad_code", "x")


def test_tokens() -> None:
    a, b = r.new_claim_token(), r.new_claim_token()
    assert a != b and r.CLAIM_TOKEN_RE.fullmatch(a)
    assert len(r.token_hash(a)) == 32
    key = b"k" * 32
    m = r.manifest_token(key, a)
    assert m == r.manifest_token(key, a) != r.manifest_token(key, b)
    assert r.CLAIM_TOKEN_RE.fullmatch(m) and a not in m
    assert r.manifest_url("https://app.example/", m) == f"https://app.example/agent/m/{m}"


# Report -----------------------------------------------------------------------------------------------


def report(**over) -> dict:
    data = json.loads((CONTRACT / "examples" / "report.example.json").read_text())["report"]
    data.update(over)
    return data


def check(**over) -> r.ReportCheck:
    base = {
        "photo_keys": frozenset({"2196400_2_4"}),
        "context_keys": frozenset({"flood.zone", "activity.count_0_5mi"}),
        "domains": r.DEFAULT_RESEARCH_DOMAINS,
    }
    base.update(over)
    return r.ReportCheck(**base)


def test_example_report_passes_and_stored_form_validates() -> None:
    model = r.parse_model(r.ReportInput, report())
    stored = r.check_report(model, check())
    schema = json.loads((CONTRACT / "report.schema.json").read_text())
    item_schema = {"$ref": "#/$defs/item_stored", "$defs": schema["$defs"]}
    v = Draft202012Validator(item_schema, format_checker=FormatChecker())
    for item in stored:
        v.validate(item)
    assert all(i["unverified_source"] is False for i in stored if i["type"] == "web")
    assert r.source_count(stored) == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://www.redfin.com/UT/Lehi/x",
        "https://ssl.cdn-redfin.com/photo/1/a.jpg",
        "https://WWW.ZILLOW.COM/homedetails/1",
        "https://photos.zillowstatic.com/fp/a.jpg",
        "https://ap.rdcpix.com/a.jpg",
        "https://www.realtor.com/x",
        "https://homes.com/x",
        "http://slc.gov/x",
        "https://user@slc.gov/x",
        "https://slc.gov/a b",
    ],
)
def test_portal_or_bad_url_is_refused(url: str) -> None:
    items = report()["items"]
    items[4] = dict(items[4], url=url)
    try:
        model = r.parse_model(r.ReportInput, report(items=items))
    except r.AgentError as exc:
        assert exc.code == "validation_failed"
        return
    with pytest.raises(r.AgentError) as exc:
        r.check_report(model, check())
    assert exc.value.code == "validation_failed"


def test_web_item_without_url_is_refused() -> None:
    items = report()["items"]
    items[4] = {k: v for k, v in items[4].items() if k != "url"}
    with pytest.raises(r.AgentError):
        r.parse_model(r.ReportInput, report(items=items))


def test_interpretation_without_refs_is_refused() -> None:
    items = report()["items"]
    items[3] = {k: v for k, v in items[3].items() if k != "refs"}
    with pytest.raises(r.AgentError):
        r.parse_model(r.ReportInput, report(items=items))


def test_unknown_ref_and_photo_key_are_refused() -> None:
    model = r.parse_model(r.ReportInput, report())
    with pytest.raises(r.AgentError) as exc:
        r.check_report(model, check(context_keys=frozenset({"flood.zone"})))
    assert any("activity.count_0_5mi" in d for d in exc.value.details)
    with pytest.raises(r.AgentError):
        r.check_report(model, check(photo_keys=frozenset()))


def test_non_allowlisted_domain_is_unverified() -> None:
    items = report()["items"]
    items[4] = dict(items[4], url="https://example.org/news/1")
    stored = r.check_report(r.parse_model(r.ReportInput, report(items=items)), check())
    web = {i["key"]: i for i in stored if i["type"] == "web"}
    assert web["news.1"]["unverified_source"] is True
    assert web["src.1"]["unverified_source"] is False
    # A subdomain of an allowlisted domain is allowed. A look-alike domain is not.
    assert r.domain_allowed("www.slc.gov", r.DEFAULT_RESEARCH_DOMAINS)
    assert not r.domain_allowed("evilslc.gov", r.DEFAULT_RESEARCH_DOMAINS)


def test_agent_cannot_set_unverified_source() -> None:
    items = report()["items"]
    items[4] = dict(items[4], unverified_source=False)
    with pytest.raises(r.AgentError):
        r.parse_model(r.ReportInput, report(items=items))


def test_report_limits() -> None:
    items = report()["items"]
    with pytest.raises(r.AgentError):
        r.parse_model(r.ReportInput, report(items=[i for i in items if i["section"] != "summary"]))
    with pytest.raises(r.AgentError):
        r.parse_model(r.ReportInput, report(items=items + [dict(items[0])]))
    long_text = " ".join(["w"] * 40)
    many = [
        {"key": f"t.{n}", "section": "listing_text", "type": "text", "text": long_text} for n in range(46)
    ]
    with pytest.raises(r.AgentError) as exc:
        r.parse_model(r.ReportInput, report(items=items + many))
    assert any("1800" in d for d in exc.value.details)
    over = dict(items[1], text=" ".join(["w"] * 41))
    with pytest.raises(r.AgentError):
        r.parse_model(r.ReportInput, report(items=[over] + items[2:] + [items[0]]))


def test_research_domains_setting() -> None:
    assert r.research_domains(None) == r.DEFAULT_RESEARCH_DOMAINS
    assert r.research_domains(["Example.org"]) == ("example.org",)
    assert r.research_domains({"domains": ["a.gov"]}) == ("a.gov",)
    assert r.research_domains([1, 2]) == r.DEFAULT_RESEARCH_DOMAINS
