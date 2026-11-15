"""Unit tests of the statewide event feeds (work package AI-7, subsystem-area-intel.md row AI-7).

No database and no network. The fixtures in fixtures/ai7_*.json are synthetic records in the documented
form of the UDOT and Idaho event endpoints (read 2026-11-14). The database tests are in
tests/egress/test_ai_7_traffic_db.py.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from scout.connectors import traffic511 as t
from scout.connectors.idaho511 import IDAHO_FEED, IDAHO_FIELD_MAP
from scout.connectors.udot_events import UDOT_FEED, UDOT_FIELD_MAP

FIXTURES = Path(__file__).parent / "fixtures"
MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "1040_ai_7_event_cache.sql"
NOW = datetime(2026, 11, 14, 18, 0, tzinfo=UTC)

# The 28 fields of the Idaho documentation (https://511.idaho.gov/help/endpoint/event).
IDAHO_DOC_FIELDS = [
    "ID", "SourceId", "Organization", "RoadwayName", "DirectionOfTravel", "Description", "Reported",
    "LastUpdated", "StartDate", "PlannedEndDate", "LanesAffected", "Latitude", "Longitude",
    "LatitudeSecondary", "LongitudeSecondary", "EventType", "EventSubType", "IsFullClosure", "Severity",
    "Comment", "EncodedPolyline", "Restrictions", "DetourPolyline", "DetourInstructions", "Recurrence",
    "RecurrenceSchedules", "Cause", "FunctionalClass",
]  # fmt: skip
UDOT_ONLY_FIELDS = [
    "Name", "EventCategory", "Location", "County", "MPStart", "MPEnd", "TrafficRestrictions",
    "NumberOfTotalLanes", "NumberOfAffectedLanes", "ExpectedImpact",
]  # fmt: skip


def _load(name: str) -> list[dict]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- field maps


def test_idaho_field_map_maps_28_fields_without_category_or_county() -> None:
    assert list(IDAHO_FIELD_MAP) == IDAHO_DOC_FIELDS
    assert len(IDAHO_FIELD_MAP) == 28
    assert "EventCategory" not in IDAHO_FIELD_MAP
    assert "County" not in IDAHO_FIELD_MAP
    # 26 fields shared with UDOT, plus Cause and FunctionalClass.
    shared = set(IDAHO_FIELD_MAP) & set(UDOT_FIELD_MAP)
    assert len(shared) == 26
    assert set(IDAHO_FIELD_MAP) - shared == {"Cause", "FunctionalClass"}


def test_idaho_records_map_without_category_or_county() -> None:
    records = _load("ai7_idaho511_events.json")
    assert all(len(r) == 28 and "EventCategory" not in r and "County" not in r for r in records)
    items = [t.map_event(IDAHO_FEED, r, now=NOW) for r in records]
    assert [i.kind for i in items] == ["roadwork_event", "closure"]
    assert items[0].detail["cause"] == "Construction"
    assert items[0].detail["functional_class"] == 1
    assert items[0].agency == "ITD"
    assert "category" not in items[0].detail and "county" not in items[0].detail
    assert items[1].full_closure is True
    assert items[1].title == "Broadway Ave - Ramp Closed"


def test_udot_field_map_has_the_36_documented_fields() -> None:
    assert len(UDOT_FIELD_MAP) == 36
    assert set(UDOT_FIELD_MAP) == set(IDAHO_DOC_FIELDS[:26]) | set(UDOT_ONLY_FIELDS)


@pytest.mark.parametrize("feed", [UDOT_FEED, IDAHO_FEED], ids=lambda f: f.layer_key)
def test_kept_fields_hold_no_personal_field(feed: t.TrafficFeed) -> None:
    pattern = re.compile(r"(?i)owner|own_|care_|applicant|contact|phone|e_?mail|mgr")
    assert not [f for f in feed.kept_fields if pattern.search(f)]
    assert "DetourPolyline" not in feed.kept_fields


@pytest.mark.parametrize("feed", [UDOT_FEED, IDAHO_FEED], ids=lambda f: f.layer_key)
def test_migration_copy_of_the_field_map_equals_the_code(feed: t.TrafficFeed) -> None:
    text = MIGRATION.read_text(encoding="utf-8").split("-- migrate:down", 1)[0]
    block = text.split(f"('{feed.layer_key}',", 1)[1]
    out_fields = re.search(r"'\{([A-Za-z,]+)\}'", block)
    field_map = re.search(r"'(\{\"ID\".*?\})'::jsonb", block)
    assert out_fields and field_map
    assert out_fields.group(1).split(",") == feed.kept_fields
    assert json.loads(field_map.group(1)) == dict(feed.field_map)


def test_field_map_validation() -> None:
    with pytest.raises(t.FieldMapError, match="not known"):
        t.validate_field_map({"ID": "external_id", "X": "nonsense"})
    with pytest.raises(t.FieldMapError, match="two times"):
        t.validate_field_map({"ID": "external_id", "A": "detail.x", "B": "detail.x"})
    with pytest.raises(t.FieldMapError, match="no source field"):
        t.validate_field_map({"ID": "external_id"})


# ---------------------------------------------------------------- mapping rules


def test_udot_mapping_rules() -> None:
    records = {r["ID"]: r for r in _load("ai7_udot_events.json")}
    line = t.map_event(UDOT_FEED, records[9001], now=NOW)
    assert line.kind == "roadwork_event"
    assert line.title == "I-15 lane work near 900 S"
    assert line.geometry["type"] == "LineString"
    assert line.geometry["coordinates"][0] == pytest.approx([-111.89317, 40.73193])
    assert line.starts_on == date(2026, 11, 2)
    assert line.ends_on == date(2026, 12, 31)
    assert line.detail["category"] == "Construction"
    assert line.detail["reported"].startswith("2026-11-01")
    assert "comment" not in line.detail  # An empty value is not stored.

    closure = t.map_event(UDOT_FEED, records[9002], now=NOW)
    assert closure.kind == "closure"
    assert closure.full_closure is True
    assert closure.ends_on is None
    assert closure.geometry == {"type": "Point", "coordinates": [-111.9, 40.74]}
    assert closure.title == "900 S - Road Closed"

    with pytest.raises(t.SkipEvent, match="planned end"):
        t.map_event(UDOT_FEED, records[9003], now=NOW)
    with pytest.raises(t.SkipEvent, match="not road work"):
        t.map_event(UDOT_FEED, records[9004], now=NOW)
    with pytest.raises(t.RejectEvent, match="outside the state box"):
        t.map_event(UDOT_FEED, records[9005], now=NOW)
    with pytest.raises(t.RejectEvent, match="no ID"):
        t.map_event(UDOT_FEED, {"EventType": "roadwork", "Latitude": 40.7, "Longitude": -111.9}, now=NOW)


def _good_record(**changes: object) -> dict:
    record = dict(_load("ai7_udot_events.json")[1])
    record.update(changes)
    return record


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_a_time_that_is_not_finite_gives_no_date(bad: str) -> None:
    """Review finding 1: json.loads accepts NaN and Infinity. Such a time must not raise."""
    record = _good_record()
    record["PlannedEndDate"] = json.loads(bad)
    record["StartDate"] = json.loads(bad)
    record["Reported"] = json.loads(bad)
    item = t.map_event(UDOT_FEED, record, now=NOW)
    assert item.ends_on is None and item.starts_on is None
    assert item.detail.get("reported") is None
    json.dumps(item.detail, allow_nan=False)
    json.dumps(t.allowlisted(UDOT_FEED, record), allow_nan=False)


def test_a_point_that_is_not_finite_is_a_reject() -> None:
    with pytest.raises(t.RejectEvent, match="no valid point"):
        t.map_event(UDOT_FEED, _good_record(Latitude=float("nan"), EncodedPolyline=None), now=NOW)
    with pytest.raises(t.RejectEvent, match="no valid point"):
        t.map_event(UDOT_FEED, _good_record(Longitude=float("inf"), EncodedPolyline=None), now=NOW)


def test_characters_that_postgresql_refuses_are_removed() -> None:
    """Review finding 2: U+0000 and a lone surrogate are in no text value, detail value or raw value."""
    record = _good_record(
        ID="90\x0002",
        Description="a\x00b",
        Comment="c\x00d\ud800e",
        Restrictions={"Wid\x00th": "1\x002", "Deep": ["x\x00", float("nan"), 3]},
    )
    item = t.map_event(UDOT_FEED, record, now=NOW)
    assert item.external_id == "9002"
    assert item.description == "ab"
    assert item.detail["comment"] == "cd?e"
    assert item.detail["restrictions"] == {"Width": "12", "Deep": ["x", None, 3]}
    raw = t.allowlisted(UDOT_FEED, record)
    text = json.dumps([raw, item.detail, item.title, item.status], allow_nan=False)
    assert "\\u0000" not in text and "\\ud800" not in text
    text.encode("utf-8")


def test_sanitize_limits_the_depth() -> None:
    deep: list = []
    for _ in range(40):
        deep = [deep]
    json.dumps(t.sanitize(deep))
    assert t.sanitize({"a": 1, "b": True, "c": None, "d": 1.5}) == {"a": 1, "b": True, "c": None, "d": 1.5}


def test_allowlist_drops_unknown_and_dropped_fields() -> None:
    record = _load("ai7_udot_events.json")[0]
    assert "ContactPhone" in record
    kept = t.allowlisted(UDOT_FEED, record)
    assert "ContactPhone" not in kept
    assert "DetourPolyline" not in kept
    assert set(kept) <= set(UDOT_FEED.kept_fields)


def test_bad_polyline_falls_back_to_the_point() -> None:
    record = dict(_load("ai7_udot_events.json")[0], EncodedPolyline="~~~~")
    item = t.map_event(UDOT_FEED, record, now=NOW)
    assert item.geometry["type"] == "Point"


def test_decode_polyline_known_value() -> None:
    # The example of the Google polyline documentation.
    points = t.decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
    flat = [value for point in points for value in point]
    assert flat == pytest.approx([-120.2, 38.5, -120.95, 40.7, -126.453, 43.252])
    with pytest.raises(ValueError):
        t.decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@", max_points=2)
    with pytest.raises(ValueError):
        t.decode_polyline("_")


def test_parse_body() -> None:
    assert t.parse_body(b"[]") == []
    with pytest.raises(ValueError, match="not a JSON list"):
        t.parse_body(b'{"Message": "Invalid key"}')
    with pytest.raises(ValueError, match="not valid JSON"):
        t.parse_body(b"<html>")


# ---------------------------------------------------------------- keys and outcomes


def test_file_key_source(tmp_path: Path) -> None:
    keys = t.FileKeySource(tmp_path)
    assert keys.key_for("udot_traffic_key") is None
    (tmp_path / "udot_traffic_key").write_text("\n", encoding="utf-8")
    assert keys.key_for("udot_traffic_key") is None
    (tmp_path / "udot_traffic_key").write_text("bad key with spaces\n", encoding="utf-8")
    assert keys.key_for("udot_traffic_key") is None
    (tmp_path / "udot_traffic_key").write_text("test-only-key-0123456789\n", encoding="utf-8")
    assert keys.key_for("udot_traffic_key") == "test-only-key-0123456789"
    assert keys.key_for("../udot_traffic_key") is None
    assert "test-only" not in repr(keys)


def test_report_outcomes_are_listing_report_layer_values() -> None:
    allowed = {"ok", "empty", "error", "truncated", "cached", "off", "denied", "blocked", "budget"}
    assert set(t.REPORT_OUTCOME) == t.OUTCOMES
    assert set(t.REPORT_OUTCOME.values()) <= allowed
    assert t.CacheResult("udot_events", "gap").report_outcome == "budget"


def test_design_values() -> None:
    assert t.CACHE_TTL.total_seconds() == 15 * 60
    assert t.GAP_S == 6.0
    assert t.DAILY_LIMIT_DEFAULT == 50
