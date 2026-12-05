"""Test data for the map snapshot tests (work package OPT-SNAP).

This module writes vector tiles and PMTiles v3 archives with the standard library only.
The writer is separate from the reader in scout.core.snapshot. Thus a fault in one of them fails a test.
The tiles use the Protomaps layer names: earth, water, landuse, roads, buildings, boundaries, places.
"""

from __future__ import annotations

import gzip
import json
import math
import struct
from pathlib import Path

EXTENT = 4096
# The test view: Salt Lake City.
CENTER = (40.7608, -111.8910)
# Colors of the renderer. The render test reads them from the module, not from here.


# Protocol buffer helpers ------------------------------------------------------------------------------


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def zigzag(n: int) -> int:
    return (n << 1) ^ (n >> 63)


def field(number: int, wire: int, payload: bytes) -> bytes:
    key = varint((number << 3) | wire)
    if wire == 2:
        return key + varint(len(payload)) + payload
    return key + payload


def _value(value: object) -> bytes:
    if isinstance(value, bool):
        return field(7, 0, varint(1 if value else 0))
    if isinstance(value, str):
        return field(1, 2, value.encode())
    if isinstance(value, float):
        return field(3, 1, struct.pack("<d", value))
    if isinstance(value, int):
        if value < 0:
            return field(6, 0, varint(zigzag(value)))
        return field(5, 0, varint(value))
    raise TypeError(type(value))


def _geometry(geom_type: int, parts: list[list[tuple[int, int]]]) -> bytes:
    """Encode points (type 1), lines (type 2) or rings (type 3) as MVT commands."""
    out: list[int] = []
    x = y = 0
    if geom_type == 1:
        points = [p for part in parts for p in part]
        out.append((len(points) << 3) | 1)
        for px, py in points:
            out += [zigzag(px - x), zigzag(py - y)]
            x, y = px, py
    else:
        for part in parts:
            out.append((1 << 3) | 1)
            out += [zigzag(part[0][0] - x), zigzag(part[0][1] - y)]
            x, y = part[0]
            out.append(((len(part) - 1) << 3) | 2)
            for px, py in part[1:]:
                out += [zigzag(px - x), zigzag(py - y)]
                x, y = px, py
            if geom_type == 3:
                out.append((1 << 3) | 7)
    return b"".join(varint(v) for v in out)


def layer(
    name: str, features: list[tuple[int, list[list[tuple[int, int]]], dict]], extent: int = EXTENT
) -> bytes:
    """Encode one layer. Each feature is (geometry type, parts, properties)."""
    keys: list[str] = []
    values: list[object] = []
    body = field(15, 0, varint(2)) + field(1, 2, name.encode())
    for geom_type, parts, props in features:
        tags: list[int] = []
        for key, value in props.items():
            if key not in keys:
                keys.append(key)
            marker = (type(value), value)
            found = [i for i, v in enumerate(values) if (type(v), v) == marker]
            if not found:
                values.append(value)
                found = [len(values) - 1]
            tags += [keys.index(key), found[0]]
        feature = field(2, 2, b"".join(varint(t) for t in tags))
        feature += field(3, 0, varint(geom_type))
        feature += field(4, 2, _geometry(geom_type, parts))
        body += field(2, 2, feature)
    for key in keys:
        body += field(3, 2, key.encode())
    for value in values:
        body += field(4, 2, _value(value))
    body += field(5, 0, varint(extent))
    return field(3, 2, body)


def square(x0: int, y0: int, x1: int, y1: int) -> list[tuple[int, int]]:
    """Return an exterior ring (clockwise on the screen, y down)."""
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def hole(x0: int, y0: int, x1: int, y1: int) -> list[tuple[int, int]]:
    """Return an interior ring (the reverse direction of square())."""
    return [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]


def sample_tile() -> bytes:
    """Return one tile with land, a lake with an island, a park, a highway, a building and a town.

    Positions in tile units (0 to 4096):
    - Land: the full tile.
    - Lake: 512 to 1536 in x and y. Island (a hole in the lake): 896 to 1152.
    - Park: 2560 to 3584 in x, 512 to 1536 in y.
    - Highway: a horizontal line at y 2048, from the left edge to the right edge.
    - Minor road: a vertical line at x 3072 from y 2048 to the bottom edge.
    - Building: 1024 to 1100 in x, 3000 to 3076 in y.
    - Town label "Testville" at 2048, 3072.
    """
    return (
        layer("earth", [(3, [square(0, 0, EXTENT, EXTENT)], {"kind": "earth"})])
        + layer(
            "water",
            [(3, [square(512, 512, 1536, 1536), hole(896, 896, 1152, 1152)], {"kind": "lake"})],
        )
        + layer("landuse", [(3, [square(2560, 512, 3584, 1536)], {"kind": "park"})])
        + layer(
            "roads",
            [
                (2, [[(0, 2048), (2048, 2048), (EXTENT, 2048)]], {"kind": "highway", "name": "I-80"}),
                (2, [[(3072, 2048), (3072, EXTENT)]], {"kind": "minor_road"}),
            ],
        )
        + layer("buildings", [(3, [square(1024, 3000, 1100, 3076)], {"kind": "building"})])
        + layer(
            "places",
            [(1, [[(2048, 3072)]], {"kind": "locality", "name": "Testville", "population_rank": 9})],
        )
        # A layer that the renderer does not draw. A point of interest has no place in a snapshot.
        + layer("pois", [(1, [[(100, 100)]], {"kind": "cafe", "name": "Ignored Cafe"})])
    )


# Tile IDs (a second implementation, from the PMTiles v3 specification) -------------------------------


def tile_id(z: int, x: int, y: int) -> int:
    """Return the PMTiles tile ID: the tiles of the lower zooms first, then the Hilbert position."""
    base = sum(4**i for i in range(z))
    n = 1 << z
    d = 0
    s = n // 2
    while s > 0:
        rx = 1 if x & s else 0
        ry = 1 if y & s else 0
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:
            if rx == 1:
                x = n - 1 - x
                y = n - 1 - y
            x, y = y, x
        s //= 2
    return base + d


def tile_of(lat: float, lon: float, z: int) -> tuple[int, int]:
    """Return the tile column and row that hold the point."""
    n = 1 << z
    x = int((lon + 180.0) / 360.0 * n)
    rad = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(rad)) / math.pi) / 2.0 * n)
    return x, y


# PMTiles v3 writer -----------------------------------------------------------------------------------


def _directory(entries: list[tuple[int, int, int, int]]) -> bytes:
    """Encode directory entries (tile ID, run length, length, offset)."""
    out = varint(len(entries))
    last = 0
    for tid, _, _, _ in entries:
        out += varint(tid - last)
        last = tid
    for _, run, _, _ in entries:
        out += varint(run)
    for _, _, length, _ in entries:
        out += varint(length)
    for i, (_, _, _, offset) in enumerate(entries):
        prev = entries[i - 1] if i else None
        if prev is not None and offset == prev[3] + prev[2]:
            out += varint(0)
        else:
            out += varint(offset + 1)
    return out


def archive(
    tiles: dict[tuple[int, int, int], bytes],
    *,
    compression: str = "gzip",
    leaves: bool = False,
    tile_type: int = 1,
    min_zoom: int | None = None,
    max_zoom: int | None = None,
) -> bytes:
    """Return a PMTiles v3 archive.

    compression: "gzip" or "none", for the directories and for the tiles.
    leaves: put the tile entries in leaf directories, 2 entries in each leaf.
    Equal tiles next to each other in the ID order share one entry with a run length.
    """
    pack = (lambda b: gzip.compress(b, mtime=0)) if compression == "gzip" else (lambda b: b)
    code = 2 if compression == "gzip" else 1
    ordered = sorted((tile_id(*zxy), data) for zxy, data in tiles.items())
    entries: list[tuple[int, int, int, int]] = []
    blob = b""
    last_data: bytes | None = None
    for tid, data in ordered:
        if entries and last_data == data and entries[-1][0] + entries[-1][1] == tid:
            prev = entries[-1]
            entries[-1] = (prev[0], prev[1] + 1, prev[2], prev[3])
            continue
        packed = pack(data)
        entries.append((tid, 1, len(packed), len(blob)))
        blob += packed
        last_data = data
    leaf_blob = b""
    if leaves:
        root_entries = []
        for i in range(0, len(entries), 2):
            packed = pack(_directory(entries[i : i + 2]))
            # A leaf entry has the run length 0. Its offset is relative to the leaf section.
            root_entries.append((entries[i][0], 0, len(packed), len(leaf_blob)))
            leaf_blob += packed
        root = pack(_directory(root_entries))
    else:
        root = pack(_directory(entries))
    meta = pack(json.dumps({"name": "OPT-SNAP test tiles"}).encode())
    zooms = [z for z, _, _ in tiles] or [0]
    root_off = 127
    meta_off = root_off + len(root)
    leaf_off = meta_off + len(meta)
    data_off = leaf_off + len(leaf_blob)

    def e7(v: float) -> int:
        return round(v * 10_000_000)

    header = b"PMTiles" + bytes([3])
    header += struct.pack(
        "<QQQQQQQQQQQ",
        root_off,
        len(root),
        meta_off,
        len(meta),
        leaf_off,
        len(leaf_blob),
        data_off,
        len(blob),
        len(tiles),
        len(entries),
        len(entries),
    )
    header += bytes(
        [
            1,
            code,
            code,
            tile_type,
            min(zooms) if min_zoom is None else min_zoom,
            max(zooms) if max_zoom is None else max_zoom,
        ]
    )
    header += struct.pack("<iiii", e7(-117.3), e7(36.9), e7(-109.0), e7(49.1))
    header += bytes([0]) + struct.pack("<ii", e7(CENTER[1]), e7(CENTER[0]))
    assert len(header) == 127
    return header + root + meta + leaf_blob + blob


def sample_archive(zooms: tuple[int, ...] = (10, 11, 12, 13, 14), **kwargs: object) -> bytes:
    """Return an archive with the sample tile at the tile of CENTER and its 8 neighbors, for each zoom."""
    tile = sample_tile()
    tiles: dict[tuple[int, int, int], bytes] = {}
    for z in zooms:
        x, y = tile_of(CENTER[0], CENTER[1], z)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                tiles[(z, x + dx, y + dy)] = tile
    return archive(tiles, **kwargs)  # type: ignore[arg-type]


def write_sample(folder: Path, name: str = "ut_id.pmtiles", **kwargs: object) -> Path:
    path = folder / name
    path.write_bytes(sample_archive(**kwargs))  # type: ignore[arg-type]
    return path
