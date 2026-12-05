"""Mock tiles for the browser tests (P0-07). The tests send no request to a tile host.

This module writes two files:
- ut_id.pmtiles: a PMTiles v3 archive with one vector tile (z0) in the Protomaps schema.
  It replaces the 953 MB file of owner action 0.16 in the tests.
- omt-tile.mvt: one vector tile in the OpenMapTiles schema. The tests answer each OpenFreeMap tile
  request with this tile.

The tile has a few features near Salt Lake City: land, a lake, a highway and a town label.
The code uses the standard library only.
"""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path

EXTENT = 4096
PLACE = (-111.891, 40.761)  # Salt Lake City
LAKE = [(-112.75, 41.35), (-112.2, 41.35), (-112.2, 40.85), (-112.75, 40.85)]
HIGHWAY = [(-112.1, 40.5), (-111.9, 40.76), (-111.85, 41.2)]


# Protocol buffer helpers ----------------------------------------------------------------------------


def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def key(field: int, wire: int) -> bytes:
    return varint((field << 3) | wire)


def len_field(field: int, data: bytes) -> bytes:
    return key(field, 2) + varint(len(data)) + data


def packed(field: int, values: list[int]) -> bytes:
    return len_field(field, b"".join(varint(v) for v in values))


def zigzag(n: int) -> int:
    return (n << 1) ^ (n >> 31)


# Vector tile encoder (z0 only) ----------------------------------------------------------------------


def to_tile(lon: float, lat: float) -> tuple[int, int]:
    x = (lon + 180.0) / 360.0
    y = (1.0 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2.0
    return round(x * EXTENT), round(y * EXTENT)


def geometry(kind: str, coords: list[tuple[int, int]]) -> list[int]:
    cmds: list[int] = []
    cx = cy = 0

    def move(points: list[tuple[int, int]]) -> list[int]:
        nonlocal cx, cy
        out = []
        for x, y in points:
            out += [zigzag(x - cx), zigzag(y - cy)]
            cx, cy = x, y
        return out

    cmds.append((1 & 7) | (1 << 3))
    cmds += move(coords[:1])
    if kind == "point":
        return cmds
    rest = coords[1:]
    cmds.append((2 & 7) | (len(rest) << 3))
    cmds += move(rest)
    if kind == "polygon":
        cmds.append((7 & 7) | (1 << 3))
    return cmds


GEOM_TYPE = {"point": 1, "line": 2, "polygon": 3}


def value(v: object) -> bytes:
    if isinstance(v, bool):
        return key(7, 0) + varint(int(v))
    if isinstance(v, int):
        return key(5, 0) + varint(v)
    return len_field(1, str(v).encode())


def layer(name: str, features: list[tuple[str, list[tuple[int, int]], dict[str, object]]]) -> bytes:
    keys: list[str] = []
    values: list[object] = []
    body = len_field(1, name.encode())
    for i, (kind, coords, props) in enumerate(features, start=1):
        tags: list[int] = []
        for k, v in props.items():
            if k not in keys:
                keys.append(k)
            if v not in values:
                values.append(v)
            tags += [keys.index(k), values.index(v)]
        feat = key(1, 0) + varint(i) + packed(2, tags) + key(3, 0) + varint(GEOM_TYPE[kind])
        feat += packed(4, geometry(kind, coords))
        body += len_field(2, feat)
    for k in keys:
        body += len_field(3, k.encode())
    for v in values:
        body += len_field(4, value(v))
    body += key(5, 0) + varint(EXTENT) + key(15, 0) + varint(2)
    return len_field(3, body)


def square(points: list[tuple[float, float]]) -> list[tuple[int, int]]:
    # Polygon rings in a vector tile go clockwise in tile coordinates (y down) for an exterior ring.
    return [to_tile(*p) for p in points]


WORLD = [(0, 0), (EXTENT, 0), (EXTENT, EXTENT), (0, EXTENT)]


def protomaps_tile() -> bytes:
    name = {"name": "Salt Lake City", "name:en": "Salt Lake City"}
    return b"".join(
        [
            layer("earth", [("polygon", WORLD, {"kind": "earth"})]),
            layer("water", [("polygon", square(LAKE), {"kind": "lake"})]),
            layer("roads", [("line", [to_tile(*p) for p in HIGHWAY], {"kind": "highway"})]),
            layer(
                "places",
                [
                    (
                        "point",
                        [to_tile(*PLACE)],
                        {"kind": "locality", **name, "min_zoom": 4, "population_rank": 12, "capital": "yes"},
                    )
                ],
            ),
        ]
    )


def openmaptiles_tile() -> bytes:
    return b"".join(
        [
            layer("water", [("polygon", square(LAKE), {"class": "lake"})]),
            layer("transportation", [("line", [to_tile(*p) for p in HIGHWAY], {"class": "motorway"})]),
            layer("place", [("point", [to_tile(*PLACE)], {"class": "city", "name": "Salt Lake City"})]),
        ]
    )


# PMTiles v3 writer (one tile, no compression) --------------------------------------------------------


def pmtiles(tile: bytes) -> bytes:
    # Directory: 1 entry. Tile ID 0, run length 1, length, offset 0 (written as offset + 1).
    directory = varint(1) + varint(0) + varint(1) + varint(len(tile)) + varint(1)
    meta = json.dumps(
        {
            "name": "Scout test tiles",
            "vector_layers": [
                {"id": n, "fields": {}, "minzoom": 0, "maxzoom": 0}
                for n in ("earth", "water", "roads", "places")
            ],
        }
    ).encode()
    root_off = 127
    meta_off = root_off + len(directory)
    data_off = meta_off + len(meta)
    e7 = lambda v: round(v * 10_000_000)  # noqa: E731
    header = b"PMTiles" + bytes([3])
    header += struct.pack(
        "<QQQQQQQQQQQ",
        root_off,
        len(directory),
        meta_off,
        len(meta),
        data_off,  # leaf directories: none
        0,
        data_off,
        len(tile),
        1,
        1,
        1,
    )
    # clustered, internal compression none (1), tile compression none (1), tile type MVT (1), zooms 0 to 0.
    header += bytes([1, 1, 1, 1, 0, 0])
    header += struct.pack("<iiii", e7(-117.3), e7(36.9), e7(-109.0), e7(49.1))
    header += bytes([0]) + struct.pack("<ii", e7(PLACE[0]), e7(PLACE[1]))
    assert len(header) == 127
    return header + directory + meta + tile


def write(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "ut_id.pmtiles").write_bytes(pmtiles(protomaps_tile()))
    (out / "omt-tile.mvt").write_bytes(openmaptiles_tile())


if __name__ == "__main__":
    write(Path(__file__).with_name(".out"))
