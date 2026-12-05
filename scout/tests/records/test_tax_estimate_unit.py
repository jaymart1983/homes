"""Unit tests of the new-owner tax estimate (work package PC-11, subsystem-property-context.md 5.4).

The tests need no database and no network.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from scout.records import tax_estimate as te

UT_RULE = te.TaxRule(
    state="UT",
    year=2026,
    residential_taxable_share=Decimal("0.55"),
    exemption_percent=None,
    exemption_cap=None,
    exemption_land_acres=None,
    verified=True,
    source_url="https://tax.utah.gov/propertytax/tax-relief/primary-residential-exemption/",
)
ID_RULE = te.TaxRule(
    state="ID",
    year=2026,
    residential_taxable_share=None,
    exemption_percent=Decimal("0.50"),
    exemption_cap=125_000,
    exemption_land_acres=Decimal("1.0"),
    verified=True,
    source_url="https://tax.idaho.gov/taxes/property/homeowners/exemption/",
)
LEHI_RATES = (
    te.RateRow(
        county_fips="49049", year=2025, district_code="10", rate=Decimal("0.010120"), source_url="https://a"
    ),
    te.RateRow(
        county_fips="49049", year=2024, district_code="10", rate=Decimal("0.010500"), source_url="https://b"
    ),
)
ADA_RATES = (
    te.RateRow(
        county_fips="16001",
        year=2025,
        district_code="1-6",
        rate=Decimal("0.009876543"),
        source_url="https://c",
    ),
)


def _slco(**kw: object) -> te.ParcelTax:
    base: dict[str, object] = {
        "county_fips": "49035",
        "market_value": 351_800,
        "tax_district": "01V",
        "tax_rate": Decimal("0.009611"),
        "tax_year": 2026,
    }
    base.update(kw)
    return te.ParcelTax(**base)  # type: ignore[arg-type]


# Formulas ----------------------------------------------------------------------------------------------


def test_salt_lake_county_check_value() -> None:
    """Section 5.4 check: 351,800 x 0.55 x 0.009611 = 1,860 USD (plus or minus 1)."""
    est = te.estimate_new_owner_tax(_slco(), rules=[UT_RULE], rates=[])
    assert est.status == "ok"
    assert est.amount_usd is not None and abs(est.amount_usd - 1_860) <= 1
    assert est.amount_usd == 1_860
    assert est.taxable_value == Decimal("193490.00")
    assert est.rate == Decimal("0.009611")
    assert est.rate_source == "parcel_layer"
    assert est.rate_year == 2026
    assert est.label == "Estimated tax for you (estimate)"
    assert "351,800" in est.formula and "0.55" in est.formula and "0.009611" in est.formula


def test_utah_formula_function() -> None:
    assert te.utah_tax(351_800, Decimal("0.55"), Decimal("0.009611")).quantize(Decimal("0.01")) == Decimal(
        "1859.63"
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (400_000, Decimal("125000")),
        (200_000, Decimal("100000")),
        (250_000, Decimal("125000")),
        (0, Decimal("0")),
    ],
)
def test_idaho_exemption_is_the_lesser_of_percent_and_cap(value: int, expected: Decimal) -> None:
    """min(percent x eligible value, cap): with 50 % and 125,000 a 400,000 house gets 125,000."""
    assert te.idaho_exemption(value, Decimal("0.50"), 125_000) == expected


def test_idaho_exemption_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        te.idaho_exemption(-1, Decimal("0.5"), 125_000)
    with pytest.raises(ValueError):
        te.idaho_exemption(100, Decimal("1.5"), 125_000)
    with pytest.raises(ValueError):
        te.idaho_exemption(100, Decimal("0.5"), -1)


def test_idaho_tax() -> None:
    assert te.idaho_tax(400_000, Decimal("125000"), Decimal("0.01")) == Decimal("2750.00")
    # The exemption cannot make the taxable value negative.
    assert te.idaho_tax(100, Decimal("125000"), Decimal("0.01")) == Decimal("0")


def test_ada_codearea_with_spaces_finds_its_tca_rate() -> None:
    """Ada CODEAREA '01-6  ' (critic live check) finds the TCA rate that the file gives as 001-6."""
    parcel = te.ParcelTax(
        county_fips="16001", market_value=400_000, tax_district="01-6  ", tax_rate=None, tax_year=2026
    )
    est = te.estimate_new_owner_tax(parcel, rules=[ID_RULE], rates=ADA_RATES)
    assert est.status == "ok"
    assert est.exemption == Decimal("125000")
    assert est.taxable_value == Decimal("275000")
    # 275,000 x 0.009876543 = 2,716.05 USD.
    assert est.amount_usd == 2_716
    assert est.rate_source == "ref_tax_rate"
    assert est.rate_year == 2025
    assert est.district_code == "1-6"
    assert est.notes and any("one acre" in n for n in est.notes)


def test_ada_house_of_200000_gets_an_exemption_of_100000() -> None:
    parcel = te.ParcelTax(
        county_fips="16001", market_value=200_000, tax_district="01-6", tax_rate=None, tax_year=2026
    )
    est = te.estimate_new_owner_tax(parcel, rules=[ID_RULE], rates=ADA_RATES)
    assert est.exemption == Decimal("100000")
    assert est.taxable_value == Decimal("100000")


def test_ada_with_no_rate_for_the_code_shows_rate_not_available() -> None:
    parcel = te.ParcelTax(
        county_fips="16001", market_value=400_000, tax_district="03-1", tax_rate=None, tax_year=2026
    )
    est = te.estimate_new_owner_tax(parcel, rules=[ID_RULE], rates=ADA_RATES)
    assert est.status == "rate_not_available"
    assert est.amount_usd is None
    assert est.message == "rate not available"


def test_ada_ignores_a_tax_rate_on_the_parcel_row() -> None:
    """The Ada layer has no tax rate. The rate must come from ref.tax_rate."""
    parcel = te.ParcelTax(
        county_fips="16001",
        market_value=400_000,
        tax_district="01-6",
        tax_rate=Decimal("0.05"),
        tax_year=2026,
    )
    est = te.estimate_new_owner_tax(parcel, rules=[ID_RULE], rates=ADA_RATES)
    assert est.rate == Decimal("0.009876543")


# Lehi and the T3 gate ------------------------------------------------------------------------------------


def _lehi(**kw: object) -> te.ParcelTax:
    base: dict[str, object] = {
        "county_fips": "49049",
        "market_value": 500_000,
        "tax_district": "10",
        "tax_rate": None,
        "tax_year": 2026,
    }
    base.update(kw)
    return te.ParcelTax(**base)  # type: ignore[arg-type]


def test_lehi_shows_rate_not_available_until_test_t3_passes() -> None:
    est = te.estimate_new_owner_tax(_lehi(), rules=[UT_RULE], rates=LEHI_RATES, join_checks={})
    assert est.status == "rate_not_available"
    assert est.message == "rate not available"
    assert est.notes and any("T3" in n for n in est.notes)
    pending = {"49049": te.JoinCheck(status="pending")}
    assert te.estimate_new_owner_tax(
        _lehi(), rules=[UT_RULE], rates=LEHI_RATES, join_checks=pending
    ).status == ("rate_not_available")


def test_lehi_finds_a_rate_after_test_t3_passes() -> None:
    passed = {"49049": te.JoinCheck(status="passed", checked_on=date(2026, 12, 1))}
    est = te.estimate_new_owner_tax(_lehi(), rules=[UT_RULE], rates=LEHI_RATES, join_checks=passed)
    assert est.status == "ok"
    # The newest rate year at or before the parcel tax year: 2025.
    assert est.rate_year == 2025
    assert est.rate == Decimal("0.010120")
    # 500,000 x 0.55 x 0.010120 = 2,783 USD.
    assert est.amount_usd == 2_783


def test_lehi_with_an_unknown_district_shows_rate_not_available() -> None:
    passed = {"49049": te.JoinCheck(status="passed", checked_on=date(2026, 12, 1))}
    est = te.estimate_new_owner_tax(
        _lehi(tax_district="77"), rules=[UT_RULE], rates=LEHI_RATES, join_checks=passed
    )
    assert est.status == "rate_not_available"


def test_join_check_from_setting() -> None:
    assert te.JoinCheck.from_setting(None).status == "pending"
    assert te.JoinCheck.from_setting({"status": "passed", "checked_on": "2026-12-01"}).passed
    assert not te.JoinCheck.from_setting({"status": "passed"}).passed  # A pass needs a date.
    assert not te.JoinCheck.from_setting({"status": "yes"}).passed
    assert not te.JoinCheck.from_setting("passed").passed
    assert not te.JoinCheck.from_setting({"status": "failed", "checked_on": "2026-12-01"}).passed


# Year choice ---------------------------------------------------------------------------------------------


def test_rate_year_choice() -> None:
    rows = [
        te.RateRow("49049", 2023, "10", Decimal("0.0101"), "https://x"),
        te.RateRow("49049", 2025, "10", Decimal("0.0103"), "https://x"),
        te.RateRow("49049", 2027, "10", Decimal("0.0105"), "https://x"),
    ]
    assert te.choose_by_year(rows, 2026).year == 2025  # type: ignore[union-attr]
    assert te.choose_by_year(rows, 2025).year == 2025  # type: ignore[union-attr]
    # No row at or before the target: use the oldest later row.
    assert te.choose_by_year(rows, 2020).year == 2023  # type: ignore[union-attr]
    assert te.choose_by_year([], 2026) is None


def test_no_parcel_tax_year_uses_the_current_year() -> None:
    passed = {"49049": te.JoinCheck(status="passed", checked_on=date(2026, 12, 1))}
    est = te.estimate_new_owner_tax(
        _lehi(tax_year=None), rules=[UT_RULE], rates=LEHI_RATES, join_checks=passed, today=date(2026, 11, 15)
    )
    assert est.rate_year == 2025


# Other states of the result --------------------------------------------------------------------------------


def test_salt_lake_county_falls_back_to_the_rate_table() -> None:
    """A fallback parcel row (SGID LIR) has no tax rate. The rate table can give one."""
    rates = [te.RateRow("49035", 2025, "1V", Decimal("0.0096"), "https://x")]
    est = te.estimate_new_owner_tax(_slco(tax_rate=None), rules=[UT_RULE], rates=rates)
    assert est.status == "ok"
    assert est.rate_source == "ref_tax_rate"
    assert est.rate == Decimal("0.0096")


def test_salt_lake_county_with_no_rate_anywhere() -> None:
    est = te.estimate_new_owner_tax(_slco(tax_rate=None), rules=[UT_RULE], rates=[])
    assert est.status == "rate_not_available"


@pytest.mark.parametrize("value", [None, 0])
def test_no_market_value(value: int | None) -> None:
    est = te.estimate_new_owner_tax(_slco(market_value=value), rules=[UT_RULE], rates=[])
    assert est.status == "value_not_available"
    assert est.amount_usd is None


def test_no_rule_for_the_state() -> None:
    est = te.estimate_new_owner_tax(_slco(), rules=[ID_RULE], rates=[])
    assert est.status == "rule_not_available"


def test_an_unverified_rule_is_marked() -> None:
    rule = te.TaxRule(**{**ID_RULE.__dict__, "verified": False})
    parcel = te.ParcelTax(
        county_fips="16001", market_value=400_000, tax_district="01-6", tax_rate=None, tax_year=2026
    )
    est = te.estimate_new_owner_tax(parcel, rules=[rule], rates=ADA_RATES)
    assert est.status == "ok"
    assert est.rule_verified is False
    assert any("not verified" in n for n in est.notes)


def test_no_parcel() -> None:
    est = te.estimate_new_owner_tax(None, rules=[UT_RULE], rates=[])
    assert est.status == "no_parcel"
    assert est.amount_usd is None


def test_result_as_dict_is_json_ready() -> None:
    import json

    est = te.estimate_new_owner_tax(_slco(), rules=[UT_RULE], rates=[])
    data = est.as_dict()
    json.dumps(data)
    assert data["amount_usd"] == 1_860
    assert data["rate"] == "0.009611"
