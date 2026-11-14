"""
Route optimization for the "drive past the most matching houses" feature.

This is the brain behind both `/route/most-houses` and the leg-relay itinerary.
It is pure-Python (no DB, no network) so it is fast to test and easy to reason
about. The DB layer hands it candidate listings (pre-filtered by PostGIS to a
corridor around the origin->destination line); this module decides WHICH houses
to include and in WHAT ORDER.

Approach:
  1. Corridor filter: keep candidates whose perpendicular distance to the
     origin->destination line is within `corridor_m`.
  2. Inclusion: if more candidates than `max_stops`, keep the best by
     cost = offset_from_line / score (good, on-the-line houses win), optionally
     sampled for "wander" mode.
  3. Ordering: visit selected houses in order of their projection along the
     origin->destination line (t in [0,1]). This guarantees forward progress
     toward the destination instead of backtracking.

Distances are planar approximations (local equirectangular projection), which is
fine for city-scale selection/ordering decisions. Real road distances and turns
are left to the navigator (Google Maps per leg, or Valhalla for the master route).
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

_EARTH_R = 6_371_000.0  # mean Earth radius (m)


@dataclass(frozen=True)
class Candidate:
    """A listing the optimizer may include as a stop."""
    id: str
    lat: float
    lng: float
    score: float = 1.0          # higher = more desirable (open house, more beds, ...)
    meta: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Stop:
    id: str
    lat: float
    lng: float
    seq: int
    score: float
    detour_m: float             # extra meters this stop adds to its ordered neighbours


@dataclass(frozen=True)
class Itinerary:
    origin: tuple[float, float]
    destination: tuple[float, float]
    stops: list[Stop]
    total_added_m: float        # realized extra distance vs the direct line
    direct_m: float             # straight-line origin->dest distance
    considered: int             # candidates that fell inside the corridor
    considered_pool: list = field(default_factory=list)  # all Candidates in the corridor


def _to_local_xy(lat: float, lng: float, lat0: float) -> tuple[float, float]:
    x = math.radians(lng) * _EARTH_R * math.cos(math.radians(lat0))
    y = math.radians(lat) * _EARTH_R
    return x, y


def _dist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _project(p, a, b) -> tuple[float, float]:
    """Return (t, offset): t = clamped projection param along a->b, offset = perp dist."""
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    if seg2 == 0.0:
        return 0.0, _dist(p, a)
    t = ((px - ax) * dx + (py - ay) * dy) / seg2
    tc = max(0.0, min(1.0, t))
    proj = (ax + tc * dx, ay + tc * dy)
    return tc, _dist(p, proj)


def build_itinerary(
    origin: tuple[float, float],
    destination: tuple[float, float],
    candidates: list[Candidate],
    *,
    max_stops: int = 9,
    corridor_m: float = 1500.0,
    randomness: float = 0.0,
    rng: random.Random | None = None,
) -> Itinerary:
    """
    Build an ordered stop sequence passing as many desirable houses as possible
    between origin and destination, always making forward progress.

    max_stops:  cap on intermediate stops. ~9 for a single Google Maps handoff;
                large for the leg-relay (each leg is handed off individually).
    corridor_m: max perpendicular distance from the direct line to be "on the way".
    randomness: 0..1. 0 = deterministic; higher = more wander (samples top picks).
    """
    rng = rng or random.Random()
    lat0 = origin[0]
    o = _to_local_xy(*origin[:2], lat0)
    d = _to_local_xy(*destination[:2], lat0)
    direct_m = _dist(o, d)

    # 1. Corridor filter + projection.
    pool = []  # (candidate, xy, t, offset)
    for c in candidates:
        xy = _to_local_xy(c.lat, c.lng, lat0)
        t, offset = _project(xy, o, d)
        if offset <= corridor_m:
            pool.append((c, xy, t, offset))
    considered = len(pool)

    # 2. Inclusion: prune to max_stops by cost = offset / score (lower = better).
    if len(pool) > max_stops:
        ranked = sorted(pool, key=lambda r: r[3] / max(r[0].score, 0.1))
        if randomness > 0:
            # Sample max_stops from a widened top band for wander variety.
            band = min(len(ranked), max_stops + 1 + int(round(randomness * max_stops)))
            chosen = rng.sample(ranked[:band], max_stops)
        else:
            chosen = ranked[:max_stops]
    else:
        chosen = pool

    # 3. Order by progression along the line (forward progress guaranteed).
    chosen = sorted(chosen, key=lambda r: r[2])

    # Realized path: origin -> stops -> destination. Compute per-stop detour and total.
    path_pts = [o] + [xy for (_, xy, _, _) in chosen] + [d]
    stops: list[Stop] = []
    for i, (c, xy, _t, _off) in enumerate(chosen):
        prev = path_pts[i]        # point before this stop in the ordered path
        nxt = path_pts[i + 2]     # point after this stop
        detour = _dist(prev, xy) + _dist(xy, nxt) - _dist(prev, nxt)
        stops.append(Stop(id=c.id, lat=c.lat, lng=c.lng, seq=i + 1,
                          score=c.score, detour_m=round(max(detour, 0.0), 1)))

    realized = sum(_dist(path_pts[i], path_pts[i + 1]) for i in range(len(path_pts) - 1))
    total_added = max(realized - direct_m, 0.0)

    return Itinerary(
        origin=origin, destination=destination, stops=stops,
        total_added_m=round(total_added, 1), direct_m=round(direct_m, 1),
        considered=considered, considered_pool=[c for (c, _xy, _t, _off) in pool],
    )


def next_leg(itinerary: Itinerary, completed_ids: set[str]) -> Stop | None:
    """
    Leg-relay helper: given the master itinerary and the stops already visited,
    return the next stop to hand to Google Maps (None => only the final
    destination remains).
    """
    for stop in itinerary.stops:
        if stop.id not in completed_ids:
            return stop
    return None
