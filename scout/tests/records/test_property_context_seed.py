"""Tests of the PC-1 seed files and the seed builder (subsystem-property-context.md section 10, row PC-1)."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from scout.records import property_context_seed as seed

REPO_DIR = Path(__file__).resolve().parents[3]
RESEARCH_FILE = REPO_DIR / "docs" / "rebuild" / "research" / "home-insurance.md"
DESIGN_FILE = REPO_DIR / "docs" / "rebuild" / "design" / "subsystem-property-context.md"

# All dwelling coverage bands of NAIC Table 4 ("$149,999 and Under" to "$1,000,000 and Over").
TABLE_4_BANDS = [
    (0, 149_999),
    (150_000, 199_999),
    (200_000, 224_999),
    (225_000, 249_999),
    (250_000, 274_999),
    (275_000, 299_999),
    (300_000, 324_999),
    (325_000, 349_999),
    (350_000, 399_999),
    (400_000, 449_999),
    (450_000, 499_999),
    (500_000, 599_999),
    (600_000, 699_999),
    (700_000, 999_999),
    (1_000_000, None),
]
# Bands that research/home-insurance.md 5.1 left out. PC-1 adds them from the report.
ADDED_BANDS = {0, 150_000, 200_000, 225_000, 275_000, 325_000}
# Curve anchors of design section 6.3, step 2.
DESIGN_ANCHORS = [262_500, 312_500, 375_000, 425_000, 475_000, 550_000, 650_000, 850_000, 1_250_000]
# Report pages of Table 4: (printed page, PDF page).
PAGES = {"UT": (121, 124), "ID": (57, 60)}


@pytest.fixture(scope="module")
def ins() -> seed.InsuranceParams:
    return seed.load_insurance_params()


def _usd(text: str) -> int:
    return int(text.replace(",", "").strip())


def _research_rows() -> dict[str, tuple[int, int]]:
    """Parse the band table of research/home-insurance.md section 5.1. Return label to (UT, ID)."""
    text = RESEARCH_FILE.read_text(encoding="utf-8")
    start = text.index("HO-3 average premium, 2023, by dwelling coverage band (Table 4)")
    rows: dict[str, tuple[int, int]] = {}
    for line in text[start:].splitlines()[1:]:
        if not line.startswith("|"):
            if rows:
                break
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not re.match(r"^[0-9,]+", cells[1]):
            continue
        rows[cells[0]] = (_usd(cells[1]), _usd(cells[2]))
    return rows


def _band_of(label: str) -> tuple[int, int | None]:
    m = re.match(r"^([0-9,]+) to ([0-9,]+)$", label)
    if m:
        return _usd(m.group(1)), _usd(m.group(2))
    m = re.match(r"^([0-9,]+) and over$", label)
    assert m, f"Unknown band label: {label}"
    return _usd(m.group(1)), None


def test_seed_file_is_up_to_date() -> None:
    assert seed.SEED_FILE.read_text(encoding="utf-8") == seed.current_seed_sql(), (
        "Run: cd scout && uv run python -m scout.records.property_context_seed"
    )


@pytest.mark.parametrize("state", ["UT", "ID"])
def test_seed_has_every_table_4_band(ins: seed.InsuranceParams, state: str) -> None:
    bands = ins.bands_of(state)
    assert [(b.band_low, b.band_high) for b in bands] == TABLE_4_BANDS
    # The bands below 250,000 USD and the two bands between 250,000 and 350,000 USD that 5.1 left out.
    assert {b.band_low for b in bands if not b.in_research} == ADDED_BANDS
    for b in bands:
        assert (b.page_printed, b.page_pdf) == PAGES[state], "Each row records the table page."
        assert b.avg_premium > 0 and b.exposure > 0


def test_research_rows_agree_with_the_seed(ins: seed.InsuranceParams) -> None:
    rows = _research_rows()
    assert "All HO-3 policies" in rows
    all_ut, all_id = rows.pop("All HO-3 policies")
    assert ins.all_policies_avg == {"UT": all_ut, "ID": all_id}
    assert len(rows) == 9, f"Expected the 9 band rows of 5.1, got {sorted(rows)}."
    by_key = {(b.state, b.band_low, b.band_high): b for b in ins.bands}
    research_keys = set()
    for label, (ut, idaho) in rows.items():
        low, high = _band_of(label)
        assert by_key[("UT", low, high)].avg_premium == ut, label
        assert by_key[("ID", low, high)].avg_premium == idaho, label
        research_keys.add(low)
    for b in ins.bands:
        assert b.in_research == (b.band_low in research_keys), (b.state, b.band_low)


@pytest.mark.parametrize("state", ["UT", "ID"])
def test_anchors_of_the_research_bands_match_the_design(ins: seed.InsuranceParams, state: str) -> None:
    anchors = [b.anchor for b in ins.bands_of(state) if b.in_research]
    assert anchors == DESIGN_ANCHORS
    text = DESIGN_FILE.read_text(encoding="utf-8")
    assert "262,500 / 312,500 / 375,000 / 425,000 / 475,000 / 550,000 / 650,000 / 850,000 / 1,250,000" in text


@pytest.mark.parametrize("state", ["UT", "ID"])
def test_added_anchors_are_band_midpoints(ins: seed.InsuranceParams, state: str) -> None:
    for b in ins.bands_of(state):
        if b.band_low == 0:
            assert b.anchor is None, "The open bottom band gives no anchor."
        elif b.band_high is not None:
            assert b.anchor == (b.band_low + b.band_high + 1) // 2


def test_taylorsville_values_of_section_6_2(ins: seed.InsuranceParams) -> None:
    want = {
        "ut_taylorsville_brick_p25": 939,
        "ut_taylorsville_brick_median": 1382,
        "ut_taylorsville_brick_p75": 3057,
        "ut_taylorsville_frame_p25": 956,
        "ut_taylorsville_frame_median": 1488,
        "ut_taylorsville_frame_p75": 2652,
        "ut_reference_dwelling": 450_000,
    }
    for key, value in want.items():
        assert ins.param(key) == value, key
    sql = seed.SEED_FILE.read_text(encoding="utf-8")
    for key, value in want.items():
        assert f"'{key}', {value}," in sql, key


def test_model_constants_of_section_6_3(ins: seed.InsuranceParams) -> None:
    want = {
        "icc_cost_per_sqft": Decimal("175.92"),
        "k_region": Decimal("1.0"),
        "price_share_for_coverage": Decimal("0.75"),
        "frame_mid_ratio": Decimal("1.02"),
        "id_trend": Decimal("1.15"),
        "id_low_factor": Decimal("0.80"),
        "id_high_factor": Decimal("1.35"),
        "factor_built_before_1960": Decimal("1.10"),
        "factor_built_after_2015": Decimal("0.90"),
        "factor_private_pool": Decimal("1.05"),
        "factor_ut_wildfire": Decimal("1.25"),
        "factor_id_wildfire": Decimal("1.15"),
        "factor_roof_unknown_high": Decimal("1.15"),
    }
    for key, value in want.items():
        assert ins.param(key) == value, key
    for p in ins.params:
        assert p.basis != "source" or p.source_url, p.key


def test_flood_quartiles_of_section_6_3(ins: seed.InsuranceParams) -> None:
    got = {(f.county_fips, f.zone_group): (f.policies, f.p25, f.median, f.p75) for f in ins.flood_costs}
    assert got == {
        ("49035", "A"): (211, 540, 723, 957),
        ("49035", "XBC"): (378, 397, 486, 687),
        ("49049", "A"): (200, 609, 783, 983),
        ("49049", "XBC"): (218, 466, 746, 1010),
        ("16001", "A"): (695, 762, 1082, 1324),
        ("16001", "XBC"): (498, 774, 1083, 1270),
    }


def test_tax_rules() -> None:
    rules = {r.state: r for r in seed.load_tax_rules()}
    assert rules["UT"].year == rules["ID"].year == 2026
    assert rules["UT"].residential_taxable_share == Decimal("0.55")
    assert rules["ID"].exemption_percent == Decimal("0.50")
    assert rules["ID"].exemption_cap == 125_000
    # PC-11 verified the Idaho values for 2026 on the state page and in Idaho Code 63-602G (2026-11-15).
    assert rules["ID"].verified is True and rules["ID"].verified_on == date(2026, 11, 15)


def test_permit_portals_cover_the_cities_of_section_4_1() -> None:
    rows = seed.load_permit_portals()
    cities = {r["city"] for r in rows}
    for city in [
        "Salt Lake City",
        "West Valley City",
        "West Jordan",
        "Sandy",
        "South Jordan",
        "Draper",
        "Riverton",
        "Murray",
        "Taylorsville",
        "Lehi",
        "Herriman",
        "Millcreek",
        "Cottonwood Heights",
        "Holladay",
        "Midvale",
        "South Salt Lake",
        "Bluffdale",
        "Boise",
        "Meridian",
        "Eagle",
        "Star",
        "Kuna",
        "Garden City",
        "Unincorporated Ada County",
    ]:
        assert city in cities, city
    for r in rows:
        assert r["verified"] == "false" or r["portal_url"] or r["status"] == "not_found", r["city"]


# Checks of the readers ------------------------------------------------------------------------------------


def _write(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_a_gap_between_bands_is_refused(tmp_path: Path) -> None:
    text = seed.INSURANCE_FILE.read_text(encoding="utf-8").replace(
        "{band_low: 275000, band_high: 299999, avg_premium: 871",
        "{band_low: 276000, band_high: 299999, avg_premium: 871",
    )
    with pytest.raises(seed.SeedError, match="contiguous"):
        seed.load_insurance_params(_write(tmp_path, "ins.yaml", text))


def test_a_source_value_with_no_url_is_refused(tmp_path: Path) -> None:
    text = seed.INSURANCE_FILE.read_text(encoding="utf-8").replace(
        "    basis: source\n    source_url: https://www.hermiston.gov",
        "    basis: source\n    x_url: https://x",
        1,
    )
    with pytest.raises(seed.SeedError, match="source_url"):
        seed.load_insurance_params(_write(tmp_path, "ins.yaml", text))


def test_a_verified_rule_needs_a_date(tmp_path: Path) -> None:
    text = seed.TAX_RULES_FILE.read_text(encoding="utf-8").replace("    verified_on: 2026-11-14\n", "")
    with pytest.raises(seed.SeedError, match="verified_on"):
        seed.load_tax_rules(_write(tmp_path, "rules.yaml", text))


@pytest.mark.parametrize(
    "line",
    [
        "Provo,UT,49035,http://x.example,,false,found,plain http",
        "Provo,UT,16001,,,false,to_research,wrong county",
        "Provo,UT,49035,,,true,to_research,verified with no URL",
        "Provo,UT,49035,https://x.example,,maybe,found,bad verified value",
        "Provo,UT,49035,https://x.example,,false,Found!,bad status",
    ],
)
def test_bad_portal_rows_are_refused(tmp_path: Path, line: str) -> None:
    text = ",".join(seed.PORTAL_COLUMNS) + "\n" + line + "\n"
    with pytest.raises(seed.SeedError):
        seed.load_permit_portals(_write(tmp_path, "portals.csv", text))


def test_sql_literals_escape_quotes() -> None:
    assert seed._lit("O'Neil") == "'O''Neil'"
    assert seed._lit(None) == "NULL"
    assert seed._lit(True) == "true"
    assert seed._lit(Decimal("0.55")) == "0.55"


def _k_region_upsert(ins: seed.InsuranceParams) -> str:
    p = next(p for p in ins.params if p.key == "k_region")
    return seed._upsert(
        "ref.insurance_param",
        ["version", "key", "value", "unit", "basis", "source_url", "note"],
        [[ins.version, p.key, p.value, p.unit, p.basis, p.source_url, p.note]],
        ["version", "key"],
    )


def test_a_changed_row_gets_a_new_load_time(ins: seed.InsuranceParams) -> None:
    # The stale query of PC-7 compares computed_at with max(loaded_at).
    sql = _k_region_upsert(ins)
    set_part, where_part = sql.split("DO UPDATE SET\n")[1].split("\nWHERE ")
    assert set_part.endswith(",\n  loaded_at = now()")
    # A load with no change must write nothing. So loaded_at is not in the change test.
    assert "loaded_at" not in where_part
    assert "loaded_at" not in sql.split("ON CONFLICT")[0]


def test_each_seed_statement_sets_the_load_time() -> None:
    text = seed.current_seed_sql()
    assert text.count("DO UPDATE SET") == 4
    assert text.count("  loaded_at = now()\nWHERE ") == 4


def test_the_database_check_runs_the_generated_statement(ins: seed.InsuranceParams) -> None:
    # scout/db/tests/pc_1_checks.sql has a copy of one generated statement. The copy must not go stale.
    checks = (seed.PROJECT_DIR / "db" / "tests" / "pc_1_checks.sql").read_text(encoding="utf-8")
    assert _k_region_upsert(ins) in checks
