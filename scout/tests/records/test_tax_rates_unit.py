"""Unit tests of the tax-rate file reader and the district-code format map (work package PC-11).

Source: subsystem-property-context.md sections 5.2 to 5.4 and the PC-11 row of section 10.
The tests need no database and no network.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from scout.records import tax_rates as tr

FIXTURES = Path(__file__).resolve().parent / "fixtures"
UT_FILE = FIXTURES / "tax_rates_ut_fixture.csv"
ID_FILE = FIXTURES / "tax_rates_id_fixture.csv"
UT_URL = "https://files.tax.utah.gov/propertytax/tax-rates/area-rates/taxarearates2025.pdf"
ID_URL = "https://tax.idaho.gov/example-levy-file"


# Format map --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("county", "raw", "expected"),
    [
        # Ada CODEAREA has trailing spaces (critic live check, parcel-gis.md 13 item 7).
        ("16001", "01-6  ", "1-6"),
        ("16001", "01-6", "1-6"),
        ("16001", "001-6", "1-6"),
        ("16001", "1-6", "1-6"),
        ("16001", " 001-0006 ", "1-6"),
        ("16001", "2-12", "2-12"),
        ("16001", "0-0", "0-0"),
        # Lehi LIR TAX_DISTRICT is 10. Utah County names the tax area "010 - LEHI CITY".
        ("49049", "10", "10"),
        ("49049", "010", "10"),
        ("49049", "010 - LEHI CITY", "10"),
        ("49049", "  010  ", "10"),
        ("49049", "000", "0"),
        # SLCo tax_dist has a letter suffix.
        ("49035", "01V", "1V"),
        ("49035", "13", "13"),
        ("49035", "21g", "21G"),
    ],
)
def test_normalize_district(county: str, raw: str, expected: str) -> None:
    assert tr.normalize_district(county, raw) == expected


@pytest.mark.parametrize("raw", [None, "", "   ", "#$%", "01/6", "A" * 40])
def test_normalize_district_gives_none_for_unusable_codes(raw: str | None) -> None:
    assert tr.normalize_district("16001", raw) is None


def test_normalize_district_accepts_an_integer() -> None:
    assert tr.normalize_district("49049", 10) == "10"


def test_normalize_district_refuses_an_unknown_county() -> None:
    with pytest.raises(tr.TaxRateError, match="county"):
        tr.normalize_district("16027", "001-0")


def test_same_function_for_parcel_and_file() -> None:
    """The join works only when both sides use one normalizer."""
    assert tr.normalize_district("16001", "01-6  ") == tr.normalize_district("16001", "001-6")
    assert tr.normalize_district("49049", "10") == tr.normalize_district("49049", "010 - LEHI CITY")


# Rate parser -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "unit", "expected"),
    [
        ("0.009611", "fraction", Decimal("0.009611")),
        (".009611", "fraction", Decimal("0.009611")),
        ("0.9611", "percent", Decimal("0.009611")),
        ("0.9876543", "percent", Decimal("0.009876543")),
        ("0.123456789012", "percent", Decimal("0.0012345679")),
        ("0.001", "fraction", Decimal("0.001")),
        ("0.1", "percent", Decimal("0.001")),
    ],
)
def test_parse_rate(raw: str, unit: str, expected: Decimal) -> None:
    assert tr.parse_rate(raw, unit) == expected


@pytest.mark.parametrize(
    ("raw", "unit", "message"),
    [
        ("abc", "fraction", "not a number"),
        ("0,0096", "fraction", "not a number"),
        ("0.96", "fraction", "rate unit"),
        ("12", "percent", "rate unit"),
        # A fraction value with the unit percent is 100 times too small.
        ("0.009611", "percent", "0.001 or more. Check the rate unit"),
        ("0.010120", "percent", "0.001 or more. Check the rate unit"),
        ("0.0104", "percent", "0.001 or more. Check the rate unit"),
        ("0.0009", "fraction", "0.001 or more. Check the rate unit"),
        ("0.00000000001", "fraction", "0.001 or more. Check the rate unit"),
        ("0", "fraction", "more than 0"),
        ("-0.01", "fraction", "more than 0"),
        ("NaN", "fraction", "not a number"),
        ("Infinity", "fraction", "not a number"),
    ],
)
def test_parse_rate_errors(raw: str, unit: str, message: str) -> None:
    with pytest.raises(tr.TaxRateError, match=message):
        tr.parse_rate(raw, unit)


def test_parse_rate_refuses_an_unknown_unit() -> None:
    with pytest.raises(tr.TaxRateError, match="unit"):
        tr.parse_rate("0.01", "mills")


# File reader -------------------------------------------------------------------------------------------


def test_read_utah_fixture() -> None:
    table = tr.read_rate_file(UT_FILE, state="UT", year=2025, source_url=UT_URL)
    by_key = {(r.county_fips, r.district_code): r for r in table.rows}
    assert set(by_key) == {("49049", "10"), ("49049", "11"), ("49049", "130"), ("49035", "1V")}
    lehi = by_key[("49049", "10")]
    assert lehi.rate == Decimal("0.010120")
    assert lehi.district_code_raw == "010"
    assert lehi.state == "UT" and lehi.year == 2025 and lehi.source_url == UT_URL
    # Two raw forms of tax area 010 give one row, because the rates are equal.
    assert table.duplicates == 1
    # Davis County is not an area of the rebuild. Tax area 099 has no rate.
    assert {s.reason for s in table.skipped} == {"county_not_in_scope", "no_rate"}
    assert len(table.skipped) == 2


def test_read_idaho_fixture_in_percent() -> None:
    table = tr.read_rate_file(ID_FILE, state="ID", year=2026, source_url=ID_URL, rate_unit="percent")
    by_code = {r.district_code: r for r in table.rows}
    assert set(by_code) == {"1-6", "1-0", "2-12"}
    assert by_code["1-6"].rate == Decimal("0.009876543")
    assert by_code["1-6"].district_code_raw == "001-6"
    # County 16027 (Canyon) is outside the rebuild.
    assert [s.reason for s in table.skipped] == ["county_not_in_scope"]


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "rates.csv"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_code_collision_with_two_rates_is_an_error(tmp_path: Path) -> None:
    path = _write(tmp_path, "county_fips,district_code,rate\n16001,01-6,0.010\n16001,001-6,0.011\n")
    with pytest.raises(tr.TaxRateError, match="two rates"):
        tr.read_rate_file(path, state="ID", year=2026, source_url=ID_URL)


def test_a_county_of_the_other_state_is_an_error(tmp_path: Path) -> None:
    path = _write(tmp_path, "county_fips,district_code,rate\n16001,01-6,0.010\n")
    with pytest.raises(tr.TaxRateError, match="state UT"):
        tr.read_rate_file(path, state="UT", year=2026, source_url=UT_URL)


def test_each_error_of_the_file_is_listed(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "county,district_code,rate\nUtah,010,abc\nUtah,%%,0.01\nUtah,011,0.5\nNowhere,1,0.01\n",
    )
    with pytest.raises(tr.TaxRateError) as caught:
        tr.read_rate_file(path, state="UT", year=2025, source_url=UT_URL)
    text = str(caught.value)
    assert "line 2" in text and "line 3" in text and "line 4" in text and "line 5" in text


def test_a_row_with_a_missing_field_is_an_error(tmp_path: Path) -> None:
    """A short row must not move the rate into another column."""
    path = _write(tmp_path, "county,district_code,district_name,rate\nUtah,010,0.010120\n")
    with pytest.raises(tr.TaxRateError, match="number of fields"):
        tr.read_rate_file(path, state="UT", year=2025, source_url=UT_URL)


def test_missing_columns_are_an_error(tmp_path: Path) -> None:
    path = _write(tmp_path, "district_code,rate\n010,0.01\n")
    with pytest.raises(tr.TaxRateError, match="county"):
        tr.read_rate_file(path, state="UT", year=2025, source_url=UT_URL)
    path = _write(tmp_path, "county_fips,rate\n49049,0.01\n")
    with pytest.raises(tr.TaxRateError, match="district_code"):
        tr.read_rate_file(path, state="UT", year=2025, source_url=UT_URL)


def test_a_file_with_no_rate_row_is_an_error(tmp_path: Path) -> None:
    path = _write(tmp_path, "county_fips,district_code,rate\n49011,1,0.01\n")
    with pytest.raises(tr.TaxRateError, match="no rate row"):
        tr.read_rate_file(path, state="UT", year=2025, source_url=UT_URL)


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"state": "NV"}, "state"),
        ({"year": 1999}, "year"),
        ({"source_url": "http://tax.utah.gov/x"}, "https"),
        ({"source_url": "https://"}, "https"),
    ],
)
def test_bad_file_settings(kw: dict[str, object], message: str) -> None:
    args: dict[str, object] = {"state": "UT", "year": 2025, "source_url": UT_URL}
    args.update(kw)
    with pytest.raises(tr.TaxRateError, match=message):
        tr.read_rate_file(UT_FILE, **args)  # type: ignore[arg-type]


def test_cli_dry_run_reads_the_file_and_opens_no_connection(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_connect(*_a: object, **_k: object) -> None:
        raise AssertionError("A dry run must not open a database connection.")

    monkeypatch.setattr(tr, "_connect", no_connect)
    code = tr.main(
        ["load", str(UT_FILE), "--state", "UT", "--year", "2025", "--source-url", UT_URL, "--dry-run"]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "4 rate rows" in out
    assert "dry run" in out


def test_cli_reports_a_bad_file(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    path = _write(tmp_path, "county_fips,district_code,rate\n49049,010,abc\n")
    code = tr.main(
        ["load", str(path), "--state", "UT", "--year", "2025", "--source-url", UT_URL, "--dry-run"]
    )
    assert code == 1
    assert "not a number" in capsys.readouterr().err
