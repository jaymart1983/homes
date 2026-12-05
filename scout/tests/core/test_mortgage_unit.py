"""Mortgage calculator (scout.core.mortgage): amortization, PMI, FHA and VA, DTI, buydowns, the estimate and
the privacy rule of derive_terms() and ai_view(). No database and no network.
"""

from __future__ import annotations

import json

import pytest

from scout.core import mortgage as m
from scout.core import mortgage_store as store

PRIVATE_WORDS = ("income", "score", "debt", "reserve", "borrower", "ratios", "cash_available", "fico")


def test_monthly_principal_and_interest() -> None:
    assert round(m.monthly_pi(400_000, 6.5, 30), 2) == 2528.27
    assert round(m.monthly_pi(300_000, 6.0, 15), 2) == 2531.57
    assert m.monthly_pi(360_000, 0, 30) == 1000
    assert m.monthly_pi(0, 6.5, 30) == 0


def test_amortization_pays_the_loan_to_zero() -> None:
    rows = m.amortization(400_000, 6.5, 30)
    assert len(rows) == 30
    assert rows[-1]["balance"] == 0
    assert round(sum(r["principal"] for r in rows)) == 400_000
    # Year 1 is mostly interest at 6.5 %.
    assert rows[0]["interest"] > rows[0]["principal"] * 4
    total = sum(r["interest"] + r["principal"] for r in rows)
    assert abs(total - m.monthly_pi(400_000, 6.5, 30) * 360) < 1


def test_fico_band_uses_the_lower_score() -> None:
    assert m.fico_band(745, 702) == 700
    assert m.fico_band(850) == 840
    assert m.fico_band(None, 760) == 760
    assert m.fico_band(580) == 620
    assert m.fico_band() is None and m.fico_band(None, None) is None
    assert m.band_range(740) == (740, 759) and m.band_range(840) == (840, 850)


def test_pmi_table_and_override() -> None:
    assert m.pmi_annual_pct(80, 740) == 0
    assert m.pmi_annual_pct(90, 740) == 0.38
    assert m.pmi_annual_pct(95.5, 740) == 0.70
    assert m.pmi_annual_pct(82, 780) == 0.19
    assert m.pmi_annual_pct(97, None) == m.PMI_TABLE[m.DEFAULT_FICO_BAND][0]
    assert m.pmi_annual_pct(90, 600) == m.PMI_TABLE[620][2]
    assert m.pmi_annual_pct(90, 740, override=0.5) == 0.5
    assert m.pmi_annual_pct(80, 740, override=0.5) == 0


def test_fha_and_va_rates() -> None:
    assert m.fha_mip_annual_pct(96.5, 30) == 0.55
    assert m.fha_mip_annual_pct(95, 30) == 0.50
    assert m.fha_mip_annual_pct(92, 15) == 0.40
    assert m.fha_mip_annual_pct(85, 15) == 0.15
    assert [m.va_funding_fee_pct(p) for p in (0, 4.9, 5, 9.9, 10, 25)] == [2.15, 2.15, 1.5, 1.5, 1.25, 1.25]


def test_dti_front_and_back_end() -> None:
    assert m.dti(10_000, 1_500, 2_800) == {"dti": 15.0, "front_end": 28.0, "back_end": 43.0}
    assert m.dti(10_000, None) == {"dti": 0.0, "front_end": None, "back_end": None}
    assert m.dti(None, 500, 2_000) == {"dti": None, "front_end": None, "back_end": None}
    assert m.income_monthly(120_000, "annual") == 10_000
    assert m.income_monthly(9_000, "monthly") == 9_000


def test_buydown_schedules() -> None:
    assert m.buydown_schedule(6.5, "2-1") == [
        {"year": "1", "rate": 4.5},
        {"year": "2", "rate": 5.5},
        {"year": "3+", "rate": 6.5},
    ]
    assert m.buydown_schedule(6.5, "1-0") == [{"year": "1", "rate": 5.5}, {"year": "2+", "rate": 6.5}]
    assert [r["rate"] for r in m.buydown_schedule(7.0, "3-2-1")] == [4.0, 5.0, 6.0, 7.0]
    assert m.buydown_schedule(1.5, "2-1")[0]["rate"] == 0
    for bad in ("2", "2-1-1-1-1", "two-one", "", "2--1"):
        with pytest.raises(ValueError):
            m.parse_schedule(bad)
    assert m.points_rate(6.5, 2) == 6.0
    assert m.credit_points(8_000, 400_000) == 2.0


PROFILE = {
    "income_amount": 180_000,
    "income_period": "annual",
    "borrower1_score": 771,
    "borrower2_score": 744,
    "monthly_debts": 900,
    "down_cash": 150_000,
    "down_pct": 20,
    "closing_reserve": 20_000,
    "loan_type": "conventional",
    "jumbo_aware": True,
    "term_years": 30,
    "points_max": 1,
    "pmi_rate_pct": None,
    "tax_rate_slco_pct": None,
    "tax_rate_utah_pct": 0.6,
    "tax_rate_other_pct": None,
    "insurance_annual": None,
    "closing_cost_pct": 3,
}
OFFERS = [
    {
        "id": 7,
        "lender": "Wasatch Lending",
        "rate_pct": 6.25,
        "apr_pct": 6.4,
        "points": 0.5,
        "lender_credits": 1000,
        "fees": 1500,
        "notes": "call Sam",
        "lock_days": 45,
        "lock_expires": "2026-12-20",
    },
    {"id": 8, "lender": "No rate", "rate_pct": None},
]


def test_derive_terms_holds_no_private_input() -> None:
    terms = m.derive_terms(PROFILE, OFFERS)
    assert terms["fico_band"] == 740 and terms["down_pct"] == 20 and terms["points_max"] == 1
    assert terms["tax_rate_pct"] == {"slco": None, "utah": 0.6, "other": None}
    assert [o["lender"] for o in terms["offers"]] == ["Wasatch Lending"]
    assert set(terms["offers"][0]) == {
        "id",
        "kind",
        "steps",
        "lender",
        "rate_pct",
        "points",
        "lender_credits",
        "fees",
        "lock_expires",
    }
    text = json.dumps(terms)
    for word in ("income", "score", "debt", "reserve", "borrower", "notes", "180000", "771", "744", "900"):
        assert word not in text, word
    assert m.default_terms()["down_pct"] == m.DEFAULT_DOWN_PCT and m.default_terms()["fico_band"] is None


FACTS = {
    "id": 5,
    "list_price": 500_000,
    "county": "Salt Lake",
    "hoa_fee_monthly": 50,
    "insurance_estimate": 1200,
}
MARKET = {"rate_pct": 6.5, "source": "pmms", "as_of": "2026-11-12", "label": "PMMS"}


def test_estimate_lines_at_the_market_rate_and_offers() -> None:
    terms = m.derive_terms(PROFILE, OFFERS)
    est = m.estimate(terms, FACTS, MARKET)
    assert est["loan_amount"] == 400_000 and est["ltv_pct"] == 80 and est["rate_type"] == "conventional"
    market = est["scenarios"][0]
    assert market["key"] == "market" and market["rate_pct"] == 6.5
    assert market["monthly"] == {
        "principal_interest": 2528.27,
        "tax": 233.33,
        "insurance": 100.0,
        "hoa": 50.0,
        "pmi": 0.0,
        "total": 2911.6,
    }
    points = est["scenarios"][1]
    assert points["key"] == "points" and points["rate_pct"] == 6.25
    offer = est["scenarios"][2]
    assert offer["key"] == "offer:7" and offer["label"] == "Wasatch Lending"
    assert offer["monthly"]["principal_interest"] == round(m.monthly_pi(400_000, 6.25, 30), 2)
    assert offer["cash_to_close"] == {
        "down_payment": 100_000.0,
        "closing_costs": 16_500.0,
        "prepaids": 1_900.0,
        "points_cost": 2_000.0,
        "credits": 1_000.0,
        "total": 119_400.0,
        "short_usd": 0.0,
    }
    assert est["tax"]["source"] == "county typical" and est["insurance"]["source"] == "listing (Scout model)"


def test_estimate_overrides_pmi_jumbo_and_counties() -> None:
    terms = m.derive_terms(PROFILE, [])
    low = m.estimate(terms, FACTS, MARKET, overrides={"down_pct": 10, "rate_pct": 7})
    assert low["scenarios"][0]["key"] == "custom" and low["scenarios"][0]["rate_pct"] == 7
    assert low["loan_amount"] == 450_000
    assert low["scenarios"][0]["monthly"]["pmi"] == round(450_000 * 0.38 / 100 / 12, 2)
    utah = m.estimate(terms, {**FACTS, "county": "Utah"}, MARKET)
    assert utah["tax"] == {"annual": 3000.0, "rate_pct": 0.6, "source": "your default"}
    jumbo = m.estimate(terms, {**FACTS, "list_price": 1_200_000}, MARKET)
    # The cash to close of 150,000 pays 36,000 of costs and 2,880 of prepaids: 111,120 down, below 20 %.
    assert jumbo["rate_type"] == "jumbo" and jumbo["base_loan"] == 1_088_880
    no_jumbo = m.estimate({**terms, "jumbo_aware": False}, {**FACTS, "list_price": 1_200_000}, MARKET)
    assert no_jumbo["rate_type"] == "conventional"
    cash_only = m.estimate({**terms, "down_pct": None, "down_cash": 60_000}, FACTS, MARKET)
    # The cash to close (all in) pays 15,000 of closing costs and 1,900 of prepaids first.
    assert cash_only["down_payment"] == 43_100
    capped = m.estimate({**terms, "down_cash": 60_000}, FACTS, MARKET)
    assert capped["down_payment"] == 43_100 and capped["cash_to_close"]["total"] == 60_000
    with pytest.raises(ValueError):
        m.estimate(terms, {**FACTS, "list_price": None}, MARKET)


def test_fha_and_va_estimates() -> None:
    fha = m.estimate({**m.derive_terms({**PROFILE, "loan_type": "fha", "down_pct": 3.5}, [])}, FACTS, MARKET)
    assert fha["base_loan"] == 482_500 and fha["upfront_fee"] == round(482_500 * 0.0175, 2)
    assert fha["scenarios"][0]["monthly"]["pmi"] == round(482_500 * 0.55 / 100 / 12, 2)
    va = m.estimate(m.derive_terms({**PROFILE, "loan_type": "va", "down_pct": 0}, []), FACTS, MARKET)
    assert va["upfront_fee"] == round(500_000 * 0.0215, 2) and va["scenarios"][0]["monthly"]["pmi"] == 0


def test_incentive_second_payments() -> None:
    terms = m.derive_terms(PROFILE, [])
    incentives = [
        {"id": 1, "kind": "temporary_buydown", "schedule": "2-1", "source": "description"},
        {"id": 2, "kind": "advertised_rate", "rate_pct": 3.49, "source": "photo", "source_ref": "photo 4"},
        {"id": 3, "kind": "seller_credit", "credit_usd": 8_000, "source": "research"},
        {"id": 4, "kind": "permanent_buydown", "rate_pct": 5.875, "source": "description"},
    ]
    est = m.estimate(terms, FACTS, MARKET, incentives)
    temp, adv, credit, perm = est["incentives"]
    assert [y["year"] for y in temp["years"]] == ["1", "2", "3+"]
    assert (
        temp["years"][0]["monthly"]["principal_interest"]
        == round(m.monthly_pi(400_000, 4.5, 30), 2)
        == 2026.74
    )
    assert temp["years"][2]["monthly"]["principal_interest"] == 2528.27
    assert temp["subsidy_usd"] > 0 and temp["label"] == "2-1 temporary buydown"
    assert adv["label"] == "Advertised teaser rate 3.49%" and adv["temporary"] is True
    assert adv["teaser_monthly"]["principal_interest"] == round(m.monthly_pi(400_000, 3.49, 30), 2)
    # The real cost of a teaser rate is the market payment.
    assert adv["monthly"]["total"] == 2911.6 and adv["token"].startswith(
        "[[temp:3.49% teaser|Advertised teaser"
    )
    # The real cost of a 2-1 buydown is the year 3+ payment.
    assert temp["kind"] == "relative_buydown" and temp["monthly"]["total"] == 2911.6
    assert temp["explain"] == (
        "Temporary discounted rate: 2 points below the estimated market rate (6.5%) in year 1, "
        "1 point below in "
        "year 2, then 6.5% from year 3. Source: listing description."
    )
    assert temp["token"].startswith("[[temp:4.5% year 1|Temporary discounted rate: 2 points")
    assert credit["points_bought"] == 2.0 and credit["effective_rate_pct"] == 6.0
    assert credit["monthly"]["principal_interest"] == 2398.2
    assert perm["monthly"]["principal_interest"] == round(m.monthly_pi(400_000, 5.875, 30), 2)
    # The seller credit lowers the cash to close.
    assert est["cash_to_close"]["credits"] == 8_000
    line = store.financing_line(est, temp)
    assert line.startswith("[[listing:5]] 2-1 temporary buydown (description): [[temp:4.5% year 1|")
    assert "then $2,912 a month from year 3 at 6.5%. The real cost is the year 3+ payment" in line


def test_no_market_rate_uses_the_first_offer_for_a_buydown() -> None:
    terms = m.derive_terms(PROFILE, OFFERS)
    est = m.estimate(
        terms, FACTS, None, [{"kind": "temporary_buydown", "schedule": "1-0", "source": "photo"}]
    )
    assert [s["key"] for s in est["scenarios"]] == ["offer:7"]
    assert est["incentives"][0]["years"][0]["rate"] == 5.25
    assert m.estimate(m.derive_terms(PROFILE, []), FACTS, None)["scenarios"] == []


def test_ai_view_has_outputs_only() -> None:
    terms = m.derive_terms(PROFILE, OFFERS)
    est = m.estimate(terms, FACTS, MARKET)
    est["ratios"] = m.dti(15_000, 900, 2_900)
    est["cash_available"] = 170_000
    view = m.ai_view(est)
    assert "ratios" not in view and "cash_available" not in view and "profile_set" not in view
    text = json.dumps(view).lower()
    for word in PRIVATE_WORDS:
        assert f'"{word}' not in text, word
    assert view["scenarios"] and view["label"] == m.LABEL
    assert "conforming" in view and view["conforming"]["status"] == "conforming"


def test_conforming_view_jumbo_and_headroom() -> None:
    terms = m.derive_terms(PROFILE, [])
    big = {**FACTS, "list_price": 1_100_000}
    jumbo_mkt = {"rate_pct": 6.75, "label": "jumbo"}
    conf_mkt = {"rate_pct": 6.5, "label": "Conforming source"}
    # 10 % down: a loan of 990,000 is above the limit. The jumbo market rate applies.
    est = m.estimate(terms, big, jumbo_mkt, overrides={"down_pct": 10}, other_market=conf_mkt)
    c = est["conforming"]
    assert est["rate_type"] == "jumbo" and c["status"] == "jumbo" and c["limit"] == 832_750
    assert c["limit_year"] == 2026 and c["headroom"] == 0 and c["extra_down"] == 157_250
    assert c["spread_pct"] == 0.25
    cmp = c["compare"]
    assert cmp["jumbo"]["rate_pct"] == 6.75 and cmp["jumbo"]["down_payment"] == 110_000
    conf = cmp["conforming"]
    assert conf["rate_pct"] == 6.5 and conf["rate_note"] == "Conforming source" and not cmp["rate_same"]
    assert conf["down_payment"] == 267_250 and conf["loan_amount"] == 832_750 and cmp["extra_down"] == 157_250
    assert conf["monthly"]["principal_interest"] == round(m.monthly_pi(832_750, 6.5, 30), 2)
    # The jumbo loan has PMI at 90 % LTV. The conforming loan at 75.7 % LTV has none.
    assert cmp["jumbo"]["monthly"]["pmi"] > 0 and conf["monthly"]["pmi"] == 0
    assert cmp["diff_monthly"] == round(cmp["jumbo"]["monthly"]["total"] - conf["monthly"]["total"], 2)
    assert cmp["diff_monthly"] > 0
    # A custom rate: the conforming column gets the custom rate minus the spread.
    custom = m.estimate(
        terms, big, jumbo_mkt, overrides={"down_pct": 10, "rate_pct": 7}, other_market=conf_mkt
    )
    assert custom["conforming"]["compare"]["conforming"]["rate_pct"] == 6.75
    # No conforming rate: the same rate on both sides.
    same = m.estimate(terms, big, jumbo_mkt, overrides={"down_pct": 10})["conforming"]
    assert same["spread_pct"] == 0 and same["compare"]["rate_same"]
    assert same["compare"]["conforming"]["rate_pct"] == 6.75
    # 30 % down: a loan of 770,000 is conforming with 62,750 of headroom. No compare.
    low = m.estimate(terms, big, conf_mkt, overrides={"down_pct": 30}, other_market=jumbo_mkt)
    lc = low["conforming"]
    assert lc["status"] == "conforming" and lc["headroom"] == 62_750 and lc["extra_down"] == 0
    assert lc["spread_pct"] == 0.25 and lc["compare"] is None
    # A jumbo size with jumbo rates off: status jumbo, the same rate on both sides.
    off = m.estimate({**terms, "jumbo_aware": False}, big, conf_mkt, overrides={"down_pct": 10})
    assert off["rate_type"] == "conventional" and off["conforming"]["status"] == "jumbo"
    assert off["conforming"]["compare"]["rate_same"]
    # FHA has no jumbo compare.
    fha = m.estimate(m.derive_terms({**PROFILE, "loan_type": "fha"}, []), big, conf_mkt)
    assert fha["conforming"] is None
    assert m.limit_year(806_500) == 2025 and m.limit_year(832_750) == 2026 and m.limit_year(850_000) is None
    # The block holds no private input.
    text = json.dumps(c).lower()
    for word in PRIVATE_WORDS:
        assert f'"{word}' not in text, word


def test_clean_incentive_rules() -> None:
    ok = store.clean_incentive(
        {
            "kind": "temporary_buydown",
            "schedule": "2-1",
            "source": "description",
            "rate_pct": 0,
            "credit_usd": 0,
            "conditions": "  with  the preferred lender ",
            "expires_on": "2026-12-31",
        }
    )
    assert (
        ok["schedule"] == "2-1" and ok["rate_pct"] is None and ok["conditions"] == "with the preferred lender"
    )
    bad = [
        {"kind": "loan", "source": "photo"},
        {"kind": "temporary_buydown", "source": "photo"},
        {"kind": "temporary_buydown", "schedule": "2:1", "source": "photo"},
        {"kind": "advertised_rate", "source": "photo"},
        {"kind": "advertised_rate", "rate_pct": 25, "source": "photo"},
        {"kind": "seller_credit", "source": "photo"},
        {"kind": "other", "source": "email"},
        {"kind": "other", "source": "photo", "expires_on": "Dec 31"},
    ]
    for data in bad:
        with pytest.raises(ValueError):
            store.clean_incentive(data)


def test_pmi_steps_for_the_web_calculator() -> None:
    terms = m.derive_terms(PROFILE, [])
    assert m.pmi_steps(terms, "conventional", 30) == [[95, 0.70], [90, 0.51], [85, 0.38], [80, 0.23]]
    assert m.pmi_steps({**terms, "pmi_rate_pct": 0.4}, "jumbo", 30) == [
        [95, 0.4],
        [90, 0.4],
        [85, 0.4],
        [80, 0.4],
    ]
    assert m.pmi_steps(terms, "fha", 30) == [[95, 0.55], [0, 0.50]]
    assert m.pmi_steps(terms, "fha", 15) == [[90, 0.40], [0, 0.15]]
    assert m.pmi_steps(terms, "va", 30) == []


def test_relative_buydown_offer_uses_the_market_base_and_the_long_term_headline() -> None:
    offers = [
        {
            "id": 4,
            "kind": "relative_buydown",
            "lender": "Ivory Homes",
            "steps": [2, 1, 0],
            "points": 0,
            "fees": 900,
        }
    ]
    terms = m.derive_terms(PROFILE, offers)
    assert terms["offers"][0]["steps"] == [2.0, 1.0] and terms["offers"][0]["rate_pct"] is None
    est = m.estimate(terms, FACTS, MARKET)
    offer = next(s for s in est["scenarios"] if s["key"] == "offer:4")
    assert offer["kind"] == "relative_buydown" and offer["rate_pct"] == 6.5
    assert offer["monthly"]["total"] == 2911.6
    temp = offer["temporary"]
    assert [(y["year"], y["rate"]) for y in temp["years"]] == [("1", 4.5), ("2", 5.5), ("3+", 6.5)]
    assert temp["explain"].endswith("then 6.5% from year 3. Source: lender offer, Ivory Homes.")
    assert offer["cash_to_close"]["closing_costs"] == 15_900
    no_market = m.estimate(terms, FACTS, None)
    assert no_market["scenarios"] == [] and "no market rate" in no_market["notes"][-1]
    assert m.steps_of("1-0") == [1.0] and m.steps_of([0, 0]) == [] and m.steps_of([9]) == []
    assert m.rate_token("4.5% [x]", "a|b\nc") == "[[temp:4.5%  x |a b c]]"


def test_tax_and_insurance_come_from_the_listing_first() -> None:
    terms = m.derive_terms({**PROFILE, "tax_rate_other_pct": 0.9, "insurance_annual": 2000}, [])
    facts = {
        "list_price": 500_000,
        "county": "Salt Lake",
        "redfin_insurance": 1100,
        "insurance_estimate": 1300,
        "tax_history": [{"year": 2024, "taxes_due": 2500}, {"year": 2025, "taxes_due": 2750}],
        "property_tax_rate": 0.58,
    }
    b = m.basis(terms, facts)
    assert (b.tax_annual, b.tax_source) == (2750, "listing tax bill 2025")
    assert (b.insurance_annual, b.insurance_source) == (1100, "listing (Redfin)")
    # core.tax_history wins over the JSON copy. Then the parcel estimate.
    b = m.basis(terms, {**facts, "tax_paid": {"amount": 2600.0, "year": 2025}})
    assert (b.tax_annual, b.tax_source) == (2600, "listing tax bill 2025")
    b = m.basis(terms, {**facts, "tax_history": [], "tax_parcel": 3100})
    assert (b.tax_annual, b.tax_source) == (3100, "parcel estimate")
    # A bill below 0.1 % of the price is refused. Then the listing rate in percent.
    b = m.basis(terms, {**facts, "tax_history": [{"year": 2025, "taxes_due": 120}], "redfin_insurance": 90})
    assert (b.tax_annual, b.tax_source) == (2900, "listing tax rate")
    assert b.insurance_source == "listing (Scout model)"
    b = m.basis(terms, {**facts, "tax_history": [], "property_tax_rate": 1.11})
    assert (b.tax_annual, b.tax_source) == (5550, "listing (state estimate)")
    # The rate 0.0002 of the owner report is refused. The profile default and insurance follow.
    b = m.basis(
        terms,
        {"list_price": 500_000, "county": "Ada", "property_tax_rate": 0.0002, "redfin_insurance": 99_000},
    )
    assert (b.tax_annual, b.tax_source) == (4500, "your default")
    assert (b.insurance_annual, b.insurance_source) == (2000, "your default")
    assert m.listing_tax_rate_pct(0.56) == 0.56 and m.listing_tax_rate_pct(0.0056) is None
    assert m.listing_tax_rate_pct(0.0002) is None and m.listing_tax_rate_pct(7) is None
    assert m.latest_tax_bill([{"year": 2023, "taxes_due": 10}, {"taxes_due": 5}, "x"]) == (10, 2023)


def test_cash_to_close_gives_the_down_payment() -> None:
    plan = m.cash_plan(60_000, 500_000, closing_pct=3, tax_annual=2_800, insurance_annual=1_200)
    # 60,000 - 15,000 closing - 1,900 prepaids.
    assert plan["down_payment"] == 43_100 and plan["short_usd"] == 0 and plan["prepaids"] == 1_900
    # 1 point on the loan, 2,000 of credits: down x 0.99 = 60,000 - 15,000 - 1,900 - 5,000 + 2,000.
    plan = m.cash_plan(
        60_000, 500_000, closing_pct=3, tax_annual=2_800, insurance_annual=1_200, points=1, credits=2_000
    )
    assert plan["down_payment"] == round(40_100 / 0.99, 2)
    assert plan["points_cost"] == round((500_000 - 40_100 / 0.99) / 100, 2)
    total = (
        plan["down_payment"]
        + plan["closing_costs"]
        + plan["prepaids"]
        + plan["points_cost"]
        - plan["credits"]
    )
    assert abs(total - 60_000) < 0.02
    # Too little cash: the least down payment of 3 % applies and the plan says what is short.
    plan = m.cash_plan(25_000, 500_000, closing_pct=3, tax_annual=2_800, insurance_annual=1_200)
    assert plan["down_payment"] == 15_000 and plan["short_usd"] == 15_000 - (25_000 - 16_900)
    assert (
        m.cash_plan(10_000, 500_000, closing_pct=3, tax_annual=0, insurance_annual=0, loan_type="va")[
            "down_payment"
        ]
        == 0
    )


def test_basis_uses_the_cash_plan_and_flags_short_cash() -> None:
    terms = m.derive_terms({**PROFILE, "down_pct": None, "down_cash": 25_000}, [])
    est = m.estimate(terms, FACTS, MARKET)
    assert est["down_payment"] == 15_000 and est["ltv_pct"] == 97
    assert est["cash_to_close"]["short_usd"] == 6_900 and "short $6,900" in est["notes"][0]
    assert est["conventional"]["monthly"]["pmi"] > 0 and est["conventional"]["cash_plan"]["cash"] == 25_000


def test_incentive_column_prefers_the_listing_then_the_buydown_offer() -> None:
    offers = [
        {"id": 4, "kind": "relative_buydown", "lender": "Pennymac", "steps": [2, 1], "points": 0, "fees": 0},
        {"id": 5, "lender": "Wasatch", "rate_pct": 6.0},
    ]
    terms = m.derive_terms(PROFILE, offers)
    est = m.estimate(terms, FACTS, MARKET)
    inc = est["incentive"]
    assert inc["from"] == "offer" and inc["kind"] == "relative_buydown" and inc["rate_pct"] == 4.5
    assert inc["monthly"]["principal_interest"] == 2026.74 and inc["long_monthly"]["total"] == 2911.6
    assert inc["long_from"] == "3" and inc["explain"].startswith("Temporary discounted rate: 2 points")
    assert est["conventional"]["monthly"]["total"] == 2911.6
    listing = m.estimate(
        terms, FACTS, MARKET, [{"kind": "seller_credit", "credit_usd": 8_000, "source": "research"}]
    )
    assert listing["incentive"]["from"] == "listing" and listing["incentive"]["rate_pct"] == 6.0
    only_fixed = m.estimate(m.derive_terms(PROFILE, offers[1:]), FACTS, MARKET)
    assert only_fixed["incentive"]["kind"] == "fixed" and only_fixed["incentive"]["rate_pct"] == 6.0
    assert m.estimate(m.derive_terms(PROFILE, []), FACTS, MARKET)["incentive"] is None
