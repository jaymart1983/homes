"""Place location check: the address parser, the address point pick, the classifier and the repair rules.

No database and no request. The database half (migration, apply, idempotency, locked rows, revert, the
person report) is in tests/app/test_location_check_db.py.
"""

from __future__ import annotations

import pytest

from scout.core import location_check as lc
from scout.core import place_photos as pp
from scout.egress import google_places as gp

# Place 12255 on prod: "Starbucks", coffee, Overture dataset Microsoft only, confidence 0.85.
STARBUCKS_LINE = "11525 S Jordan Pkwy Plz (Target South, Jordan T-2123)"
SB_LAT, SB_LON = 40.54562, -112.04501


# ---------------------------------------------------------------- address parser


def test_parse_the_starbucks_address() -> None:
    status, addr = lc.parse_address(STARBUCKS_LINE)
    assert status == "ok"
    assert addr is not None
    assert (addr.number, addr.predir, addr.name) == ("11525", "S", "JORDAN")
    assert addr.key("UT") == "11525|S|JORDAN|UT"


@pytest.mark.parametrize(
    ("line", "number", "predir", "name", "sufdir"),
    [
        ("1300 E 3300 S", "1300", "E", "3300", "S"),
        ("150 S State St Ste 100", "150", "S", "STATE", None),
        ("2100 S. Highland Dr., Salt Lake City", "2100", "S", "HIGHLAND", None),
        ("123A Main Street #4", "123", None, "MAIN", None),
        ("1550 W 12th Ave", "1550", "W", "12TH", None),
        ("400 North Main", "400", "N", "MAIN", None),
        # App-test audit 2026-11-18: these were counted as unparseable.
        ("951 E Plaza Dr Suite 120", "951", "E", "PLAZA", None),
        ("Valley Fair Mall, 3601 S. 2700 W.", "3601", "S", "2700", "W"),
        ("28 South Street, Fc 114A", "28", None, "SOUTH", None),
        ("West View Park, 6036 W 4100 S", "6036", "W", "4100", "S"),
        ("3031 Pkwy Blvd", "3031", None, "PARKWAY", None),
        ("Glendale Shopping Plaza, 1133 Glendale Dr", "1133", None, "GLENDALE", None),
    ],
)
def test_parse_common_forms(
    line: str, number: str, predir: str | None, name: str, sufdir: str | None
) -> None:
    status, addr = lc.parse_address(line)
    assert status == "ok", line
    assert addr is not None
    assert (addr.number, addr.predir, addr.name, addr.sufdir) == (number, predir, name, sufdir)


@pytest.mark.parametrize("line", [None, "", "   "])
def test_no_address_is_missing(line: str | None) -> None:
    assert lc.parse_address(line) == ("missing", None)


@pytest.mark.parametrize(
    "line",
    ["Fashion Place Mall", "PO Box 12", "Suite 4", "12", "!!!", "Serving", "S 700 W", "Salt Lake, UT 84101"],
)
def test_unparseable_addresses(line: str) -> None:
    assert lc.parse_address(line) == ("unparseable", None)


# ---------------------------------------------------------------- address point pick


def _hit(lat: float, lon: float, *, predir: str | None = "S", city: str | None = None) -> lc.PointHit:
    return lc.PointHit(lon=lon, lat=lat, full="11525 S JORDAN PKWY", predir=predir, city=city, zip=None)


def _addr() -> lc.Address:
    status, addr = lc.parse_address(STARBUCKS_LINE)
    assert status == "ok" and addr is not None
    return addr


def test_pick_no_hit_is_none() -> None:
    assert lc.pick_address_point(_addr(), SB_LAT, SB_LON, None, None, []) == ("none", None, 0)


def test_pick_a_near_hit_wins_over_far_hits() -> None:
    near = _hit(SB_LAT + 0.0002, SB_LON)
    far = _hit(SB_LAT + 0.02, SB_LON)
    outcome, hit, n = lc.pick_address_point(_addr(), SB_LAT, SB_LON, None, None, [far, near])
    assert (outcome, hit, n) == ("match", near, 2)


def test_pick_one_cluster_far_away_is_a_match() -> None:
    a = _hit(SB_LAT + 0.0080, SB_LON)
    b = _hit(SB_LAT + 0.0081, SB_LON)
    outcome, hit, _ = lc.pick_address_point(_addr(), SB_LAT, SB_LON, None, None, [a, b])
    assert outcome == "match"
    assert hit == a


def test_pick_a_wrong_direction_does_not_match() -> None:
    assert (
        lc.pick_address_point(_addr(), SB_LAT, SB_LON, None, None, [_hit(SB_LAT, SB_LON, predir="N")])[0]
        == "none"
    )


def test_pick_spread_hits_use_the_city_or_are_ambiguous() -> None:
    a = _hit(SB_LAT + 0.01, SB_LON, city="SOUTH JORDAN")
    b = _hit(SB_LAT - 0.01, SB_LON, city="RIVERTON")
    outcome, hit, _ = lc.pick_address_point(_addr(), SB_LAT, SB_LON, "South Jordan", None, [a, b])
    assert (outcome, hit) == ("match", a)
    assert lc.pick_address_point(_addr(), SB_LAT, SB_LON, None, None, [a, b])[0] == "ambiguous"


# ---------------------------------------------------------------- classifier


def ev(**kw: object) -> lc.Evidence:
    base: dict[str, object] = {"datasets": ("Microsoft",), "source": "overture", "address_status": "ok"}
    base.update(kw)
    return lc.Evidence(**base)  # type: ignore[arg-type]


def test_starbucks_case_is_suspect_by_the_google_signal() -> None:
    v = lc.classify(ev(lookup="none", google="far"))
    assert (v.cls, v.reason, v.move) == ("suspect", "google-name-far", False)


def test_starbucks_case_with_a_far_address_point_is_moved() -> None:
    v = lc.classify(ev(lookup="match", lookup_m=900.0, google="far"))
    assert (v.cls, v.reason, v.move) == ("moved", "address-point", True)


def test_starbucks_case_with_no_signal_is_unknown() -> None:
    v = lc.classify(ev(lookup="none"))
    assert (v.cls, v.reason) == ("unknown", "address-not-found")


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"osm_link": True, "osm_m": 12.0}, "osm"),
        ({"osm_link": True, "osm_m": None}, "osm"),
        ({"source": "osm", "datasets": ()}, "osm"),
        ({"datasets": ("meta", "Microsoft")}, "overture-datasets"),
        ({"nearby": True}, "nearby-record"),
        ({"lookup": "match", "lookup_m": 40.0}, "address-point"),
        ({"google": "near"}, "google"),
        ({"google": "match"}, "google"),
    ],
)
def test_corroboration_gives_verified(kw: dict[str, object], reason: str) -> None:
    v = lc.classify(ev(**kw))
    assert (v.cls, v.reason, v.move) == ("verified", reason, False)


def test_corroboration_wins_over_a_far_address_point() -> None:
    # Two sources agree on the point. The address point does not move it.
    v = lc.classify(ev(nearby=True, lookup="match", lookup_m=600.0, google="far"))
    assert (v.cls, v.move) == ("verified", False)


def test_a_far_osm_element_is_not_corroboration() -> None:
    v = lc.classify(ev(osm_link=True, osm_m=400.0))
    assert v.cls == "unknown"


def test_a_moved_place_stays_moved() -> None:
    v = lc.classify(ev(moved_by_check=True, lookup="match", lookup_m=0.4))
    assert (v.cls, v.reason, v.move) == ("moved", "address-point", False)


def test_the_gap_between_75_and_150_m_moves_nothing() -> None:
    v = lc.classify(ev(lookup="match", lookup_m=110.0))
    assert (v.cls, v.reason, v.move) == ("unknown", "address-near", False)


def test_a_move_beyond_the_limit_is_suspect() -> None:
    v = lc.classify(ev(lookup="match", lookup_m=lc.MOVE_MAX_M + 1))
    assert (v.cls, v.reason, v.move) == ("suspect", "address-elsewhere", False)


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"lookup": "ambiguous"}, "address-elsewhere"),
        ({"zip_mismatch": True}, "zip-mismatch"),
    ],
)
def test_single_source_signals_give_suspect(kw: dict[str, object], reason: str) -> None:
    assert lc.classify(ev(**kw)) == lc.Verdict("suspect", reason)


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"address_status": "missing"}, "no-address"),
        # An address that does not parse alone is not a sign of a wrong point.
        ({"address_status": "unparseable"}, "address-unparseable"),
        ({"google": "spot"}, "google-other-name"),
        ({"google": "none"}, "google-none"),
        ({}, "single-source"),
    ],
)
def test_unknown_reasons(kw: dict[str, object], reason: str) -> None:
    assert lc.classify(ev(**kw)) == lc.Verdict("unknown", reason)


@pytest.mark.parametrize("dataset", ["Microsoft", "Foursquare"])
def test_a_lone_weak_record_with_no_address_point_is_suspect(dataset: str) -> None:
    v = lc.classify(ev(datasets=(dataset,), lookup="none", confidence=0.85))
    assert v == lc.Verdict("suspect", "address-not-found-single-source")


@pytest.mark.parametrize(
    "kw",
    [
        {"datasets": ("meta",), "lookup": "none", "confidence": 0.85},
        {"datasets": ("AllThePlaces",), "lookup": "none", "confidence": 0.5},
        {"lookup": "none", "confidence": 0.9},
        {"lookup": "none", "confidence": None},
        {"lookup": None, "confidence": 0.5},
        {"lookup": "none", "confidence": 0.5, "nearby": True},
        {"source": "osm", "datasets": (), "lookup": "none", "confidence": 0.5},
    ],
)
def test_the_weak_record_rule_needs_each_condition(kw: dict[str, object]) -> None:
    assert lc.classify(ev(**kw)).reason != "address-not-found-single-source"


def test_starbucks_case_with_a_lookup_none_and_confidence_085_is_suspect() -> None:
    # Place 12255: Microsoft only, confidence 0.85, UGRC has no point for its address.
    v = lc.classify(ev(lookup="none", confidence=0.85))
    assert (v.cls, v.reason) == ("suspect", "address-not-found-single-source")


def test_classes_and_reasons_fit_the_table_checks() -> None:
    import re

    for v in (lc.classify(ev(google="far")), lc.classify(ev()), lc.classify(ev(nearby=True))):
        assert v.cls in lc.CLASSES
        assert re.fullmatch(r"[a-z0-9-]{1,40}", v.reason)


# ---------------------------------------------------------------- repair rules


def row(**kw: object) -> lc.PlaceRow:
    base: dict[str, object] = {"id": 1, "protected": False, "location_class": None, "location_reason": None}
    base.update(kw)
    return lc.PlaceRow(**base)  # type: ignore[arg-type]


def test_a_protected_row_gets_no_action() -> None:
    v = lc.Verdict("moved", "address-point", move=True)
    assert lc.decide(row(protected=True), v) == lc.Action(write_class=False, move=False)


def test_a_new_class_is_written() -> None:
    assert lc.decide(row(), lc.Verdict("suspect", "google-name-far")) == lc.Action(True, False)


def test_the_same_class_writes_nothing() -> None:
    r = row(location_class="suspect", location_reason="google-name-far")
    assert lc.decide(r, lc.Verdict("suspect", "google-name-far")) == lc.Action(False, False)


def test_a_reported_row_is_never_changed() -> None:
    r = row(location_class="reported", location_reason="person")
    assert lc.decide(r, lc.Verdict("verified", "osm")) == lc.Action(False, False)


def test_a_move_writes_the_point_and_the_class() -> None:
    v = lc.Verdict("moved", "address-point", move=True)
    assert lc.decide(row(location_class="unknown", location_reason="single-source"), v) == lc.Action(
        True, True
    )


# ---------------------------------------------------------------- Google name signal (place card)


def _g(name: str, lat: float, lon: float) -> gp.PlaceHit:
    return gp.PlaceHit(google_id="ChIJ" + "x" * 23, name=name, lat=lat, lon=lon, photos=())


def test_google_far_signal_for_the_starbucks_case() -> None:
    # The nearest Starbucks hits are about 2.1 km and 2.3 km away. Nothing near matches.
    hits = [_g("Starbucks", SB_LAT + 0.019, SB_LON), _g("Starbucks", SB_LAT - 0.0207, SB_LON)]
    best = pp.pick_match("Starbucks", SB_LAT, SB_LON, hits)
    assert best is None
    assert pp.name_signal("Starbucks", SB_LAT, SB_LON, hits, best) == "far"


def test_google_near_and_spot_signals() -> None:
    near = [_g("Starbucks", SB_LAT + 0.0003, SB_LON)]
    assert (
        pp.name_signal("Starbucks", SB_LAT, SB_LON, near, pp.pick_match("Starbucks", SB_LAT, SB_LON, near))
        == "near"
    )
    spot = [_g("Dutch Bros Coffee", SB_LAT + 0.0001, SB_LON)]
    assert (
        pp.name_signal("Starbucks", SB_LAT, SB_LON, spot, pp.pick_match("Starbucks", SB_LAT, SB_LON, spot))
        == "spot"
    )


def test_google_no_signal_for_a_far_other_name() -> None:
    hits = [_g("Dutch Bros Coffee", SB_LAT + 0.02, SB_LON)]
    assert pp.name_signal("Starbucks", SB_LAT, SB_LON, hits, None) is None


def test_google_far_needs_a_close_name() -> None:
    # 0.6 is enough for a near match, but a far hit needs 0.9 or more.
    hits = [_g("Starbucks Reserve Roastery Bar", SB_LAT + 0.02, SB_LON)]
    assert pp.name_similarity("Starbucks", "Starbucks Reserve Roastery Bar") >= 0.9
    assert pp.name_signal("Starbucks", SB_LAT, SB_LON, hits, None) == "far"
    other = [_g("Starbuck Cafe", SB_LAT + 0.02, SB_LON)]
    assert pp.name_similarity("Starbucks", "Starbuck Cafe") < 0.9
    assert pp.name_signal("Starbucks", SB_LAT, SB_LON, other, None) is None
