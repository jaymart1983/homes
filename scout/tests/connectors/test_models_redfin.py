"""Tests of the RealtyAPI Redfin models (work package L4).

Acceptance checks (subsystem-listings.md section 11, row L4):
- The fixtures use the field names and the JSON types of L4a (price and square feet as strings).
- The parser reads them.
- A fixture with 3 percent bad rows gives a schema failure and writes no rows.
- A non-numeric price string fails.
- An unknown status code or a null status gives "unknown" and a warning.
The fixtures in tests/fixtures/redfin_synthetic/ are synthetic. No value comes from a real listing.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from scout.connectors import models_redfin as m

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "redfin_synthetic"


def load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def home(n: int = 0) -> dict[str, Any]:
    """Return a copy of the homeData object of row n of the main fixture."""
    return copy.deepcopy(load("search_page.json")["searchResults"][n]["homeData"])


def page_of(*homes: dict[str, Any], next_page: bool = False) -> dict[str, Any]:
    return {
        "message": "Success",
        "source": "synthetic",
        "nextPage": next_page,
        "resultCount": len(homes),
        "searchResults": [{"defaultExtension": {}, "homeData": h} for h in homes],
    }


def by_pid(parsed: m.ParsedSearch) -> dict[str, m.HomeData]:
    return {r.home.property_id: r.home for r in parsed.rows}


# ---------------------------------------------------------------- fixtures follow L4a


# Measured JSON types of L4a section 4.2 (path below homeData -> allowed Python types).
L4A_TYPES: dict[str, tuple[type, ...]] = {
    "propertyId": (str,),
    "listingId": (str,),
    "mlsId": (str,),
    "url": (str,),
    "beds": (int,),
    "baths": (float,),
    "propertyType": (int,),
    "priceInfo.amount": (str,),
    "priceInfo.displayLevel": (int,),
    "sqftInfo.amount": (str,),
    "sqftInfo.displayLevel": (int,),
    "lotSize.amount": (str,),
    "hoaDues.amount": (str,),
    "yearBuilt.yearBuilt": (int,),
    "addressInfo.centroid.centroid.latitude": (float,),
    "addressInfo.centroid.centroid.longitude": (float,),
    "addressInfo.zip": (str,),
    "addressInfo.unitNumber": (str,),
    "listingMetadata.listingType": (int,),
    "listingMetadata.searchStatus": (int,),
    "daysOnMarket.listingAddedDate": (str,),
    "daysOnMarket.daysOnMarket": (str,),
}


def _get(obj: dict[str, Any], path: str) -> tuple[bool, Any]:
    cur: Any = obj
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            return False, None
        cur = cur[key]
    return True, cur


@pytest.mark.parametrize(
    "name",
    ["search_page.json", "search_page_2pct_bad.json", "search_page_3pct_bad.json", "search_page_empty.json"],
)
def test_search_fixtures_use_the_l4a_names_and_types(name: str) -> None:
    data = load(name)
    assert data["_fixture"].startswith("Synthetic test data")
    assert isinstance(data["nextPage"], bool)
    assert isinstance(data["resultCount"], int)
    assert isinstance(data["searchResults"], list)
    bad_rows = 0
    for row in data["searchResults"]:
        h = row["homeData"]
        wrong = []
        for path, types in L4A_TYPES.items():
            present, value = _get(h, path)
            # JSON null is allowed only for searchStatus (design section 8.3, one Ada row).
            if present and value is not None and type(value) not in types:
                wrong.append(path)
        bad_rows += bool(wrong)
        for photo in h.get("photoUrls", {}).get("mediumRes", []):
            assert photo.startswith("https://ssl.cdn-redfin.com/photo/")
    # Only the designed bad rows break a type. The other bad rows break a presence rule or a format.
    assert bad_rows <= (1 if "pct_bad" in name else 0)


def test_the_main_fixture_has_price_and_square_feet_as_strings() -> None:
    rows = load("search_page.json")["searchResults"]
    priced = [r["homeData"]["priceInfo"]["amount"] for r in rows if "amount" in r["homeData"]["priceInfo"]]
    sqft = [r["homeData"]["sqftInfo"]["amount"] for r in rows if "amount" in r["homeData"]["sqftInfo"]]
    assert priced and all(isinstance(v, str) and v.isdigit() for v in priced)
    assert sqft and all(isinstance(v, str) and v.isdigit() for v in sqft)


def test_the_detail_fixture_uses_the_l4a_types() -> None:
    d = load("detail.json")["details"]
    assert isinstance(d["aboveTheFold"]["mainHouseInfo"]["listingId"], int)
    assert isinstance(d["aboveTheFold"]["homeViewFactsDTO"]["propertyId"], int)
    basic = d["belowTheFold"]["publicRecordsInfo"]["basicInfo"]
    assert isinstance(basic["numStories"], float) and isinstance(basic["yearRenovated"], int)
    assert isinstance(basic["apn"], str)
    calc = d["belowTheFold"]["publicRecordsInfo"]["mortgageCalculatorInfo"]
    assert isinstance(calc["propertyTaxRate"], float)
    assert isinstance(calc["homeInsuranceData"]["homeInsuranceYearlyEstimate"], int)
    event = d["belowTheFold"]["propertyHistoryInfo"]["events"][0]
    assert isinstance(event["eventDate"], int) and isinstance(event["price"], int)


# ---------------------------------------------------------------- the parser reads the fixtures


def test_the_parser_reads_the_main_fixture() -> None:
    data = load("search_page.json")
    parsed = m.parse_search(data)
    assert parsed.row_count == len(data["searchResults"]) == 12
    assert parsed.rejects == ()
    assert len(parsed.rows) == 12
    assert parsed.next_page is False
    assert parsed.result_count == 12
    rows = by_pid(parsed)

    one = rows["990000001"]
    assert one.external_id == "redfin:990000001"
    assert one.listing_id == "880000001"
    assert one.mls_id == "SYN00001"
    assert one.url == "/UT/Testville/101-Example-Way-84999/home/990000001"
    assert one.list_price == 401000
    assert one.sqft == 1801
    assert one.lot_sqft == 6010
    assert one.hoa_fee_monthly is None  # No HOA value means "not given", not 0.
    assert one.beds == 3 and one.baths == 2.5
    assert one.year_built.value == 1991
    assert one.list_date == datetime(2026, 11, 1, 9, 30, tzinfo=timezone(timedelta(hours=-7)))
    assert one.address_info.formatted_street_line == "101 Example Way"
    assert one.address_info.zip == "84999"
    assert one.latitude == pytest.approx(40.6011) and one.longitude == pytest.approx(-111.8987)
    assert one.listing_agent == "Test Agent" and one.listing_office == "Example Realty"
    assert one.sash_names == ("Open House", "New")
    assert len(one.open_houses) == 1
    assert one.open_houses[0].open_house_start == datetime(2026, 11, 21, 20, 0, tzinfo=UTC)
    assert len(one.photos) == 3
    medium, large = one.photos[0]
    assert "/islphoto/" in medium and large is not None and "/bigphoto/" in large
    assert one.status == m.ListingStatus("active", None, 1)
    assert one.is_early_access is False and one.show_mls_id is False
    assert one.listing_metadata.is_new_construction is False  # Absent bool gives False.

    condo = rows["990000002"]
    assert condo.address_info.unit_number == "4B"
    assert condo.hoa_fee_monthly == Decimal("325")
    assert condo.baths == 2.75
    assert condo.status == m.ListingStatus("pending", "Under Contract", 128)

    builder = rows["990000005"]
    assert builder.listing_metadata.listing_type == 5
    assert builder.listing_metadata.is_new_construction is True
    assert (
        builder.beds is None and builder.baths is None and builder.sqft is None and builder.lot_sqft is None
    )
    assert builder.year_built.value is None
    assert "Ready to Build" in builder.sash_names

    assert rows["990000006"].sash_names == ("FLOOR PLAN",)
    assert rows["990000010"].listing_metadata.listing_type == 4
    assert rows["990000011"].listing_metadata.listing_type == 2
    assert rows["990000011"].listing_agent is None


def test_each_row_keeps_its_raw_payload() -> None:
    data = load("search_page.json")
    parsed = m.parse_search(data)
    for row, raw in zip(parsed.rows, data["searchResults"], strict=True):
        assert row.payload is raw["homeData"]
        assert row.external_id == f"redfin:{raw['homeData']['propertyId']}"


def test_hidden_and_absent_values_give_none() -> None:
    rows = by_pid(m.parse_search(load("search_page.json")))
    hidden = rows["990000007"]
    assert hidden.price_info.display_level == 5
    assert hidden.list_price is None
    assert hidden.hoa_fee_monthly is None
    assert hidden.mls_id is None
    assert hidden.photos == ()
    absent = rows["990000008"]
    assert absent.price_info.display_level == 1
    assert absent.list_price is None
    assert absent.address_info.formatted_street_line is None
    assert absent.address_info.centroid.display_level == 5
    assert absent.latitude is not None  # Display level 5 on the centroid keeps the coordinates (L4a 3.1).


def test_display_level_5_hides_a_value_that_is_present() -> None:
    h = home(0)
    h["priceInfo"]["displayLevel"] = 5
    h["sqftInfo"]["displayLevel"] = 5
    h["daysOnMarket"]["displayLevel"] = 5
    row = m.parse_row({"homeData": h}).home
    assert row.list_price is None and row.sqft is None and row.list_date is None


def test_absent_key_and_null_value_give_the_same_result() -> None:
    a, b = home(0), home(0)
    del a["beds"], a["mlsId"], a["addressInfo"]["zip"]
    del a["priceInfo"]["amount"]
    b["beds"] = None
    b["mlsId"] = None
    b["addressInfo"]["zip"] = None
    b["priceInfo"]["amount"] = None
    b["sashes"] = None
    b["openHouses"] = None
    b["isEarlyAccess"] = None
    del a["sashes"], a["openHouses"], a["isEarlyAccess"]
    ra, rb = m.parse_row({"homeData": a}).home, m.parse_row({"homeData": b}).home
    assert ra == rb
    assert rb.beds is None and rb.list_price is None and rb.sashes == () and rb.is_early_access is False


def test_unknown_keys_are_ignored() -> None:
    h = home(0)
    h["aNewVendorKey"] = {"nested": [1, 2, 3]}
    h["priceInfo"]["newFlag"] = True
    assert m.parse_row({"homeData": h}).home.list_price == 401000


# ---------------------------------------------------------------- amounts


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("450000", 450000),
        ("0", 0),
        (" 450000 ", 450000),
        ("450,000", 450000),
        ("1,250,000", 1250000),
        ("450000.50", 450001),
        ("450000.49", 450000),
        (None, None),
    ],
)
def test_a_numeric_price_string_gives_an_integer(text: str | None, expected: int | None) -> None:
    h = home(0)
    h["priceInfo"]["amount"] = text
    assert m.parse_row({"homeData": h}).home.list_price == expected


@pytest.mark.parametrize(
    "text",
    [
        "Call for price",
        "abc",
        "450000a",
        "$450,000",
        "-450000",
        "45,00,00",
        "4.5e5",
        "",
        " ",
        "450 000",
        "NaN",
    ],
)
def test_a_non_numeric_price_string_fails(text: str) -> None:
    h = home(0)
    h["priceInfo"]["amount"] = text
    with pytest.raises(m.RedfinSchemaError, match=r"priceInfo\.amount"):
        m.parse_row({"homeData": h})


@pytest.mark.parametrize("field", ["sqftInfo", "lotSize", "hoaDues"])
def test_a_non_numeric_amount_fails_for_each_amount_field(field: str) -> None:
    h = home(1)
    h[field]["amount"] = "unknown"
    with pytest.raises(m.RedfinSchemaError, match=field):
        m.parse_row({"homeData": h})


@pytest.mark.parametrize("value", [True, [1], {"a": 1}])
def test_an_amount_of_another_json_type_fails(value: Any) -> None:
    h = home(0)
    h["priceInfo"]["amount"] = value
    with pytest.raises(m.RedfinSchemaError):
        m.parse_row({"homeData": h})


def test_the_hoa_fee_keeps_cents() -> None:
    h = home(1)
    h["hoaDues"]["amount"] = "325.50"
    assert m.parse_row({"homeData": h}).home.hoa_fee_monthly == Decimal("325.50")


# ---------------------------------------------------------------- strict types and required keys


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("beds",), "3"),
        (("beds",), True),
        (("beds",), 3.0),
        (("baths",), "2.5"),
        (("listingMetadata", "listingType"), "1"),
        (("listingMetadata", "searchStatus"), "1"),
        (("addressInfo", "centroid", "centroid", "latitude"), "40.7"),
        (("yearBuilt", "yearBuilt"), "1990"),
        (("propertyId",), "99-01"),
        (("propertyId",), True),
        (("isEarlyAccess",), "false"),
        (("daysOnMarket", "listingAddedDate"), "2026-11-01T09:30:00"),
        (("daysOnMarket", "listingAddedDate"), "yesterday"),
        (("photoUrls", "mediumRes"), "https://ssl.cdn-redfin.com/photo/1/a.jpg"),
    ],
)
def test_a_wrong_json_type_fails(path: tuple[str, ...], value: Any) -> None:
    h = home(0)
    cur = h
    for key in path[:-1]:
        cur = cur[key]
    cur[path[-1]] = value
    with pytest.raises(m.RedfinSchemaError):
        m.parse_row({"homeData": h})


def test_baths_accepts_a_json_int() -> None:
    h = home(0)
    h["baths"] = 2
    assert m.parse_row({"homeData": h}).home.baths == 2.0


@pytest.mark.parametrize(
    "path",
    [
        ("propertyId",),
        ("listingId",),
        ("addressInfo",),
        ("addressInfo", "centroid"),
        ("addressInfo", "centroid", "centroid", "latitude"),
        ("addressInfo", "centroid", "centroid", "longitude"),
        ("listingMetadata",),
    ],
)
def test_a_row_without_ids_or_coordinates_fails(path: tuple[str, ...]) -> None:
    h = home(0)
    cur = h
    for key in path[:-1]:
        cur = cur[key]
    del cur[path[-1]]
    with pytest.raises(m.RedfinSchemaError):
        m.parse_row({"homeData": h})


@pytest.mark.parametrize(("lat", "lon"), [(0.0, 0.0), (51.5, -0.1), (40.7, 111.9), (10.0, -80.0)])
def test_coordinates_outside_the_us_box_fail(lat: float, lon: float) -> None:
    h = home(0)
    h["addressInfo"]["centroid"]["centroid"] = {"latitude": lat, "longitude": lon}
    with pytest.raises(m.RedfinSchemaError, match="US box"):
        m.parse_row({"homeData": h})


@pytest.mark.parametrize("row", [None, [], "row", {"homeData": None}, {"homeData": []}, {}])
def test_a_row_that_is_not_an_object_fails(row: Any) -> None:
    with pytest.raises(m.RedfinSchemaError):
        m.parse_row(row)


def test_an_id_as_a_json_int_becomes_a_string() -> None:
    h = home(0)
    h["propertyId"] = 990000001
    h["listingId"] = 880000001
    row = m.parse_row({"homeData": h}).home
    assert row.property_id == "990000001" and row.listing_id == "880000001"


def test_an_mls_id_with_letters_stays_a_string() -> None:
    h = home(0)
    h["mlsId"] = "AB-1234"
    assert m.parse_row({"homeData": h}).home.mls_id == "AB-1234"


# ---------------------------------------------------------------- status


@pytest.mark.parametrize(
    ("code", "sash", "expected"),
    [
        (1, None, ("active", None)),
        (2, None, ("active", "Backup Offers")),
        (2, (5, "Backup Offers"), ("active", "Backup Offers")),
        (8, (20, "Coming Soon"), ("coming_soon", "Coming Soon")),
        (128, (2, "Pending"), ("pending", "Pending")),
        (128, (4, "Under Contract"), ("pending", "Under Contract")),
        (128, None, ("pending", None)),
        (1, (10, "Open House"), ("active", None)),
    ],
)
def test_known_status_codes(
    code: int, sash: tuple[int, str] | None, expected: tuple[str, str | None]
) -> None:
    h = home(0)
    h["listingMetadata"]["searchStatus"] = code
    h["sashes"] = [] if sash is None else [{"sashTypeId": sash[0], "sashTypeName": sash[1]}]
    row = m.parse_row({"homeData": h})
    assert (row.home.status.status, row.home.status.detail) == expected
    assert row.home.status.warning is None
    assert row.warnings == ()


@pytest.mark.parametrize("code", [0, 3, 4, 16, 64, 129, 999])
def test_an_unknown_status_code_gives_unknown_and_a_warning(code: int) -> None:
    h = home(0)
    h["listingMetadata"]["searchStatus"] = code
    row = m.parse_row({"homeData": h})
    assert row.home.status.status == "unknown"
    assert row.home.status.code == code
    assert row.home.status.warning == f"status_unknown_code:{code}"
    assert row.warnings == (f"status_unknown_code:{code}",)


@pytest.mark.parametrize("how", ["absent", "null"])
def test_a_null_status_gives_unknown_and_a_warning(how: str) -> None:
    h = home(0)
    if how == "absent":
        del h["listingMetadata"]["searchStatus"]
    else:
        h["listingMetadata"]["searchStatus"] = None
    row = m.parse_row({"homeData": h})
    assert row.home.status == m.ListingStatus("unknown", None, None, "status_null")
    assert row.warnings == ("status_null",)


def test_the_page_counts_the_status_warnings() -> None:
    parsed = m.parse_search(load("search_page.json"))
    statuses = {pid: r.status.status for pid, r in by_pid(parsed).items()}
    assert statuses["990000009"] == "unknown"  # Code 4 of the sold search.
    assert statuses["990000007"] == "unknown"  # No searchStatus key.
    assert statuses["990000012"] == "unknown"  # JSON null.
    assert parsed.warnings == {"status_unknown_code": 1, "status_null": 2}
    assert all(s in m.STATUSES for s in statuses.values())


def test_an_unknown_display_level_gives_a_warning() -> None:
    h = home(0)
    h["priceInfo"]["displayLevel"] = 3
    row = m.parse_row({"homeData": h})
    assert row.home.list_price == 401000
    assert "display_level_unknown" in row.warnings


# ---------------------------------------------------------------- schema failure rule


def test_a_fixture_with_3_percent_bad_rows_gives_a_schema_failure_and_no_rows() -> None:
    data = load("search_page_3pct_bad.json")
    assert len(data["searchResults"]) == 100
    with pytest.raises(m.SearchSchemaFailure) as info:
        m.parse_search(data)
    failure = info.value
    assert failure.row_count == 100
    assert len(failure.rejects) == 3
    reasons = " ".join(r.reason for r in failure.rejects)
    assert "priceInfo.amount" in reasons
    assert "listingId" in reasons
    assert "latitude" in reasons
    # The error holds key paths and error types only, never a listing value.
    text = str(failure) + reasons
    assert "Call for price" not in text and "40.7" not in text


def test_2_percent_bad_rows_pass_and_the_bad_rows_are_rejects() -> None:
    data = load("search_page_2pct_bad.json")
    parsed = m.parse_search(data)
    assert parsed.row_count == 100
    assert len(parsed.rows) == 98
    assert [r.property_id for r in parsed.rejects] == ["990000200", "990000201"]
    assert parsed.rejects[0].index == 98


def test_the_fail_ratio_is_more_than_2_percent_of_the_rows() -> None:
    good = [home(i) for i in range(12)]
    for n_rows, n_bad, fails in [
        (50, 1, False),
        (50, 2, True),
        (51, 1, False),
        (49, 1, True),
        (10, 1, True),
        (1, 1, True),
    ]:
        homes = [copy.deepcopy(good[i % 12]) for i in range(n_rows)]
        for h in homes[:n_bad]:
            h["priceInfo"]["amount"] = "bad"
        data = page_of(*homes)
        if fails:
            with pytest.raises(m.SearchSchemaFailure):
                m.parse_search(data)
        else:
            assert len(m.parse_search(data).rejects) == n_bad


def test_unknown_status_rows_are_not_bad_rows() -> None:
    homes = [home(0) for _ in range(10)]
    for h in homes:
        h["listingMetadata"]["searchStatus"] = 4096
    parsed = m.parse_search(page_of(*homes))
    assert len(parsed.rows) == 10 and parsed.rejects == ()
    assert parsed.warnings == {"status_unknown_code": 10}


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        "text",
        {"searchResults": []},  # No nextPage.
        {"nextPage": "false", "searchResults": []},
        {"nextPage": False, "searchResults": {}},
        {"nextPage": False, "resultCount": 5},  # No searchResults with rows announced.
        {"nextPage": False, "resultCount": "5", "searchResults": []},
    ],
)
def test_a_bad_envelope_is_a_schema_failure(data: Any) -> None:
    with pytest.raises(m.SearchSchemaFailure) as info:
        m.parse_search(data)
    assert info.value.row_count == 0


def test_an_empty_page_is_valid() -> None:
    parsed = m.parse_search(load("search_page_empty.json"))
    assert parsed.rows == () and parsed.row_count == 0 and parsed.next_page is False
    no_list = m.parse_search({"nextPage": False, "resultCount": 0})
    assert no_list.rows == ()


def test_no_reason_text_holds_an_input_value() -> None:
    secret = "ZQX-unique-value-7781"
    cases: list[tuple[str, Any]] = [
        ("priceInfo.amount", secret),
        ("beds", secret),
        ("propertyId", secret),
        ("daysOnMarket.listingAddedDate", secret),
        ("addressInfo.centroid.centroid.latitude", secret),
        ("sashes", secret),
    ]
    for path, value in cases:
        h = home(0)
        keys = path.split(".")
        cur = h
        for key in keys[:-1]:
            cur = cur[key]
        cur[keys[-1]] = value
        with pytest.raises(m.RedfinSchemaError) as info:
            m.parse_row({"homeData": h})
        assert secret not in str(info.value)
        assert "ZQX" not in repr(info.value)


# ---------------------------------------------------------------- detail response


def test_the_parser_reads_the_detail_fixture() -> None:
    d = m.parse_detail(load("detail.json"))
    assert d.property_id == "990000001"
    assert d.listing_id == "880000001"
    assert d.description == "Synthetic remark one.\n\nSynthetic remark two."
    assert d.listing_agent == "Test Agent"
    assert d.listing_office == "Example Realty"
    assert d.basic_info is not None and d.basic_info.apn == "99999999990000"
    assert d.stories == 2
    assert d.basic_info.year_renovated == 2015
    assert d.basic_info.property_type_name == "Single Family Residential"
    assert [(t.roll_year, t.taxes_due) for t in d.tax_history] == [(2025, 2100.55), (2024, 2050.1)]
    assert d.tax_history[1].taxable_land_value == 150000
    assert d.insurance_estimate == 1200
    assert d.property_tax_rate == pytest.approx(0.5123)
    assert [(s.name, s.great_schools_rating, s.distance_in_miles) for s in d.schools] == [
        ("Example Elementary", 7, Decimal("0.8"))
    ]
    entries = d.amenity_entries
    assert [(g, e.amenity_name, e.amenity_values) for g, e in entries] == [
        ("Heating & Cooling", "Heating", ("Forced Air",)),
        ("Heating & Cooling", None, ("Central Air",)),
    ]
    events = d.history_events
    assert events[0].at == datetime(2025, 11, 1, tzinfo=UTC)
    assert events[0].shown_price == 401000
    assert events[1].price is None and events[1].shown_price is None
    assert d.mls_source_name == "Synthetic MLS"
    assert d.mls_disclaimer == "Synthetic MLS notice."
    assert d.neighborhood_stats is not None
    walk = d.neighborhood_stats.walk_score_data
    assert walk is not None and walk.walk_score is not None and walk.walk_score.value == 55.0


def test_an_empty_detail_object_is_valid() -> None:
    d = m.parse_detail({"status": "success", "details": {}})
    assert d.description is None and d.listing_agent is None and d.stories is None
    assert d.tax_history == () and d.schools == () and d.history_events == () and d.amenity_entries == ()
    assert d.insurance_estimate is None and d.property_tax_rate is None and d.mls_source_name is None


def test_hidden_remarks_are_not_in_the_description() -> None:
    data = load("detail.json")
    data["details"]["aboveTheFold"]["mainHouseInfo"]["marketingRemarks"][1]["displayLevel"] = 5
    assert m.parse_detail(data).description == "Synthetic remark one."


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("belowTheFold", "publicRecordsInfo", "basicInfo", "numStories"), "2"),
        (("belowTheFold", "publicRecordsInfo", "mortgageCalculatorInfo", "propertyTaxRate"), "0.5"),
        (("belowTheFold", "propertyHistoryInfo", "events"), {"a": 1}),
        (("aboveTheFold", "mainHouseInfo", "listingId"), "88x"),
        (("belowTheFold", "schoolsInfo", "servingThisHomeSchools", 0, "distanceInMiles"), "near"),
    ],
)
def test_a_wrong_detail_type_fails(path: tuple[Any, ...], value: Any) -> None:
    data = load("detail.json")
    cur: Any = data["details"]
    for key in path[:-1]:
        cur = cur[key]
    cur[path[-1]] = value
    with pytest.raises(m.RedfinSchemaError):
        m.parse_detail(data)


@pytest.mark.parametrize("data", [None, [], {"status": "success"}, {"details": []}])
def test_a_bad_detail_envelope_fails(data: Any) -> None:
    with pytest.raises(m.RedfinSchemaError):
        m.parse_detail(data)


def test_the_detail_subset_keeps_only_the_design_sections() -> None:
    details = load("detail.json")["details"]
    subset = m.detail_subset(details)
    assert set(subset) == {
        "aboveTheFold",
        "belowTheFold",
        "amenities",
        "neighborhoodStats",
        "mainHouseInfoPanelInfo",
    }
    assert "avm" not in subset and "customerConversionInfo" not in subset and "popularityInfo" not in subset
    assert "schoolsAndDistrictsInfo" not in subset["belowTheFold"]
    assert "buyingAgents" not in subset["aboveTheFold"]["mainHouseInfo"]
    assert set(subset["belowTheFold"]["mlsDisclaimerInfo"]) == {"mlsDislcaimerPlainText"}
    # The subset still parses to the same values.
    assert m.parse_detail({"details": subset}) == m.parse_detail({"details": details})
