"""Unit tests of the property context view (work package PC-9).

Acceptance checks (subsystem-property-context.md section 10, row PC-9, and section 6.6):
- The view has the label "Insurance estimate (not a quote)", the range text of 6.6, the status, and
  separate flood and earthquake lines.
- A listing with no detail has the text "Redfin estimate: not available".
- The rules of section 6.5 select the primary value and the label of the view.

The panel and the MCP tool show this view. The database tests are in
tests/app/test_pc_9_property_context_db.py.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from scout.records import insurance as ins
from scout.records import property_context as pcx
from scout.records import tax_estimate as tax
from scout.records.property_context_seed import load_insurance_params

SEED = load_insurance_params()
RESEARCH = ins.ModelParams.from_seed(SEED, research_only=True)


def _c_model() -> ins.ModelParams:
    """Return the research constants with icc_cost_per_sqft = 1, so sqft = C."""
    values = dict(RESEARCH.values)
    values["icc_cost_per_sqft"] = Decimal(1)
    return ins.ModelParams(RESEARCH.version, RESEARCH.anchors, values, RESEARCH.flood_costs)


C_MODEL = _c_model()


def row(county: str = "49035", c: int = 450_000, **kw: Any) -> dict[str, Any]:
    """Return the stored form of one estimate: the columns of core.insurance_estimate."""
    values: dict[str, Any] = {"county_fips": county, "sqft": c, "roof_known": True}
    values.update(kw)
    est = ins.estimate(ins.HouseInputs(**values), C_MODEL)
    out = est.row(1)
    out["inputs"] = est.inputs
    out["computed_at"] = None
    return out


def view(estimate: dict[str, Any] | None, **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"county_fips": "49035", "area": None, "redfin_estimate": None}
    args.update(kw)
    return pcx.insurance_view(estimate, **args)


# ------------------------------------------------------------------------------------------ texts of 6.6


def test_title_is_the_label_of_the_design() -> None:
    assert pcx.TITLE == "Insurance estimate (not a quote)"
    assert view(row())["title"] == "Insurance estimate (not a quote)"
    assert view(None)["title"] == "Insurance estimate (not a quote)"


def test_utah_example_of_section_6_6() -> None:
    # Design example: C = 450,000 USD, frame, roof age known, no other factors.
    v = view(row())
    m = v["model"]
    assert (m["low"], m["mid"], m["high"]) == (956, 1410, 2652)
    assert m["range_text"] == (
        "About 960 to 2,650 USD each year (estimate). "
        "Half of the carriers in a 2025 Utah state sample priced a similar house in this range. "
        "Accuracy for this house is not known until calibration."
    )
    assert m["range_short"] == "About 960 to 2,650 USD each year (estimate)."
    assert m["range_text"] == f"{m['range_short']} {m['range_note']}"
    assert m["mid_text"] == "Median carrier price, 2025 Taylorsville sample, scaled: 1,410 USD (estimate)."
    assert v["state"] == "ok" and v["primary"] == "model" and v["label"] is None
    assert v["status"] == "Not calibrated" and v["calibrated"] is False


def test_idaho_middle_value_text() -> None:
    v = view(row("16001", construction="brick"), county_fips="16001")
    m = v["model"]
    # The check table of design section 6.3 gives 1,046, 1,308 and 1,766 (plus or minus 1 USD).
    assert abs(m["low"] - 1046) <= 1 and m["mid"] == 1308 and abs(m["high"] - 1766) <= 1
    assert m["mid_text"] == "State average (2023, trend-adjusted): 1,308 USD (estimate)."
    assert m["range_short"] == "About 1,050 to 1,770 USD each year (estimate)."
    assert "Utah" not in m["range_text"]
    assert m["range_text"].endswith("Accuracy for this house is not known until calibration.")
    assert "Idaho: T = 1.15 is an unsourced estimate." in v["detail"]["notes"]


@pytest.mark.parametrize(
    ("value", "want"),
    [(956, 960), (2652, 2650), (1045, 1050), (1044, 1040), (4, 0), (5, 10), (1410, 1410)],
)
def test_about_rounds_half_up_to_10_usd(value: int, want: int) -> None:
    assert pcx.about(value) == want


def test_redfin_line_with_and_without_a_detail() -> None:
    with_detail = view(row(redfin_estimate=1039))
    assert with_detail["redfin"] == {
        "amount": 1039,
        "text": "Redfin estimate: 1,039 USD (method not published)",
        "role": "second",
    }
    without = view(row())
    assert without["redfin"]["text"] == "Redfin estimate: not available"
    assert without["redfin"]["amount"] is None
    # A listing with no estimate row and a stored detail value shows the detail value.
    assert view(None, redfin_estimate=1500)["redfin"]["text"] == (
        "Redfin estimate: 1,500 USD (method not published)"
    )
    assert view(None)["redfin"]["text"] == "Redfin estimate: not available"


def test_flood_and_earthquake_are_separate_lines() -> None:
    v = view(row(flood_zone="AE", flood_sfha=True, liquefaction_class="H", fault_rupture_zone=False))
    flood, quake = v["flood"], v["earthquake"]
    assert flood["text"] == "Flood: not included in home insurance"
    assert flood["required"] is True and flood["required_text"] == "Required by lender (zone AE)"
    # The OpenFEMA row of Salt Lake County, zone group A (design section 6.3, step 6).
    assert (flood["low"], flood["mid"], flood["high"], flood["source"]) == (540, 723, 957, "openfema")
    assert flood["value_text"] == "540 to 957 USD each year, median 723 (existing policies in the county)"
    assert quake["text"].startswith("Earthquake: not included. Quote required.")
    assert "Liquefaction class: H" in quake["text"] and "Fault rupture zone: no" in quake["text"]
    # The flood and earthquake values are not part of the HO-3 range.
    assert "flood" not in v["model"]["range_text"].lower()


def test_flood_line_from_flood_info() -> None:
    info = ins.FloodInfo(flood_factor=3, low_price=400, high_price=900)
    v = view(row(flood_zone="X", flood_info=info))
    flood = v["flood"]
    assert flood["source"] == "floodinfo" and flood["required"] is False and flood["required_text"] is None
    assert flood["value_text"] == "400 to 900 USD each year (First Street estimate, unit not confirmed)"
    assert flood["flood_factor"] == 3


def test_flood_line_with_no_data() -> None:
    flood = view(row())["flood"]
    assert flood["text"] == "Flood: not included in home insurance"
    assert flood["value_text"] is None and flood["source"] is None and flood["required"] is False


# ------------------------------------------------------------------------------------------ status and rules


def _area(rule: int | None, **kw: Any) -> dict[str, Any]:
    area = {"state": "calibrated", "quotes": 3, "last_quote_on": "2026-12-04", "rule": rule, "k_area": 1.08}
    area.update(kw)
    return area


def test_status_text_of_a_calibrated_area() -> None:
    v = view(row(k_area=Decimal("1.08")), area=_area(3))
    assert v["status"] == "Calibrated with 3 quotes, 2026-12"
    assert v["calibrated"] is True and v["k_area"] == 1.08
    m = v["model"]
    assert "not known until calibration" not in m["range_text"]
    assert m["range_text"].endswith("The values include the calibration factor 1.08 of the area.")


def test_rule_3_keeps_the_model_as_the_primary_value() -> None:
    v = view(row(redfin_estimate=1039, k_area=Decimal("1.08")), area=_area(3))
    assert (v["primary"], v["label"]) == ("model", None)
    assert v["model"]["shown"] is True and v["redfin"]["role"] == "second"
    assert v["headline"] == v["model"]["range_short"]


def test_rule_2_makes_redfin_the_primary_value() -> None:
    v = view(row(redfin_estimate=1039, k_area=Decimal("1.08")), area=_area(2))
    assert (v["primary"], v["label"]) == ("redfin", None)
    assert v["redfin"]["role"] == "primary" and v["model"]["role"] == "second"
    assert v["headline"] == "Redfin estimate: 1,039 USD (method not published)"


def test_rule_2_with_no_detail_shows_the_model_as_second_value() -> None:
    v = view(row(k_area=Decimal("1.08")), area=_area(2))
    assert (v["primary"], v["label"]) == ("model", "second value")
    assert v["model"]["shown"] is True
    assert v["redfin"]["text"] == "Redfin estimate: not available"


def test_rule_1_shows_only_the_quotes_and_the_fallback_values() -> None:
    quotes = [{"id": 7, "line": "ho3", "carrier": "Test Mutual", "premium": 1500.0}]
    v = view(row(redfin_estimate=1039, k_area=Decimal("1.08")), area=_area(1), quotes=quotes)
    assert (v["primary"], v["label"]) == ("quotes", "low confidence")
    assert v["model"] is None
    assert v["quotes"] == quotes
    assert v["redfin"]["text"] == "Redfin estimate: 1,039 USD (method not published)"
    assert v["headline"] == "Model not used (low confidence)"


def test_rule_4_labels_the_model_low_confidence() -> None:
    v = view(row(k_area=Decimal("1.08")), area=_area(4))
    assert (v["primary"], v["label"]) == ("model", "low confidence")
    assert v["model"]["shown"] is True


def test_an_area_that_is_not_calibrated_has_no_rule() -> None:
    v = view(row(), area={"state": "not_calibrated", "quotes": 2, "rule": None})
    assert v["status"] == "Not calibrated" and (v["primary"], v["label"]) == ("model", None)
    assert v["recalculation_pending"] is False


# The setting insurance.calibration changes before the job insurance.estimate writes the rows again.
# In this interval the stored values do not agree with the calibration of the area.


@pytest.mark.parametrize("rule", [1, 2, 3, 4])
def test_calibrated_area_with_a_row_that_is_not_calibrated_applies_no_rule(rule: int) -> None:
    v = view(row(redfin_estimate=1039), area=_area(rule))
    assert v["status"] == "Calibrated with 3 quotes, 2026-12. Recalculation pending"
    assert v["recalculation_pending"] is True
    # The check of section 6.5 used the calibrated model. Thus no rule applies to these values.
    assert (v["primary"], v["label"]) == ("model", None)
    assert v["model"]["shown"] is True and v["model"]["role"] == "primary"
    assert v["redfin"]["role"] == "second"
    assert v["calibrated"] is False and v["k_area"] is None


def test_a_row_with_a_different_factor_applies_no_rule() -> None:
    v = view(row(redfin_estimate=1039, k_area=Decimal("1.2")), area=_area(2))
    assert v["status"] == "Calibrated with 3 quotes, 2026-12. Recalculation pending"
    assert v["recalculation_pending"] is True
    assert (v["primary"], v["label"]) == ("model", None)


@pytest.mark.parametrize("area", [None, {"state": "not_calibrated", "quotes": 2, "rule": None}])
def test_calibrated_row_in_an_area_that_is_not_calibrated(area: dict[str, Any] | None) -> None:
    # Example: a quote is hidden, so the area has fewer than 3 quotes.
    v = view(row(k_area=Decimal("1.08")), area=area)
    assert v["status"] == "Not calibrated. Recalculation pending"
    assert v["recalculation_pending"] is True
    assert (v["primary"], v["label"]) == ("model", None)


def test_a_row_with_no_value_is_not_pending() -> None:
    v = view(row(sqft=None), area=_area(2))
    assert v["model"] is None
    assert v["status"] == "Calibrated with 3 quotes, 2026-12" and v["recalculation_pending"] is False


def test_the_factor_of_the_row_agrees_with_the_stored_factor_of_the_area() -> None:
    v = view(row(k_area=Decimal("1.0800")), area=_area(3, k_area=1.08))
    assert v["recalculation_pending"] is False
    assert v["quote_count"] == 0


# ------------------------------------------------------------------------------------------ no estimate


def test_no_estimate_row_gives_the_fallback_texts() -> None:
    v = view(None)
    assert v["state"] == "not_calculated" and v["model"] is None
    assert v["headline"] == "Insurance: no estimate available"
    assert v["redfin"]["text"] == "Redfin estimate: not available"
    assert v["flood"]["text"] == "Flood: not included in home insurance"
    assert v["earthquake"]["text"] == "Earthquake: not included. Quote required."
    assert v["status"] == "Not calibrated"


def test_a_lot_has_no_ho3_value() -> None:
    v = view(row(property_type="land"))
    assert v["state"] == "no_house" and v["model"] is None
    assert v["headline"] == "Insurance: no estimate available"


def test_no_square_feet_and_no_price_gives_no_value() -> None:
    v = view(row(c=0))
    assert v["state"] == "no_coverage_input" and v["model"] is None


# ------------------------------------------------------------------------------------------ detail


def test_detail_has_the_sources_the_scenario_the_factors_and_the_assumptions() -> None:
    v = view(row(year_built=1950, pool=True, roof_known=False, wildfire=True))
    d = v["detail"]
    names = " ".join(s["name"] for s in d["sources"])
    for part in ("NAIC 2023", "Utah 2025", "ICC 2026", "OpenFEMA", "Hazard layers"):
        assert part in names
    assert d["reference_scenario"].startswith("Taylorsville 84123")
    assert len(d["assumptions"]) == 5
    assert "Idaho: T = 1.15 is an unsourced estimate." in " ".join(d["assumptions"])
    keys = {f["key"]: f for f in d["factors"]}
    assert set(keys) == {"built_before_1960", "private_pool", "ut_wildfire", "roof_unknown"}
    assert keys["roof_unknown"]["applies_to"] == "high" and keys["roof_unknown"]["value"] == 1.15
    assert keys["built_before_1960"]["label"] == "Built before 1960"
    assert d["inputs"]["C"] == 450000 and d["inputs"]["column"] == "frame"
    assert any("HB 48" in n for n in d["notes"])


def test_source_urls_come_from_the_given_sources() -> None:
    sources = {"naic": "https://example.org/naic.pdf", "openfema": "https://example.org/fema"}
    d = view(row(), source_urls=sources)["detail"]
    by_key = {s["key"]: s["url"] for s in d["sources"]}
    assert by_key["naic"] == "https://example.org/naic.pdf"
    assert by_key["openfema"] == "https://example.org/fema"
    assert by_key["hazards"] is None


# ------------------------------------------------------------------------------------------ tax lines


def test_tax_view_with_both_lines() -> None:
    est = tax.TaxEstimate(status="ok", amount_usd=1860, formula="351,800 x 0.55 x 0.009611")
    raw = {
        "current_owner": {"label": "Tax paid by the current owner, 2025", "year": 2025, "amount": "1804.11"},
        "new_owner": est.as_dict(),
    }
    v = pcx.tax_view(raw, "49035")
    assert v["current_owner"]["text"] == "Tax paid by the current owner, 2025: 1,804 USD"
    assert v["new_owner"]["text"] == "Estimated tax for you (estimate): 1,860 USD"
    assert v["new_owner"]["amount_usd"] == 1860
    assert v["treasurer"] == {"name": "Salt Lake County Treasurer", "url": pcx.TREASURER_LINKS["49035"][1]}


def test_tax_view_with_no_history_and_no_rate() -> None:
    est = tax.TaxEstimate(status="rate_not_available", message=tax.RATE_NOT_AVAILABLE)
    v = pcx.tax_view({"current_owner": None, "new_owner": est.as_dict()}, "49049")
    assert v["current_owner"] == {"text": "Tax history: not available", "year": None, "amount": None}
    assert v["new_owner"]["text"] == "Estimated tax for you (estimate): rate not available"
    assert v["treasurer"]["name"] == "Utah County Treasurer"
    no_parcel = tax.TaxEstimate(status="no_parcel").as_dict()
    none = pcx.tax_view({"current_owner": None, "new_owner": no_parcel}, None)
    assert none["new_owner"]["text"] == "Estimated tax for you (estimate): not available"
    assert none["treasurer"] is None
