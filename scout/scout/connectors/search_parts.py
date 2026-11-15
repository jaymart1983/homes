"""Search parts of the listing provider (subsystem-listings.md section 5.1, work package L1c).

A search part is one search request that returns fewer than 1,000 rows. With parts, the collector
needs no second page. Thus a sort change between pages cannot skip rows (section 2.2).

There are two part kinds:

- polygon: one tile of a collection area, for GET /search/bypolygon. The tiles are rectangles that
  touch and do not overlap. They cover the area polygon with no gap. The query polygon of a tile is
  the rectangle cut to the area polygon plus a margin (SQL function jobs.search_part_ring).
- location: one GET /search/bylocation search with a location name. The API test of 2026-11-14 used
  this method (research/realtyapi-test.md section 3). It needs paging with page and nextPage.

Test T4 selects the method (section 5.6). Until T4 passes, the polygon parts are on and the location
parts are off. The provider itself is off after install, so no part sends a request.

The plan file scout/data/search_parts/realtyapi-redfin.json holds the tile rectangles and aggregate
row counts only. It holds no listing value. The raw test responses stay in the gitignored folder
.realtyapi-samples/. This module reads only the property id and the coordinates from them.

Usage (in the folder scout/):
    uv run python -m scout.connectors.search_parts plan --samples ../.realtyapi-samples
        Make the tiles from the test coordinates. Write the plan file.
    uv run python -m scout.connectors.search_parts verify --samples ../.realtyapi-samples
        Count the test rows in each tile. Exit with 1 if a tile holds 800 rows or more.
    uv run python -m scout.connectors.search_parts seed [--check]
        Write scout/db/seeds/search_parts.sql from the plan file.

This module opens no network connection and sends no request.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout.core import areas_seed

PROJECT_DIR = Path(__file__).resolve().parents[2]
PLAN_FILE = PROJECT_DIR / "data" / "search_parts" / "realtyapi-redfin.json"
SEED_FILE = PROJECT_DIR / "db" / "seeds" / "search_parts.sql"

PROVIDER_KEY = "realtyapi-redfin"

#: A tile must hold fewer rows than this value in the test coordinates (design L1c check).
ROW_LIMIT = 800
#: The planner splits a tile until it holds fewer rows than this value. The gap to ROW_LIMIT and to
#: FULL_ROWS gives room for market growth.
TILE_TARGET = 700
#: A part is "full" when it returns this count of rows or more, or nextPage true (section 5.1, rule 2).
FULL_ROWS = 900
#: Maximum rows of one search request (measured).
MAX_RESULT_COUNT = 1000

#: Margin around the area polygon in the query polygon, in meters. It must be larger than the
#: simplification tolerance, so that the query polygon still covers the area polygon.
MARGIN_M = 200.0
#: Simplification tolerance of the query polygon, in degrees (about 111 m or less).
TOLERANCE_DEG = 0.001
#: The tiles cover the area bounding box plus this pad, in degrees (about 50 m).
BBOX_PAD_DEG = 0.0005
#: Decimal places of the tile coordinates (about 0.1 m).
COORD_DECIMALS = 6

#: Request parameters that worked in the API test of 2026-11-14 (research/realtyapi-test.md section 3).
COMMON_PARAMS: Mapping[str, str | int] = {
    "status": "Active_ComingSoon_UnderContract",
    "resultCount": MAX_RESULT_COUNT,
}
ENDPOINTS: Mapping[str, str] = {
    "polygon": "/search/bypolygon",
    "location": "/search/bylocation",
}

#: The collection areas and their location names. The API test measured each of these names.
COLLECTION_AREAS: Mapping[str, str] = {
    "ut-salt-lake-county": "Salt Lake County, UT",
    "ut-lehi": "Lehi, UT",
    "id-ada-county": "Ada County, ID",
}

LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
SAMPLE_GLOB = "*_p[0-9]*.json"
_M_PER_DEG = 111_320.0

Point = tuple[float, float]  # (longitude, latitude)


class SearchPartError(ValueError):
    """A plan, a part or a sample file has a bad value."""


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise SearchPartError(msg)


# ------------------------------------------------------------------------------------------ geometry


@dataclass(frozen=True)
class BBox:
    """A rectangle in degrees: west, south, east, north. The edges belong to the rectangle."""

    west: float
    south: float
    east: float
    north: float

    def __post_init__(self) -> None:
        _require(
            -180.0 <= self.west < self.east <= 180.0 and -90.0 <= self.south < self.north <= 90.0,
            f"The box {self.as_list()} is not valid.",
        )

    def as_list(self) -> list[float]:
        return [self.west, self.south, self.east, self.north]

    def contains(self, p: Point) -> bool:
        return self.west <= p[0] <= self.east and self.south <= p[1] <= self.north

    def width_m(self) -> float:
        mid = math.radians((self.south + self.north) / 2)
        return (self.east - self.west) * _M_PER_DEG * math.cos(mid)

    def height_m(self) -> float:
        return (self.north - self.south) * _M_PER_DEG

    def overlaps(self, other: BBox) -> bool:
        """Return True if the interiors of the two boxes share a point. Shared edges do not count."""
        return (
            self.west < other.east
            and other.west < self.east
            and self.south < other.north
            and other.south < self.north
        )

    def ring(self) -> list[list[float]]:
        """Return the closed ring of the box, counterclockwise, longitude first."""
        w, s, e, n = self.west, self.south, self.east, self.north
        return [[w, s], [e, s], [e, n], [w, n], [w, s]]


def outer_rings(geometry: Mapping[str, Any]) -> list[list[Point]]:
    """Return the outer ring of each polygon of a GeoJSON Polygon or MultiPolygon. Holes are dropped."""
    kind = geometry.get("type")
    _require(kind in ("Polygon", "MultiPolygon"), "The geometry must be a Polygon or a MultiPolygon.")
    polys = geometry["coordinates"] if kind == "MultiPolygon" else [geometry["coordinates"]]
    return [[(float(x), float(y)) for x, y, *_ in rings[0]] for rings in polys]


def ring_contains(ring: Sequence[Point], p: Point) -> bool:
    """Return True if the point is inside the ring (even-odd rule)."""
    x, y = p
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _segments_cross(a: Point, b: Point, c: Point, d: Point) -> bool:
    def orient(p: Point, q: Point, r: Point) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    def on_segment(p: Point, q: Point, r: Point) -> bool:
        return min(p[0], q[0]) <= r[0] <= max(p[0], q[0]) and min(p[1], q[1]) <= r[1] <= max(p[1], q[1])

    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    if (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0) and o1 != 0 and o2 != 0 and o3 != 0 and o4 != 0:
        return True
    return (
        (o1 == 0 and on_segment(a, b, c))
        or (o2 == 0 and on_segment(a, b, d))
        or (o3 == 0 and on_segment(c, d, a))
        or (o4 == 0 and on_segment(c, d, b))
    )


def box_touches_rings(box: BBox, rings: Sequence[Sequence[Point]]) -> bool:
    """Return True if the box and the area of the rings share a point."""
    corners = [(c[0], c[1]) for c in box.ring()[:4]]
    edges = list(zip(corners, corners[1:] + corners[:1], strict=True))
    for ring in rings:
        if any(box.contains(p) for p in ring):
            return True
        if any(ring_contains(ring, c) for c in corners):
            return True
        for a, b in zip(ring, ring[1:], strict=False):
            if any(_segments_cross(a, b, c, d) for c, d in edges):
                return True
    return False


def rings_bbox(rings: Sequence[Sequence[Point]], pad_deg: float = BBOX_PAD_DEG) -> BBox:
    """Return the bounding box of the rings plus the pad, rounded outward."""
    xs = [p[0] for r in rings for p in r]
    ys = [p[1] for r in rings for p in r]
    f = 10**COORD_DECIMALS
    return BBox(
        math.floor((min(xs) - pad_deg) * f) / f,
        math.floor((min(ys) - pad_deg) * f) / f,
        math.ceil((max(xs) + pad_deg) * f) / f,
        math.ceil((max(ys) + pad_deg) * f) / f,
    )


# ------------------------------------------------------------------------------------------ tiling


def _cut_value(values: list[float], index: int, low: float, high: float) -> float:
    """Return a cut value between values[index - 1] and values[index], strictly inside (low, high).

    values is sorted. If the two values are equal, the function moves the index to the nearest gap.
    """
    n = len(values)
    candidates = sorted(range(1, n), key=lambda i: (abs(i - index), i))
    for i in candidates:
        a, b = values[i - 1], values[i]
        if a == b:
            continue
        cut = round((a + b) / 2, COORD_DECIMALS)
        if a < cut < b and low < cut < high:
            return cut
    raise SearchPartError("The tile cannot be split: its points have the same coordinate.")


def split_box(box: BBox, points: Iterable[Point], left_share: float = 0.5) -> tuple[BBox, BBox]:
    """Split the box in two along its longer side, at the quantile left_share of the points.

    The two boxes touch and do not overlap. Together they are the box. The job can use this function
    to split a "full" part before the next run (section 5.1, rule 2).
    """
    _require(0.0 < left_share < 1.0, "left_share must be between 0 and 1.")
    pts = [p for p in points if box.contains(p)]
    _require(len(pts) >= 2, "A split needs two points or more in the box.")
    vertical_cut = box.width_m() >= box.height_m()
    axis = 0 if vertical_cut else 1
    values = sorted(p[axis] for p in pts)
    index = min(max(1, round(len(values) * left_share)), len(values) - 1)
    if vertical_cut:
        cut = _cut_value(values, index, box.west, box.east)
        return BBox(box.west, box.south, cut, box.north), BBox(cut, box.south, box.east, box.north)
    cut = _cut_value(values, index, box.south, box.north)
    return BBox(box.west, box.south, box.east, cut), BBox(box.west, cut, box.east, box.north)


def tile_box(box: BBox, points: Sequence[Point], target: int = TILE_TARGET) -> list[BBox]:
    """Split the box until each tile holds fewer than target points. Return the tiles.

    The tiles touch and do not overlap. Together they are the box. A point on a shared edge counts
    in both tiles, so each count is an upper bound.
    """
    _require(target >= 2, "The target must be 2 or more.")
    pts = [p for p in points if box.contains(p)]
    n = len(pts)
    if n < target:
        return [box]
    parts = n // target + 1
    left, right = split_box(box, pts, (parts // 2) / parts)
    return tile_box(left, pts, target) + tile_box(right, pts, target)


def count_in(box: BBox, points: Iterable[Point]) -> int:
    return sum(1 for p in points if box.contains(p))


# ------------------------------------------------------------------------------------------ plan


@dataclass(frozen=True)
class PlannedPart:
    """One part of the plan file."""

    label: str
    area: str
    kind: str
    enabled: bool
    bbox: BBox | None = None
    location_name: str | None = None
    test_rows: int | None = None

    def __post_init__(self) -> None:
        _require(bool(LABEL_RE.match(self.label)), f"The label {self.label!r} is not valid.")
        _require(self.area in COLLECTION_AREAS, f"The part {self.label} has an unknown area {self.area!r}.")
        _require(self.kind in ENDPOINTS, f"The part {self.label} has an unknown kind {self.kind!r}.")
        if self.kind == "polygon":
            _require(self.bbox is not None, f"The polygon part {self.label} needs a bbox.")
            _require(self.location_name is None, f"The polygon part {self.label} has a location name.")
        else:
            _require(
                isinstance(self.location_name, str) and bool(self.location_name.strip()),
                f"The location part {self.label} needs a location name.",
            )
            _require(self.bbox is None, f"The location part {self.label} has a bbox.")
        _require(
            self.test_rows is None or (isinstance(self.test_rows, int) and self.test_rows >= 0),
            f"The part {self.label} has a bad test_rows value.",
        )

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"label": self.label, "area": self.area, "kind": self.kind}
        if self.bbox is not None:
            out["bbox"] = self.bbox.as_list()
        if self.location_name is not None:
            out["location_name"] = self.location_name
        out["test_rows"] = self.test_rows
        out["enabled"] = self.enabled
        return out


@dataclass(frozen=True)
class Plan:
    provider_key: str
    parts: tuple[PlannedPart, ...]
    settings: Mapping[str, Any] = field(default_factory=dict)
    basis: Mapping[str, Any] = field(default_factory=dict)

    def polygon_parts(self, area: str | None = None) -> list[PlannedPart]:
        return [p for p in self.parts if p.kind == "polygon" and (area is None or p.area == area)]


def make_plan(
    areas: Mapping[str, Mapping[str, Any]],
    points: Sequence[Point],
    target: int = TILE_TARGET,
) -> Plan:
    """Make the tiles of each collection area from the test points. Add one location part for each area.

    areas maps each collection area slug to its GeoJSON geometry.
    """
    parts: list[PlannedPart] = []
    for slug, location_name in COLLECTION_AREAS.items():
        _require(slug in areas, f"The collection area {slug} is not in the area data.")
        rings = outer_rings(areas[slug])
        tiles = [t for t in tile_box(rings_bbox(rings), points, target) if box_touches_rings(t, rings)]
        # A stable order: north to south, then west to east.
        tiles.sort(key=lambda t: (-t.north, t.west))
        for i, t in enumerate(tiles, start=1):
            parts.append(
                PlannedPart(f"{slug}-t{i:02d}", slug, "polygon", True, bbox=t, test_rows=count_in(t, points))
            )
        # The fallback of section 5.1, rule 4 starts from the location searches that the API test measured.
        parts.append(PlannedPart(f"{slug}-location", slug, "location", False, location_name=location_name))
    settings = {
        "tile_target": target,
        "row_limit": ROW_LIMIT,
        "margin_m": MARGIN_M,
        "tolerance_deg": TOLERANCE_DEG,
        "bbox_pad_deg": BBOX_PAD_DEG,
    }
    basis = {
        "sample": "RealtyAPI test of 2026-11-14: search pages of Salt Lake County, Lehi and Ada County",
        "unique_points": len(points),
    }
    return Plan(PROVIDER_KEY, tuple(parts), settings, basis)


def plan_to_json(plan: Plan) -> str:
    doc = {
        "about": (
            "Search parts of the provider realtyapi-redfin (subsystem-listings.md section 5.1, work "
            "package L1c). Generated by scout/scout/connectors/search_parts.py. Tile rectangles and "
            "aggregate row counts only. No listing value."
        ),
        "provider_key": plan.provider_key,
        "basis": dict(plan.basis),
        "settings": dict(plan.settings),
        "parts": [p.to_json() for p in plan.parts],
    }
    return json.dumps(doc, indent=1) + "\n"


def load_plan(path: Path = PLAN_FILE) -> Plan:
    """Read and check the plan file."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    _require(isinstance(doc, dict), f"{path.name}: the plan must be an object.")
    _require(doc.get("provider_key") == PROVIDER_KEY, f"{path.name}: the provider must be {PROVIDER_KEY}.")
    raw_parts = doc.get("parts")
    _require(isinstance(raw_parts, list) and bool(raw_parts), f"{path.name}: the plan has no parts.")
    parts: list[PlannedPart] = []
    for raw in raw_parts:
        _require(isinstance(raw, dict), f"{path.name}: a part is not an object.")
        bbox = raw.get("bbox")
        if bbox is not None:
            _require(
                isinstance(bbox, list) and len(bbox) == 4 and all(isinstance(v, int | float) for v in bbox),
                f"{path.name}: the part {raw.get('label')} has a bad bbox.",
            )
            bbox = BBox(*(float(v) for v in bbox))
        enabled = raw.get("enabled")
        _require(isinstance(enabled, bool), f"{path.name}: the part {raw.get('label')} needs enabled.")
        parts.append(
            PlannedPart(
                label=str(raw.get("label")),
                area=str(raw.get("area")),
                kind=str(raw.get("kind")),
                enabled=enabled,
                bbox=bbox,
                location_name=raw.get("location_name"),
                test_rows=raw.get("test_rows"),
            )
        )
    labels = [p.label for p in parts]
    _require(len(labels) == len(set(labels)), f"{path.name}: a label occurs two times.")
    for area in COLLECTION_AREAS:
        tiles = [p.bbox for p in parts if p.kind == "polygon" and p.area == area and p.bbox is not None]
        _require(bool(tiles), f"{path.name}: the area {area} has no polygon part.")
        for i, a in enumerate(tiles):
            for b in tiles[i + 1 :]:
                _require(not a.overlaps(b), f"{path.name}: two tiles of {area} overlap.")
    settings = doc.get("settings") or {}
    for key, want in (("margin_m", MARGIN_M), ("tolerance_deg", TOLERANCE_DEG)):
        _require(settings.get(key) == want, f"{path.name}: the setting {key} must be {want}.")
    return Plan(PROVIDER_KEY, tuple(parts), settings, doc.get("basis") or {})


# ------------------------------------------------------------------------------------------ samples


def _coord(home: Mapping[str, Any]) -> Point | None:
    centroid = ((home.get("addressInfo") or {}).get("centroid") or {}).get("centroid") or {}
    lat, lon = centroid.get("latitude"), centroid.get("longitude")
    if isinstance(lat, int | float) and isinstance(lon, int | float):
        return (float(lon), float(lat))
    return None


def load_sample_points(folder: Path) -> list[Point]:
    """Read the coordinates of the test search pages. Remove duplicates by propertyId.

    The function reads only propertyId and the coordinates. It returns no other value.
    """
    files = sorted(folder.glob(SAMPLE_GLOB))
    _require(bool(files), f"No search page ({SAMPLE_GLOB}) in {folder}.")
    seen: dict[str, Point] = {}
    for path in files:
        doc = json.loads(path.read_text(encoding="utf-8"))
        rows = doc.get("searchResults") if isinstance(doc, dict) else None
        _require(isinstance(rows, list), f"{path.name}: searchResults is not a list.")
        for row in rows:
            home = (row or {}).get("homeData") or {}
            pid = home.get("propertyId")
            point = _coord(home)
            if isinstance(pid, str) and pid and point is not None:
                seen.setdefault(pid, point)
    return list(seen.values())


def area_geometries() -> dict[str, dict[str, Any]]:
    """Return the GeoJSON geometry of each collection area from scout/data/areas/."""
    _, areas = areas_seed.load()
    by_slug = {a.slug: a for a in areas}
    out: dict[str, dict[str, Any]] = {}
    for slug in COLLECTION_AREAS:
        _require(slug in by_slug, f"The area {slug} is not in scout/data/areas/.")
        _require(by_slug[slug].collect, f"The area {slug} does not have collect true.")
        out[slug] = by_slug[slug].geometry
    return out


def verify_counts(plan: Plan, points: Sequence[Point], limit: int = ROW_LIMIT) -> list[str]:
    """Return one message for each polygon part that holds limit points or more in its tile."""
    errors = []
    for p in plan.polygon_parts():
        assert p.bbox is not None
        n = count_in(p.bbox, points)
        if n >= limit:
            errors.append(f"The tile {p.label} holds {n} test rows. The limit is fewer than {limit}.")
    return errors


# ------------------------------------------------------------------------------------------ requests


@dataclass(frozen=True)
class SearchPart:
    """One row of jobs.search_part, as the refresh job reads it."""

    id: int
    provider_key: str
    area_id: int
    kind: str
    query: Mapping[str, Any]
    last_rows: int | None = None
    enabled: bool = True
    label: str | None = None

    def __post_init__(self) -> None:
        _require(self.kind in ENDPOINTS, f"The part {self.id} has an unknown kind {self.kind!r}.")
        if self.kind == "polygon":
            ring = self.query.get("polygon")
            _require(isinstance(ring, list) and len(ring) >= 4, f"The part {self.id} has no polygon ring.")
            assert isinstance(ring, list)
            for pt in ring:
                _require(
                    isinstance(pt, list | tuple)
                    and len(pt) == 2
                    and all(isinstance(v, int | float) for v in pt)
                    and -180 <= pt[0] <= 180
                    and -90 <= pt[1] <= 90,
                    f"The part {self.id} has a bad point. Use [longitude, latitude].",
                )
            _require(list(ring[0]) == list(ring[-1]), f"The ring of the part {self.id} is not closed.")
        else:
            name = self.query.get("locationName")
            _require(isinstance(name, str) and bool(name.strip()), f"The part {self.id} has no locationName.")

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> SearchPart:
        return cls(
            id=int(row["id"]),
            provider_key=str(row["provider_key"]),
            area_id=int(row["area_id"]),
            kind=str(row["kind"]),
            query=row["query"],
            last_rows=row.get("last_rows"),
            enabled=bool(row.get("enabled", True)),
            label=row.get("label"),
        )

    def ring(self) -> list[Point]:
        """Return the polygon ring, longitude first. Only for a polygon part."""
        _require(self.kind == "polygon", f"The part {self.id} is not a polygon part.")
        return [(float(x), float(y)) for x, y in self.query["polygon"]]


@dataclass(frozen=True)
class SearchRequest:
    """One search request of a part. The client (work package L4) sends it through scout.egress.

    params holds the query parameters. For a polygon part, ring holds the polygon, longitude first.
    The client writes the ring in the parameter format that test T4 confirms.
    """

    path: str
    params: Mapping[str, str | int]
    ring: tuple[Point, ...] | None = None


def search_request(part: SearchPart, page: int = 1) -> SearchRequest:
    """Return the request for one page of a part. A part needs page 2 only if page 1 was full."""
    _require(isinstance(page, int) and page >= 1, "The page number must be 1 or more.")
    params: dict[str, str | int] = dict(COMMON_PARAMS)
    params["page"] = page
    if part.kind == "location":
        params["locationName"] = str(part.query["locationName"])
        return SearchRequest(ENDPOINTS["location"], params)
    return SearchRequest(ENDPOINTS["polygon"], params, tuple(part.ring()))


def is_full(rows: int, next_page: bool) -> bool:
    """Return True if a part response is "full" (section 5.1, rule 2).

    A full part needs its next page. The run then counts no miss for the area, and the job splits
    the part before the next run.
    """
    _require(isinstance(rows, int) and rows >= 0, "The row count must be 0 or more.")
    return bool(next_page) or rows >= FULL_ROWS


# ------------------------------------------------------------------------------------------ seed SQL


def _lit(value: object) -> str:
    """Return a SQL literal for the values of the plan."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        _require(math.isfinite(value), "A number is not finite.")
        return repr(value)
    text = str(value)
    _require("\x00" not in text, "A value has a NUL character.")
    return "'" + text.replace("'", "''") + "'"


#: Maximum overlap of two enabled polygon parts of one area, in square meters. Tiles touch at a line.
OVERLAP_LIMIT_M2 = 1

_SEED_HEADER = """\
-- Search parts of the provider realtyapi-redfin (subsystem-listings.md section 5.1, L1c).
-- Generated by scout/scout/connectors/search_parts.py from
-- scout/data/search_parts/realtyapi-redfin.json. Do not edit.
-- Regenerate: cd scout && uv run python -m scout.connectors.search_parts seed
-- Load after areas.sql:
--   psql -X -v ON_ERROR_STOP=1 -d <database> -f scout/db/seeds/search_parts.sql
-- The seed needs no network. It is idempotent. It does not delete a row. It does not change last_rows.
-- Rules for the switch "enabled":
--   1. If each plan part has a row with the same area, kind and query, the seed keeps each switch.
--      A switch of the owner or of a split by the job (section 5.1, rule 2) stays as it is.
--   2. If the plan adds a part or changes the query of a part, the plan is new. Then the seed sets
--      each switch of a plan part to the plan value. It turns off each polygon part of the provider
--      whose label is not in the plan.
-- At the end, the seed checks the enabled polygon parts of each collection area. They must cover the
-- area polygon and must not overlap. If a check fails, the transaction rolls back and changes nothing.
BEGIN;
SET LOCAL ROLE scout_owner;

DO $seed$
DECLARE
  v_provider constant text := {provider};
  v_count    constant int  := {count};
  v_plan     jsonb;
  v_new_plan boolean;
  v_off      int;
  r          record;
BEGIN
  -- 1. The planned parts with their queries. The query polygon of a tile comes from the area polygon.
  SELECT coalesce(jsonb_agg(jsonb_build_object(
           'label', v.label, 'area_id', a.id, 'kind', v.kind, 'test_rows', v.test_rows, 'enabled', v.enabled,
           'query', CASE v.kind
                      WHEN 'polygon' THEN jsonb_build_object('polygon',
                        jobs.search_part_ring(a.id, v.west, v.south, v.east, v.north, {margin}, {tolerance}))
                      ELSE jsonb_build_object('locationName', v.location_name)
                    END)), '[]'::jsonb)
    INTO v_plan
    FROM (VALUES
"""

_SEED_FOOTER = """\
    ) AS v(label, area, kind, west, south, east, north, location_name, test_rows, enabled)
    JOIN core.area a ON a.slug = v.area AND a.collect;
  IF jsonb_array_length(v_plan) <> v_count THEN
    RAISE EXCEPTION 'A search part has no collection area. Load areas.sql first.';
  END IF;

  -- 2. The plan is new if a plan part has no row, or a row with a different area, kind or query.
  SELECT EXISTS (
           SELECT 1
             FROM jsonb_to_recordset(v_plan) AS n(label text, area_id int, kind text, query jsonb)
             LEFT JOIN jobs.search_part p ON p.provider_key = v_provider AND p.label = n.label
            WHERE p.id IS NULL OR (p.area_id, p.kind, p.query) IS DISTINCT FROM (n.area_id, n.kind, n.query))
    INTO v_new_plan;

  -- 3. Write the plan parts. A new plan also sets each switch of a plan part to the plan value.
  INSERT INTO jobs.search_part AS p (provider_key, label, area_id, kind, query, test_rows, enabled)
  SELECT v_provider, n.label, n.area_id, n.kind, n.query, n.test_rows, n.enabled
    FROM jsonb_to_recordset(v_plan)
         AS n(label text, area_id int, kind text, query jsonb, test_rows int, enabled boolean)
  ON CONFLICT (provider_key, label) DO UPDATE SET
    area_id = EXCLUDED.area_id, kind = EXCLUDED.kind, query = EXCLUDED.query, test_rows = EXCLUDED.test_rows,
    enabled = CASE WHEN v_new_plan THEN EXCLUDED.enabled ELSE p.enabled END
  WHERE (p.area_id, p.kind, p.query, p.test_rows,
         CASE WHEN v_new_plan THEN EXCLUDED.enabled ELSE p.enabled END)
    IS DISTINCT FROM (EXCLUDED.area_id, EXCLUDED.kind, EXCLUDED.query, EXCLUDED.test_rows, p.enabled);

  -- 4. A new plan replaces the tiles. Turn off each old tile and each tile of an old split.
  IF v_new_plan THEN
    UPDATE jobs.search_part s
       SET enabled = false
     WHERE s.provider_key = v_provider
       AND s.kind = 'polygon'
       AND s.enabled
       AND s.label NOT IN (SELECT n.label FROM jsonb_to_recordset(v_plan) AS n(label text));
    GET DIAGNOSTICS v_off = ROW_COUNT;
    RAISE NOTICE 'search_parts: the plan is new. The seed set each switch from the plan. %',
      format('It turned off %s old polygon parts.', v_off);
  END IF;

  -- 5. Check the enabled polygon parts of each collection area that has one or more.
  --    The geometry operations use longitude and latitude as plane coordinates, as the tiles do.
  --    ST_Transform to EPSG:5070 (CONUS Albers) gives an area in square meters.
  FOR r IN
    WITH parts AS (
      SELECT s.area_id, s.label, jobs.search_part_geom(s.query) AS g
        FROM jobs.search_part s
       WHERE s.provider_key = v_provider AND s.kind = 'polygon' AND s.enabled
    ), overlap AS (
      SELECT x.area_id,
             max(ST_Area(ST_Transform(ST_CollectionExtract(ST_Intersection(x.g, y.g), 3), 5070))) AS m2
        FROM parts x JOIN parts y ON y.area_id = x.area_id AND x.label < y.label
       GROUP BY x.area_id
    )
    SELECT a.slug,
           ST_Covers(ST_Union(p.g), a.geom::geometry) AS covers,
           coalesce(max(o.m2), 0) AS overlap_m2
      FROM core.area a
      JOIN parts p ON p.area_id = a.id
      LEFT JOIN overlap o ON o.area_id = a.id
     WHERE a.collect
     GROUP BY a.slug, a.geom
  LOOP
    IF NOT coalesce(r.covers, false) THEN
      RAISE EXCEPTION 'search_parts: the enabled polygon parts of % do not cover the area.', r.slug
        USING HINT = 'Read scout/ops/runbooks/search-parts.md.';
    END IF;
    IF r.overlap_m2 > {overlap} THEN
      RAISE EXCEPTION 'search_parts: two enabled polygon parts of % overlap by % square meters.',
        r.slug, round(r.overlap_m2::numeric, 1)
        USING HINT = 'Read scout/ops/runbooks/search-parts.md.';
    END IF;
  END LOOP;
END $seed$;

COMMIT;
"""


def build_sql(plan: Plan) -> str:
    """Return the seed SQL. The output depends only on the plan, so a check can compare it.

    The seed is one DO block. It writes the plan parts, turns off the old polygon parts of a new plan
    and checks the cover and the overlap of the enabled polygon parts.
    """
    # Each value in the SQL text comes from _lit(), which quotes it.
    margin = _lit(float(plan.settings.get("margin_m", MARGIN_M)))
    tolerance = _lit(float(plan.settings.get("tolerance_deg", TOLERANCE_DEG)))
    rows: list[str] = []
    for i, part in enumerate(plan.parts):
        box: list[object] = list(part.bbox.as_list()) if part.bbox is not None else [None] * 4
        values = [part.label, part.area, part.kind, *box, part.location_name, part.test_rows, part.enabled]
        cells = [_lit(v) for v in values]
        if i == 0:
            # The first row gives the type of each column.
            types = ("text", "text", "text", "float8", "float8", "float8", "float8", "text", "int", "boolean")
            cells = [f"{c}::{t}" for c, t in zip(cells, types, strict=True)]
        rows.append("      (" + ", ".join(cells) + ")")
    head = _SEED_HEADER.format(
        provider=_lit(plan.provider_key), count=len(plan.parts), margin=margin, tolerance=tolerance
    )
    return head + ",\n".join(rows) + "\n" + _SEED_FOOTER.format(overlap=OVERLAP_LIMIT_M2)


# ------------------------------------------------------------------------------------------ command


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make, check and seed the search parts of realtyapi-redfin.")
    sub = parser.add_subparsers(dest="command", required=True)
    p_plan = sub.add_parser("plan", help="Make the tiles from the test coordinates. Write the plan file.")
    p_plan.add_argument("--samples", type=Path, required=True)
    p_plan.add_argument("--target", type=int, default=TILE_TARGET)
    p_plan.add_argument("--out", type=Path, default=PLAN_FILE)
    p_verify = sub.add_parser("verify", help="Count the test rows in each tile of the plan file.")
    p_verify.add_argument("--samples", type=Path, required=True)
    p_verify.add_argument("--plan", type=Path, default=PLAN_FILE)
    p_seed = sub.add_parser("seed", help="Write the seed SQL from the plan file.")
    p_seed.add_argument(
        "--check", action="store_true", help="Exit with 1 if the seed file is not up to date."
    )
    p_seed.add_argument("--plan", type=Path, default=PLAN_FILE)
    p_seed.add_argument("--out", type=Path, default=SEED_FILE)
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            points = load_sample_points(args.samples)
            plan = make_plan(area_geometries(), points, args.target)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(plan_to_json(plan), encoding="utf-8")
            print(f"search_parts: wrote {args.out} with {len(plan.parts)} parts.")
            return 0
        if args.command == "verify":
            points = load_sample_points(args.samples)
            plan = load_plan(args.plan)
            errors = verify_counts(plan, points)
            for p in plan.polygon_parts():
                assert p.bbox is not None
                print(f"search_parts: {p.label}: {count_in(p.bbox, points)} test rows.")
            for e in errors:
                print(f"search_parts: {e}", file=sys.stderr)
            return 1 if errors else 0
        sql = build_sql(load_plan(args.plan))
    except SearchPartError as exc:
        print(f"search_parts: {exc}", file=sys.stderr)
        return 2
    if args.check:
        current = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        if current != sql:
            print(
                f"search_parts: {args.out} is not up to date. "
                "Run: uv run python -m scout.connectors.search_parts seed",
                file=sys.stderr,
            )
            return 1
        print(f"search_parts: {args.out} is up to date.")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(sql, encoding="utf-8")
    print(f"search_parts: wrote {args.out}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
