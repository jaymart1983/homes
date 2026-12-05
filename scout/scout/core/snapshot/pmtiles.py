"""Reader for a local PMTiles v3 archive of vector tiles (work package OPT-SNAP).

The reader follows the PMTiles v3 specification:
- A header of 127 bytes. Then a root directory, JSON metadata, leaf directories and the tile data.
- A directory is a list of entries: tile ID, run length, length and offset. The values are varints.
- An entry with the run length 0 points to a leaf directory.
- A tile ID is the count of the tiles of the lower zooms plus the Hilbert position of the tile.

Rules:
- The reader opens only a local file. It sends no request.
- The reader accepts only the tile type MVT (vector). It refuses PNG, JPEG, WebP and AVIF archives.
- The reader accepts no compression and gzip. Protomaps builds use gzip.
- The reader checks each offset and each length against the file size and against fixed limits.
"""

from __future__ import annotations

import os
import struct
import zlib
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path

HEADER_BYTES = 127
MAGIC = b"PMTiles"
VERSION = 3
TILE_TYPE_MVT = 1
COMPRESSION_NONE = 1
COMPRESSION_GZIP = 2
MAX_ZOOM = 26
# A directory of a planet build is smaller than 1 MB after decompression.
MAX_DIRECTORY_BYTES = 16 * 1024 * 1024
MAX_DIRECTORY_ENTRIES = 2_000_000
# A Protomaps tile is smaller than 1 MB after decompression.
MAX_TILE_BYTES = 8 * 1024 * 1024
# The specification permits a root directory and 3 levels of leaf directories.
MAX_DEPTH = 4
LEAF_CACHE_SIZE = 32


class PmtilesError(Exception):
    """The file is not a usable PMTiles v3 archive of vector tiles."""


@dataclass(frozen=True)
class Header:
    """The header values that the reader uses."""

    root_offset: int
    root_length: int
    leaf_offset: int
    leaf_length: int
    data_offset: int
    data_length: int
    tile_entries: int
    internal_compression: int
    tile_compression: int
    tile_type: int
    min_zoom: int
    max_zoom: int


@dataclass(frozen=True)
class Directory:
    """One directory. The four lists have the same length. tile_ids is in ascending order."""

    tile_ids: list[int]
    run_lengths: list[int]
    lengths: list[int]
    offsets: list[int]


def tile_id(z: int, x: int, y: int) -> int:
    """Return the PMTiles tile ID of the tile z/x/y."""
    if not 0 <= z <= MAX_ZOOM:
        raise PmtilesError("The tile zoom is outside the range 0 to 26.")
    n = 1 << z
    if not (0 <= x < n and 0 <= y < n):
        raise PmtilesError("The tile is outside the grid of its zoom.")
    # The tiles of the lower zooms: 1 + 4 + 16 + ... = (4^z - 1) / 3.
    base = ((1 << (2 * z)) - 1) // 3
    d = 0
    s = n >> 1
    while s:
        rx = 1 if x & s else 0
        ry = 1 if y & s else 0
        d += s * s * ((3 * rx) ^ ry)
        # Rotate the quadrant. Only the bits below s are used after this step.
        if ry == 0:
            if rx == 1:
                x = n - 1 - x
                y = n - 1 - y
            x, y = y, x
        s >>= 1
    return base + d


def _varint(data: bytes, pos: int) -> tuple[int, int]:
    """Read one varint at pos. Return the value and the next position."""
    value = 0
    shift = 0
    while True:
        if pos >= len(data) or shift > 63:
            raise PmtilesError("A directory has a number that is not valid.")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, pos
        shift += 7


def parse_directory(data: bytes) -> Directory:
    """Decode a directory that is not compressed."""
    count, pos = _varint(data, 0)
    if count > MAX_DIRECTORY_ENTRIES or count > len(data):
        raise PmtilesError("A directory has too many entries.")
    tile_ids: list[int] = []
    last = 0
    for _ in range(count):
        delta, pos = _varint(data, pos)
        last += delta
        tile_ids.append(last)
    run_lengths: list[int] = []
    for _ in range(count):
        value, pos = _varint(data, pos)
        run_lengths.append(value)
    lengths: list[int] = []
    for _ in range(count):
        value, pos = _varint(data, pos)
        lengths.append(value)
    offsets: list[int] = []
    for i in range(count):
        value, pos = _varint(data, pos)
        if value == 0 and i > 0:
            # The entry starts at the end of the entry before it.
            offsets.append(offsets[i - 1] + lengths[i - 1])
        elif value == 0:
            raise PmtilesError("The first entry of a directory has no offset.")
        else:
            offsets.append(value - 1)
    for i in range(1, count):
        if tile_ids[i] <= tile_ids[i - 1]:
            raise PmtilesError("The entries of a directory are not in ascending order.")
    return Directory(tile_ids, run_lengths, lengths, offsets)


def _inflate(data: bytes, compression: int, limit: int, what: str) -> bytes:
    """Return the data with no compression. Stop when the result is larger than the limit."""
    if compression == COMPRESSION_NONE:
        if len(data) > limit:
            raise PmtilesError(f"A {what} is too large.")
        return data
    try:
        engine = zlib.decompressobj(wbits=31)
        out = engine.decompress(data, limit + 1)
    except zlib.error:
        raise PmtilesError(f"A {what} has bad gzip data.") from None
    if len(out) > limit or engine.unconsumed_tail:
        raise PmtilesError(f"A {what} is too large.")
    if not engine.eof:
        raise PmtilesError(f"A {what} has bad gzip data.")
    return out


class Archive:
    """One open PMTiles file. Use it in a with block, or call close()."""

    def __init__(self, path: Path | str) -> None:
        self._fd = -1
        try:
            fd = os.open(os.fspath(path), os.O_RDONLY)
        except OSError:
            raise PmtilesError("The PMTiles file does not exist or the app cannot read it.") from None
        self._fd = fd
        try:
            self._size = os.fstat(fd).st_size
            self.header = self._read_header()
            root = self._read(self.header.root_offset, self.header.root_length, MAX_DIRECTORY_BYTES)
            self._root = parse_directory(
                _inflate(root, self.header.internal_compression, MAX_DIRECTORY_BYTES, "directory")
            )
        except BaseException:
            self.close()
            raise
        self._leaves: dict[tuple[int, int], Directory] = {}

    def __enter__(self) -> Archive:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1

    def _read(self, offset: int, length: int, limit: int) -> bytes:
        """Read length bytes at offset. Refuse a range outside the file or above the limit."""
        if self._fd < 0:
            raise PmtilesError("The PMTiles file is closed.")
        if length > limit:
            raise PmtilesError("A part of the PMTiles file is too large.")
        if offset < 0 or length < 0 or offset + length > self._size:
            raise PmtilesError("A part of the PMTiles file is outside the file.")
        chunks: list[bytes] = []
        done = 0
        while done < length:
            chunk = os.pread(self._fd, length - done, offset + done)
            if not chunk:
                raise PmtilesError("A part of the PMTiles file is outside the file.")
            chunks.append(chunk)
            done += len(chunk)
        return b"".join(chunks)

    def _read_header(self) -> Header:
        if self._size < HEADER_BYTES:
            raise PmtilesError("The file is too small for a PMTiles header.")
        raw = self._read(0, HEADER_BYTES, HEADER_BYTES)
        if raw[:7] != MAGIC or raw[7] != VERSION:
            raise PmtilesError("The file is not a PMTiles version 3 archive.")
        (root_off, root_len, _meta_off, _meta_len, leaf_off, leaf_len, data_off, data_len) = (
            struct.unpack_from("<8Q", raw, 8)
        )
        (tile_entries,) = struct.unpack_from("<Q", raw, 80)
        internal, tile_compression, tile_type, min_zoom, max_zoom = (
            raw[97],
            raw[98],
            raw[99],
            raw[100],
            raw[101],
        )
        if tile_type != TILE_TYPE_MVT:
            raise PmtilesError(
                "The PMTiles archive does not hold vector tiles. Scout draws only vector tiles."
            )
        for code in (internal, tile_compression):
            if code not in (COMPRESSION_NONE, COMPRESSION_GZIP):
                raise PmtilesError("The PMTiles archive uses a compression that Scout cannot read.")
        if min_zoom > max_zoom or max_zoom > MAX_ZOOM:
            raise PmtilesError("The PMTiles archive has a zoom range that is not valid.")
        for offset, length in ((root_off, root_len), (leaf_off, leaf_len), (data_off, data_len)):
            if offset + length > self._size:
                raise PmtilesError("A section of the PMTiles archive is outside the file.")
        return Header(
            root_offset=root_off,
            root_length=root_len,
            leaf_offset=leaf_off,
            leaf_length=leaf_len,
            data_offset=data_off,
            data_length=data_len,
            tile_entries=tile_entries,
            internal_compression=internal,
            tile_compression=tile_compression,
            tile_type=tile_type,
            min_zoom=min_zoom,
            max_zoom=max_zoom,
        )

    def _leaf(self, offset: int, length: int) -> Directory:
        key = (offset, length)
        found = self._leaves.get(key)
        if found is not None:
            return found
        if offset + length > self.header.leaf_length:
            raise PmtilesError("A leaf directory is outside the leaf section.")
        raw = self._read(self.header.leaf_offset + offset, length, MAX_DIRECTORY_BYTES)
        directory = parse_directory(
            _inflate(raw, self.header.internal_compression, MAX_DIRECTORY_BYTES, "directory")
        )
        if len(self._leaves) >= LEAF_CACHE_SIZE:
            self._leaves.pop(next(iter(self._leaves)))
        self._leaves[key] = directory
        return directory

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        """Return the vector tile with no compression. Return None when the archive has no such tile."""
        if not self.header.min_zoom <= z <= self.header.max_zoom:
            return None
        n = 1 << z
        if not (0 <= x < n and 0 <= y < n):
            return None
        target = tile_id(z, x, y)
        directory = self._root
        for _ in range(MAX_DEPTH):
            index = bisect_right(directory.tile_ids, target) - 1
            if index < 0:
                return None
            run = directory.run_lengths[index]
            offset, length = directory.offsets[index], directory.lengths[index]
            if run == 0:
                directory = self._leaf(offset, length)
                continue
            if target >= directory.tile_ids[index] + run:
                return None
            if offset + length > self.header.data_length:
                raise PmtilesError("A tile is outside the tile section.")
            raw = self._read(self.header.data_offset + offset, length, MAX_TILE_BYTES)
            return _inflate(raw, self.header.tile_compression, MAX_TILE_BYTES, "tile")
        raise PmtilesError("The directory depth of the PMTiles archive is larger than the limit.")


__all__ = ["Archive", "Directory", "Header", "PmtilesError", "parse_directory", "tile_id"]
