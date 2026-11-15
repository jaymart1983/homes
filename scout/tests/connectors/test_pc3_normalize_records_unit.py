"""Unit tests of the RealtyAPI detail field map for the local records (work package PC-3).

Acceptance checks (subsystem-property-context.md section 10, row PC-3):
- A synthetic detail fixture gives 12 tax_history rows (2014 to 2025) and redfin_estimate = 1039.
- Reprocess sends 0 requests. This file checks that the module has no path to a request.
  tests/egress/test_pc3_records_db.py checks the request ledger.
- No MLS content in the repository. tests/connectors/test_no_raw_samples.py checks the fixture marker.

No test opens a network connection or a database connection.
"""

from __future__ import annotations

import ast
import copy
import inspect
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from scout.connectors import realtyapi_normalize_records as nr
from scout.connectors.models_redfin import detail_subset

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "redfin_synthetic" / "detail_records.json"


def details() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["details"]


def records(payload: dict[str, Any]) -> dict[str, Any]:
    return payload["belowTheFold"]["publicRecordsInfo"]


def with_tax(rows: list[dict[str, Any]]) -> dict[str, Any]:
    payload = details()
    records(payload)["allTaxInfo"] = rows
    return payload


# ------------------------------------------------------------------------------------------ acceptance


def test_the_fixture_gives_12_tax_rows_from_2014_to_2025() -> None:
    fields = nr.record_fields(details())
    assert [row.roll_year for row in fields.tax_rows] == list(range(2014, 2026))
    assert len(fields.tax_rows) == 12
    assert fields.warnings == ()


def test_the_fixture_gives_the_redfin_estimate_1039() -> None:
    assert nr.record_fields(details()).redfin_estimate == 1039


def test_the_fixture_has_the_synthetic_marker() -> None:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data["_fixture"].startswith("Synthetic test data")


# ------------------------------------------------------------------------------------------ field map


def test_tax_amounts_are_exact_decimals_with_two_places() -> None:
    rows = {row.roll_year: row for row in nr.record_fields(details()).tax_rows}
    assert rows[2025].taxes_due == Decimal("2400.25")
    assert rows[2014].taxes_due == Decimal("1294.75")
    assert all(row.taxes_due == row.taxes_due.quantize(Decimal("0.01")) for row in rows.values())


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1804.11, Decimal("1804.11")),
        (1804, Decimal("1804.00")),
        (0.0, Decimal("0.00")),
        (1294.755, Decimal("1294.76")),  # Half up on the decimal text of the float.
        (0.1 + 0.2, Decimal("0.30")),
    ],
)
def test_a_tax_amount_uses_the_decimal_text_of_the_json_number(value: float, expected: Decimal) -> None:
    fields = nr.record_fields(with_tax([{"rollYear": 2025, "taxesDue": value}]))
    assert fields.tax_rows[0].taxes_due == expected


def test_only_the_older_rows_have_land_and_improvement_values() -> None:
    rows = {row.roll_year: row for row in nr.record_fields(details()).tax_rows}
    assert (rows[2014].land_value, rows[2014].improvement_value) == (90_000, 160_000)
    assert (rows[2016].land_value, rows[2016].improvement_value) == (100_000, 174_000)
    assert all(
        rows[year].land_value is None and rows[year].improvement_value is None for year in range(2017, 2026)
    )


def test_the_apn_is_normalized_with_the_pc_2_rule() -> None:
    fields = nr.record_fields(details())
    assert fields.apn_raw == "99-88-777-666-0000"
    assert fields.apn_norm == "99887776660000"


def test_the_model_inputs_come_from_the_public_records() -> None:
    fields = nr.record_fields(details())
    assert fields.year_built == 1987
    assert fields.stories == 2
    assert fields.sqft_finished == 1801
    assert fields.property_tax_rate == Decimal("0.4326")
    assert fields.has_private_pool is True


def test_roof_construction_and_heating_text_come_from_the_amenities() -> None:
    fields = nr.record_fields(details())
    assert fields.roof == ("Asphalt Shingles",)
    assert fields.construction == ("Brick", "Stucco")
    assert fields.heating == ("Forced Air",)


def test_the_entry_exterior_features_is_not_a_construction_material() -> None:
    fields = nr.record_fields(details())
    assert "Covered Patio" not in fields.construction


def test_an_amenity_entry_with_no_name_uses_its_reference_name() -> None:
    payload = details()
    group = payload["amenities"]["superGroups"][-1]["amenityGroups"][0]
    group["amenityEntries"] = [{"referenceName": "ROOF_TYPE", "amenityValues": [" Metal ", "", "Metal"]}]
    fields = nr.record_fields(payload)
    assert fields.roof == ("Metal",)
    assert fields.construction == ()


def test_the_stored_raw_record_gives_the_same_fields() -> None:
    """raw.record holds only the sections of design 4.5 (detail_subset). The map must not need more."""
    assert nr.record_fields(detail_subset(details())) == nr.record_fields(details())


def test_record_fields_does_not_change_the_payload() -> None:
    payload = details()
    before = copy.deepcopy(payload)
    nr.record_fields(payload)
    assert payload == before


# ------------------------------------------------------------------------------------------ absent data


def test_an_empty_detail_gives_empty_fields() -> None:
    fields = nr.record_fields({})
    assert fields.tax_rows == ()
    assert fields.redfin_estimate is None
    assert fields.apn_norm is None and fields.apn_raw is None
    assert fields.has_private_pool is None
    assert fields.year_built is None and fields.stories is None and fields.sqft_finished is None
    assert fields.property_tax_rate is None
    assert fields.roof == () and fields.construction == () and fields.heating == ()
    assert fields.warnings == ()


def test_a_detail_with_no_insurance_data_gives_no_redfin_estimate() -> None:
    payload = details()
    del records(payload)["mortgageCalculatorInfo"]["homeInsuranceData"]
    fields = nr.record_fields(payload)
    assert fields.redfin_estimate is None
    assert fields.has_private_pool is None
    assert len(fields.tax_rows) == 12


def test_the_year_built_falls_back_to_the_insurance_data() -> None:
    payload = details()
    del records(payload)["basicInfo"]["yearBuilt"]
    records(payload)["mortgageCalculatorInfo"]["homeInsuranceData"]["yearBuilt"] = 1990
    assert nr.record_fields(payload).year_built == 1990


@pytest.mark.parametrize("value", ["true", 1, 0, None, "no"])
def test_the_pool_flag_accepts_only_a_json_boolean(value: Any) -> None:
    payload = details()
    records(payload)["mortgageCalculatorInfo"]["homeInsuranceData"]["hasPrivatePool"] = value
    assert nr.record_fields(payload).has_private_pool is None


def test_the_pool_flag_false_stays_false() -> None:
    payload = details()
    records(payload)["mortgageCalculatorInfo"]["homeInsuranceData"]["hasPrivatePool"] = False
    assert nr.record_fields(payload).has_private_pool is False


# ------------------------------------------------------------------------------------------ bad values


def test_a_row_with_no_year_is_dropped_with_a_warning() -> None:
    fields = nr.record_fields(with_tax([{"taxesDue": 100.0}, {"rollYear": 2024, "taxesDue": 90.0}]))
    assert [row.roll_year for row in fields.tax_rows] == [2024]
    assert fields.warnings == (nr.WARN_TAX_NO_YEAR,)


@pytest.mark.parametrize("year", [1989, 2101, 0, -2020])
def test_a_year_outside_the_table_range_is_dropped_with_a_warning(year: int) -> None:
    fields = nr.record_fields(with_tax([{"rollYear": year, "taxesDue": 100.0}]))
    assert fields.tax_rows == ()
    assert fields.warnings == (nr.WARN_TAX_YEAR_RANGE,)


@pytest.mark.parametrize("year", [1990, 2100])
def test_the_limits_of_the_year_range_are_kept(year: int) -> None:
    fields = nr.record_fields(with_tax([{"rollYear": year, "taxesDue": 100.0}]))
    assert [row.roll_year for row in fields.tax_rows] == [year]


def test_a_negative_tax_amount_becomes_null_and_the_row_keeps_its_other_values() -> None:
    fields = nr.record_fields(
        with_tax(
            [{"rollYear": 2015, "taxesDue": -5.0, "taxableLandValue": 1000, "taxableImprovementValue": 2000}]
        )
    )
    row = fields.tax_rows[0]
    assert (row.taxes_due, row.land_value, row.improvement_value) == (None, 1000, 2000)
    assert fields.warnings == (f"{nr.WARN_VALUE_RANGE}:taxes_due",)


def test_a_tax_amount_above_the_column_limit_becomes_null() -> None:
    fields = nr.record_fields(with_tax([{"rollYear": 2015, "taxesDue": 1e10, "taxableLandValue": 1000}]))
    assert fields.tax_rows[0].taxes_due is None
    assert fields.warnings == (f"{nr.WARN_VALUE_RANGE}:taxes_due",)


def test_a_value_above_the_int_limit_becomes_null() -> None:
    fields = nr.record_fields(
        with_tax(
            [{"rollYear": 2015, "taxesDue": 5.0, "taxableLandValue": 2**31, "taxableImprovementValue": -1}]
        )
    )
    row = fields.tax_rows[0]
    assert (row.taxes_due, row.land_value, row.improvement_value) == (Decimal("5.00"), None, None)
    assert set(fields.warnings) == {
        f"{nr.WARN_VALUE_RANGE}:land_value",
        f"{nr.WARN_VALUE_RANGE}:improvement_value",
    }


def test_a_row_with_a_year_and_no_value_is_dropped() -> None:
    fields = nr.record_fields(with_tax([{"rollYear": 2015}, {"rollYear": 2016, "taxesDue": -1.0}]))
    assert fields.tax_rows == ()
    assert nr.WARN_TAX_EMPTY in fields.warnings


def test_a_repeated_year_keeps_the_first_row_and_gives_a_warning() -> None:
    fields = nr.record_fields(
        with_tax(
            [
                {"rollYear": 2024, "taxesDue": 100.0},
                {"rollYear": 2024, "taxesDue": 999.0},
                {"rollYear": 2023, "taxesDue": 90.0},
            ]
        )
    )
    assert [(row.roll_year, row.taxes_due) for row in fields.tax_rows] == [
        (2023, Decimal("90.00")),
        (2024, Decimal("100.00")),
    ]
    assert fields.warnings == (nr.WARN_TAX_YEAR_REPEATED,)


def test_a_repeated_year_after_an_empty_row_keeps_the_row_with_a_value() -> None:
    fields = nr.record_fields(with_tax([{"rollYear": 2024}, {"rollYear": 2024, "taxesDue": 50.0}]))
    assert [(row.roll_year, row.taxes_due) for row in fields.tax_rows] == [(2024, Decimal("50.00"))]


def test_an_apn_that_is_too_long_gives_no_key_and_a_warning() -> None:
    payload = details()
    records(payload)["basicInfo"]["apn"] = "9" * 33
    fields = nr.record_fields(payload)
    assert fields.apn_norm is None
    assert fields.warnings == (f"{nr.WARN_VALUE_RANGE}:apn",)
    assert len(fields.tax_rows) == 12


def test_an_apn_with_no_letter_or_digit_gives_no_key() -> None:
    payload = details()
    records(payload)["basicInfo"]["apn"] = " - "
    fields = nr.record_fields(payload)
    assert fields.apn_norm is None and fields.apn_raw is None
    assert fields.warnings == ()


@pytest.mark.parametrize("value", [-1, 2**31])
def test_a_redfin_estimate_outside_the_column_range_becomes_null(value: int) -> None:
    payload = details()
    records(payload)["mortgageCalculatorInfo"]["homeInsuranceData"]["homeInsuranceYearlyEstimate"] = value
    fields = nr.record_fields(payload)
    assert fields.redfin_estimate is None
    assert fields.warnings == (f"{nr.WARN_VALUE_RANGE}:redfin_estimate",)


def test_a_redfin_estimate_of_0_is_kept() -> None:
    payload = details()
    records(payload)["mortgageCalculatorInfo"]["homeInsuranceData"]["homeInsuranceYearlyEstimate"] = 0
    assert nr.record_fields(payload).redfin_estimate == 0


@pytest.mark.parametrize(
    ("key", "value", "name"),
    [
        ("yearBuilt", 1500, "year_built"),
        ("sqFtFinished", -3, "sqft_finished"),
        ("numStories", 900.0, "stories"),
    ],
)
def test_a_model_input_outside_its_range_becomes_null(key: str, value: Any, name: str) -> None:
    payload = details()
    records(payload)["basicInfo"][key] = value
    # The insurance data repeats yearBuilt. Remove it, so that the fallback does not hide the check.
    records(payload)["mortgageCalculatorInfo"]["homeInsuranceData"].pop("yearBuilt", None)
    fields = nr.record_fields(payload)
    assert getattr(fields, name) is None
    assert fields.warnings == (f"{nr.WARN_VALUE_RANGE}:{name}",)


@pytest.mark.parametrize("payload", [None, [], "text", 5])
def test_a_payload_that_is_not_an_object_is_refused(payload: Any) -> None:
    with pytest.raises(nr.RecordsSchemaError):
        nr.record_fields(payload)


def test_a_payload_with_a_wrong_json_type_is_refused() -> None:
    with pytest.raises(nr.RecordsSchemaError):
        nr.record_fields(with_tax([{"rollYear": "2025", "taxesDue": 5.0}]))


def test_an_error_and_a_warning_hold_no_listing_value() -> None:
    payload = with_tax([{"rollYear": 1800, "taxesDue": 987654.32}, {"rollYear": 2024, "taxesDue": -77777.0}])
    records(payload)["basicInfo"]["apn"] = "A" * 40
    fields = nr.record_fields(payload)
    text = " ".join(fields.warnings)
    assert "987654" not in text and "77777" not in text and "AAAA" not in text and "1800" not in text


def test_the_json_form_of_the_fields_is_plain_json() -> None:
    data = nr.record_fields(details()).as_dict()
    assert json.loads(json.dumps(data)) == data
    assert data["redfin_estimate"] == 1039
    assert data["tax_rows"][0] == {
        "roll_year": 2014,
        "taxes_due": "1294.75",
        "land_value": 90_000,
        "improvement_value": 160_000,
    }


# ------------------------------------------------------------------------------------------ no request


def test_the_module_imports_no_egress_module_and_no_http_client() -> None:
    """Reprocess sends 0 requests: the module has no import that can send one."""
    tree = ast.parse(Path(inspect.getfile(nr)).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    banned = (
        "scout.egress",
        "httpx",
        "aiohttp",
        "urllib",
        "socket",
        "requests",
        "scout.connectors.realtyapi_redfin",
    )
    assert [name for name in names if name.startswith(banned)] == []


@pytest.mark.parametrize("name", ["reprocess", "apply_records", "write_tax_history", "load_record_fields"])
def test_no_database_function_takes_an_http_client(name: str) -> None:
    params = inspect.signature(getattr(nr, name)).parameters
    assert not {"http", "client", "egress", "ctx"} & set(params)
