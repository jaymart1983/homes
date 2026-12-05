"""Unit tests of the quote calibration (work package PC-8).

Acceptance checks (subsystem-property-context.md section 10, row PC-8):
- With 3 fixture quotes with different dwelling limits, k_area equals the median of the ratios of
  section 6.4 step 6.
- The rules of section 6.5, in order, select the correct primary value in 4 fixture cases (one for each rule).

The fixtures hold no real quote. Each value is a test value.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from fractions import Fraction
from statistics import median

import pytest

from scout.records import calibrate as cal
from scout.records import insurance as ins

D = Decimal
MID = D(1000)
C = D(400_000)


def point(
    n: int,
    premium: int | str,
    *,
    limit: int | str = 400_000,
    mid: Decimal = MID,
    c: Decimal = C,
    redfin: int | None = None,
    on: date = date(2026, 12, 1),
) -> cal.QuotePoint:
    return cal.QuotePoint(
        quote_id=n,
        listing_id=100 + n,
        premium=D(premium),
        dwelling_limit=D(limit),
        model_mid=mid,
        coverage=c,
        redfin_estimate=D(redfin) if redfin is not None else None,
        quoted_on=on,
    )


def close(got: Decimal | None, want: float | Fraction, tol: float = 1e-9) -> bool:
    return got is not None and abs(float(got) - float(want)) <= tol


# ------------------------------------------------------------------------------------------ k_area (6.4)

# Three quotes with different dwelling limits. Model: mid 1,410 USD at C = 450,000 USD.
K_QUOTES = [
    point(1, 1500, limit=500_000, mid=D(1410), c=D(450_000)),
    point(2, 1800, limit=450_000, mid=D(1410), c=D(450_000)),
    point(3, 1300, limit=400_000, mid=D(1410), c=D(450_000)),
]


def test_k_area_is_the_median_of_the_ratios_of_step_6() -> None:
    # An independent calculation with fractions: (premium / dwelling_limit) / (model_mid / C).
    ratios = [
        Fraction(1500, 500_000) / Fraction(1410, 450_000),
        Fraction(1800, 450_000) / Fraction(1410, 450_000),
        Fraction(1300, 400_000) / Fraction(1410, 450_000),
    ]
    want = median(ratios)
    assert want == ratios[2]
    assert close(cal.k_area(K_QUOTES), want)
    assert [close(p.ratio, r) for p, r in zip(K_QUOTES, ratios, strict=True)] == [True, True, True]
    area = cal.calibrate_area(K_QUOTES)
    assert area.state == "calibrated"
    assert area.k_area == D("1.0372")  # 4 decimal places, the scale of core.insurance_estimate.k_area
    assert area.quotes == 3


def test_a_different_dwelling_limit_does_not_change_k_area() -> None:
    # The agent used twice the limit. The premium for each 1,000 USD of coverage is the same.
    scaled = [
        cal.QuotePoint(
            p.quote_id, p.listing_id, p.premium * 2, p.dwelling_limit * 2, p.model_mid, p.coverage, None, None
        )
        for p in K_QUOTES
    ]
    assert cal.k_area(scaled) == cal.k_area(K_QUOTES)


def test_the_median_of_an_even_count_is_the_mean_of_the_two_middle_values() -> None:
    assert cal.median_of([D(4), D(1), D(3), D(2)]) == D("2.5")
    assert cal.median_of([D(3), D(1), D(2)]) == D(2)
    with pytest.raises(ValueError):
        cal.median_of([])


def test_fewer_than_3_quotes_give_no_k_area() -> None:
    assert cal.k_area(K_QUOTES[:2]) is None
    area = cal.calibrate_area(K_QUOTES[:2])
    assert area.state == "not_calibrated"
    assert area.k_area is None and area.decision is None and area.quotes == 2
    assert cal.calibrate_area([]).state == "not_calibrated"


def test_a_k_area_outside_the_range_of_the_model_is_not_used() -> None:
    # scout.records.insurance ignores a factor outside 0.1 to 10. The calibration must not store it.
    high = [point(1, 20_000), point(2, 30_000), point(3, 40_000)]
    area = cal.calibrate_area(high)
    assert area.state == "k_out_of_range"
    assert area.k_area is None and area.decision is None
    assert ins.k_area_of_setting({"49035": float(cal.K_MAX)}) == {"49035": cal.K_MAX}
    assert ins.k_area_of_setting({"49035": float(cal.K_MIN)}) == {"49035": cal.K_MIN}


def test_a_point_needs_positive_values() -> None:
    for bad in (
        {"premium": D(0)},
        {"dwelling_limit": D(0)},
        {"model_mid": D(0)},
        {"coverage": D(-1)},
    ):
        values = {
            "quote_id": 1,
            "listing_id": 1,
            "premium": D(1000),
            "dwelling_limit": D(400_000),
            "model_mid": D(1000),
            "coverage": D(400_000),
        }
        values.update(bad)
        with pytest.raises(ValueError):
            cal.QuotePoint(**values)  # type: ignore[arg-type]


# -------------------------------------------------------------------------------------- leave one out (6.5)


def test_leave_one_out_uses_only_the_other_quotes() -> None:
    checks = cal.leave_one_out([point(1, 1000), point(2, 1100), point(3, 1200)])
    # Quote 1: k from quotes 2 and 3 = median(1.1, 1.2) = 1.15. Model value 1,150. Error 15 %.
    assert close(checks[0].k_others, 1.15) and close(checks[0].model_value, 1150)
    assert close(checks[0].model_error, 0.15)
    # Quote 2: k = median(1.0, 1.2) = 1.1. Error 0.
    assert close(checks[1].k_others, 1.1) and close(checks[1].model_error, 0)
    # Quote 3: k = median(1.0, 1.1) = 1.05. Model value 1,050. Error 150 / 1,200 = 12.5 %.
    assert close(checks[2].k_others, 1.05) and close(checks[2].model_error, 0.125)
    assert [c.redfin_error for c in checks] == [None, None, None]


def test_the_redfin_error_uses_only_quotes_with_a_redfin_value() -> None:
    checks = cal.leave_one_out([point(1, 1000, redfin=1200), point(2, 1100), point(3, 1200, redfin=900)])
    assert close(checks[0].redfin_error, 0.2)
    assert checks[1].redfin_error is None
    assert close(checks[2].redfin_error, 0.25)
    decision = cal.select_rule(checks)
    assert decision.redfin_quotes == 2
    assert close(decision.median_redfin_error, 0.225)


def test_leave_one_out_needs_3_quotes() -> None:
    with pytest.raises(ValueError):
        cal.leave_one_out([point(1, 1000), point(2, 1100)])


# ------------------------------------------------------------------------------------------ rules (6.5)

# One fixture case for each rule. Model mid 1,000 USD at C = 400,000 USD. Each dwelling limit is 400,000 USD.
#
# Rule 1. Model errors 300 %, 75 %, 75 % (median 75 %). Redfin errors 50 %, 50 %, 50 % (median 50 %).
#         Redfin is lower for each quote, so rule 2 is also true. Rule 1 comes first.
RULE_1 = [point(1, 500, redfin=250), point(2, 1000, redfin=1500), point(3, 3000, redfin=1500)]
# Rule 2. Model errors 15 %, 0 %, 12.5 % (median 12.5 %, so rule 3 is also true).
#         Redfin errors 1 %, 0 %, 0.8 %: lower for 2 of 3 quotes. Rule 2 comes before rule 3.
RULE_2 = [point(1, 1000, redfin=1010), point(2, 1100, redfin=1100), point(3, 1200, redfin=1190)]
# Rule 3. Model errors 15 %, 0 %, 12.5 %. Redfin errors 100 %, 82 %, 67 %: not lower for any quote.
RULE_3 = [point(1, 1000, redfin=2000), point(2, 1100, redfin=2000), point(3, 1200, redfin=2000)]
# Rule 4. Ratios 0.5, 1.0, 1.1, 3.0. Model errors 120 %, 10 %, 9.1 %, 66.7 % (median 38.3 %).
#         Redfin errors 20 %, 30 %, 30 %, 20 % (median 25 %): lower for 2 of 4 quotes, which is not most.
RULE_4 = [
    point(1, 500, redfin=600),
    point(2, 1000, redfin=1300),
    point(3, 1100, redfin=1430),
    point(4, 3000, redfin=2400),
]


@pytest.mark.parametrize(
    ("name", "points", "rule", "primary", "low_confidence"),
    [
        ("rule 1: both median errors are more than 35 %", RULE_1, 1, "quotes", True),
        ("rule 2: the Redfin error is lower for most quotes", RULE_2, 2, "redfin", False),
        ("rule 3: the median model error is 35 % or less", RULE_3, 3, "model", False),
        ("rule 4: else", RULE_4, 4, "model", True),
    ],
)
def test_each_rule_selects_its_primary_value(
    name: str, points: list[cal.QuotePoint], rule: int, primary: str, low_confidence: bool
) -> None:
    area = cal.calibrate_area(points)
    assert area.state == "calibrated", name
    assert area.decision is not None
    assert (area.decision.rule, area.decision.primary, area.decision.low_confidence) == (
        rule,
        primary,
        low_confidence,
    ), name


def test_the_fixture_cases_have_the_stated_errors() -> None:
    d1 = cal.calibrate_area(RULE_1).decision
    d2 = cal.calibrate_area(RULE_2).decision
    d3 = cal.calibrate_area(RULE_3).decision
    d4 = cal.calibrate_area(RULE_4).decision
    assert d1 and d2 and d3 and d4
    assert close(d1.median_model_error, 0.75) and close(d1.median_redfin_error, 0.5) and d1.redfin_wins == 3
    assert close(d2.median_model_error, 0.125) and d2.redfin_wins == 2
    assert close(d3.median_model_error, 0.125) and d3.redfin_wins == 0
    assert close(d4.median_model_error, (0.1 + 2 / 3) / 2) and close(d4.median_redfin_error, 0.25)
    assert d4.redfin_wins == 2 and d4.quotes == 4


def check(n: int, model_error: str, redfin_error: str | None) -> cal.QuoteCheck:
    return cal.QuoteCheck(
        quote_id=n,
        ratio=D(1),
        k_others=D(1),
        model_value=D(1000),
        model_error=D(model_error),
        redfin_error=D(redfin_error) if redfin_error is not None else None,
    )


def test_the_limit_of_35_percent_is_inclusive_for_the_model() -> None:
    # Exactly 35 % is "35 % or less": rule 3. Rule 1 needs "more than 35 %".
    at_limit = [check(1, "0.35", "0.9"), check(2, "0.35", "0.9"), check(3, "0.35", "0.9")]
    assert cal.select_rule(at_limit).rule == 3
    above = [check(1, "0.36", "0.9"), check(2, "0.36", "0.9"), check(3, "0.36", "0.9")]
    assert cal.select_rule(above).rule == 1
    # The Redfin median is exactly 35 %: rule 1 is false. Redfin is lower for each quote: rule 2.
    redfin_at_limit = [check(1, "0.5", "0.35"), check(2, "0.5", "0.35"), check(3, "0.5", "0.35")]
    assert cal.select_rule(redfin_at_limit).rule == 2


def test_with_no_redfin_value_only_rule_3_or_rule_4_can_apply() -> None:
    good = [check(1, "0.1", None), check(2, "0.2", None), check(3, "0.3", None)]
    bad = [check(1, "0.5", None), check(2, "0.6", None), check(3, "0.7", None)]
    assert cal.select_rule(good).rule == 3
    decision = cal.select_rule(bad)
    assert (decision.rule, decision.primary, decision.low_confidence) == (4, "model", True)
    assert decision.median_redfin_error is None and decision.redfin_quotes == 0


def test_most_quotes_means_more_than_half_of_all_quotes_of_the_check() -> None:
    # Redfin is lower for the one quote that has a Redfin value. 1 of 3 quotes is not most.
    one = [check(1, "0.2", "0.1"), check(2, "0.2", None), check(3, "0.2", None)]
    assert cal.select_rule(one).rule == 3
    # 2 of 4 quotes is not most. An equal error is not lower.
    half = [check(1, "0.2", "0.1"), check(2, "0.2", "0.1"), check(3, "0.2", "0.2"), check(4, "0.2", "0.3")]
    assert cal.select_rule(half).rule == 3
    most = [check(1, "0.2", "0.1"), check(2, "0.2", "0.1"), check(3, "0.2", "0.1"), check(4, "0.2", "0.3")]
    assert cal.select_rule(most).rule == 2


# -------------------------------------------------------------------------------------- view of one listing


@pytest.mark.parametrize(
    ("rule", "has_redfin", "want"),
    [
        (1, True, ("quotes", "low confidence", False)),
        (1, False, ("quotes", "low confidence", False)),
        (2, True, ("redfin", None, True)),
        # Rule 2: a listing with no detail fetch shows the model range only, labeled "second value".
        (2, False, ("model", "second value", True)),
        (3, True, ("model", None, True)),
        (3, False, ("model", None, True)),
        (4, True, ("model", "low confidence", True)),
    ],
)
def test_listing_view_gives_the_primary_value_and_the_label(
    rule: int, has_redfin: bool, want: tuple[str, str | None, bool]
) -> None:
    view = cal.listing_view(rule, has_redfin=has_redfin)
    assert (view.primary, view.label, view.show_model) == want


def test_an_area_with_no_check_shows_the_model() -> None:
    view = cal.listing_view(None, has_redfin=True)
    assert (view.primary, view.label, view.show_model) == ("model", None, True)


# ------------------------------------------------------------------------------------------ stored form


def test_the_stored_form_holds_the_status_values() -> None:
    area = cal.calibrate_area(
        [
            point(1, 1000, redfin=2000, on=date(2026, 11, 20)),
            point(2, 1100, redfin=2000, on=date(2026, 12, 3)),
            point(3, 1200, redfin=2000, on=date(2026, 12, 1)),
        ]
    )
    doc = area.as_dict()
    assert doc["state"] == "calibrated"
    assert doc["k_area"] == 1.1
    assert doc["quotes"] == 3
    assert doc["last_quote_on"] == "2026-12-03"
    assert doc["rule"] == 3 and doc["primary"] == "model" and doc["low_confidence"] is False
    assert doc["median_model_error"] == 0.125
    assert doc["redfin_quotes"] == 3 and doc["redfin_wins"] == 0
    assert [c["quote_id"] for c in doc["checks"]] == [1, 2, 3]
    # The status text of design section 6.6.
    assert cal.status_text(doc) == "Calibrated with 3 quotes, 2026-12"
    assert cal.status_text(cal.calibrate_area([]).as_dict()) == "Not calibrated"
    assert cal.status_text(None) == "Not calibrated"


def test_k_area_setting_value_holds_only_calibrated_counties() -> None:
    areas = {
        "49035": cal.calibrate_area(K_QUOTES),
        "49049": cal.calibrate_area(K_QUOTES[:2]),
        "16001": cal.calibrate_area([point(1, 20_000), point(2, 30_000), point(3, 40_000)]),
    }
    value = cal.k_area_setting_value(areas)
    assert value == {"49035": 1.0372}
    # The model of PC-7 reads the same value.
    assert ins.k_area_of_setting(value) == {"49035": D("1.0372")}
