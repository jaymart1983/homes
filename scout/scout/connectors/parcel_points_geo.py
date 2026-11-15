"""Geometry and file helpers of the residential parcel point import (work package AI-9).

This module has four parts. Each part is a pure function or a reader of a local byte stream.
The module opens no network connection and no database connection.

1. point_on_surface(): a point inside a polygon, from the rings of an ArcGIS polygon.
   The import keeps the point and drops the polygon (subsystem-area-intel.md row B3).
2. TransverseMercator: the inverse projection for the Ada County parcel points.
   parse_tm_prj() reads the parameters from the .prj file of the shapefile.
3. read_dbf(): a reader for a dBASE III table. It decodes only the fields that the caller names.
4. read_shp_points(): a reader for the points of a point shapefile.
"""

from __future__ import annotations

import math
import re
import struct
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, BinaryIO


class GeoFileError(ValueError):
    """A file or a projection text is not in the format that the import can read."""


# ---------------------------------------------------------------- point on surface


def _clean_rings(rings: Any) -> list[list[tuple[float, float]]]:
    out: list[list[tuple[float, float]]] = []
    if not isinstance(rings, list):
        return out
    for ring in rings:
        if not isinstance(ring, list):
            continue
        points: list[tuple[float, float]] = []
        for vertex in ring:
            if not isinstance(vertex, list | tuple) or len(vertex) < 2:
                continue
            x, y = vertex[0], vertex[1]
            if isinstance(x, bool) or isinstance(y, bool):
                continue
            if not isinstance(x, int | float) or not isinstance(y, int | float):
                continue
            if math.isfinite(x) and math.isfinite(y):
                points.append((float(x), float(y)))
        if points:
            out.append(points)
    return out


def _scan_y(ys: Sequence[float]) -> float | None:
    """Return a scan line between two vertex rows, near the middle of the box. None: all rows are equal."""
    rows = sorted(set(ys))
    if len(rows) < 2:
        return None
    middle = (rows[0] + rows[-1]) / 2
    best: float | None = None
    for low, high in zip(rows, rows[1:], strict=False):
        y = (low + high) / 2
        if not low < y < high:
            continue
        if best is None or abs(y - middle) < abs(best - middle):
            best = y
    return best


def point_on_surface(rings: Any) -> tuple[float, float] | None:
    """Return a point inside the polygon with these rings, or None when the rings have no vertex.

    The rings are lists of [x, y] vertices. Each ring is closed or open. The even-odd rule applies,
    so a hole and a second outer ring need no special order.
    Method: one horizontal scan line between two vertex rows near the middle of the box.
    The result is the middle of the widest part of the line that is inside the polygon.
    A polygon with no area (a line or one point) gives the mean of the vertices of the first ring.
    """
    clean = _clean_rings(rings)
    if not clean:
        return None
    y = _scan_y([p[1] for ring in clean for p in ring])
    crossings: list[float] = []
    if y is not None:
        for ring in clean:
            count = len(ring)
            for i in range(count):
                x1, y1 = ring[i]
                x2, y2 = ring[(i + 1) % count]
                if (y1 > y) != (y2 > y):
                    crossings.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
    crossings.sort()
    best_width = 0.0
    best_x: float | None = None
    for left, right in zip(crossings[0::2], crossings[1::2], strict=False):
        if right - left > best_width:
            best_width = right - left
            best_x = (left + right) / 2
    if best_x is not None and y is not None:
        return best_x, y
    first = clean[0]
    return sum(p[0] for p in first) / len(first), sum(p[1] for p in first) / len(first)


# ---------------------------------------------------------------- transverse Mercator

_PARAM_RE = re.compile(r'PARAMETER\s*\[\s*"([^"]+)"\s*,\s*([-+0-9.eE]+)\s*\]')
_SPHEROID_RE = re.compile(r'SPHEROID\s*\[\s*"([^"]+)"\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)')
_UNIT_RE = re.compile(r'UNIT\s*\[\s*"([^"]+)"\s*,\s*([-+0-9.eE]+)')
_PROJECTION_RE = re.compile(r'PROJECTION\s*\[\s*"([^"]+)"\s*\]')


def _conformal_tan(lat: float, e: float) -> float:
    """Return the tangent of the conformal latitude."""
    s = math.sin(lat)
    return math.sinh(math.atanh(s) - e * math.atanh(e * s))


@dataclass(frozen=True)
class TransverseMercator:
    """A transverse Mercator projection on an ellipsoid. inverse() gives longitude and latitude in degrees.

    The method is the Krueger series to the third order of the third flattening.
    The error is less than 1 mm inside a zone of 6 degrees.
    """

    semi_major_m: float
    inverse_flattening: float
    central_meridian_deg: float
    latitude_of_origin_deg: float
    scale_factor: float
    false_easting: float
    false_northing: float
    unit_m: float

    def _constants(self) -> tuple[float, float, tuple[float, ...], tuple[float, ...], tuple[float, ...]]:
        f = 1 / self.inverse_flattening
        n = f / (2 - f)
        radius = self.semi_major_m / (1 + n) * (1 + n**2 / 4 + n**4 / 64)
        alpha = (n / 2 - 2 * n**2 / 3 + 5 * n**3 / 16, 13 * n**2 / 48 - 3 * n**3 / 5, 61 * n**3 / 240)
        beta = (n / 2 - 2 * n**2 / 3 + 37 * n**3 / 96, n**2 / 48 + n**3 / 15, 17 * n**3 / 480)
        delta = (2 * n - 2 * n**2 / 3 - 2 * n**3, 7 * n**2 / 3 - 8 * n**3 / 5, 56 * n**3 / 15)
        e = math.sqrt(f * (2 - f))
        return radius, e, alpha, beta, delta

    def inverse(self, x: float, y: float) -> tuple[float, float]:
        """Return (longitude, latitude) in degrees for the projected point (x, y) in the unit of the file."""
        radius, e, alpha, beta, delta = self._constants()
        # Northing of the latitude of origin on the central meridian, as a fraction of the radius.
        xi_origin = math.atan(_conformal_tan(math.radians(self.latitude_of_origin_deg), e))
        xi0 = xi_origin + sum(a * math.sin(2 * (j + 1) * xi_origin) for j, a in enumerate(alpha))
        scale = self.scale_factor * radius
        xi = (y - self.false_northing) * self.unit_m / scale + xi0
        eta = (x - self.false_easting) * self.unit_m / scale
        xi_p = xi - sum(
            b * math.sin(2 * (j + 1) * xi) * math.cosh(2 * (j + 1) * eta) for j, b in enumerate(beta)
        )
        eta_p = eta - sum(
            b * math.cos(2 * (j + 1) * xi) * math.sinh(2 * (j + 1) * eta) for j, b in enumerate(beta)
        )
        chi = math.asin(math.sin(xi_p) / math.cosh(eta_p))
        lat = chi + sum(d * math.sin(2 * (j + 1) * chi) for j, d in enumerate(delta))
        lon = math.radians(self.central_meridian_deg) + math.atan2(math.sinh(eta_p), math.cos(xi_p))
        return math.degrees(lon), math.degrees(lat)


def parse_tm_prj(text: str) -> TransverseMercator:
    """Read a transverse Mercator projection from the text of a .prj file. Raise GeoFileError on an error.

    The function accepts only the datum NAD 1983, because the import uses the result as WGS 84.
    The two datums differ by about 1 m. The cluster rule does not need more accuracy.
    """
    projection = _PROJECTION_RE.search(text)
    if projection is None or projection.group(1).lower() != "transverse_mercator":
        raise GeoFileError("The projection of the .prj file is not Transverse_Mercator.")
    if "north_american_1983" not in text.lower():
        raise GeoFileError("The datum of the .prj file is not NAD 1983.")
    spheroid = _SPHEROID_RE.search(text)
    units = _UNIT_RE.findall(text)
    if spheroid is None or not units:
        raise GeoFileError("The .prj file has no spheroid or no unit.")
    params = {name.lower(): float(value) for name, value in _PARAM_RE.findall(text)}
    names = ("false_easting", "false_northing", "central_meridian", "scale_factor", "latitude_of_origin")
    missing = [name for name in names if name not in params]
    if missing:
        raise GeoFileError(f"The .prj file has no parameter {', '.join(missing)}.")
    # The last UNIT entry is the linear unit. The first one is the angle unit of the datum.
    unit_m = float(units[-1][1])
    tm = TransverseMercator(
        semi_major_m=float(spheroid.group(2)),
        inverse_flattening=float(spheroid.group(3)),
        central_meridian_deg=params["central_meridian"],
        latitude_of_origin_deg=params["latitude_of_origin"],
        scale_factor=params["scale_factor"],
        false_easting=params["false_easting"],
        false_northing=params["false_northing"],
        unit_m=unit_m,
    )
    ok = (
        6_300_000 < tm.semi_major_m < 6_400_000
        and 290 < tm.inverse_flattening < 305
        and 0.9 < tm.scale_factor < 1.1
        and 0.1 < tm.unit_m < 1.1
        and -180 <= tm.central_meridian_deg <= 180
        and -90 < tm.latitude_of_origin_deg < 90
    )
    if not ok:
        raise GeoFileError("A parameter of the .prj file is outside its valid range.")
    return tm


# ---------------------------------------------------------------- dBASE table

MAX_DBF_RECORDS = 5_000_000
MAX_DBF_FIELDS = 512


@dataclass(frozen=True)
class DbfInfo:
    """Header values of a dBASE table."""

    record_count: int
    updated: date | None
    field_names: tuple[str, ...]


def _read_exact(stream: BinaryIO, size: int, what: str) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise GeoFileError(f"The file ends before the end of {what}.")
    return data


def read_dbf(stream: BinaryIO, fields: Sequence[str]) -> tuple[DbfInfo, Iterator[tuple[str, ...]]]:
    """Read a dBASE III table. Return the header values and an iterator of rows.

    Each row holds the text of the named fields only, in the order of the names, with no outer spaces.
    The reader does not decode each other field. Thus an address or a name field never leaves this function.
    The iterator skips a deleted record. It reads the stream one record at a time.
    """
    head = _read_exact(stream, 32, "the table header")
    year, month, day = head[1], head[2], head[3]
    count, header_len, record_len = struct.unpack("<IHH", head[4:12])
    if count > MAX_DBF_RECORDS or header_len < 33 or record_len < 1:
        raise GeoFileError("The table header is not valid.")
    rest = _read_exact(stream, header_len - 32, "the field list")
    layout: dict[str, tuple[int, int]] = {}
    names: list[str] = []
    offset = 1
    position = 0
    while position < len(rest) and rest[position] != 0x0D:
        entry = rest[position : position + 32]
        if len(entry) < 32 or len(names) >= MAX_DBF_FIELDS:
            raise GeoFileError("The field list of the table is not valid.")
        name = entry[:11].split(b"\0", 1)[0].decode("ascii", "replace")
        length = entry[16]
        names.append(name)
        layout.setdefault(name, (offset, length))
        offset += length
        position += 32
    if offset > record_len:
        raise GeoFileError("The fields of the table are longer than one record.")
    missing = [name for name in fields if name not in layout]
    if missing:
        raise GeoFileError(f"The table has no field {', '.join(missing)}.")
    try:
        updated: date | None = date(1900 + year, month, day)
    except ValueError:
        updated = None
    spans = [layout[name] for name in fields]

    def rows() -> Iterator[tuple[str, ...]]:
        for _ in range(count):
            record = stream.read(record_len)
            if len(record) < record_len:
                raise GeoFileError("The file ends before the last record of the table.")
            if record[:1] == b"*":
                continue
            yield tuple(record[start : start + size].decode("latin-1").strip() for start, size in spans)

    return DbfInfo(record_count=count, updated=updated, field_names=tuple(names)), rows()


# ---------------------------------------------------------------- point shapefile

_SHP_FILE_CODE = 9994
# Point, PointZ and PointM. Each record starts with the shape type, then x and y.
_SHP_POINT_TYPES = frozenset({1, 11, 21})
MAX_SHP_RECORD_BYTES = 1024


def read_shp_points(stream: BinaryIO) -> Iterator[tuple[float, float] | None]:
    """Yield the (x, y) of each record of a point shapefile, in file order. A null shape gives None.

    The order of the records equals the order of the rows of the .dbf file of the shapefile.
    """
    head = _read_exact(stream, 100, "the shapefile header")
    if struct.unpack(">i", head[:4])[0] != _SHP_FILE_CODE:
        raise GeoFileError("The file is not a shapefile.")
    if struct.unpack("<i", head[32:36])[0] not in _SHP_POINT_TYPES:
        raise GeoFileError("The shapefile is not a point shapefile.")
    while True:
        record_head = stream.read(8)
        if not record_head:
            return
        if len(record_head) < 8:
            raise GeoFileError("The file ends inside a record header of the shapefile.")
        size = struct.unpack(">i", record_head[4:8])[0] * 2
        if not 4 <= size <= MAX_SHP_RECORD_BYTES:
            raise GeoFileError("A record of the shapefile has a size that is not valid.")
        record = _read_exact(stream, size, "a record of the shapefile")
        shape = struct.unpack("<i", record[:4])[0]
        if shape == 0:
            yield None
            continue
        if shape not in _SHP_POINT_TYPES or size < 20:
            raise GeoFileError("A record of the shapefile is not a point.")
        x, y = struct.unpack("<2d", record[4:20])
        yield (x, y) if math.isfinite(x) and math.isfinite(y) else None
