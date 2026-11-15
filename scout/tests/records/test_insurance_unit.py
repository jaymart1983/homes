"""Unit tests of the insurance model and the flood line (work package PC-7).

Acceptance checks (subsystem-property-context.md section 10, row PC-7):
- The tests use a fixture with the band rows of research/home-insurance.md 5.1 only.
- Roof age known, no other factors: each row of the check table in design section 6.3 gives its
  low, mid and high (plus or minus 1 USD).
- Utah brick, C = 450,000, roof age unknown: high 3,516.
- A Lehi listing with no floodInfo gets the Utah County row.

The floodInfo batch rules (zone A or V or a saved listing, daily batch, cap of 200) have their unit tests in
tests/connectors/test_realtyapi_floodinfo_unit.py and their database tests in
tests/egress/test_pc7_floodinfo_db.py.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from scout.records import insurance as ins
from scout.records.property_context_seed import load_insurance_params

SEED = load_insurance_params()
# The fixture of the acceptance checks: the band rows of research/home-insurance.md 5.1 only.
RESEARCH = ins.ModelParams.from_seed(SEED, research_only=True)
# The production constants: each NAIC band of the PC-1 seed.
FULL = ins.ModelParams.from_seed(SEED)

ICC = Decimal("175.92")


def at_coverage(params: ins.ModelParams) -> ins.ModelParams:
    """Return a copy of the constants with icc_cost_per_sqft = 1, so sqft = C."""
    values = dict(params.values)
    values["icc_cost_per_sqft"] = Decimal(1)
    return ins.ModelParams(params.version, params.anchors, values, params.flood_costs)


C_MODEL = at_coverage(RESEARCH)


def house(c: int, county: str = "49035", **kw: object) -> ins.HouseInputs:
    values: dict[str, object] = {"county_fips": county, "sqft": c, "roof_known": True}
    values.update(kw)
    return ins.HouseInputs(**values)  # type: ignore[arg-type]


def ho3(est: ins.Estimate) -> tuple[int | None, int | None, int | None]:
    return est.ho3_low, est.ho3_mid, est.ho3_high


def close(got: tuple[int | None, ...], want: tuple[int, ...]) -> bool:
    return all(g is not None and abs(g - w) <= 1 for g, w in zip(got, want, strict=True))


# ------------------------------------------------------------------------------------------ fixture


def test_the_fixture_has_only_the_research_bands() -> None:
    xs = [int(a.x) for a in RESEARCH.anchors["UT"]]
    assert xs == [262_500, 312_500, 375_000, 425_000, 475_000, 550_000, 650_000, 850_000, 1_250_000]
    assert [int(a.x) for a in RESEARCH.anchors["ID"]] == xs
    # The full seed has more bands below 250,000 USD and between 250,000 and 350,000 USD.
    assert len(FULL.anchors["UT"]) > len(RESEARCH.anchors["UT"])


# ------------------------------------------------------------------------------------------ check table


@pytest.mark.parametrize(
    ("case", "c", "county", "construction", "n", "want"),
    [
        ("Utah, C = 450,000, brick", 450_000, "49035", "brick", Decimal("1019.5"), (939, 1382, 3057)),
        ("Utah, C = 450,000, frame", 450_000, "49035", "frame", Decimal("1019.5"), (956, 1410, 2652)),
        ("Utah, C = 600,000, brick", 600_000, "49035", "brick", Decimal("1211.0"), (1115, 1642, 3631)),
        ("Utah, C = 211,104, brick", 211_104, "49035", "brick", Decimal("853.0"), (786, 1156, 2558)),
        ("Idaho, C = 450,000, brick", 450_000, "16001", "brick", Decimal("1137.5"), (1046, 1308, 1766)),
    ],
)
def test_each_row_of_the_check_table(
    case: str, c: int, county: str, construction: str, n: Decimal, want: tuple[int, int, int]
) -> None:
    est = ins.estimate(house(c, county, construction=construction), C_MODEL)
    assert close(ho3(est), want), (case, ho3(est))
    assert Decimal(str(est.inputs["N"])) == n
    assert est.inputs["factors"] == []


def test_the_s_values_of_the_check_table() -> None:
    s = {
        c: ins.estimate(house(c, construction="brick"), C_MODEL).inputs["S"]
        for c in (450_000, 600_000, 211_104)
    }
    assert s == {450_000: 1.0, 600_000: 1.1878, 211_104: 0.8367}


def test_utah_brick_450000_with_roof_age_unknown_gives_high_3516() -> None:
    est = ins.estimate(house(450_000, construction="brick", roof_known=False), C_MODEL)
    assert est.ho3_high == 3516
    assert (est.ho3_low, est.ho3_mid) == (939, 1382)
    assert est.inputs["factors"] == [{"key": "roof_unknown", "value": 1.15, "applies_to": "high"}]


def test_the_test_listing_c_comes_from_1200_sqft() -> None:
    est = ins.estimate(house(1200, construction="brick"), RESEARCH)
    assert est.inputs["C"] == float(Decimal(1200) * ICC) == 211_104.0
    assert close(ho3(est), (786, 1156, 2558))


def test_unknown_construction_uses_the_frame_column() -> None:
    est = ins.estimate(house(450_000), C_MODEL)
    assert ho3(est) == (956, 1410, 2652)
    assert est.inputs["construction"] == "frame" and est.inputs["construction_basis"] == "default"


def test_idaho_frame_multiplies_low_mid_and_high_by_1_02() -> None:
    brick = ins.estimate(house(450_000, "16001", construction="brick"), C_MODEL).inputs["exact"]
    frame = ins.estimate(house(450_000, "16001"), C_MODEL).inputs["exact"]
    for key in ("low", "mid", "high"):
        assert frame[key] == pytest.approx(brick[key] * 1.02, abs=0.001)


# ------------------------------------------------------------------------------------------ curve


def test_the_curve_is_flat_below_the_lowest_anchor() -> None:
    anchors = RESEARCH.anchors["UT"]
    assert ins.naic_curve(Decimal(100_000), anchors) == Decimal(853)
    assert ins.naic_curve(Decimal(262_500), anchors) == Decimal(853)


def test_the_curve_is_linear_above_the_top_anchor() -> None:
    anchors = RESEARCH.anchors["UT"]
    assert ins.naic_curve(Decimal(1_250_000), anchors) == Decimal(2594)
    assert ins.naic_curve(Decimal(2_500_000), anchors) == Decimal(2594) * 2


def test_the_full_seed_uses_the_lower_bands() -> None:
    # The full seed has the bands 150,000 to 199,999 (anchor 175,000, 730 USD) and 200,000 to 224,999
    # (anchor 212,500, 795 USD). C = 211,104 is between them.
    n = ins.naic_curve(Decimal(211_104), FULL.anchors["UT"])
    assert n == Decimal(730) + Decimal(65) * Decimal(36_104) / Decimal(37_500)


def test_a_model_with_a_missing_constant_is_refused() -> None:
    values = dict(RESEARCH.values)
    del values["id_trend"]
    with pytest.raises(ins.InsuranceModelError, match="id_trend"):
        ins.ModelParams("2026.1", RESEARCH.anchors, values)


def test_a_model_with_no_idaho_anchor_is_refused() -> None:
    with pytest.raises(ins.InsuranceModelError, match="ID"):
        ins.ModelParams("2026.1", {"UT": RESEARCH.anchors["UT"]}, RESEARCH.values)


# ------------------------------------------------------------------------------------------ coverage


def test_the_price_gives_c_only_when_the_square_feet_are_missing() -> None:
    c, basis = ins.dwelling_coverage(None, 600_000, RESEARCH) or (None, None)
    assert (c, basis) == (Decimal("450000.00"), "price")
    c, basis = ins.dwelling_coverage(2000, 600_000, RESEARCH) or (None, None)
    assert basis == "sqft" and c == Decimal(2000) * ICC
    est = ins.estimate(
        ins.HouseInputs("49035", price=600_000, construction="brick", roof_known=True), RESEARCH
    )
    assert ho3(est) == (939, 1382, 3057)
    assert "No square feet" in est.inputs["notes"][0]


def test_no_square_feet_and_no_price_gives_no_ho3_values() -> None:
    est = ins.estimate(ins.HouseInputs("49035"), RESEARCH)
    assert ho3(est) == (None, None, None)
    assert est.inputs["status"] == "no_coverage_input"
    assert est.earthquake_note.startswith("Earthquake: not included. Quote required.")


def test_a_lot_gets_no_ho3_values() -> None:
    est = ins.estimate(house(450_000, property_type="land"), C_MODEL)
    assert ho3(est) == (None, None, None) and est.inputs["status"] == "no_house"


# ------------------------------------------------------------------------------------------ factors


def test_each_house_factor_applies_to_low_mid_and_high() -> None:
    base = ins.estimate(house(450_000, construction="brick"), C_MODEL).inputs["exact"]
    cases = {
        "built_before_1960": ({"year_built": 1952}, 1.10),
        "built_after_2015": ({"year_built": 2020}, 0.90),
        "private_pool": ({"pool": True}, 1.05),
        "ut_wildfire": ({"wildfire": True}, 1.25),
    }
    for key, (kw, factor) in cases.items():
        est = ins.estimate(house(450_000, construction="brick", **kw), C_MODEL)
        assert [f["key"] for f in est.inputs["factors"]] == [key]
        for part in ("low", "mid", "high"):
            assert est.inputs["exact"][part] == pytest.approx(base[part] * factor, abs=0.001)


def test_the_year_limits_are_exclusive() -> None:
    for year in (1960, 2015):
        est = ins.estimate(house(450_000, construction="brick", year_built=year), C_MODEL)
        assert est.inputs["factors"] == []


def test_the_utah_wildfire_factor_adds_the_hb48_note() -> None:
    est = ins.estimate(house(450_000, construction="brick", wildfire=True), C_MODEL)
    assert ins.HB48_NOTE in est.inputs["notes"]


def test_the_idaho_wildfire_factor_is_1_15() -> None:
    base = ins.estimate(house(450_000, "16001", construction="brick"), C_MODEL).inputs["exact"]
    est = ins.estimate(house(450_000, "16001", construction="brick", wildfire=True), C_MODEL)
    assert est.inputs["factors"] == [{"key": "id_wildfire", "value": 1.15, "applies_to": "all"}]
    assert est.inputs["exact"]["mid"] == pytest.approx(base["mid"] * 1.15, abs=0.001)
    assert "Idaho: T = 1.15 is an unsourced estimate." in est.inputs["notes"]


def test_k_area_multiplies_each_value_and_marks_the_row_calibrated() -> None:
    est = ins.estimate(house(450_000, construction="brick", k_area=Decimal("1.2")), C_MODEL)
    assert ho3(est) == (1127, 1658, 3668)
    assert est.calibrated and est.k_area == Decimal("1.2")
    plain = ins.estimate(house(450_000, construction="brick"), C_MODEL)
    assert not plain.calibrated and plain.k_area is None


def test_the_factors_combine() -> None:
    est = ins.estimate(
        house(450_000, construction="brick", year_built=1950, pool=True, roof_known=False), C_MODEL
    )
    f = Decimal("1.10") * Decimal("1.05")
    assert ho3(est) == (
        ins.usd(939 * f),
        ins.usd(1382 * f),
        ins.usd(3057 * f * Decimal("1.15")),
    )


# ------------------------------------------------------------------------------------------ flood line


def test_a_lehi_listing_with_no_floodinfo_gets_the_utah_county_row() -> None:
    zone_x = ins.estimate(house(450_000, "49049", flood_zone="X"), FULL)
    assert (zone_x.flood.low, zone_x.flood.mid, zone_x.flood.high) == (466, 746, 1010)
    assert zone_x.flood.source == "openfema" and not zone_x.flood.required
    zone_a = ins.estimate(house(450_000, "49049", flood_zone="AE"), FULL)
    assert (zone_a.flood.low, zone_a.flood.mid, zone_a.flood.high) == (609, 783, 983)
    assert zone_a.flood.required
    row = zone_a.row(7)
    assert (row["flood_low"], row["flood_mid"], row["flood_high"], row["flood_source"]) == (
        609,
        783,
        983,
        "openfema",
    )


def test_floodinfo_low_and_high_win_over_the_openfema_row() -> None:
    info = ins.FloodInfo(flood_factor=1, low_price=507, high_price=1088, providers=5)
    est = ins.estimate(house(450_000, flood_zone="X", flood_info=info), FULL)
    assert (est.flood.low, est.flood.mid, est.flood.high, est.flood.source) == (507, None, 1088, "floodinfo")
    assert est.inputs["flood_factor"] == 1


def test_floodinfo_with_no_price_uses_the_openfema_row() -> None:
    info = ins.FloodInfo(flood_factor=2, low_price=None, high_price=None)
    est = ins.estimate(house(450_000, flood_zone="X", flood_info=info), FULL)
    assert (est.flood.low, est.flood.mid, est.flood.high, est.flood.source) == (397, 486, 687, "openfema")


def test_an_unknown_zone_gives_no_openfema_row() -> None:
    est = ins.estimate(house(450_000, flood_zone="unknown"), FULL)
    assert est.flood == ins.FloodLine()
    assert est.row(1)["flood_source"] is None


@pytest.mark.parametrize(
    ("zone", "group"),
    [
        ("A", "A"), ("AE", "A"), ("AO", "A"), ("AH", "A"), ("A99", "A"), ("VE", "A"), ("V", "A"),
        ("X", "XBC"), ("B", "XBC"), ("C", "XBC"), (" x ", "XBC"),
        ("D", None), ("unknown", None), ("AREA NOT INCLUDED", None), ("OPEN WATER", None), (None, None),
    ],
)  # fmt: skip
def test_zone_group(zone: str | None, group: str | None) -> None:
    assert ins.zone_group(zone) == group


def test_the_sfha_flag_marks_the_flood_line_required() -> None:
    line = ins.flood_line("49035", "X", True, None, FULL.flood_costs)
    assert line.required and line.zone_group == "XBC"


def test_ada_rows() -> None:
    est = ins.estimate(house(450_000, "16001", flood_zone="AE"), FULL)
    assert (est.flood.low, est.flood.mid, est.flood.high) == (762, 1082, 1324)


# ------------------------------------------------------------------------------------------ earthquake


def test_the_earthquake_line() -> None:
    utah = ins.estimate(house(450_000, liquefaction_class="H", fault_rupture_zone=False), FULL)
    assert utah.earthquake_note == (
        "Earthquake: not included. Quote required. Liquefaction class: H. Fault rupture zone: no."
    )
    unknown = ins.estimate(house(450_000), FULL)
    assert "Liquefaction class: not known. Fault rupture zone: not known." in unknown.earthquake_note
    idaho = ins.estimate(house(450_000, "16001"), FULL)
    assert "No liquefaction or fault rupture data for Idaho." in idaho.earthquake_note


# ------------------------------------------------------------------------------------------ inputs


@pytest.mark.parametrize(
    ("texts", "want"),
    [
        (["Brick"], "brick"),
        (["BRICK"], "brick"),
        (["Masonry"], "brick"),
        (["Brick", "Vinyl Siding"], "brick"),
        (["Frame"], "frame"),
        (["Wood Frame", "Brick"], "frame"),
        (["Stucco"], None),
        (["Vinyl Siding"], None),
        ([], None),
        ([None, "  "], None),
    ],
)
def test_classify_construction(texts: list[str | None], want: str | None) -> None:
    assert ins.classify_construction(texts) == want


@pytest.mark.parametrize(
    ("texts", "want"),
    [
        (["New Roof 2022"], True),
        (["Roof replaced"], True),
        (["Asphalt Shingle", "Roof Age: 2019"], True),
        (["Asphalt Shingle"], False),
        (["Newport"], False),
        ([], False),
    ],
)
def test_roof_age_known(texts: list[str], want: bool) -> None:
    assert ins.roof_age_known(texts) is want


@pytest.mark.parametrize(
    ("parcel", "state", "county", "want"),
    [
        ("49049", "UT", "Salt Lake", "49049"),
        (None, "UT", "Salt Lake", "49035"),
        (None, "UT", "Utah", "49049"),
        (None, "UT", "Utah County", "49049"),
        (None, "ID", "Ada", "16001"),
        (None, "ID", "Canyon", None),
        (None, None, "Ada", None),
        ("99999", "UT", None, None),
    ],
)
def test_county_of(parcel: str | None, state: str | None, county: str | None, want: str | None) -> None:
    assert ins.county_of(parcel, state, county) == want


def test_k_area_setting_ignores_bad_values() -> None:
    got = ins.k_area_of_setting({"49035": 1.08, "49049": "0.95", "16001": True, "99999": 1.0, "x": "bad"})
    assert got == {"49035": Decimal("1.08"), "49049": Decimal("0.95")}
    assert ins.k_area_of_setting({"49035": 50}) == {}
    assert ins.k_area_of_setting(None) == {}


# ------------------------------------------------------------------------------------------ floodInfo payload


def test_parse_flood_info_reads_the_research_fields() -> None:
    data = {
        "fsid": 123,
        "floodFactor": 1,
        "femaZones": ["X (unshaded)"],
        "lowInsurancePrice": 507,
        "highInsurancePrice": 1088,
        "numberOfProviders": 5,
        "ffLink": "https://firststreet.org/property/123",
    }
    info = ins.parse_flood_info(data)
    assert info == ins.FloodInfo(1, 507, 1088, 5, ("X (unshaded)",))
    assert info.has_price


def test_parse_flood_info_refuses_bad_types() -> None:
    with pytest.raises(ins.FloodInfoError):
        ins.parse_flood_info({"floodFactor": "high"})
    with pytest.raises(ins.FloodInfoError):
        ins.parse_flood_info({"floodFactor": 11})
    with pytest.raises(ins.FloodInfoError):
        ins.parse_flood_info([])


def test_a_reversed_price_range_is_not_used() -> None:
    info = ins.parse_flood_info({"lowInsurancePrice": 900, "highInsurancePrice": 100})
    assert not info.has_price


def test_flood_info_of_raw() -> None:
    assert ins.flood_info_of_raw({"query": {}, "error": "http_404"}) is None
    assert ins.flood_info_of_raw({"data": {"floodFactor": "x"}}) is None
    assert ins.flood_info_of_raw({"data": {"floodFactor": 3}}) == ins.FloodInfo(flood_factor=3)


# ------------------------------------------------------------------------------------------ row inputs


def _row(**kw: object) -> tuple[object, ...]:
    base: dict[str, object] = {
        "id": 1, "state": "UT", "county": "Utah", "sqft": 2000, "price": 500_000, "year": 2010,
        "ptype": "single_family",
        "p_fips": None, "p_sqft": None, "p_year": None, "p_cons": None,
        "zone": "X", "sfha": False, "wui": None, "liq": None, "rupture": None, "nri": None,
        "redfin": None, "detail": None, "flood": None,
    }  # fmt: skip
    base.update(kw)
    return tuple(base.values())


def test_inputs_of_row_uses_the_lehi_construction_first() -> None:
    item = ins.inputs_of_row(_row(p_fips="49049", p_cons="BRICK"), {})
    assert item.inputs is not None
    assert item.inputs.construction == "brick" and item.inputs.construction_basis == "parcel"
    assert item.inputs.county_fips == "49049"


def test_inputs_of_row_has_no_county_for_an_unknown_county() -> None:
    item = ins.inputs_of_row(_row(state="ID", county="Canyon"), {})
    assert item.inputs is None and item.reason == "county_not_known"


def test_inputs_of_row_idaho_wildfire_rule() -> None:
    high = ins.inputs_of_row(_row(state="ID", county="Ada", nri="Relatively High"), {})
    low = ins.inputs_of_row(_row(state="ID", county="Ada", nri="Relatively Low", wui=False), {})
    none = ins.inputs_of_row(_row(state="ID", county="Ada"), {})
    assert high.inputs and high.inputs.wildfire is True
    assert low.inputs and low.inputs.wildfire is False
    assert none.inputs and none.inputs.wildfire is None


def test_inputs_of_row_reads_the_floodinfo_record_and_k_area() -> None:
    item = ins.inputs_of_row(
        _row(flood={"data": {"lowInsurancePrice": 507, "highInsurancePrice": 1088}}),
        {"49049": Decimal("1.1")},
    )
    assert item.inputs is not None
    assert item.inputs.flood_info == ins.FloodInfo(low_price=507, high_price=1088)
    assert item.inputs.k_area == Decimal("1.1")


def test_inputs_of_row_falls_back_to_the_parcel_values() -> None:
    item = ins.inputs_of_row(_row(sqft=None, year=None, p_fips="49035", p_sqft=1200, p_year=1952), {})
    assert item.inputs is not None
    assert (item.inputs.sqft, item.inputs.year_built, item.inputs.county_fips) == (1200, 1952, "49035")
