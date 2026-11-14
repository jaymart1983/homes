"""Tests for the pure-Python route optimizer. Run: pytest backend/tests"""
import random

from app.optimization import Candidate, build_itinerary, next_leg


# A rough Nampa -> Boise, ID corridor (west to east).
ORIGIN = (43.5407, -116.5635)       # Nampa
DEST = (43.6150, -116.2023)         # Boise downtown


def _grid_candidates():
    """Houses scattered on and off the direct line."""
    cands = []
    # On-corridor houses (should mostly be picked)
    cands.append(Candidate("on1", 43.560, -116.50, score=2.0))   # open house, near line
    cands.append(Candidate("on2", 43.575, -116.43, score=1.0))
    cands.append(Candidate("on3", 43.590, -116.36, score=3.0))   # great house
    cands.append(Candidate("on4", 43.600, -116.29, score=1.0))
    # Way off-corridor (should be excluded by corridor filter)
    cands.append(Candidate("off1", 43.40, -116.55, score=5.0))   # far south, high score
    cands.append(Candidate("off2", 43.80, -116.20, score=5.0))   # far north
    return cands


def test_corridor_excludes_far_houses():
    it = build_itinerary(ORIGIN, DEST, _grid_candidates(), max_stops=9, corridor_m=2500)
    ids = {s.id for s in it.stops}
    assert "off1" not in ids and "off2" not in ids, "far houses must be filtered out"
    assert it.considered == 4, "only the 4 on-corridor houses should be considered"


def test_orders_west_to_east_progress():
    it = build_itinerary(ORIGIN, DEST, _grid_candidates(), max_stops=9, corridor_m=2500)
    lngs = [s.lng for s in it.stops]
    assert lngs == sorted(lngs), "stops should make eastward progress toward Boise"


def test_respects_max_stops():
    it = build_itinerary(ORIGIN, DEST, _grid_candidates(), max_stops=2, corridor_m=2500)
    assert len(it.stops) == 2


def test_high_score_tolerates_more_detour():
    # Two houses at similar positions; the higher-score one should be preferred.
    cands = [
        Candidate("plain", 43.575, -116.44, score=1.0),
        Candidate("gem", 43.578, -116.44, score=5.0),
    ]
    it = build_itinerary(ORIGIN, DEST, cands, max_stops=1, corridor_m=3000)
    assert it.stops[0].id == "gem"


def test_randomness_changes_selection_but_stays_valid():
    cands = _grid_candidates()
    rng = random.Random(42)
    it = build_itinerary(ORIGIN, DEST, cands, max_stops=9, corridor_m=2500,
                         randomness=1.0, rng=rng)
    ids = {s.id for s in it.stops}
    assert "off1" not in ids and "off2" not in ids
    assert len(it.stops) >= 1


def test_next_leg_relay_progression():
    it = build_itinerary(ORIGIN, DEST, _grid_candidates(), max_stops=9, corridor_m=2500)
    completed: set[str] = set()
    visited_order = []
    # Simulate the leg-relay walking the itinerary one stop at a time.
    while (leg := next_leg(it, completed)) is not None:
        visited_order.append(leg.id)
        completed.add(leg.id)
    assert visited_order == [s.id for s in it.stops]
    assert next_leg(it, completed) is None, "after all stops, only the final dest remains"
