"""Decoder for Mapbox Vector Tiles, version 2 (work package OPT-SNAP).

A tile is a protocol buffer message:
- Tile: layers (field 3).
- Layer: name (1), features (2), keys (3), values (4), extent (5), version (15).
- Feature: id (1), tags (2), type (3), geometry (4).
- Geometry: commands MoveTo (1), LineTo (2) and ClosePath (7) with zigzag deltas.

The decoder reads only the layers that the caller names. It stops at fixed limits.
"""

from __future__ import annotations

import struct
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any

POINT = 1
LINE = 2
POLYGON = 3
DEFAULT_EXTENT = 4096
MAX_FEATURES = 200_000
# The limit for the points of all decoded layers of one tile.
MAX_POINTS = 3_000_000
# The largest coordinate that the decoder accepts. A tile uses a small buffer around 0 to extent.
MAX_COORD = 1 << 24

Point = tuple[int, int]


class MvtError(Exception):
    """The data is not a valid vector tile, or it is larger than a limit."""


@dataclass
class Feature:
    """One feature. parts holds the points (one list), the lines or the rings of the geometry.

    A ring has no copy of its first point at the end.
    """

    geom_type: int
    props: dict[str, Any]
    parts: list[list[Point]]


@dataclass
class Layer:
    name: str
    extent: int = DEFAULT_EXTENT
    features: list[Feature] = field(default_factory=list)


def _varint(data: bytes, pos: int, end: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while True:
        if pos >= end or shift > 63:
            raise MvtError("The tile has a number that is not valid.")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, pos
        shift += 7


def _fields(data: bytes, start: int, end: int) -> list[tuple[int, int, int, int]]:
    """Return the fields of a message as (field number, wire type, value or start, end).

    For wire type 0 the third item is the value. For the types 1, 2 and 5 the third and the fourth item
    are the start and the end of the payload in data.
    """
    out: list[tuple[int, int, int, int]] = []
    pos = start
    while pos < end:
        key, pos = _varint(data, pos, end)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = _varint(data, pos, end)
            out.append((number, 0, value, 0))
        elif wire == 2:
            length, pos = _varint(data, pos, end)
            if length > end - pos:
                raise MvtError("A part of the tile is longer than the tile.")
            out.append((number, 2, pos, pos + length))
            pos += length
        elif wire in (1, 5):
            length = 8 if wire == 1 else 4
            if length > end - pos:
                raise MvtError("A part of the tile is longer than the tile.")
            out.append((number, wire, pos, pos + length))
            pos += length
        else:
            raise MvtError("The tile uses a wire type that a vector tile does not have.")
    return out


def _packed(data: bytes, start: int, end: int) -> list[int]:
    out: list[int] = []
    pos = start
    while pos < end:
        value, pos = _varint(data, pos, end)
        out.append(value)
    return out


def _value(data: bytes, start: int, end: int) -> Any:
    """Decode one Value message. Return None for an empty message."""
    result: Any = None
    for number, wire, a, b in _fields(data, start, end):
        if number == 1 and wire == 2:
            result = data[a:b].decode("utf-8", errors="replace")
        elif number == 2 and wire == 5:
            result = struct.unpack_from("<f", data, a)[0]
        elif number == 3 and wire == 1:
            result = struct.unpack_from("<d", data, a)[0]
        elif number == 4 and wire == 0:
            result = a - (1 << 64) if a >= (1 << 63) else a
        elif number == 5 and wire == 0:
            result = a
        elif number == 6 and wire == 0:
            result = (a >> 1) ^ -(a & 1)
        elif number == 7 and wire == 0:
            result = a != 0
    return result


def _geometry(commands: list[int], geom_type: int, budget: list[int]) -> list[list[Point]]:
    """Decode the geometry commands. budget[0] is the count of points that the tile can still use."""
    parts: list[list[Point]] = []
    current: list[Point] = []
    x = y = 0
    i = 0
    total = len(commands)
    while i < total:
        command = commands[i]
        i += 1
        op, count = command & 7, command >> 3
        if op == 7:
            # ClosePath ends a ring. The ring keeps no copy of its first point.
            if current:
                parts.append(current)
                current = []
            continue
        if op not in (1, 2) or count == 0 or i + 2 * count > total:
            raise MvtError("A geometry of the tile is not valid.")
        budget[0] -= count
        if budget[0] < 0:
            raise MvtError("The tile has too many points.")
        if op == 1 and geom_type != POINT and current:
            # MoveTo starts a new line or a new ring.
            parts.append(current)
            current = []
        for _ in range(count):
            dx, dy = commands[i], commands[i + 1]
            i += 2
            x += (dx >> 1) ^ -(dx & 1)
            y += (dy >> 1) ^ -(dy & 1)
            if not (-MAX_COORD <= x <= MAX_COORD and -MAX_COORD <= y <= MAX_COORD):
                raise MvtError("A geometry of the tile is not valid.")
            current.append((x, y))
    if current:
        parts.append(current)
    return parts


def _layer(data: bytes, start: int, end: int, want: Collection[str], budget: list[int]) -> Layer | None:
    fields = _fields(data, start, end)
    name = ""
    for number, wire, a, b in fields:
        if number == 1 and wire == 2:
            name = data[a:b].decode("utf-8", errors="replace")
    if name not in want:
        return None
    layer = Layer(name=name)
    keys: list[str] = []
    values: list[Any] = []
    feature_spans: list[tuple[int, int]] = []
    for number, wire, a, b in fields:
        if number == 2 and wire == 2:
            feature_spans.append((a, b))
        elif number == 3 and wire == 2:
            keys.append(data[a:b].decode("utf-8", errors="replace"))
        elif number == 4 and wire == 2:
            values.append(_value(data, a, b))
        elif number == 5 and wire == 0:
            layer.extent = a
    if not 1 <= layer.extent <= 65536:
        raise MvtError("A layer of the tile has an extent that is not valid.")
    if len(feature_spans) > MAX_FEATURES:
        raise MvtError("A layer of the tile has too many features.")
    for a, b in feature_spans:
        geom_type = 0
        tags: list[int] = []
        commands: list[int] = []
        for number, wire, c, d in _fields(data, a, b):
            if number == 2 and wire == 2:
                tags = _packed(data, c, d)
            elif number == 3 and wire == 0:
                geom_type = c
            elif number == 4 and wire == 2:
                commands = _packed(data, c, d)
        if geom_type not in (POINT, LINE, POLYGON):
            continue
        props: dict[str, Any] = {}
        for t in range(0, len(tags) - 1, 2):
            k, v = tags[t], tags[t + 1]
            if k >= len(keys) or v >= len(values):
                raise MvtError("A feature of the tile has a tag that is not valid.")
            props[keys[k]] = values[v]
        layer.features.append(Feature(geom_type, props, _geometry(commands, geom_type, budget)))
    return layer


def decode(data: bytes, want: Collection[str]) -> dict[str, Layer]:
    """Decode the named layers of one tile. Return the layers by name. The data has no compression."""
    budget = [MAX_POINTS]
    out: dict[str, Layer] = {}
    for number, wire, a, b in _fields(data, 0, len(data)):
        if number == 3 and wire == 2:
            layer = _layer(data, a, b, want, budget)
            if layer is not None and layer.name not in out:
                out[layer.name] = layer
    return out


def ring_area(ring: list[Point]) -> float:
    """Return the signed area of a ring. An exterior ring is positive (y goes down). A hole is negative."""
    total = 0
    count = len(ring)
    for i in range(count):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % count]
        total += x1 * y2 - x2 * y1
    return total / 2.0


__all__ = ["LINE", "POINT", "POLYGON", "Feature", "Layer", "MvtError", "decode", "ring_area"]
