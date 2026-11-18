"""Place card photos (Google Places API (New)): the money guard and the matcher. No database, no request.

The tests of the money guard come first (CLAUDE.md section 10). The database half of the guard is in
tests/app/test_place_photos_db.py.
"""

from __future__ import annotations

import pytest

from scout.core import place_photos as pp
from scout.egress import google_places as gp

# ---------------------------------------------------------------- money guard: caps


def test_default_caps_are_under_the_free_events() -> None:
    caps = pp.caps_from_settings({})
    assert caps["search"] == pp.Caps(day=40, month=4500)
    assert caps["photo"] == pp.Caps(day=40, month=900)
    # Google gives 5,000 free Text Search Pro events and 1,000 free Place Photos events each month.
    assert caps["search"].month < 5000
    assert caps["photo"].month < 1000


def test_settings_change_the_caps() -> None:
    caps = pp.caps_from_settings(
        {
            "google_places.search_daily_cap": 10,
            "google_places.search_monthly_cap": 100,
            "google_places.photo_daily_cap": 0,
            "google_places.photo_monthly_cap": 50,
        }
    )
    assert caps["search"] == pp.Caps(day=10, month=100)
    assert caps["photo"] == pp.Caps(day=0, month=50)


def test_a_setting_cannot_pass_the_hard_ceiling() -> None:
    caps = pp.caps_from_settings(
        {
            "google_places.search_daily_cap": 99999,
            "google_places.search_monthly_cap": 99999,
            "google_places.photo_daily_cap": 5000,
            "google_places.photo_monthly_cap": 5000,
        }
    )
    assert caps["search"].month == pp.HARD_CEILING["search"] == 5000
    assert caps["photo"].month == pp.HARD_CEILING["photo"] == 1000
    assert caps["search"].day <= caps["search"].month
    assert caps["photo"].day <= caps["photo"].month


@pytest.mark.parametrize("bad", [None, -1, "40", 1.5, True, [], {"a": 1}])
def test_a_bad_setting_gives_the_default(bad: object) -> None:
    caps = pp.caps_from_settings({"google_places.photo_daily_cap": bad})
    assert caps["photo"].day == 40


@pytest.mark.parametrize(
    ("day", "month", "caps", "ok"),
    [
        (0, 0, pp.Caps(40, 900), True),
        (39, 500, pp.Caps(40, 900), True),
        (40, 500, pp.Caps(40, 900), False),
        (10, 899, pp.Caps(40, 900), True),
        (10, 900, pp.Caps(40, 900), False),
        (0, 0, pp.Caps(0, 900), False),
        (0, 0, pp.Caps(40, 0), False),
    ],
)
def test_within_caps(day: int, month: int, caps: pp.Caps, ok: bool) -> None:
    assert pp.within_caps(day, month, caps) is ok


def test_the_money_guard_counts_only_two_billable_kinds() -> None:
    assert set(pp.KINDS) == {"search", "photo"}
    assert set(pp.caps_from_settings({})) == {"search", "photo"}


# ---------------------------------------------------------------- matcher


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Current Fish & Oyster", "Current Fish and Oyster"),
        ("Café Rio", "Cafe Rio"),
        ("Smith's Marketplace", "Smiths Marketplace"),
        ("THE ROSE ESTABLISHMENT", "Rose Establishment"),
    ],
)
def test_same_name_in_another_form(a: str, b: str) -> None:
    assert pp.name_similarity(a, b) == 1.0


@pytest.mark.parametrize(
    ("ours", "google"),
    [
        ("Smith's", "Smith's Marketplace"),
        ("Cafe Rio", "Cafe Rio Fresh Modern Mexican"),
        ("Liberty Park", "Liberty Park"),
        ("Planet Fitness", "Planet Fitness - Salt Lake City"),
        ("Harmons Grocery", "Harmons"),
        ("Rowland Hall", "Rowland Hall School"),
        ("Gold's Gym", "Golds Gym Salt Lake"),
        ("Caffe Ibis", "Cafe Ibis"),
    ],
)
def test_similar_names_pass(ours: str, google: str) -> None:
    assert pp.name_similarity(ours, google) >= pp.NAME_MIN


@pytest.mark.parametrize(
    ("ours", "google"),
    [
        ("Harmons", "Whole Foods Market"),
        ("Liberty Park", "Sugar House Park"),
        ("Planet Fitness", "Crunch Fitness"),
        ("", "Anything"),
        ("Bar", ""),
    ],
)
def test_other_names_fail(ours: str, google: str) -> None:
    assert pp.name_similarity(ours, google) < pp.NAME_MIN


def test_distance() -> None:
    # 0.001 degree of latitude is about 111 m.
    assert 105 < pp.distance_m(40.0, -111.0, 40.001, -111.0) < 117
    assert pp.distance_m(40.0, -111.0, 40.0, -111.0) == 0.0


def _cand(gid: str, name: str, lat: float, lon: float, photos: int = 2) -> gp.PlaceHit:
    refs = tuple(
        gp.PhotoRef(name=f"places/{gid}/photos/P{i}abcdefgh", width=800, height=600, authors=())
        for i in range(photos)
    )
    return gp.PlaceHit(google_id=gid, name=name, lat=lat, lon=lon, photos=refs)


LAT, LON = 40.7605, -111.8905


def test_pick_the_near_match_with_the_same_name() -> None:
    hits = [
        _cand("ChIJfar0000001", "Current Fish & Oyster", LAT + 0.003, LON),  # about 330 m
        _cand("ChIJnear000001", "Current Fish and Oyster", LAT + 0.0005, LON),  # about 55 m
    ]
    best = pp.pick_match("Current Fish & Oyster", LAT, LON, hits)
    assert best is not None and best.google_id == "ChIJnear000001"


def test_a_match_must_be_within_200_m() -> None:
    hits = [_cand("ChIJfar0000001", "Current Fish & Oyster", LAT + 0.0025, LON)]  # about 280 m
    assert pp.pick_match("Current Fish & Oyster", LAT, LON, hits) is None
    hits = [_cand("ChIJnear000001", "Current Fish & Oyster", LAT + 0.0015, LON)]  # about 170 m
    assert pp.pick_match("Current Fish & Oyster", LAT, LON, hits) is not None


def test_a_near_place_with_another_name_is_no_match() -> None:
    hits = [_cand("ChIJnear000001", "Whole Foods Market", LAT + 0.0005, LON)]  # about 55 m
    assert pp.pick_match("Harmons", LAT, LON, hits) is None


def test_a_renamed_place_at_the_same_spot_is_a_match() -> None:
    hits = [
        _cand("ChIJsame000001", "The Hub and Biscotts Cafe", LAT + 0.00002, LON),  # about 2 m
        _cand("ChIJfar0000001", "Daybreak Community Center", LAT + 0.009, LON),  # about 1 km
    ]
    best = pp.pick_match("Daybreak Information Center & Cafe", LAT, LON, hits)
    assert best is not None and best.google_id == "ChIJsame000001"


def test_two_places_at_the_same_spot_with_other_names_is_no_match() -> None:
    hits = [
        _cand("ChIJsame000001", "Whole Foods Market", LAT, LON),
        _cand("ChIJsame000002", "Planet Fitness", LAT + 0.0004, LON),  # about 45 m
    ]
    assert pp.pick_match("Harmons", LAT, LON, hits) is None


def test_the_best_name_wins_over_the_nearest() -> None:
    hits = [
        _cand("ChIJclose00001", "Smith's Fuel Center", LAT, LON),
        _cand("ChIJstore00001", "Smith's Marketplace", LAT + 0.001, LON),
    ]
    best = pp.pick_match("Smith's Marketplace", LAT, LON, hits)
    assert best is not None and best.google_id == "ChIJstore00001"


def test_the_stored_google_id_wins() -> None:
    hits = [
        _cand("ChIJother00001", "Liberty Park", LAT, LON),
        _cand("ChIJknown00001", "Liberty Park Pool", LAT + 0.001, LON),
    ]
    best = pp.pick_match("Liberty Park", LAT, LON, hits, known_id="ChIJknown00001")
    assert best is not None and best.google_id == "ChIJknown00001"
    # The stored ID still needs the distance check.
    far = [_cand("ChIJknown00001", "Liberty Park", LAT + 0.01, LON)]
    assert pp.pick_match("Liberty Park", LAT, LON, far, known_id="ChIJknown00001") is None


def test_no_hit_is_no_match() -> None:
    assert pp.pick_match("Liberty Park", LAT, LON, []) is None
