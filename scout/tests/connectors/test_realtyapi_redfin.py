"""Tests of the RealtyAPI Redfin normalizer, area filter, dedupe and price band (work package L5).

Acceptance checks (subsystem-listings.md section 11, row L5, and PLAN.md section 13.3, row L5):
- A fixture with a duplicate propertyId gives one row.
- A Saratoga Springs point is skipped for Lehi.
- Builder plan rows (sash or type 5) get is_builder_plan = true.
- Type 4 gives "other" and a warning count.
- City comes from the polygon.
- A 1,250,000 USD new row is skipped as out_of_band.
- A stored listing that rises to 1,300,000 USD stays with in_band = false.
- A null price row is stored with price_known = false.

The rows are synthetic. They are copies of the L4 fixture rows with changed values.
The area polygons come from scout/data/areas/ (the seed files of P0-04). No test opens a connection.
"""

from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from scout.connectors import realtyapi_redfin as r
from scout.connectors.realtyapi_redfin_client import ApiKey
from scout.connectors.search_parts import SearchPart, outer_rings, ring_contains
from scout.core import areas_seed
from scout.ingest.connector import RawItem, RejectRecord, SkipRecord
from scout.ingest.registry import get_connector

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "redfin_synthetic"
FAKE_KEY = "fake-realtyapi-key-L5-" + "0a1b2c3d"
NOW = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)

# Test points (longitude, latitude). The P0-04 tests use the same points.
LEHI = (-111.8508, 40.3916)
SARATOGA_SPRINGS = (-111.9047, 40.3491)
SLCO_UNINCORPORATED = (-111.7100, 40.6250)
COTTONWOOD_HEIGHTS = (-111.8102, 40.6197)
MIDVALE = (-111.8987, 40.6011)  # The point of row 0 of the L4 fixture.
MERIDIAN = (-116.3915, 43.6121)
PARK_CITY = (-111.4980, 40.6461)  # Summit County. Outside each collection area.


def fixture_home(n: int = 0) -> dict[str, Any]:
    data = json.loads((FIXTURES / "search_page.json").read_text(encoding="utf-8"))
    return copy.deepcopy(data["searchResults"][n]["homeData"])


def make_home(
    pid: str = "990000001",
    *,
    at: tuple[float, float] = MIDVALE,
    price: str | None = "401000",
    hidden_price: bool = False,
    listing_type: int = 1,
    sashes: list[tuple[int, str]] | None = None,
    city: str | None = "Testville",
    street: str | None = "101 Example Way",
    unit: str | None = None,
    zip_code: str | None = "84999",
    property_type: int | None = 6,
    status: int | None = 1,
    centroid_level: int | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Return one synthetic homeData object."""
    home = fixture_home(0)
    home["propertyId"] = pid
    home["listingId"] = "8" + pid[1:]
    home["url"] = f"/UT/Testville/101-Example-Way-84999/home/{pid}"
    addr = home["addressInfo"]
    addr["centroid"]["centroid"] = {"latitude": at[1], "longitude": at[0]}
    if centroid_level is not None:
        addr["centroid"]["displayLevel"] = centroid_level
    for key, value in (
        ("city", city),
        ("formattedStreetLine", street),
        ("unitNumber", unit),
        ("zip", zip_code),
    ):
        if value is None:
            addr.pop(key, None)
        else:
            addr[key] = value
    if hidden_price:
        home["priceInfo"] = {"displayLevel": 5, "homePrice": {"displayLevel": 5}, "priceType": 1}
    elif price is None:
        home["priceInfo"] = {"displayLevel": 1, "homePrice": {"displayLevel": 1}, "priceType": 1}
    else:
        home["priceInfo"] = {"amount": price, "displayLevel": 1, "priceType": 1}
    home["listingMetadata"] = {"listingType": listing_type}
    if status is not None:
        home["listingMetadata"]["searchStatus"] = status
    if sashes is None:
        home.pop("sashes", None)
    else:
        home["sashes"] = [
            {"sashTypeId": i, "sashTypeName": name, "sashTypeColor": "#000"} for i, name in sashes
        ]
    if property_type is None:
        home.pop("propertyType", None)
    else:
        home["propertyType"] = property_type
    home.update(extra)
    return home


def page(*homes: dict[str, Any], next_page: bool = False) -> dict[str, Any]:
    return {
        "message": "Success",
        "source": "synthetic",
        "nextPage": next_page,
        "resultCount": len(homes),
        "searchResults": [{"defaultExtension": {}, "homeData": h} for h in homes],
    }


@pytest.fixture(scope="module")
def areas() -> r.AreaIndex:
    return r.AreaIndex.from_seed()


def connector(areas: r.AreaIndex, stored: set[str] | None = None) -> r.RealtyApiRedfinConnector:
    return r.RealtyApiRedfinConnector(areas=areas, stored_property_ids=stored or set(), now=NOW)


def item(home: dict[str, Any]) -> RawItem:
    return RawItem(external_id=f"redfin:{home['propertyId']}", payload=home)


def one(conn: r.RealtyApiRedfinConnector, home: dict[str, Any]) -> dict[str, Any]:
    candidates = conn.normalize(item(home))
    assert len(candidates) == 1 and candidates[0].entity_type == "listing"
    return dict(candidates[0].data)


def area_id(areas: r.AreaIndex, slug: str) -> int:
    return areas.by_slug(slug).id


# ---------------------------------------------------------------- price band (PLAN.md section 5, rule 1)


def test_band_limits_are_the_owner_values() -> None:
    assert (r.PRICE_BAND_MIN, r.PRICE_BAND_MAX) == (225_000, 1_200_000)
    assert r.price_in_band(225_000) and r.price_in_band(1_200_000) and r.price_in_band(None)
    assert not r.price_in_band(224_999) and not r.price_in_band(1_200_001)


def test_a_new_row_at_1_250_000_is_skipped_as_out_of_band(areas: r.AreaIndex) -> None:
    with pytest.raises(SkipRecord) as info:
        connector(areas).normalize(item(make_home("990001250", price="1250000")))
    assert info.value.reason == r.SKIP_OUT_OF_BAND == "out_of_band"


def test_a_new_row_below_the_band_is_skipped(areas: r.AreaIndex) -> None:
    with pytest.raises(SkipRecord) as info:
        connector(areas).normalize(item(make_home("990000224", price="224999")))
    assert info.value.reason == "out_of_band"


def test_a_stored_listing_that_rises_to_1_300_000_stays_with_in_band_false(areas: r.AreaIndex) -> None:
    data = one(connector(areas, stored={"990001300"}), make_home("990001300", price="1300000"))
    assert data["list_price"] == 1_300_000
    assert data["in_band"] is False and data["price_known"] is True
    assert data["external_id"] == "redfin:990001300" and data["redfin_property_id"] == "990001300"


def test_a_stored_listing_that_comes_back_into_the_band_gets_in_band_true(areas: r.AreaIndex) -> None:
    data = one(connector(areas, stored={"990001300"}), make_home("990001300", price="1150000"))
    assert data["in_band"] is True


def test_band_edges_are_in_the_band(areas: r.AreaIndex) -> None:
    conn = connector(areas)
    assert one(conn, make_home("990000225", price="225000"))["in_band"] is True
    assert one(conn, make_home("990001200", price="1200000"))["in_band"] is True


def test_a_null_price_row_is_kept_with_price_known_false(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000007", price=None))
    assert data["list_price"] is None and data["price_known"] is False and data["in_band"] is True


def test_a_hidden_price_row_is_kept_with_price_known_false(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000008", hidden_price=True))
    assert data["list_price"] is None and data["price_known"] is False and data["in_band"] is True


def test_a_zero_price_is_not_known_and_gives_a_warning(areas: r.AreaIndex) -> None:
    conn = connector(areas)
    data = one(conn, make_home("990000009", price="0"))
    assert data["list_price"] is None and data["price_known"] is False and data["in_band"] is True
    assert r.WARN_PRICE_ZERO in data["warnings"]


def test_band_decision_function() -> None:
    assert r.band_decision(500_000, stored=False) == (True, None)
    assert r.band_decision(None, stored=False) == (True, None)
    assert r.band_decision(1_250_000, stored=False) == (False, "out_of_band")
    assert r.band_decision(1_300_000, stored=True) == (False, None)


# ---------------------------------------------------------------- area filter and city from the polygon


def test_a_saratoga_springs_point_is_skipped_for_lehi(areas: r.AreaIndex) -> None:
    conn = connector(areas)
    with pytest.raises(SkipRecord) as info:
        conn.normalize(item(make_home("990000101", at=SARATOGA_SPRINGS, city="Saratoga Springs")))
    assert info.value.reason == r.SKIP_OUTSIDE_AREA == "outside_area"
    assert conn.stats.skipped["outside_area"] == 1


def test_a_park_city_point_from_the_slco_search_is_skipped(areas: r.AreaIndex) -> None:
    with pytest.raises(SkipRecord):
        connector(areas).normalize(item(make_home("990000102", at=PARK_CITY, city="Park City")))


def test_a_lehi_point_is_in_lehi(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000103", at=LEHI, city="Lehi"))
    lehi = area_id(areas, "ut-lehi")
    assert data["collect_area_id"] == lehi and data["collect_area_slug"] == "ut-lehi"
    assert data["city_area_id"] == lehi and data["county"] == "Utah"


def test_city_comes_from_the_polygon_not_from_the_text(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000104", at=COTTONWOOD_HEIGHTS, city="Cottonwd Hts"))
    assert data["city_area_id"] == area_id(areas, "ut-cottonwood-heights")
    assert data["collect_area_id"] == area_id(areas, "ut-salt-lake-county")
    assert data["city"] == "Cottonwd Hts"  # The source text stays as display text only.
    assert data["county"] == "Salt Lake"


def test_a_wrong_city_text_does_not_change_the_area(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000105", at=MIDVALE, city="West Valley"))
    assert data["city_area_id"] == area_id(areas, "ut-midvale")


def test_an_unincorporated_slco_point_has_no_city_area(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000106", at=SLCO_UNINCORPORATED))
    assert data["collect_area_id"] == area_id(areas, "ut-salt-lake-county")
    assert data["city_area_id"] is None and data["zip_area_id"] is None


def test_a_meridian_point_is_in_ada_county_and_meridian(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000107", at=MERIDIAN, zip_code="83642"))
    assert data["collect_area_id"] == area_id(areas, "id-ada-county")
    assert data["city_area_id"] == area_id(areas, "id-meridian") and data["county"] == "Ada"


def test_a_point_in_a_hole_of_a_city_is_not_in_the_city(areas: r.AreaIndex) -> None:
    """Meridian has holes (unincorporated islands). A point in a hole is in Ada County only."""
    _, all_areas = areas_seed.load()
    meridian = next(a for a in all_areas if a.slug == "id-meridian").geometry
    hole_point = None
    for polygon in meridian["coordinates"]:
        for hole in polygon[1:]:
            ring = [(float(x), float(y)) for x, y, *_ in hole]
            cx = sum(p[0] for p in ring[:-1]) / (len(ring) - 1)
            cy = sum(p[1] for p in ring[:-1]) / (len(ring) - 1)
            if ring_contains(ring, (cx, cy)) and any(
                ring_contains(o, (cx, cy)) for o in outer_rings(meridian)
            ):
                hole_point = (cx, cy)
                break
        if hole_point:
            break
    assert hole_point is not None
    assert areas.by_slug("id-meridian").contains(*hole_point) is False
    data = one(connector(areas), make_home("990000108", at=hole_point))
    assert data["city_area_id"] != area_id(areas, "id-meridian")
    assert data["collect_area_id"] == area_id(areas, "id-ada-county")


def test_area_index_from_seed_has_the_three_collection_areas(areas: r.AreaIndex) -> None:
    assert sorted(a.slug for a in areas.collect_areas) == ["id-ada-county", "ut-lehi", "ut-salt-lake-county"]


def test_normalize_needs_the_areas() -> None:
    conn = r.RealtyApiRedfinConnector(now=NOW)
    with pytest.raises(r.ConnectorNotPreparedError):
        conn.normalize(item(make_home()))


def test_an_approximate_point_is_kept_with_a_flag_and_a_warning(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000109", centroid_level=5))
    assert data["location_approximate"] is True and r.WARN_LOCATION_APPROXIMATE in data["warnings"]


# ---------------------------------------------------------------- builder plans and listing kind


@pytest.mark.parametrize(
    ("sashes", "listing_type"),
    [([(99, "FLOOR PLAN")], 1), ([(17, "Ready to Build"), (18, "New Construction")], 1), (None, 5)],
)
def test_builder_plan_rows_get_is_builder_plan(
    areas: r.AreaIndex, sashes: list[tuple[int, str]] | None, listing_type: int
) -> None:
    data = one(connector(areas), make_home("990000201", sashes=sashes, listing_type=listing_type))
    assert data["is_builder_plan"] is True and data["listing_kind"] == "builder_plan"


def test_a_floor_plan_sash_name_in_other_case_is_a_builder_plan(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000202", sashes=[(0, "Floor Plan")]))
    assert data["is_builder_plan"] is True


def test_new_construction_alone_is_not_a_builder_plan(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000203", sashes=[(18, "New Construction")]))
    assert data["is_builder_plan"] is False and data["listing_kind"] == "mls"


def test_type_4_gives_other_and_a_warning_count(areas: r.AreaIndex) -> None:
    conn = connector(areas)
    a = one(conn, make_home("990000204", listing_type=4))
    b = one(conn, make_home("990000205", listing_type=4))
    assert a["listing_kind"] == b["listing_kind"] == "other"
    assert a["is_builder_plan"] is False
    assert "listing_type_other:4" in a["warnings"]
    assert conn.stats.warnings["listing_type_other"] == 2


def test_type_1_is_mls_and_type_2_is_fsbo(areas: r.AreaIndex) -> None:
    conn = connector(areas)
    assert one(conn, make_home("990000206", listing_type=1))["listing_kind"] == "mls"
    assert one(conn, make_home("990000207", listing_type=2))["listing_kind"] == "fsbo"


# ---------------------------------------------------------------- field map (design section 4.3)


def test_field_map_of_a_normal_row(areas: r.AreaIndex) -> None:
    home = make_home(
        "990000301",
        sashes=[(10, "Open House"), (7, "New")],
        beds=4,
        baths=2.75,
        sqftInfo={"amount": "2500", "displayLevel": 1},
        lotSize={"amount": "7405", "displayLevel": 1},
        yearBuilt={"yearBuilt": 1998, "displayLevel": 1},
        hoaDues={"amount": "125", "displayLevel": 1},
        daysOnMarket={
            "listingAddedDate": "2026-11-03T23:30:00-07:00",
            "daysOnMarket": "11",
            "displayLevel": 1,
        },
        openHouses=[
            {"openHouseStart": "2026-11-10T10:00:00-07:00", "openHouseEnd": "2026-11-10T12:00:00-07:00"},
            {"openHouseStart": "2026-11-21T13:00:00-07:00", "openHouseEnd": "2026-11-21T15:00:00-07:00"},
            {"openHouseStart": "2026-11-15T13:00:00-07:00", "openHouseEnd": "2026-11-15T15:00:00-07:00"},
        ],
        mlsId="1880001",
        brokers={"listingBrokerAndAgent": {"agentName": "Test Agent", "brokerName": "Test Office"}},
    )
    data = one(connector(areas), home)
    assert data["listing_ref"] == "890000301"
    assert data["portal_path"] == "/UT/Testville/101-Example-Way-84999/home/990000301"
    assert data["mls_number"] == "1880001"
    assert (data["address_line"], data["unit"], data["state"], data["postal_code"]) == (
        "101 Example Way",
        None,
        "UT",
        "84999",
    )
    assert data["address_key"] == "101 example way||84999"
    assert (data["lon"], data["lat"]) == MIDVALE
    assert (data["status"], data["status_code"]) == ("active", 1)
    assert data["list_price"] == 401_000
    assert (data["beds"], data["baths"], data["sqft"], data["lot_sqft"], data["year_built"]) == (
        4,
        Decimal("2.8"),
        2500,
        7405,
        1998,
    )
    assert data["hoa_fee_monthly"] == 125
    assert data["list_date"] == date(2026, 11, 3)  # Local date in America/Denver, not the UTC date.
    assert data["open_house_at"] == datetime.fromisoformat("2026-11-15T13:00:00-07:00")
    assert [o[0] for o in data["open_houses"]] == [
        datetime.fromisoformat("2026-11-10T10:00:00-07:00"),
        datetime.fromisoformat("2026-11-15T13:00:00-07:00"),
        datetime.fromisoformat("2026-11-21T13:00:00-07:00"),
    ]
    assert (data["listing_agent"], data["listing_office"]) == ("Test Agent", "Test Office")
    assert data["photo_count"] == len(home["photoUrls"]["mediumRes"])
    assert data["photos"][0] == (home["photoUrls"]["mediumRes"][0], home["photoUrls"]["highRes"][0])
    assert data["property_type"] == "single_family" and data["property_type_code"] == 6
    assert data["warnings"] == ()


def test_the_listing_ref_is_the_listing_id(areas: r.AreaIndex) -> None:
    home = make_home("990000302")
    assert one(connector(areas), home)["listing_ref"] == home["listingId"]


def test_unit_from_unit_number(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000303", street="55 Test Ct #204", unit="#204"))
    assert data["unit"] == "204" and data["address_key"] == "55 test ct|204|84999"
    assert data["address_line"] == "55 Test Ct #204"


def test_unit_parsed_from_the_street_line_when_unit_number_is_absent(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000304", street="55 Test Ct Unit 12b"))
    assert data["unit"] == "12B" and data["address_key"] == "55 test ct|12b|84999"


def test_address_key_agrees_with_the_legacy_formula() -> None:
    # db/migrate_legacy/listings.sql: lower street base, only [a-z0-9 ], one space, then |unit|zip.
    assert r.address_key("123 N. Main St.", None, "83702") == "123 n main st||83702"
    assert r.address_key("  77  W  Elm-Ln Apt 3 ", None, "84101") == "77 w elmln|3|84101"
    assert r.address_key("9 A St", "C-2", None) == "9 a st|c-2|"


def test_a_row_with_no_street_line_is_kept(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000305", street=None))
    assert data["address_line"] == r.NO_STREET_TEXT
    assert data["address_key"] == "no-street|redfin:990000305"
    assert r.WARN_NO_STREET in data["warnings"]


def test_a_row_with_no_zip_is_kept(areas: r.AreaIndex) -> None:
    data = one(connector(areas), make_home("990000306", zip_code=None))
    assert data["postal_code"] is None and data["address_key"] == "101 example way||"


def test_a_zip_plus_four_keeps_five_digits(areas: r.AreaIndex) -> None:
    assert one(connector(areas), make_home("990000307", zip_code="84047-1234"))["postal_code"] == "84047"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (3, "condo"),
        (4, "multi_family"),
        (5, "multi_family"),
        (6, "single_family"),
        (8, "land"),
        (10, "manufactured"),
        (13, "townhouse"),
        (1, "other"),
        (2, "other"),
        (7, "other"),
        (99, "other"),
        (None, None),
    ],
)
def test_property_type_codes(areas: r.AreaIndex, code: int | None, expected: str | None) -> None:
    assert one(connector(areas), make_home("990000308", property_type=code))["property_type"] == expected


def test_status_codes_and_warnings(areas: r.AreaIndex) -> None:
    conn = connector(areas)
    assert one(conn, make_home("990000401", status=8))["status"] == "coming_soon"
    assert one(conn, make_home("990000402", status=128))["status"] == "pending"
    sold = one(conn, make_home("990000403", status=4))
    assert sold["status"] == "unknown" and "status_unknown_code:4" in sold["warnings"]
    none = one(conn, make_home("990000404", status=None))
    assert none["status"] == "unknown" and "status_null" in none["warnings"]
    assert conn.stats.warnings["status_unknown_code"] == 1 and conn.stats.warnings["status_null"] == 1


@pytest.mark.parametrize(
    ("field_name", "value", "column"),
    [
        ("beds", 400, "beds"),
        ("baths", 150.0, "baths"),
        ("sqftInfo", {"amount": "900000", "displayLevel": 1}, "sqft"),
        ("lotSize", {"amount": "9000000000", "displayLevel": 1}, "lot_sqft"),
        ("yearBuilt", {"yearBuilt": 20260, "displayLevel": 1}, "year_built"),
        ("hoaDues", {"amount": "250000", "displayLevel": 1}, "hoa_fee_monthly"),
    ],
)
def test_a_value_outside_the_column_range_becomes_null_with_a_warning(
    areas: r.AreaIndex, field_name: str, value: Any, column: str
) -> None:
    data = one(connector(areas), make_home("990000501", **{field_name: value}))
    assert data[column] is None and f"{r.WARN_VALUE_RANGE}:{column}" in data["warnings"]


def test_a_price_over_the_int_range_is_rejected(areas: r.AreaIndex) -> None:
    with pytest.raises(RejectRecord):
        connector(areas, stored={"990000502"}).normalize(item(make_home("990000502", price="3000000000")))


def test_a_non_numeric_price_is_rejected(areas: r.AreaIndex) -> None:
    with pytest.raises(RejectRecord) as info:
        connector(areas).normalize(item(make_home("990000503", price="call agent")))
    assert "priceInfo.amount" in info.value.reason and "call agent" not in info.value.reason


def test_an_external_id_that_differs_from_the_payload_is_rejected(areas: r.AreaIndex) -> None:
    with pytest.raises(RejectRecord):
        connector(areas).normalize(RawItem(external_id="redfin:1", payload=make_home("990000504")))


def test_a_payload_that_is_not_an_object_is_rejected(areas: r.AreaIndex) -> None:
    with pytest.raises(RejectRecord):
        connector(areas).normalize(RawItem(external_id="redfin:990000505", payload_text="not json"))


def test_normalize_is_repeatable(areas: r.AreaIndex) -> None:
    home = make_home("990000506", openHouses=[{"openHouseStart": "2026-11-21T13:00:00-07:00"}])
    conn = connector(areas)
    assert one(conn, home) == one(conn, copy.deepcopy(home))


# ---------------------------------------------------------------- fetch: dedupe and full parts


@dataclass
class FakeResponse:
    status_code: int
    headers: dict[str, str]
    content: bytes


class FakeHttp:
    """Returns one scripted page for each request. It records the part and the page."""

    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages = pages
        self.calls: list[dict[str, Any]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, "params": kwargs.get("params", {})})
        body = self.pages[len(self.calls) - 1]
        return FakeResponse(200, {"x-credits-remaining": "1000"}, json.dumps(body).encode())


@dataclass
class FakeCtx:
    http: FakeHttp
    complete: bool = False
    params: dict[str, Any] = field(default_factory=dict)

    def mark_complete(self) -> None:
        self.complete = True


RING = [[-111.95, 40.40], [-111.80, 40.40], [-111.80, 40.50], [-111.95, 40.50], [-111.95, 40.40]]


def parts(*area_ids: int) -> list[SearchPart]:
    return [
        SearchPart(i + 1, r.PROVIDER_KEY, a, "polygon", {"polygon": RING}, label=f"t{i + 1:02d}")
        for i, a in enumerate(area_ids)
    ]


def fetch_all(conn: r.RealtyApiRedfinConnector, ctx: FakeCtx) -> list[RawItem]:
    async def go() -> list[RawItem]:
        out: list[RawItem] = []
        for request in conn.plan(None, ctx.params):
            out.extend(await conn.fetch(ctx, request))  # type: ignore[arg-type]
        return out

    return asyncio.run(go())


def fetch_connector(areas: r.AreaIndex, plan: list[SearchPart]) -> r.RealtyApiRedfinConnector:
    return r.RealtyApiRedfinConnector(
        api_key=ApiKey(FAKE_KEY), areas=areas, stored_property_ids=set(), parts=plan, now=NOW
    )


def test_a_duplicate_property_id_gives_one_row(areas: r.AreaIndex) -> None:
    a, b, c = make_home("990000601"), make_home("990000602"), make_home("990000603")
    # The same property is on page 1 of part 1 twice, and again on part 2 with another price.
    later = make_home("990000602", price="455000")
    http = FakeHttp([page(a, b, copy.deepcopy(b)), page(later, c)])
    conn = fetch_connector(areas, parts(1, 1))
    items = fetch_all(conn, FakeCtx(http))
    assert [i.external_id for i in items] == ["redfin:990000601", "redfin:990000602", "redfin:990000603"]
    assert items[1].payload["priceInfo"]["amount"] == "401000"  # The first sighting wins.
    assert conn.stats.duplicates == 2 and conn.stats.rows == 5 and conn.stats.unique_rows == 3
    assert conn.stats.part_rows == {1: 3, 2: 2}


def bad_home(pid: str) -> dict[str, Any]:
    """Return one homeData object that fails the schema check: it has no coordinates."""
    home = make_home(pid)
    del home["addressInfo"]["centroid"]
    return home


def check_slco(conn: r.RealtyApiRedfinConnector, areas: r.AreaIndex) -> Any:
    from scout.ingest import reconcile as rc

    slco = area_id(areas, "ut-salt-lake-county")
    enabled = [rc.PartBaseline(p.id, p.label, None) for p in conn.planned_parts]
    return rc.check_area(slco, enabled, conn.stats.part_reads.values(), previous_unique=None)


def test_a_schema_reject_on_the_page_keeps_a_raw_record_and_counts_no_mismatch(
    areas: r.AreaIndex,
) -> None:
    # 1 bad row in 100 (1 percent, below the 2 percent limit of the page).
    slco = area_id(areas, "ut-salt-lake-county")
    homes = [make_home(f"99000{n:04d}") for n in range(100)]
    homes[37] = bad_home("990000037")
    plan = [SearchPart(1, r.PROVIDER_KEY, slco, "polygon", {"polygon": RING}, label="t01")]
    conn = fetch_connector(areas, plan)
    items = fetch_all(conn, FakeCtx(FakeHttp([page(*homes)])))

    assert len(items) == 100 and conn.stats.reject_rows == 1 and conn.stats.unique_rows == 100
    bad = items[37]
    assert bad.external_id == "redfin:990000037" and bad.payload == homes[37] and bad.hash_basis is None
    with pytest.raises(RejectRecord):
        conn.normalize(bad)
    read = conn.stats.part_reads[1]
    assert read.source_rows == 100 and len(read.property_ids) == 100
    assert read.property_ids[37] == "990000037"
    check = check_slco(conn, areas)
    assert check.complete and (check.source_rows, check.unique_rows) == (100, 100)


def test_a_schema_reject_with_no_property_id_makes_count_mismatch(areas: r.AreaIndex) -> None:
    from scout.ingest import reconcile as rc

    slco = area_id(areas, "ut-salt-lake-county")
    homes = [make_home(f"99000{n:04d}") for n in range(100)]
    homes[5] = bad_home("990000005")
    del homes[5]["propertyId"]
    plan = [SearchPart(1, r.PROVIDER_KEY, slco, "polygon", {"polygon": RING}, label="t01")]
    conn = fetch_connector(areas, plan)
    items = fetch_all(conn, FakeCtx(FakeHttp([page(*homes)])))

    assert len(items) == 99 and conn.stats.reject_rows == 1
    assert check_slco(conn, areas).reasons == (rc.REASON_COUNT_MISMATCH,)


class NoteCtx(FakeCtx):
    """A context whose gate records each failure note."""

    def __init__(self, http: FakeHttp) -> None:
        super().__init__(http)
        self.notes: list[tuple[str, dict[str, Any]]] = []

        async def note_failure(reason_code: str, detail: dict[str, Any]) -> None:
            self.notes.append((reason_code, dict(detail)))

        http.note_failure = note_failure  # type: ignore[attr-defined]


def test_a_page_that_fails_the_schema_check_keeps_its_raw_rows_and_then_stops_the_run(
    areas: r.AreaIndex,
) -> None:
    # 5 bad rows in 100 (5 percent, above the 2 percent limit of the page). Design section 8.3, rule 5.
    homes = [make_home(f"99001{n:04d}") for n in range(100)]
    for n in range(5):
        homes[n] = bad_home(f"99001{n:04d}")
    del homes[4]["propertyId"]
    body = page(*homes)
    body["searchResults"].append("not a row")
    conn = fetch_connector(areas, parts(1, 1))
    ctx = NoteCtx(FakeHttp([body]))
    plan = conn.plan(None, {})

    items = asyncio.run(conn.fetch(ctx, plan[0]))  # type: ignore[arg-type]

    assert ctx.notes == [("schema_failure", {"part_id": 1, "page": 1})]
    by_id = {i.external_id: i for i in items}
    assert len(items) == 100 and len(by_id) == 100
    # A row with a propertyId keeps the raw record id of its listing. A reprocess can read it.
    assert by_id["redfin:990010000"].payload == homes[0] and by_id["redfin:990010000"].hash_basis is None
    assert by_id["redfin:990010050"].payload == homes[50]
    assert by_id["redfin:990010050"].hash_basis == r.hash_basis(r.parse_row({"homeData": homes[50]}).home)
    # One page record keeps the envelope and each row that has no raw record of its own.
    page_item = by_id["redfin:schema-failure:1:p1"]
    assert page_item.payload["part_id"] == 1 and page_item.payload["page"] == 1
    assert page_item.payload["response"]["resultCount"] == 100
    assert page_item.payload["response"]["searchResults"] == [
        {"defaultExtension": {}, "homeData": homes[4]},
        "not a row",
    ]
    with pytest.raises(RejectRecord):
        r.RealtyApiRedfinConnector(areas=areas).normalize(page_item)

    # The run stops: no part read, no complete pull, and each later step raises the failure.
    assert conn.stats.part_reads == {} and conn.stats.parts_done == 0 and not ctx.complete
    with pytest.raises(r.SearchSchemaFailure):
        asyncio.run(conn.fetch(ctx, plan[1]))  # type: ignore[arg-type]
    assert len(ctx.http.calls) == 1  # The second part sends no request.
    with pytest.raises(r.SearchSchemaFailure):
        conn.normalize(by_id["redfin:990010050"])
    with pytest.raises(r.SearchSchemaFailure):
        asyncio.run(conn.finish(None, ctx))  # type: ignore[arg-type]


def test_a_bad_envelope_keeps_the_response_in_one_page_record(areas: r.AreaIndex) -> None:
    conn = fetch_connector(areas, parts(1))
    ctx = NoteCtx(FakeHttp([{"message": "Success", "nextPage": False, "newField": {"a": 1}}]))
    items = asyncio.run(conn.fetch(ctx, conn.plan(None, {})[0]))  # type: ignore[arg-type]
    assert [i.external_id for i in items] == ["redfin:schema-failure:1:p1"]
    assert items[0].payload["response"] == {"message": "Success", "nextPage": False, "newField": {"a": 1}}
    assert "searchResults" in items[0].payload["reason"]
    with pytest.raises(r.SearchSchemaFailure):
        conn.normalize(items[0])


def test_a_failure_on_page_2_keeps_the_rows_of_page_1_and_skips_a_seen_property(
    areas: r.AreaIndex,
) -> None:
    first = [make_home(f"99002{n:04d}") for n in range(3)]
    second = [bad_home("990020000"), bad_home("990020007"), make_home("990020008")]
    conn = fetch_connector(areas, parts(1))
    ctx = NoteCtx(FakeHttp([page(*first, next_page=True), page(*second)]))
    items = asyncio.run(conn.fetch(ctx, conn.plan(None, {})[0]))  # type: ignore[arg-type]
    # The run stored 990020000 from page 1. The first sighting wins.
    assert [i.external_id for i in items] == [
        "redfin:990020000",
        "redfin:990020001",
        "redfin:990020002",
        "redfin:990020007",
        "redfin:990020008",
    ]
    assert items[0].payload == first[0]
    assert ctx.notes == [("schema_failure", {"part_id": 1, "page": 2})]


def test_a_valid_row_replaces_an_earlier_reject_of_the_same_property(areas: r.AreaIndex) -> None:
    good = make_home("990000641")
    others = [make_home(f"99000{n:04d}") for n in range(700, 760)]
    http = FakeHttp([page(bad_home("990000641"), *others), page(good)])
    conn = fetch_connector(areas, parts(1, 1))
    items = fetch_all(conn, FakeCtx(http))
    mine = [i for i in items if i.external_id == "redfin:990000641"]
    assert len(mine) == 2 and mine[0].hash_basis is None and mine[1].payload == good
    assert conn.normalize(mine[1])[0].entity_type == "listing"
    assert conn.stats.unique_rows == 61 and conn.stats.duplicates == 1

    # A reject after a valid row of the same property gives no raw item.
    http = FakeHttp([page(good), page(bad_home("990000641"), *others)])
    conn = fetch_connector(areas, parts(1, 1))
    items = fetch_all(conn, FakeCtx(http))
    assert [i.external_id for i in items].count("redfin:990000641") == 1
    assert conn.stats.duplicates == 1


def test_the_raw_payload_is_the_home_data_object(areas: r.AreaIndex) -> None:
    home = make_home("990000604")
    items = fetch_all(fetch_connector(areas, parts(1)), FakeCtx(FakeHttp([page(home)])))
    assert items[0].payload == home and items[0].external_id == "redfin:990000604"


def test_fetch_marks_the_run_complete_when_no_part_is_full(areas: r.AreaIndex) -> None:
    ctx = FakeCtx(FakeHttp([page(make_home("990000611")), page(make_home("990000612"))]))
    fetch_all(fetch_connector(areas, parts(1, 1)), ctx)
    assert ctx.complete is True and len(ctx.http.calls) == 2


def test_a_full_part_reads_page_2_and_the_run_is_not_complete(areas: r.AreaIndex) -> None:
    ctx = FakeCtx(
        FakeHttp(
            [
                page(make_home("990000621"), next_page=True),
                page(make_home("990000622")),
                page(make_home("990000623")),
            ]
        )
    )
    conn = fetch_connector(areas, parts(1, 1))
    items = fetch_all(conn, ctx)
    assert [c["params"]["page"] for c in ctx.http.calls] == [1, 2, 1]
    assert len(items) == 3 and conn.stats.full_parts == {1} and ctx.complete is False


def test_fetch_sends_the_key_only_in_the_header(areas: r.AreaIndex) -> None:
    ctx = FakeCtx(FakeHttp([page(make_home("990000631"))]))
    fetch_all(fetch_connector(areas, parts(1)), ctx)
    assert FAKE_KEY not in json.dumps(ctx.http.calls)


def test_plan_follows_the_run_area_and_the_part_ids(areas: r.AreaIndex) -> None:
    conn = fetch_connector(areas, parts(7, 8, 8))
    assert [p.id for p in conn.plan(None, {})] == [1, 2, 3]
    from scout.ingest.connector import AreaRef

    assert [p.id for p in conn.plan(AreaRef(8, "x", "x", "utah"), {})] == [2, 3]
    assert [p.id for p in conn.plan(None, {"part_ids": [3]})] == [3]


def test_plan_needs_prepare() -> None:
    with pytest.raises(r.ConnectorNotPreparedError):
        r.RealtyApiRedfinConnector(now=NOW).plan(None, {})


def test_the_connector_is_registered() -> None:
    conn = get_connector("realtyapi-redfin")
    assert isinstance(conn, r.RealtyApiRedfinConnector)
    assert (conn.source_slug, conn.provider_key) == ("realtyapi-redfin", "realtyapi-redfin")


def test_the_module_does_not_import_an_http_client() -> None:
    text = Path(r.__file__).read_text(encoding="utf-8")
    for name in ("httpx", "requests", "urllib.request", "aiohttp", "socket"):
        assert f"import {name}" not in text and f"from {name}" not in text
