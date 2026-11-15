"""Unit tests of the activity and plan rules of the area report (work package AI-4).

Sources: subsystem-area-intel.md sections 3.2, 3.3, 3.4 (steps 10 and 11) and row AI-4.
These tests need no database and no network.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from scout.records.activity import (
    LayerSpec,
    band_for,
    map_layer_features,
    merge_geometries,
    parse_where,
    plan_group,
    to_date,
    where_keeps,
)
from scout.records.gis_layers_seed import load_catalog
from tests.records.area_report_fixtures import (
    BOISE_LAT,
    BOISE_LON,
    UDOT_LOCAL_PINS,
    epoch_ms,
    feature,
    line,
    point,
    square,
    udot_features,
)

TODAY = date(2026, 11, 15)
CATALOG = load_catalog()


def spec(key: str, **changes: Any) -> LayerSpec:
    """Return the LayerSpec of a row of scout/data/gis_layers.yaml."""
    layer = CATALOG.layer(key)
    row = {
        "key": layer.key,
        "provider_key": layer.provider,
        "source_slug": layer.source,
        "source_id": 1,
        "parts": list(layer.parts),
        "item_table": layer.item_table,
        "item_kind": layer.item_kind,
        "url": layer.url,
        "geometry_type": layer.geometry,
        "area_slugs": list(layer.areas),
        "query_mode": layer.query_mode,
        "out_fields": list(layer.out_fields),
        "strip_fields": list(layer.strip_fields),
        "where_filter": layer.where_filter,
        "deny_ids": list(layer.deny_ids),
        "field_map": layer.field_map,
        "group_field": layer.group_field,
        "state": layer.state,
        "fallback_for": layer.fallback_for,
    }
    row.update(changes)
    return LayerSpec.from_row(row)


# Bands and plan groups ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("meters", "band"),
    [
        (0.0, "0.25"),
        (300.0, "0.25"),
        (402.3, "0.25"),
        (402.4, "0.50"),
        (700.0, "0.50"),
        (804.7, "1.00"),
        (1500.0, "1.00"),
        (1609.3, "1.00"),
    ],
)
def test_band_for_each_distance(meters: float, band: str) -> None:
    assert band_for(meters) == Decimal(band)


def test_band_for_a_distance_over_1_mile_is_none() -> None:
    assert band_for(1700.0) is None
    assert band_for(-1.0) is None
    assert band_for(float("nan")) is None


def test_plan_items_after_2031_are_long_range() -> None:
    assert plan_group(2031, TODAY) == "default"
    assert plan_group(2032, TODAY) == "long_range"
    assert plan_group(2026, TODAY) == "default"
    # An item with no start year shows by default (design section 3.2).
    assert plan_group(None, TODAY) == "default"


# Values ------------------------------------------------------------------------------------------------


def test_to_date_reads_each_source_form() -> None:
    assert to_date(epoch_ms(date(2026, 11, 14))) == date(2026, 11, 14)
    assert to_date("2027-08-20") == date(2027, 8, 20)
    assert to_date("2027-08-20T06:00:00Z") == date(2027, 8, 20)
    assert to_date("8/20/2027") == date(2027, 8, 20)
    assert to_date("not a date") is None
    assert to_date(None) is None
    assert to_date(True) is None
    assert to_date(10**18) is None


def test_where_rule_forms() -> None:
    keep = parse_where("pin_stat_nm IN ('Under Construction', 'Advertised', 'STIP')")
    assert keep is not None
    assert where_keeps(keep, {"pin_stat_nm": "Advertised"})
    assert not where_keeps(keep, {"pin_stat_nm": "Concept"})
    assert not where_keeps(keep, {"pin_stat_nm": None})
    drop = parse_where("status IS NULL OR status NOT IN ('Built', 'Denied', 'Withdrawn')")
    assert drop is not None
    assert where_keeps(drop, {"status": None})
    assert where_keeps(drop, {"status": "Approved"})
    assert not where_keeps(drop, {"status": "built "})
    equal = parse_where("make_public = 'Yes'")
    assert equal is not None
    assert not where_keeps(equal, {"make_public": "No"})
    # The rule cannot read a field that the response does not have. It then keeps the feature.
    assert where_keeps(equal, {"Project_Name": "x"})
    assert parse_where("a = 1 AND b LIKE '%x%'") is None
    assert parse_where(None) is None


def test_merge_geometries() -> None:
    a = line(0.0, 0.0, 10.0)
    b = line(0.0, 0.0, 20.0)
    merged = merge_geometries([a, b, a])
    assert merged is not None and merged["type"] == "MultiLineString"
    assert len(merged["coordinates"]) == 2
    assert merge_geometries([point(1.0, 2.0)]) == point(1.0, 2.0)
    mixed = merge_geometries([point(1.0, 2.0), a])
    assert mixed is not None and mixed["type"] == "GeometryCollection"
    assert merge_geometries([None, None]) is None


# Layer rules -------------------------------------------------------------------------------------------


def test_udot_765_segments_of_7_pins_give_5_items() -> None:
    result = map_layer_features(spec("udot_projects"), udot_features(), today=TODAY)
    assert len(result.items) == 5
    assert sorted(item.external_id for item in result.items) == sorted(str(p) for p in UDOT_LOCAL_PINS)
    # The count is in features: 110 segments for each of the 2 statewide pins.
    assert result.dropped["denied_id"] == 220
    item = result.items[0]
    assert item.table == "activity_item" and item.kind == "road_project"
    assert item.columns["group_id"] == item.external_id
    assert item.columns["agency"] == "UDOT"
    assert item.columns["starts_on"] == date(2026, 4, 1)
    assert item.columns["ends_on"] == date(2027, 10, 1)
    assert item.columns["value_usd"] == Decimal("1250000.00") + int(item.external_id)
    assert item.geometry is not None and item.geometry["type"] == "MultiLineString"
    # The segments of one pin have equal attributes. The raw record holds each different row one time.
    assert len(item.raw_rows) == 1
    assert item.detail["route_id"] == "0089P"
    assert "pin_desc" not in item.detail


def test_udot_status_outside_the_keep_list_gives_no_item() -> None:
    rows = udot_features()[:7]
    concept = [feature({**f.attributes, "pin_stat_nm": "Concept"}, f.geometry) for f in rows]
    result = map_layer_features(spec("udot_projects"), concept, today=TODAY)
    assert result.items == ()
    # 2 of the 7 segments belong to the statewide pins. The deny list removes them first.
    assert result.dropped == {"no_id": 0, "denied_id": 2, "where": 5, "ended": 0}


def test_achd_rita_with_finish_before_today_gives_no_item() -> None:
    def row(gid: str, finish: date) -> Any:
        return feature(
            {
                "GlobalID": gid,
                "PROJECT_STATUS": "Current Projects",
                "ROADWAY": "W State St",
                "LOCATION": "16th St to 23rd St",
                "START": epoch_ms(date(2026, 9, 1)),
                "FINISH": epoch_ms(finish),
                "CITY": "Boise",
                "PURPOSE": "Utility work",
                "TYPE": "Lane restriction",
                "CONTRACTOR": "A contractor company",
                "PERMITNO": "P-1",
                "PROJ_NO": "R-1",
            },
            line(BOISE_LON, BOISE_LAT, 100.0),
        )

    layer = spec("achd_rita_projects")
    ended = map_layer_features(layer, [row("{A}", date(2026, 11, 14))], today=TODAY)
    assert ended.items == ()
    assert ended.dropped["ended"] == 1
    current = map_layer_features(layer, [row("{B}", TODAY), row("{C}", date(2027, 1, 5))], today=TODAY)
    assert [i.external_id for i in current.items] == ["{B}", "{C}"]
    assert current.items[0].columns["ends_on"] == TODAY
    assert current.items[0].columns["title"] == "W State St"


def test_compass_built_gives_no_item() -> None:
    def row(pid: int, status: str | None) -> Any:
        return feature(
            {
                "projectid": pid,
                "dev_name": f"Subdivision {pid}",
                "agency": "Meridian",
                "appdate": epoch_ms(date(2026, 5, 1)),
                "type": "Preliminary Plat",
                "status": status,
                "resunits_total": 42,
                "sfunits": 42,
                "mfunits": 0,
                "thunits": 0,
                "commsqft": 0,
                "landusetype": "Residential",
            },
            square(BOISE_LON, BOISE_LAT),
        )

    layer = spec("compass_entitlements")
    built = map_layer_features(layer, [row(1, "Built")], today=TODAY)
    assert built.items == ()
    assert built.dropped["where"] == 1
    rows = [row(2, "Approved"), row(3, "Denied"), row(4, "Withdrawn"), row(5, None)]
    kept = map_layer_features(layer, rows, today=TODAY)
    assert [i.external_id for i in kept.items] == ["2", "5"]
    assert kept.items[0].columns["housing_units"] == 42
    assert kept.items[0].columns["agency"] == "Meridian"


def test_boise_child_records_group_under_the_parent() -> None:
    def row(rid: str, parent: str | None) -> Any:
        return feature(
            {
                "RecordID": rid,
                "ParentRecordID": parent,
                "RecordName": f"Record {rid}",
                "RecordType": "Design Review",
                "Status": "In Review",
                "AddToTrackerDate": epoch_ms(date(2026, 10, 1)),
                "PropertyAddress": "100 N 8th St",
                "HearingBody": "Planning and Zoning Commission",
                "NextHearingDate": epoch_ms(date(2026, 12, 7)),
                "ZoningCode": "MX-5",
                "Description": "A mixed-use building.",
                "Website": "https://example.org/record/" + rid,
            },
            square(BOISE_LON, BOISE_LAT),
        )

    rows = [row("PUD26-00010", None), row("DRH26-00100", "PUD26-00010"), row("SUB26-00020", "PUD26-00010")]
    result = map_layer_features(spec("boise_tracker"), rows, today=TODAY)
    assert len(result.items) == 3
    assert {i.columns["group_id"] for i in result.items} == {"PUD26-00010"}
    assert result.items[1].columns["hearing_on"] == date(2026, 12, 7)
    assert result.items[1].columns["link_url"] == "https://example.org/record/DRH26-00100"
    other = map_layer_features(spec("boise_tracker"), [row("CAR26-00001", None)], today=TODAY)
    assert other.items[0].columns["group_id"] == "CAR26-00001"


def test_plan_start_year_from_a_phase_map_and_from_a_year_field() -> None:
    def rtp(uid: str, phase: Any) -> Any:
        return feature(
            {
                "unique_id": uid,
                "name": f"Road {uid}",
                "description": "Widening",
                "phase": phase,
                "cost": "12,500,000",
                "factsheet": "https://example.org/fact/" + uid,
                "jurisdiction": "Salt Lake City",
            },
            line(0.0, 40.0, 50.0),
        )

    result = map_layer_features(
        spec("wfrc_rtp_roads"), [rtp("R-1", 1), rtp("R-2", "2"), rtp("R-9", "x")], today=TODAY
    )
    years = {i.external_id: i.columns["start_year"] for i in result.items}
    assert years == {"R-1": 2023, "R-2": 2033, "R-9": None}
    assert result.items[0].columns["plan_name"] == "WFRC RTP 2023-2050"
    assert result.items[0].columns["cost_usd"] == Decimal("12500000.00")
    assert result.items[0].columns["plan_url"] == "https://example.org/fact/R-1"
    assert [plan_group(y, TODAY) for y in (2023, 2033, None)] == ["default", "long_range", "default"]

    itip = feature(
        {"KeyNo": 23456, "ProgramYear": "Preliminary", "Location": "Linder Rd", "Total_Est": 900000},
        point(BOISE_LON, BOISE_LAT),
    )
    item = map_layer_features(spec("itd_itip_points_state"), [itip], today=TODAY).items[0]
    assert item.columns["start_year"] is None
    assert item.external_id == "23456"


def test_feature_with_no_geometry_is_unplaced() -> None:
    row = feature(
        {
            "PermitNumber": "TRN2025-02242",
            "fullClosure": "no",
            "StartDate": "2025-08-20",
            "EndDate": "2027-08-20",
            "ClosureType": "Street",
            "StAddr": "262 W 1300 S",
        }
    )
    result = map_layer_features(spec("slc_closures"), [row], today=TODAY)
    assert result.items == ()
    assert len(result.unplaced) == 1
    item = result.unplaced[0]
    assert item.columns["full_closure"] is False
    assert item.columns["ends_on"] == date(2027, 8, 20)
    assert item.columns["title"] == "262 W 1300 S"


def test_permit_gets_a_normalized_parcel_number_and_no_bad_value() -> None:
    row = feature(
        {
            "PermitNumber": "BLD2024-01234",
            "PermitType": "Residential Building",
            "ParcelNumber": "15-13-428-019-0000",
            "FULL_": "1234 S 500 E",
            "WorkDescription": "  Kitchen remodel  ",
            "JobValue": -5,
            "NumberOfResidentialUnits": "1",
            "AppliedDate": epoch_ms(date(2024, 3, 1)),
            "ApplicationStatus": "Issued",
            "TotalSqFt": 250,
        },
        point(-111.89, 40.73),
    )
    result = map_layer_features(spec("slc_bldg_permits"), [row], today=TODAY)
    item = result.items[0]
    assert item.table == "permit" and item.kind == "building"
    assert item.columns["apn_norm"] == "15134280190000"
    assert item.columns["apn_raw"] == "15-13-428-019-0000"
    assert item.columns["work_desc"] == "Kitchen remodel"
    # A negative value breaks the CHECK of the column. The item keeps no value.
    assert item.columns["job_value"] is None
    assert item.columns["units"] == 1
    assert item.columns["applied_on"] == date(2024, 3, 1)
    assert item.detail == {"TotalSqFt": 250}
    assert item.source_stale is True


def test_feature_with_no_id_is_dropped() -> None:
    row = feature({"PermitNumber": None, "StAddr": "x"}, point(0.0, 0.0))
    result = map_layer_features(spec("slc_closures"), [row], today=TODAY)
    assert result.items == () and result.dropped["no_id"] == 1
