"""Point and polygon helpers for the parcel buffer query (work package PC-4).

The functions project the rings to a local plane in meters around the listing point. The error of this
projection is small at a distance of a few meters. The functions use the even-odd rule, so a hole ring
of a polygon counts as outside.

This module sends no request.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from scout.connectors.parcels.query import M_PER_DEG_LAT, M_PER_DEG_LON, Ring


def _to_local(rings: Sequence[Ring], lon: float, lat: float) -> list[list[tuple[float, float]]]:
    kx = M_PER_DEG_LON * math.cos(math.radians(lat))
    return [[((x - lon) * kx, (y - lat) * M_PER_DEG_LAT) for x, y in ring] for ring in rings]


def contains(rings: Sequence[Ring], lon: float, lat: float) -> bool:
    """Return True when the point is inside the polygon (even-odd rule over all rings)."""
    inside = False
    for ring in _to_local(rings, lon, lat):
        n = len(ring)
        for i in range(n):
            x1, y1 = ring[i]
            x2, y2 = ring[(i + 1) % n]
            if (y1 > 0) != (y2 > 0):
                x_cross = x1 + (0 - y1) * (x2 - x1) / (y2 - y1)
                if x_cross > 0:
                    inside = not inside
    return inside


def _segment_distance(ax: float, ay: float, bx: float, by: float) -> float:
    """Return the distance from the origin to the segment a-b."""
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length2))
    return math.hypot(ax + t * dx, ay + t * dy)


def distance_m(rings: Sequence[Ring], lon: float, lat: float) -> float:
    """Return the distance in meters from the point to the polygon. 0 when the polygon contains the point."""
    if contains(rings, lon, lat):
        return 0.0
    best = math.inf
    for ring in _to_local(rings, lon, lat):
        n = len(ring)
        for i in range(n):
            ax, ay = ring[i]
            bx, by = ring[(i + 1) % n]
            best = min(best, _segment_distance(ax, ay, bx, by))
    return best
