"""Unit tests of the APN normalizer (work package PC-2, subsystem-property-context.md section 5.3)."""

from __future__ import annotations

import pytest

from scout.records.apn import APN_MAX_LEN, COUNTY_FIPS, ApnError, ParcelKey, normalize_apn, parcel_key


def test_salt_lake_dashes_are_removed() -> None:
    # Acceptance check: 07-25-301-003-0000 gives 07253010030000.
    assert normalize_apn("07-25-301-003-0000") == "07253010030000"


def test_ada_letter_prefix_becomes_uppercase_and_stays() -> None:
    # Acceptance check: r0044300030 gives R0044300030.
    assert normalize_apn("r0044300030") == "R0044300030"
    assert normalize_apn("R0044300030") == "R0044300030"
    assert normalize_apn("O1234567890") == "O1234567890"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("15134280190000", "15134280190000"),
        ("15-13-428-019-0000", "15134280190000"),
        (" 15 13 428 019 0000 ", "15134280190000"),
        ("15.13.428.019.0000", "15134280190000"),
        ("42:123:1420", "421231420"),
        ("\t01-6  ", "016"),
        (421231420, "421231420"),
    ],
)
def test_spaces_dashes_and_dots_are_removed(raw: object, expected: str) -> None:
    assert normalize_apn(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "   ", "--", ". - ."])
def test_empty_values_give_none(raw: object) -> None:
    assert normalize_apn(raw) is None


def test_non_ascii_characters_are_removed() -> None:
    # "ß".upper() is "SS". The normalizer must not add letters.
    assert normalize_apn("12ß34") == "1234"
    # Arabic-Indic digits are digits for str.isdigit, but the key keeps ASCII only.
    assert normalize_apn("12٣٤34") == "1234"


def test_too_long_value_is_an_error() -> None:
    assert normalize_apn("1" * APN_MAX_LEN) == "1" * APN_MAX_LEN
    with pytest.raises(ApnError):
        normalize_apn("1" * (APN_MAX_LEN + 1))


@pytest.mark.parametrize("raw", [True, 1.5, b"123", ["1"]])
def test_other_types_are_an_error(raw: object) -> None:
    with pytest.raises(ApnError):
        normalize_apn(raw)


def test_normalized_value_matches_the_database_check() -> None:
    import re

    pattern = re.compile(r"^[A-Z0-9]{1,32}$")
    for raw in ("07-25-301-003-0000", "r0044300030", "a-b.c d"):
        value = normalize_apn(raw)
        assert value is not None and pattern.match(value)


def test_parcel_key_is_county_and_apn() -> None:
    assert parcel_key("49035", "15-13-428-019-0000") == ParcelKey("49035", "15134280190000")
    assert parcel_key("16001", "r0044300030") == ParcelKey("16001", "R0044300030")
    assert parcel_key("49049", None) is None


def test_parcel_key_refuses_an_unknown_county() -> None:
    assert COUNTY_FIPS == frozenset({"49035", "49049", "16001"})
    with pytest.raises(ApnError):
        parcel_key("06037", "1234")
