"""Draw a map snapshot as a PNG from vector tiles of the local PMTiles file (work package OPT-SNAP).

Input: an open archive (scout.core.snapshot.pmtiles), a view and a list of markers.
Output: the bytes of one PNG image.

Rules:
- The renderer makes each pixel from vector data: polygons, lines, text and marker circles.
  It has no image input. A marker is a point, a short label and a kind. It has no picture.
- The renderer sends no request and reads no file. The archive reads the one local file.
- The renderer draws the Protomaps basemap layers: earth, landcover, landuse, water, buildings, roads,
  boundaries and places. It does not draw points of interest.
- The work stops at fixed limits: image size, tile count, marker count, time and PNG size.

The zoom is the MapLibre zoom of the web map: the world is 512 * 2^zoom pixels wide.
"""

from __future__ import annotations

import io
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from scout.core.snapshot import mvt
from scout.core.snapshot.pmtiles import Archive

# Limits ------------------------------------------------------------------------------------------------

MIN_ZOOM = 4.0
MAX_ZOOM = 17.0
# The zoom of a view that holds one point only.
POINT_ZOOM = 15.0
MAX_LAT = 85.0
MIN_WIDTH, MAX_WIDTH = 160, 1024
MIN_HEIGHT, MAX_HEIGHT = 120, 1024
MAX_MARKERS = 50
MAX_TILES = 30
MAX_LABELS = 10
MAX_LABEL_CHARS = 40
DEFAULT_TIME_LIMIT_S = 10.0
# The largest PNG that the renderer returns.
MAX_PNG_BYTES = 600_000
# A larger PNG gets a palette of this many colors.
PALETTE_ABOVE_BYTES = 200_000
PALETTE_COLORS = (128, 48)
TILE_PX = 512
# The renderer draws at 2 times the size and then makes the image smaller. This gives smooth edges.
SCALE = 2
# The margin around a box or a circle, as a part of the image size on each side.
VIEW_MARGIN = 0.1
EARTH_M_PER_DEGREE = 111_320.0

# Colors ------------------------------------------------------------------------------------------------

Color = tuple[int, int, int]

NO_DATA: Color = (200, 200, 200)
LAND: Color = (236, 232, 222)
WATER: Color = (166, 198, 232)
PARK: Color = (200, 226, 186)
WOOD: Color = (186, 214, 172)
BUILDING: Color = (212, 204, 192)
HIGHWAY: Color = (242, 190, 100)
ROAD: Color = (255, 255, 255)
ROAD_CASING: Color = (188, 180, 168)
PATH: Color = (200, 190, 176)
RAIL: Color = (168, 163, 158)
BOUNDARY: Color = (150, 140, 172)
LABEL: Color = (64, 64, 76)
HALO: Color = (255, 255, 255)
MARKER_EDGE: Color = (48, 48, 56)
ATTRIBUTION_BOX: Color = (250, 250, 250)

MARKER_COLORS: dict[str, Color] = {
    "listing": (214, 60, 60),
    "place": (38, 110, 210),
    "event": (136, 70, 190),
    "point": (40, 40, 48),
}
# The marker radius in pixels of the final image.
MARKER_RADIUS = 11

ATTRIBUTION = "© OpenStreetMap contributors"

PARK_KINDS = frozenset(
    {
        "park",
        "grass",
        "grassland",
        "golf_course",
        "cemetery",
        "nature_reserve",
        "national_park",
        "protected_area",
        "playground",
        "pitch",
        "garden",
        "recreation_ground",
        "meadow",
        "village_green",
        "farmland",
    }
)
WOOD_KINDS = frozenset({"forest", "wood", "scrub"})
LABEL_KINDS = frozenset({"locality", "neighbourhood"})
# Line width in pixels of the final image at zoom 13. The width grows with the zoom.
ROAD_WIDTHS: dict[str, float] = {"highway": 4.0, "major_road": 3.2, "medium_road": 2.8, "minor_road": 2.5}
ROAD_ORDER = ("minor_road", "medium_road", "major_road", "highway")
WANTED_LAYERS = frozenset(
    {"earth", "landcover", "landuse", "water", "buildings", "roads", "boundaries", "places"}
)

_LABEL_TEXT_OK = frozenset("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")


class RenderError(Exception):
    """The renderer cannot draw the snapshot. The message has no file path and no data value."""


@dataclass(frozen=True)
class View:
    """The center, the zoom and the size in pixels of a snapshot."""

    lat: float
    lon: float
    zoom: float
    width: int
    height: int


@dataclass(frozen=True)
class Marker:
    """One marker: a point, a label of 1 to 3 letters or digits, and a kind of MARKER_COLORS."""

    lat: float
    lon: float
    label: str
    kind: str


# Projection ---------------------------------------------------------------------------------------------


def project(lat: float, lon: float, zoom: float) -> tuple[float, float]:
    """Return the world pixel position of a point at this zoom (Web Mercator, 512 pixel tiles)."""
    size = TILE_PX * 2.0**zoom
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    x = (lon + 180.0) / 360.0 * size
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * size
    return x, y


def unproject(x: float, y: float, zoom: float) -> tuple[float, float]:
    """Return the latitude and the longitude of a world pixel position at this zoom."""
    size = TILE_PX * 2.0**zoom
    lon = x / size * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / size))))
    return lat, lon


def pixel(view: View, lat: float, lon: float) -> tuple[float, float]:
    """Return the position of a point in the image of the view."""
    cx, cy = project(view.lat, view.lon, view.zoom)
    x, y = project(lat, lon, view.zoom)
    return x - cx + view.width / 2.0, y - cy + view.height / 2.0


def bounds(view: View) -> tuple[float, float, float, float]:
    """Return west, south, east and north of the view."""
    cx, cy = project(view.lat, view.lon, view.zoom)
    north, west = unproject(cx - view.width / 2.0, cy - view.height / 2.0, view.zoom)
    south, east = unproject(cx + view.width / 2.0, cy + view.height / 2.0, view.zoom)
    return west, south, east, north


def _fit_zoom(west: float, south: float, east: float, north: float, width: int, height: int) -> float:
    """Return the largest zoom that shows the box with the margin, in the zoom limits."""
    x0, y0 = project(north, west, 0.0)
    x1, y1 = project(south, east, 0.0)
    dx, dy = abs(x1 - x0), abs(y1 - y0)
    if dx < 1e-9 and dy < 1e-9:
        return POINT_ZOOM
    usable = 1.0 - 2.0 * VIEW_MARGIN
    scale = min(
        width * usable / dx if dx >= 1e-9 else math.inf, height * usable / dy if dy >= 1e-9 else math.inf
    )
    # Round down, so that the box stays in the view.
    zoom = math.floor(math.log2(scale) * 100.0) / 100.0
    return max(MIN_ZOOM, min(MAX_ZOOM, zoom))


def view_for_bounds(west: float, south: float, east: float, north: float, width: int, height: int) -> View:
    """Return a view that shows the full box."""
    zoom = _fit_zoom(west, south, east, north, width, height)
    x0, y0 = project(north, west, zoom)
    x1, y1 = project(south, east, zoom)
    lat, lon = unproject((x0 + x1) / 2.0, (y0 + y1) / 2.0, zoom)
    return View(lat=lat, lon=lon, zoom=zoom, width=width, height=height)


def view_for_circle(lat: float, lon: float, radius_m: float, width: int, height: int) -> View:
    """Return a view with the point at the center that shows the full circle."""
    dlat = radius_m / EARTH_M_PER_DEGREE
    dlon = dlat / max(0.05, math.cos(math.radians(lat)))
    zoom = _fit_zoom(lon - dlon, lat - dlat, lon + dlon, lat + dlat, width, height)
    return View(lat=lat, lon=lon, zoom=zoom, width=width, height=height)


# Checks -------------------------------------------------------------------------------------------------


def check_view(view: View) -> None:
    values = (view.lat, view.lon, view.zoom)
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in values):
        raise RenderError("The view has a value that is not a number.")
    if not (-MAX_LAT <= view.lat <= MAX_LAT and -180.0 <= view.lon <= 180.0):
        raise RenderError("The view center is outside the map.")
    if not MIN_ZOOM <= view.zoom <= MAX_ZOOM:
        raise RenderError("The view zoom is outside the limits.")
    if not (MIN_WIDTH <= view.width <= MAX_WIDTH and MIN_HEIGHT <= view.height <= MAX_HEIGHT):
        raise RenderError("The image size is outside the limits.")


def check_marker(marker: Marker) -> None:
    """Refuse a marker that is not a point with a short label and a known kind."""
    if marker.kind not in MARKER_COLORS:
        raise RenderError("A marker has a kind that the renderer does not know.")
    if not 1 <= len(marker.label) <= 3 or not set(marker.label) <= _LABEL_TEXT_OK:
        raise RenderError("A marker label must be 1 to 3 letters or digits.")
    if not (math.isfinite(marker.lat) and math.isfinite(marker.lon)):
        raise RenderError("A marker has a position that is not a number.")
    if not (-90.0 <= marker.lat <= 90.0 and -180.0 <= marker.lon <= 180.0):
        raise RenderError("A marker is outside the map.")


# Drawing ------------------------------------------------------------------------------------------------


@dataclass
class _Tile:
    """The decoded layers of one tile and the transform from tile units to image pixels."""

    layers: dict[str, mvt.Layer]
    ox: float
    oy: float
    size: float

    def points(self, part: list[mvt.Point], extent: int) -> list[tuple[float, float]]:
        k = self.size / extent
        ox, oy = self.ox, self.oy
        return [(ox + x * k, oy + y * k) for x, y in part]


class _Clock:
    def __init__(self, limit_s: float) -> None:
        self.end = time.monotonic() + limit_s

    def check(self) -> None:
        if time.monotonic() >= self.end:
            raise RenderError("The snapshot took more time than the limit.")


def _font(size: int) -> Any:
    """Return the font that Pillow bundles. The renderer loads no font file from the disk."""
    try:
        return ImageFont.load_default(size=size)
    except (OSError, ValueError, TypeError):
        return ImageFont.load_default()


def _text_box(draw: ImageDraw.ImageDraw, text: str, font: Any, stroke: int = 0) -> tuple[int, int, int, int]:
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
    return int(left), int(top), int(right), int(bottom)


def _centered_text(
    draw: ImageDraw.ImageDraw,
    center: tuple[float, float],
    text: str,
    font: Any,
    fill: Color,
    stroke: int = 0,
    stroke_fill: Color | None = None,
) -> tuple[float, float, float, float]:
    """Draw the text with its center at the point. Return the box of the text."""
    left, top, right, bottom = _text_box(draw, text, font, stroke)
    x = center[0] - (left + right) / 2.0
    y = center[1] - (top + bottom) / 2.0
    draw.text((x, y), text, font=font, fill=fill, stroke_width=stroke, stroke_fill=stroke_fill)
    return x + left, y + top, x + right, y + bottom


def _outside(points: list[tuple[float, float]], width: int, height: int, pad: float) -> bool:
    """Return True when the box of the points is fully outside the image."""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return max(xs) < -pad or min(xs) > width + pad or max(ys) < -pad or min(ys) > height + pad


def _polygons(feature: mvt.Feature) -> list[tuple[list[mvt.Point], list[list[mvt.Point]]]]:
    """Group the rings of a polygon feature: each exterior ring with the holes that follow it."""
    out: list[tuple[list[mvt.Point], list[list[mvt.Point]]]] = []
    for ring in feature.parts:
        if len(ring) < 3:
            continue
        if mvt.ring_area(ring) < 0 and out:
            out[-1][1].append(ring)
        else:
            out.append((ring, []))
    return out


def _fill(
    image: Image.Image,
    tiles: list[_Tile],
    layer_name: str,
    color: Color,
    kinds: frozenset[str] | None = None,
) -> None:
    """Fill the polygons of one layer in each tile. kinds limits the features by their kind."""
    width, height = image.size
    mask = Image.new("L", (width, height), 0)
    pen = ImageDraw.Draw(mask)
    used = False
    for tile in tiles:
        layer = tile.layers.get(layer_name)
        if layer is None:
            continue
        for feature in layer.features:
            if feature.geom_type != mvt.POLYGON:
                continue
            if kinds is not None and feature.props.get("kind") not in kinds:
                continue
            for exterior, holes in _polygons(feature):
                outer = tile.points(exterior, layer.extent)
                if _outside(outer, width, height, 2.0):
                    continue
                used = True
                if not holes:
                    pen.polygon(outer, fill=255)
                    continue
                # A polygon with holes gets its own small mask. Then a hole does not cut other polygons.
                x0 = max(0, math.floor(min(p[0] for p in outer)))
                y0 = max(0, math.floor(min(p[1] for p in outer)))
                x1 = min(width, math.ceil(max(p[0] for p in outer)) + 1)
                y1 = min(height, math.ceil(max(p[1] for p in outer)) + 1)
                if x1 <= x0 or y1 <= y0:
                    continue
                part = Image.new("L", (x1 - x0, y1 - y0), 0)
                part_pen = ImageDraw.Draw(part)
                part_pen.polygon([(x - x0, y - y0) for x, y in outer], fill=255)
                for ring in holes:
                    inner = tile.points(ring, layer.extent)
                    part_pen.polygon([(x - x0, y - y0) for x, y in inner], fill=0)
                mask.paste(255, (x0, y0), part)
    if used:
        image.paste(color, (0, 0), mask)


def _lines(
    draw: ImageDraw.ImageDraw,
    size: tuple[int, int],
    tiles: list[_Tile],
    layer_name: str,
    color: Color,
    width: float,
    kinds: frozenset[str] | None = None,
) -> None:
    """Draw the lines of one layer in each tile with a width in pixels of the large image."""
    stroke = max(1, round(width))
    for tile in tiles:
        layer = tile.layers.get(layer_name)
        if layer is None:
            continue
        for feature in layer.features:
            if feature.geom_type != mvt.LINE:
                continue
            if kinds is not None and feature.props.get("kind") not in kinds:
                continue
            for part in feature.parts:
                if len(part) < 2:
                    continue
                points = tile.points(part, layer.extent)
                if _outside(points, size[0], size[1], stroke + 2.0):
                    continue
                draw.line(points, fill=color, width=stroke, joint="curve")
                if stroke >= 4:
                    # Round line ends hide the gap at a tile edge.
                    r = stroke / 2.0
                    for x, y in (points[0], points[-1]):
                        draw.ellipse((x - r, y - r, x + r, y + r), fill=color)


def _labels(draw: ImageDraw.ImageDraw, size: tuple[int, int], tiles: list[_Tile], zoom: float) -> None:
    """Draw the names of towns and neighborhoods. A label does not cover another label."""
    found: dict[str, tuple[float, float, float, str]] = {}
    for tile in tiles:
        layer = tile.layers.get("places")
        if layer is None:
            continue
        for feature in layer.features:
            kind = feature.props.get("kind")
            name = feature.props.get("name")
            if feature.geom_type != mvt.POINT or kind not in LABEL_KINDS or not isinstance(name, str):
                continue
            if kind == "neighbourhood" and zoom < 13.0:
                continue
            if not feature.parts or not feature.parts[0]:
                continue
            ((x, y),) = tile.points(feature.parts[0][:1], layer.extent)
            if not (0 <= x <= size[0] and 0 <= y <= size[1]):
                continue
            rank = feature.props.get("population_rank")
            weight = float(rank) if isinstance(rank, (int, float)) and not isinstance(rank, bool) else 0.0
            if kind == "locality":
                weight += 100.0
            text = " ".join(name.split())[:MAX_LABEL_CHARS]
            if text and (text not in found or found[text][0] < weight):
                found[text] = (weight, x, y, kind)
    boxes: list[tuple[float, float, float, float]] = []
    fonts = {"locality": _font(13 * SCALE), "neighbourhood": _font(11 * SCALE)}
    for text, (_, x, y, kind) in sorted(found.items(), key=lambda item: (-item[1][0], item[0])):
        if len(boxes) >= MAX_LABELS:
            break
        font = fonts[kind]
        left, top, right, bottom = _text_box(draw, text, font, SCALE)
        w, h = right - left, bottom - top
        box = (x - w / 2.0, y - h / 2.0, x + w / 2.0, y + h / 2.0)
        if box[0] < 0 or box[1] < 0 or box[2] > size[0] or box[3] > size[1]:
            continue
        if any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3] for b in boxes):
            continue
        boxes.append(box)
        _centered_text(draw, (x, y), text, font, LABEL, stroke=SCALE, stroke_fill=HALO)


def _markers(draw: ImageDraw.ImageDraw, view: View, markers: Sequence[Marker]) -> None:
    """Draw each marker in the view: a circle in the color of its kind with the label."""
    font = _font(12 * SCALE)
    radius = MARKER_RADIUS * SCALE
    # The first marker is drawn last, so that it is on top.
    for marker in reversed(markers):
        x, y = pixel(view, marker.lat, marker.lon)
        if not (-MARKER_RADIUS <= x <= view.width + MARKER_RADIUS):
            continue
        if not (-MARKER_RADIUS <= y <= view.height + MARKER_RADIUS):
            continue
        x, y = x * SCALE, y * SCALE
        edge = radius + SCALE
        draw.ellipse((x - edge, y - edge, x + edge, y + edge), fill=MARKER_EDGE)
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=HALO)
        inner = radius - 2 * SCALE
        draw.ellipse((x - inner, y - inner, x + inner, y + inner), fill=MARKER_COLORS[marker.kind])
        _centered_text(draw, (x, y), marker.label, font, HALO)


def _attribution(draw: ImageDraw.ImageDraw, size: tuple[int, int]) -> None:
    """Draw the OpenStreetMap credit in the bottom right corner."""
    font = _font(10 * SCALE)
    text = ATTRIBUTION
    try:
        left, top, right, bottom = _text_box(draw, text, font)
    except UnicodeEncodeError:
        # The small font of a Pillow build with no FreeType has no copyright sign.
        text = text.replace("©", "(c)")
        left, top, right, bottom = _text_box(draw, text, font)
    pad = 3 * SCALE
    w, h = right - left, bottom - top
    x0, y0 = size[0] - w - 2 * pad, size[1] - h - 2 * pad
    draw.rectangle((x0, y0, size[0], size[1]), fill=ATTRIBUTION_BOX)
    draw.text((x0 + pad - left, y0 + pad - top), text, font=font, fill=LABEL)


def _load_tiles(archive: Archive, view: View, clock: _Clock) -> tuple[list[_Tile], list[tuple[float, ...]]]:
    """Read and decode each tile of the view. Return the tiles and the box of each tile in the image."""
    header = archive.header
    tile_zoom = max(header.min_zoom, min(header.max_zoom, math.floor(view.zoom)))
    # The size of one tile in pixels of the large image.
    tile_size = TILE_PX * 2.0 ** (view.zoom - tile_zoom) * SCALE
    cx, cy = project(view.lat, view.lon, view.zoom)
    left = (cx - view.width / 2.0) * SCALE
    top = (cy - view.height / 2.0) * SCALE
    count = 1 << tile_zoom
    x_first = max(0, math.floor(left / tile_size))
    x_last = min(count - 1, math.floor((left + view.width * SCALE - 1) / tile_size))
    y_first = max(0, math.floor(top / tile_size))
    y_last = min(count - 1, math.floor((top + view.height * SCALE - 1) / tile_size))
    if (x_last - x_first + 1) * (y_last - y_first + 1) > MAX_TILES:
        raise RenderError("The view needs more map tiles than the limit.")
    tiles: list[_Tile] = []
    boxes: list[tuple[float, ...]] = []
    for tx in range(x_first, x_last + 1):
        for ty in range(y_first, y_last + 1):
            clock.check()
            data = archive.tile(tile_zoom, tx, ty)
            if data is None:
                continue
            ox, oy = tx * tile_size - left, ty * tile_size - top
            tiles.append(_Tile(mvt.decode(data, WANTED_LAYERS), ox, oy, tile_size))
            boxes.append((ox, oy, ox + tile_size, oy + tile_size))
    return tiles, boxes


def _encode(image: Image.Image) -> bytes:
    """Return the PNG bytes. A large image gets a color palette."""
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    data = out.getvalue()
    if len(data) <= PALETTE_ABOVE_BYTES:
        return data
    for colors in PALETTE_COLORS:
        small = image.quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
        out = io.BytesIO()
        small.save(out, format="PNG", optimize=True)
        data = out.getvalue()
        if len(data) <= MAX_PNG_BYTES:
            return data
    raise RenderError("The snapshot is larger than the size limit.")


def render(
    archive: Archive,
    view: View,
    markers: Sequence[Marker],
    *,
    time_limit_s: float = DEFAULT_TIME_LIMIT_S,
) -> bytes:
    """Draw the view with the markers. Return the PNG bytes.

    Raise RenderError for a bad view, a bad marker or a limit. The archive raises PmtilesError and the
    decoder raises MvtError for bad map data.
    """
    check_view(view)
    if len(markers) > MAX_MARKERS:
        raise RenderError("The snapshot has more markers than the limit.")
    for marker in markers:
        check_marker(marker)
    clock = _Clock(time_limit_s)
    clock.check()
    size = (view.width * SCALE, view.height * SCALE)
    image = Image.new("RGB", size, NO_DATA)
    draw = ImageDraw.Draw(image)
    tiles, boxes = _load_tiles(archive, view, clock)

    # A tile with no earth polygon at a position is water there (Protomaps schema).
    for box in boxes:
        draw.rectangle(box, fill=WATER)
    _fill(image, tiles, "earth", LAND)
    clock.check()
    _fill(image, tiles, "landcover", PARK, PARK_KINDS)
    _fill(image, tiles, "landcover", WOOD, WOOD_KINDS)
    _fill(image, tiles, "landuse", PARK, PARK_KINDS)
    _fill(image, tiles, "landuse", WOOD, WOOD_KINDS)
    clock.check()
    _fill(image, tiles, "water", WATER)
    grow = max(0.4, min(3.0, 1.45 ** (view.zoom - 13.0)))
    if view.zoom >= 12.0:
        _lines(draw, size, tiles, "water", WATER, 1.5 * grow * SCALE)
    clock.check()
    _fill(image, tiles, "buildings", BUILDING)
    clock.check()
    _lines(draw, size, tiles, "boundaries", BOUNDARY, 1.2 * SCALE)
    if view.zoom >= 14.0:
        _lines(draw, size, tiles, "roads", PATH, 1.0 * SCALE, frozenset({"path"}))
    if view.zoom >= 11.0:
        _lines(draw, size, tiles, "roads", RAIL, 1.2 * SCALE, frozenset({"rail"}))
    if view.zoom >= 12.0:
        for kind in ROAD_ORDER:
            casing = (ROAD_WIDTHS[kind] * grow + 1.5) * SCALE
            _lines(draw, size, tiles, "roads", ROAD_CASING, casing, frozenset({kind}))
        clock.check()
    for kind in ROAD_ORDER:
        color = HIGHWAY if kind == "highway" else ROAD
        _lines(draw, size, tiles, "roads", color, ROAD_WIDTHS[kind] * grow * SCALE, frozenset({kind}))
    clock.check()
    _labels(draw, size, tiles, view.zoom)
    _markers(draw, view, markers)
    _attribution(draw, size)
    clock.check()
    final = image.resize((view.width, view.height), Image.Resampling.LANCZOS)
    return _encode(final)


__all__ = [
    "ATTRIBUTION",
    "MARKER_COLORS",
    "MAX_MARKERS",
    "Marker",
    "RenderError",
    "View",
    "bounds",
    "check_marker",
    "check_view",
    "pixel",
    "project",
    "render",
    "unproject",
    "view_for_bounds",
    "view_for_circle",
]
