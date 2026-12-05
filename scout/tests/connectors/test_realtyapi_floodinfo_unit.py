"""Unit tests of the floodInfo batch rules (work package PC-7).

Acceptance check (subsystem-property-context.md section 10, row PC-7): floodInfo is selected only for zone A
or V or a saved listing, in the daily batch, under the cap of 200. These tests check the pure rules. The
database tests in tests/egress/test_pc7_floodinfo_db.py run the batch with a mock RealtyAPI host.
"""

from __future__ import annotations

import pytest

from scout.connectors import realtyapi_floodinfo as fi
from scout.ingest.connector import RawItem, RejectRecord, SkipRecord
from scout.jobs import usage
from scout.jobs.kinds import get_schedule_kind
from scout.records import insurance

TASK = fi.FloodTask(
    listing_id=42, county_fips="49035", apn="15134280190000", lon=-111.8910, lat=40.7608, saved=False
)


def test_the_cap_is_200_calls_each_month() -> None:
    assert fi.MONTHLY_CAP == usage.FLOOD_INFO_MONTHLY_CAP == 200
    assert fi.SOURCE_SLUG == usage.FLOOD_INFO_SOURCE == insurance.FLOOD_INFO_SOURCE


def test_the_batch_is_a_daily_schedule_kind() -> None:
    kind = get_schedule_kind(fi.SCHEDULE_KIND)
    assert kind is not None and kind.connector == fi.CONNECTOR_KEY and not kind.reprocess


def test_the_request_has_the_four_parameters() -> None:
    assert TASK.params() == {
        "fipsCode": "49035",
        "apn": "15134280190000",
        "lat": "40.760800",
        "lng": "-111.891000",
    }


@pytest.mark.parametrize(
    ("used", "room"),
    [(0, 200), (150, 50), (199, 1), (200, 0), (260, 0), (-5, 200)],
)
def test_cap_room(used: int, room: int) -> None:
    assert fi.cap_room(used) == room


@pytest.mark.parametrize(
    ("room", "days", "pace"),
    [(200, 30, 7), (200, 1, 200), (10, 16, 1), (0, 10, 0), (5, 0, 5)],
)
def test_zone_pace(room: int, days: int, pace: int) -> None:
    assert fi.zone_pace(room, days) == pace


def test_saved_listings_go_first_and_the_zone_backfill_keeps_its_pace() -> None:
    assert fi.plan_limits(used=0, days_left=30, max_calls=200, budget_room=500, saved_found=3) == (3, 7)


def test_the_plan_never_passes_the_cap() -> None:
    assert fi.plan_limits(used=199, days_left=1, max_calls=200, budget_room=500, saved_found=5) == (1, 0)
    assert fi.plan_limits(used=199, days_left=1, max_calls=200, budget_room=500, saved_found=0) == (0, 1)
    assert fi.plan_limits(used=200, days_left=1, max_calls=200, budget_room=500, saved_found=5) == (0, 0)
    for used in range(0, 201, 7):
        for saved_found in (0, 1, 50, 300):
            saved, zone = fi.plan_limits(
                used=used, days_left=1, max_calls=200, budget_room=10_000, saved_found=saved_found
            )
            assert used + saved + zone <= 200


def test_the_plan_keeps_the_budget_room_and_the_run_limit() -> None:
    assert fi.plan_limits(used=0, days_left=1, max_calls=200, budget_room=4, saved_found=3) == (3, 1)
    assert fi.plan_limits(used=0, days_left=1, max_calls=2, budget_room=500, saved_found=3) == (2, 0)
    assert fi.plan_limits(used=0, days_left=1, max_calls=200, budget_room=-3, saved_found=3) == (0, 0)


@pytest.mark.parametrize("value", [0, 201, "10", 1.5, True])
def test_a_bad_max_calls_parameter_is_refused(value: object) -> None:
    with pytest.raises(ValueError, match="max_calls"):
        fi.max_calls_param({"max_calls": value})


def test_the_default_run_limit_is_the_cap() -> None:
    assert fi.max_calls_param({}) == 200


def test_external_ids() -> None:
    assert fi.external_id(42) == "listing:42:floodinfo"
    assert fi.listing_id_of("listing:42:floodinfo") == 42
    assert fi.listing_id_of("redfin:42:detail") is None


def test_the_raw_payload_keeps_the_query_and_the_listed_fields() -> None:
    body = {
        "status": "success",
        "message": "ok",
        "data": {
            "fsid": 1,
            "floodFactor": 1,
            "femaZones": ["X (unshaded)"],
            "lowInsurancePrice": 507,
            "highInsurancePrice": 1088,
            "numberOfProviders": 5,
            "ffLink": "https://firststreet.org/x",
            "chance": [{"low": 0.1}],
            "quotes": [{"providerUrl": "https://example.invalid"}],
        },
    }
    payload = fi.raw_payload(TASK, body)
    assert payload["query"] == TASK.params()
    assert set(payload["data"]) == {
        "fsid",
        "floodFactor",
        "femaZones",
        "lowInsurancePrice",
        "highInsurancePrice",
        "numberOfProviders",
        "ffLink",
    }
    assert fi.raw_payload(TASK, {"status": "error", "data": None})["error"] == "no_data"
    assert fi.raw_payload(TASK, [1])["error"] == "not_object"


def test_normalize_gives_the_flood_factor() -> None:
    connector = fi.RealtyApiFloodInfoConnector()
    item = RawItem(external_id="listing:42:floodinfo", payload={"data": {"floodFactor": 3}})
    (cand,) = connector.normalize(item)
    assert cand.entity_type == "listing" and dict(cand.data) == {"listing_id": 42, "flood_factor": 3}


def test_normalize_skips_a_record_with_no_data_and_rejects_a_bad_one() -> None:
    connector = fi.RealtyApiFloodInfoConnector()
    with pytest.raises(SkipRecord, match="floodinfo_http_404"):
        connector.normalize(RawItem(external_id="listing:42:floodinfo", payload={"error": "http_404"}))
    with pytest.raises(RejectRecord):
        connector.normalize(
            RawItem(external_id="listing:42:floodinfo", payload={"data": {"floodFactor": "x"}})
        )
    with pytest.raises(RejectRecord):
        connector.normalize(RawItem(external_id="other:42", payload={"data": {}}))


def test_the_zone_pattern_of_the_sql_is_the_model_pattern() -> None:
    assert fi.ZONE_A_PATTERN == insurance.ZONE_A_PATTERN


@pytest.mark.parametrize(
    "apn",
    ["15134280190000", "15-13-428-019-0000", "13:023:0112", "R1523300005", "12/345.6 A", "9" * 40],
)
def test_the_apn_rule_accepts_the_county_forms(apn: str) -> None:
    assert fi.apn_valid(apn)


@pytest.mark.parametrize("apn", ["", "9" * 41, "12#4", "1;2", "a&b=c", "12?x", "1\n", "ä1", "1%2"])
def test_the_apn_rule_refuses_other_characters(apn: str) -> None:
    assert not fi.apn_valid(apn)
