"""Unit tests of the parcel matcher (work package PC-2, subsystem-property-context.md section 5.3).

The tests use a fake parcel source. They send no request.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field

import pytest

from scout.records.match import (
    BUFFER_M,
    ListingInput,
    ParcelRow,
    dedupe,
    match_parcel,
    normalize_unit,
    unit_from_address,
)

SLCO = "49035"
UTAH = "49049"
ADA = "16001"


@dataclass
class FakeSource:
    """A parcel source with fixed answers. It records each query in order."""

    by_apn: dict[str, list[ParcelRow]] = field(default_factory=dict)
    by_buffer: dict[float, list[ParcelRow]] = field(default_factory=dict)
    calls: list[tuple] = field(default_factory=list)

    async def query_apn(self, apn_norm: str) -> Sequence[ParcelRow]:
        self.calls.append(("apn", apn_norm))
        return self.by_apn.get(apn_norm, [])

    async def query_point(self, lon: float, lat: float, buffer_m: float) -> Sequence[ParcelRow]:
        self.calls.append(("point", lon, lat, buffer_m))
        return self.by_buffer.get(buffer_m, [])


def run(listing: ListingInput, source: FakeSource):
    return asyncio.run(match_parcel(listing, source))


def listing(county: str = SLCO, **kw) -> ListingInput:
    base = {"listing_id": 1, "county_fips": county, "lon": -111.89, "lat": 40.76}
    base.update(kw)
    return ListingInput(**base)


def row(county: str, apn: str, **kw) -> ParcelRow:
    return ParcelRow(county_fips=county, apn_raw=apn, **kw)


# Unit numbers ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("4", "4"),
        ("#4", "4"),
        ("Unit 4", "4"),
        ("unit 04", "4"),
        ("UNIT 0004", "4"),
        ("Apt 4B", "4B"),
        ("APT. 4-B", "4B"),
        ("Ste 200", "200"),
        ("Suite 200", "200"),
        ("No. 7", "7"),
        ("0", "0"),
        ("B", "B"),
        ("", None),
        ("  ", None),
        ("#", None),
        ("Unit", None),
        (None, None),
    ],
)
def test_normalize_unit(raw: str | None, expected: str | None) -> None:
    assert normalize_unit(raw) == expected


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("123 S Main St #4", "4"),
        ("123 S Main St # 4", "4"),
        ("123 S Main St Unit 4B", "4B"),
        ("123 S Main St Apt. 12", "12"),
        ("440 E 100 S Ste 300", "300"),
        ("100 E 200 S", None),
        ("1 Unity Way", None),
        ("", None),
        (None, None),
    ],
)
def test_unit_from_address(address: str | None, expected: str | None) -> None:
    assert unit_from_address(address) == expected


# Row checks -----------------------------------------------------------------------------------------------


def test_row_computes_the_normalized_apn() -> None:
    assert row(ADA, "r0044300030").apn_norm == "R0044300030"


def test_row_refuses_an_unknown_value_column() -> None:
    with pytest.raises(ValueError, match="column"):
        row(SLCO, "1", values={"owner_name": "x"})


@pytest.mark.parametrize("key", ["OWNER_NAME", "own_addr", "OWN_NAME", "CARE_NAME", "MAIL_ADDR", "Owner1"])
def test_row_refuses_an_owner_field_in_the_flags(key: str) -> None:
    with pytest.raises(ValueError, match="owner"):
        row(SLCO, "1", flags={key: "x"})


def test_row_refuses_an_empty_apn() -> None:
    with pytest.raises(ValueError):
        row(SLCO, " - ")


# Duplicate rows (rule 3) ----------------------------------------------------------------------------------


def test_two_ada_rows_for_one_parcel_give_one_parcel() -> None:
    # Acceptance check: a fixture with two Ada rows for one PARCEL gives one parcel.
    older = row(ADA, "R0044300030", tax_year=2025, values={"market_value": 400_000})
    newer = row(ADA, "R0044300030 ", tax_year=2026, values={"market_value": 420_000})
    out = dedupe([older, newer])
    assert len(out) == 1
    assert out[0].tax_year == 2026
    assert out[0].values["market_value"] == 420_000
    assert "duplicate_rows" not in out[0].flags


def test_equal_duplicates_give_one_parcel_with_no_flag() -> None:
    a = row(ADA, "R1", tax_year=2026, values={"market_value": 1})
    out = dedupe([a, row(ADA, "r1", tax_year=2026, values={"market_value": 1})])
    assert len(out) == 1
    assert "duplicate_rows" not in out[0].flags


def test_different_rows_of_one_year_keep_the_first_and_set_the_flag() -> None:
    first = row(ADA, "R1", tax_year=2026, values={"market_value": 1})
    second = row(ADA, "R1", tax_year=2026, values={"market_value": 2})
    out = dedupe([row(ADA, "R1", tax_year=2024), first, second])
    assert len(out) == 1
    assert out[0].values["market_value"] == 1
    assert out[0].flags["duplicate_rows"] == 3


def test_a_null_year_is_older_than_each_year() -> None:
    out = dedupe([row(UTAH, "1", tax_year=None), row(UTAH, "1", tax_year=2020, values={"market_value": 5})])
    assert out[0].tax_year == 2020


def test_dedupe_keeps_distinct_parcels_in_order() -> None:
    out = dedupe([row(ADA, "R2"), row(ADA, "R1"), row(ADA, "R2")])
    assert [r.apn_norm for r in out] == ["R2", "R1"]


def test_dedupe_keeps_the_best_position_of_the_group() -> None:
    a = row(ADA, "R1", tax_year=2026, contains_point=False, distance_m=4.0)
    b = row(ADA, "R1", tax_year=2025, contains_point=True, distance_m=0.0)
    out = dedupe([a, b])
    assert out[0].tax_year == 2026
    assert out[0].contains_point is True
    assert out[0].distance_m == 0.0


# Match order (rules 4, 5 and 6) ---------------------------------------------------------------------------


def test_match_by_apn() -> None:
    # Acceptance check: a fixture matches by APN. The point query is not sent.
    target = row(SLCO, "15134280190000", tax_year=2026)
    src = FakeSource(by_apn={"15134280190000": [target]})
    result = run(listing(apn="15-13-428-019-0000"), src)
    assert result.method == "apn"
    assert result.parcel is not None and result.parcel.apn_norm == "15134280190000"
    assert src.calls == [("apn", "15134280190000")]


def test_match_by_point_when_the_apn_has_no_hit() -> None:
    # Acceptance check: a fixture matches by point.
    target = row(SLCO, "15134280190000")
    src = FakeSource(by_buffer={0.0: [target]})
    result = run(listing(apn="99-99"), src)
    assert result.method == "point"
    assert result.parcel == target
    assert src.calls == [("apn", "9999"), ("point", -111.89, 40.76, 0.0)]


def test_match_by_point_when_the_listing_has_no_apn() -> None:
    src = FakeSource(by_buffer={0.0: [row(SLCO, "1")]})
    result = run(listing(apn=None), src)
    assert result.method == "point"
    assert src.calls == [("point", -111.89, 40.76, 0.0)]


def test_match_by_5_m_buffer_when_the_point_is_in_no_parcel() -> None:
    # Acceptance check: a fixture matches by 5 m buffer.
    near = row(UTAH, "421231420", contains_point=False, distance_m=2.5)
    far = row(UTAH, "421231421", contains_point=False, distance_m=4.5)
    src = FakeSource(by_buffer={BUFFER_M: [far, near]})
    result = run(listing(UTAH, apn=None), src)
    assert BUFFER_M == 5.0
    assert result.method == "buffer"
    assert result.parcel is not None and result.parcel.apn_norm == "421231420"
    assert result.candidates == 2
    assert src.calls == [("point", -111.89, 40.76, 0.0), ("point", -111.89, 40.76, 5.0)]


def test_no_parcel_gives_none() -> None:
    src = FakeSource()
    result = run(listing(apn="1"), src)
    assert result.method == "none"
    assert result.parcel is None
    assert len(src.calls) == 3


def test_apn_rows_with_another_key_are_ignored() -> None:
    other = row(SLCO, "15134280190001")
    src = FakeSource(by_apn={"15134280190000": [other]}, by_buffer={0.0: [row(SLCO, "15134280190000")]})
    result = run(listing(apn="15134280190000"), src)
    assert result.method == "point"


def test_rows_of_another_county_are_ignored() -> None:
    src = FakeSource(by_buffer={0.0: [row(UTAH, "1")], BUFFER_M: [row(SLCO, "2", distance_m=1.0)]})
    result = run(listing(SLCO), src)
    assert result.method == "buffer"
    assert result.parcel is not None and result.parcel.apn_norm == "2"


def test_two_ada_rows_from_the_apn_query_give_one_parcel() -> None:
    rows = [row(ADA, "R0044300030", tax_year=2025), row(ADA, "R0044300030", tax_year=2026)]
    result = run(listing(ADA, apn="r0044300030"), FakeSource(by_apn={"R0044300030": rows}))
    assert result.method == "apn"
    assert result.candidates == 1
    assert result.parcel is not None and result.parcel.tax_year == 2026


def test_invalid_apn_uses_the_point_query() -> None:
    src = FakeSource(by_buffer={0.0: [row(SLCO, "1")]})
    result = run(listing(apn="1" * 40), src)
    assert result.method == "point"
    assert src.calls[0][0] == "point"


def test_listing_with_an_unknown_county_is_refused() -> None:
    with pytest.raises(ValueError):
        listing("06037")


# Condo stack (rule 7) -------------------------------------------------------------------------------------


def _stack(county: str) -> list[ParcelRow]:
    return [
        row(county, "100", unit="UNIT 1"),
        row(county, "101", unit="2"),
        row(county, "102", unit="3"),
    ]


@pytest.mark.parametrize("county", [ADA, SLCO])
def test_condo_stack_selects_the_unit_of_the_address(county: str) -> None:
    # Acceptance check: a condo stack with 3 parcels at one point selects the unit from the address.
    src = FakeSource(by_buffer={0.0: _stack(county)})
    result = run(listing(county, address_line="440 E 100 S #2"), src)
    assert result.method == "address"
    assert result.parcel is not None and result.parcel.apn_norm == "101"
    assert result.candidates == 3


def test_condo_stack_uses_the_unit_column_of_the_listing_first() -> None:
    src = FakeSource(by_buffer={0.0: _stack(ADA)})
    result = run(listing(ADA, unit="Unit 01", address_line="440 E 100 S #2"), src)
    assert result.parcel is not None and result.parcel.apn_norm == "100"


def test_condo_stack_with_no_matching_unit_gives_none() -> None:
    # Acceptance check: a condo stack with no unit match gives none.
    src = FakeSource(by_buffer={0.0: _stack(ADA)})
    result = run(listing(ADA, address_line="440 E 100 S #9"), src)
    assert result.method == "none"
    assert result.parcel is None
    assert result.candidates == 3


def test_condo_stack_with_no_unit_in_the_address_gives_none() -> None:
    src = FakeSource(by_buffer={0.0: _stack(ADA)})
    result = run(listing(ADA, address_line="440 E 100 S"), src)
    assert result.method == "none"
    # A stack at the point stops the match. The buffer query is not sent.
    assert len(src.calls) == 1


def test_condo_stack_with_two_rows_of_one_unit_gives_none() -> None:
    rows = [row(ADA, "100", unit="2"), row(ADA, "101", unit="#2"), row(ADA, "102", unit="3")]
    result = run(listing(ADA, unit="2"), FakeSource(by_buffer={0.0: rows}))
    assert result.method == "none"


def test_condo_stack_in_the_buffer_selects_the_unit() -> None:
    rows = [row(SLCO, "100", unit="1", distance_m=1.0), row(SLCO, "101", unit="2", distance_m=3.0)]
    result = run(listing(SLCO, unit="2"), FakeSource(by_buffer={BUFFER_M: rows}))
    assert result.method == "address"
    assert result.parcel is not None and result.parcel.apn_norm == "101"


# Several parcels with no unit -----------------------------------------------------------------------------


def test_point_results_sort_by_containment_then_distance() -> None:
    rows = [
        row(SLCO, "3", contains_point=False, distance_m=0.5),
        row(SLCO, "2", contains_point=True, distance_m=1.0),
        row(SLCO, "1", contains_point=True, distance_m=0.0),
    ]
    result = run(listing(SLCO), FakeSource(by_buffer={0.0: rows}))
    assert result.method == "point"
    assert result.parcel is not None and result.parcel.apn_norm == "1"
    assert result.candidates == 3


def test_ada_prefers_propcode_r() -> None:
    rows = [row(ADA, "O0001", flags={"PROPCODE": "O"}), row(ADA, "R0001", flags={"PROPCODE": "R"})]
    result = run(listing(ADA), FakeSource(by_buffer={0.0: rows}))
    assert result.parcel is not None and result.parcel.apn_norm == "R0001"


# One parcel with a unit (rule 7) --------------------------------------------------------------------------


@pytest.mark.parametrize("buffer_m", [0.0, BUFFER_M])
def test_one_parcel_with_another_unit_gives_none(buffer_m: float) -> None:
    # Review finding 2: a layer can return only one row of a condo stack.
    src = FakeSource(by_buffer={buffer_m: [row(ADA, "R1", unit="101", values={"market_value": 1})]})
    result = run(listing(ADA, unit="999"), src)
    assert result.method == "none"
    assert result.parcel is None
    assert result.candidates == 1
    assert "999" in result.reason and "101" in result.reason


def test_one_parcel_with_another_unit_at_the_point_stops_the_match() -> None:
    src = FakeSource(by_buffer={0.0: [row(ADA, "R1", unit="101")], BUFFER_M: [row(ADA, "R2")]})
    assert run(listing(ADA, unit="999"), src).method == "none"
    assert len(src.calls) == 1


@pytest.mark.parametrize(("buffer_m", "method"), [(0.0, "point"), (BUFFER_M, "buffer")])
def test_one_parcel_with_the_same_unit_is_selected(buffer_m: float, method: str) -> None:
    src = FakeSource(by_buffer={buffer_m: [row(ADA, "R1", unit="UNIT 02")]})
    result = run(listing(ADA, address_line="1 Main St #2"), src)
    assert result.method == method
    assert result.parcel is not None and result.parcel.apn_norm == "R1"


def test_one_parcel_with_a_unit_and_a_listing_with_no_unit_is_selected() -> None:
    result = run(listing(ADA), FakeSource(by_buffer={0.0: [row(ADA, "R1", unit="2")]}))
    assert result.method == "point"


def test_one_parcel_with_no_unit_and_a_listing_with_a_unit_is_selected() -> None:
    result = run(listing(ADA, unit="7"), FakeSource(by_buffer={0.0: [row(ADA, "R1")]}))
    assert result.method == "point"


def test_an_apn_hit_of_one_parcel_has_no_unit_check() -> None:
    src = FakeSource(by_apn={"R1": [row(ADA, "R1", unit="2")]})
    result = run(listing(ADA, apn="R1", unit="7"), src)
    assert result.method == "apn"
    assert result.parcel is not None and result.parcel.unit == "2"


# One parcel number with different units (rules 3 and 7) ---------------------------------------------------


def _two_units() -> list[ParcelRow]:
    # Review finding 1: two Ada rows of one PARCEL, same tax year, different units.
    return [
        row(ADA, "R0044300030", unit="101", tax_year=2026, values={"market_value": 300_000}),
        row(ADA, "R0044300030", unit="202", tax_year=2026, values={"market_value": 350_000}),
    ]


def test_dedupe_does_not_merge_rows_with_different_units() -> None:
    out = dedupe(_two_units())
    assert [r.unit for r in out] == ["101", "202"]
    assert all("duplicate_rows" not in r.flags for r in out)


def test_dedupe_merges_rows_with_one_unit_in_two_forms() -> None:
    out = dedupe([row(ADA, "R1", unit="Unit 02", tax_year=2026), row(ADA, "R1", unit="#2", tax_year=2026)])
    assert len(out) == 1


def test_dedupe_merges_a_row_with_a_unit_and_a_row_with_no_unit() -> None:
    out = dedupe([row(ADA, "R1", unit="2", tax_year=2026), row(ADA, "R1", tax_year=2026)])
    assert len(out) == 1


def test_dedupe_ignores_the_units_of_older_rows() -> None:
    rows = [row(ADA, "R1", unit="101", tax_year=2025), row(ADA, "R1", unit="202", tax_year=2026)]
    out = dedupe(rows)
    assert [r.unit for r in out] == ["202"]


def test_dedupe_merges_the_rows_of_each_unit() -> None:
    rows = [
        *_two_units(),
        row(ADA, "R0044300030", unit="#202", tax_year=2026, values={"market_value": 351_000}),
        row(ADA, "R0044300030", unit="101", tax_year=2025, contains_point=True),
    ]
    out = dedupe(rows)
    assert [r.unit for r in out] == ["101", "202"]
    assert "duplicate_rows" not in out[0].flags
    assert out[1].flags["duplicate_rows"] == 2
    assert out[1].values["market_value"] == 350_000
    # The older row has the same key. Its position is valid for each unit of the parcel number.
    assert out[0].contains_point is True and out[1].contains_point is True


@pytest.mark.parametrize("path", ["apn", "point"])
def test_one_parcel_number_with_two_units_selects_the_unit_of_the_listing(path: str) -> None:
    src = (
        FakeSource(by_apn={"R0044300030": _two_units()})
        if path == "apn"
        else FakeSource(by_buffer={0.0: _two_units()})
    )
    result = run(listing(ADA, apn="R0044300030" if path == "apn" else None, unit="202"), src)
    assert result.method == "address"
    assert result.parcel is not None
    assert result.parcel.unit == "202"
    assert result.parcel.values["market_value"] == 350_000
    assert result.candidates == 2


@pytest.mark.parametrize("unit", [None, "999"])
def test_one_parcel_number_with_two_units_and_no_unit_match_gives_none(unit: str | None) -> None:
    src = FakeSource(by_apn={"R0044300030": _two_units()}, by_buffer={0.0: _two_units()})
    result = run(listing(ADA, apn="R0044300030", unit=unit), src)
    assert result.method == "none"
    assert result.parcel is None
    # The APN hit is a stack. The match stops. No point query is sent.
    assert src.calls == [("apn", "R0044300030")]
