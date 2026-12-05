"""Test fixture of the Overture bucket (work package PLC-01). No test sends a request to the network.

- fixture_rows(): real Overture rows (release 2026-10-21.0, Salt Lake Valley box, CDLA-Permissive-2.0,
  Apache-2.0 and CC0-1.0 data) from fixtures/overture_real_rows.json, plus synthetic rows.
- write_release(): writes Parquet files with the Overture column layout. Each file has row groups of
  2,048 rows. Far-away filler rows (Paris, New York, Tokyo) fill row groups that no region touches.
- FakeBucket: an S3 ListObjectsV2 and Range GET double. handler() serves httpx requests. It records each
  request, so a test can prove that the connector downloads only the needed byte ranges.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import duckdb
import httpx

FIXTURES = Path(__file__).resolve().parent / "fixtures"
HOST = "overturemaps-us-west-2.s3.us-west-2.amazonaws.com"
GROUP = 2048

COLUMNS = {
    "id": "VARCHAR",
    "names": 'STRUCT("primary" VARCHAR)',
    "taxonomy": 'STRUCT("primary" VARCHAR, hierarchy VARCHAR[], alternates VARCHAR[])',
    "basic_category": "VARCHAR",
    "confidence": "DOUBLE",
    "operating_status": "VARCHAR",
    "sources": (
        "STRUCT(property VARCHAR, dataset VARCHAR, license VARCHAR, update_time VARCHAR, confidence DOUBLE)[]"
    ),
    "brand": 'STRUCT(wikidata VARCHAR, names STRUCT("primary" VARCHAR))',
    "websites": "VARCHAR[]",
    "phones": "VARCHAR[]",
    "addresses": (
        "STRUCT(freeform VARCHAR, locality VARCHAR, postcode VARCHAR, region VARCHAR, country VARCHAR)[]"
    ),
    "bbox": "STRUCT(xmin DOUBLE, xmax DOUBLE, ymin DOUBLE, ymax DOUBLE)",
}

SIGNAL = {
    "property": "/properties/operating_status",
    "dataset": "Overture-signals",
    "license": "CDLA-Permissive-2.0",
    "update_time": "2026-10-13T21:05:00Z",
    "confidence": 1.0,
}
CONF = {
    "property": "/properties/confidence",
    "dataset": "Overture",
    "license": "CDLA-Permissive-2.0",
    "update_time": "2026-10-15T18:00:21Z",
    "confidence": None,
}


def real_rows() -> list[dict[str, Any]]:
    return json.loads((FIXTURES / "overture_real_rows.json").read_text(encoding="utf-8"))


def place(
    gers: str,
    name: str,
    lon: float,
    lat: float,
    *,
    primary: str = "pizza_restaurant",
    hierarchy: Sequence[str] = ("food_and_drink", "restaurant", "pizza_restaurant"),
    confidence: float = 0.9,
    status: str | None = "open",
    datasets: Sequence[str] = ("meta",),
) -> dict[str, Any]:
    """Return one synthetic row with the Overture layout."""
    sources = [
        {
            "property": "",
            "dataset": d,
            "license": "CDLA-Permissive-2.0",
            "update_time": "2026-10-12",
            "confidence": 0.8,
        }
        for d in datasets
    ]
    sources.append(dict(CONF))
    if status:
        sources.append(dict(SIGNAL))
    return {
        "id": gers,
        "names": {"primary": name},
        "taxonomy": {"primary": primary, "hierarchy": list(hierarchy), "alternates": None},
        "basic_category": hierarchy[1] if len(hierarchy) > 1 else None,
        "confidence": confidence,
        "operating_status": status,
        "sources": sources,
        "brand": {"wikidata": None, "names": {"primary": None}},
        "websites": ["https://example.org/" + gers[:8]],
        "phones": ["+18015550100"],
        "addresses": [
            {
                "freeform": "1 Main St",
                "locality": "Salt Lake City",
                "postcode": "84101",
                "region": "UT",
                "country": "US",
            }
        ],
        "bbox": {"xmin": lon, "xmax": lon, "ymin": lat, "ymax": lat},
    }


#: Synthetic rows. GERS ids are fake UUID-like texts.
SYN = {
    # Bountiful, Davis County: inside the Utah box, outside the polygons. No row.
    "davis": place("00000000-0000-4000-8000-00000000da01", "Bountiful Pizza", -111.8806, 40.8894),
    # Lehi: inside the Lehi polygon.
    "lehi": place(
        "00000000-0000-4000-8000-000000001e01",
        "Lehi Roller Mills Cafe",
        -111.8508,
        40.3916,
        primary="cafe",
        hierarchy=("food_and_drink", "casual_eatery", "cafe"),
    ),
    # Boise rows.
    "boise": place(
        "00000000-0000-4000-8000-00000000b001",
        "Boise Fry Company",
        -116.2003,
        43.6150,
        primary="burger_restaurant",
        hierarchy=("food_and_drink", "restaurant", "burger_restaurant"),
    ),
    "kuna": place(
        "00000000-0000-4000-8000-00000000b002",
        "Kuna Coffee",
        -116.4202,
        43.4918,
        primary="coffee_shop",
        hierarchy=("food_and_drink", "non_alcoholic_beverage_venue", "coffee_shop"),
    ),
    # A visible duplicate pair, about 11 m apart. The higher confidence stays.
    "dup_a": place(
        "00000000-0000-4000-8000-0000000d0a01", "Sugar House Pizza Co", -111.8650, 40.7230, confidence=0.95
    ),
    "dup_b": place(
        "00000000-0000-4000-8000-0000000d0a02",
        "Sugar House Pizza Co.",
        -111.8651,
        40.72307,
        confidence=0.8,
        datasets=("Microsoft",),
    ),
}

#: Real rows by name (the fixture has two "Cakes By Edith" rows).
NAMES = {
    "bq_only": "Current Fish And Oyster",
    "closed": "Bangkok Terrace",
    "low_conf": "Nutty Bavarian of Utah",
    "car": "Danny's Auto Sales & Services INC",
    "health": "Quest For The Gift Of Life",
    "brewery": "Desert Edge Brewery",
    "gone": "La Casa Del Tamal",
    "wine_bar": "BTG Wine Bar",
}


def filler(prefix: str, n: int, lon: float, lat: float, *, confidence: float = 0.95) -> list[dict[str, Any]]:
    """Rows that fill a row group. Category health_care, so the loader never keeps them."""
    rows = []
    for i in range(n):
        r = place(
            f"{prefix}-{i:06d}-0000-4000-8000-000000000000"[:36],
            f"Filler {prefix} {i}",
            lon + (i % 50) * 1e-4,
            lat + (i // 50) * 1e-4,
            primary="doctor",
            hierarchy=("health_care", "doctor"),
            confidence=confidence,
        )
        rows.append(r)
    return rows


def default_regions_rows(
    *, drop: Sequence[str] = (), extra: Sequence[dict[str, Any]] = ()
) -> dict[str, list[dict[str, Any]]]:
    """Return the rows of each cluster. drop holds GERS ids or names that the release does not have."""
    utah = [r for r in real_rows()] + [SYN["davis"], SYN["lehi"], SYN["dup_a"], SYN["dup_b"]] + list(extra)
    boise = [SYN["boise"], SYN["kuna"]]

    def keep(r: Mapping[str, Any]) -> bool:
        return r["id"] not in drop and r["names"]["primary"] not in drop

    return {
        "utah": [copy.deepcopy(r) for r in utah if keep(r)],
        "boise": [copy.deepcopy(r) for r in boise if keep(r)],
    }


def _pad(rows: list[dict[str, Any]], prefix: str, lon: float, lat: float) -> list[dict[str, Any]]:
    if len(rows) > GROUP:
        raise ValueError("Too many rows for one row group.")
    # Low confidence filler inside the same box. The loader drops it.
    return rows + filler(prefix, GROUP - len(rows), lon, lat, confidence=0.1)


def write_parquet(path: Path, groups: Sequence[list[dict[str, Any]]]) -> None:
    """Write the row groups in order. Each group must have exactly 2,048 rows."""
    con = duckdb.connect(":memory:", config={"threads": 1, "preserve_insertion_order": True})
    try:
        lines = path.with_suffix(".jsonl")
        with lines.open("w", encoding="utf-8") as handle:
            for i, group in enumerate(groups):
                if len(group) != GROUP:
                    raise ValueError("Each row group must have 2,048 rows.")
                for j, row in enumerate(group):
                    handle.write(json.dumps({**row, "_ord": i * GROUP + j}) + "\n")
        cols = ", ".join(f"'{k}': '{v}'" for k, v in {**COLUMNS, "_ord": "BIGINT"}.items())
        select = ", ".join(f'"{k}"' for k in COLUMNS)
        con.execute(
            f"COPY (SELECT {select} FROM read_json('{lines}', columns = {{{cols}}}, "
            "format = 'newline_delimited') "
            f"ORDER BY _ord) TO '{path}' (FORMAT parquet, ROW_GROUP_SIZE {GROUP}, COMPRESSION zstd)"
        )
        lines.unlink()
    finally:
        con.close()


def write_release(folder: Path, rows: Mapping[str, list[dict[str, Any]]]) -> dict[str, Path]:
    """Write two Parquet files of one release. Return {file name: path}.

    part-00000: Paris filler, Utah rows, Boise rows, New York filler (4 row groups).
    part-00001: Tokyo filler only (1 row group). No region touches it.
    """
    folder.mkdir(parents=True, exist_ok=True)
    a = folder / "part-00000-aaaa-c000.zstd.parquet"
    b = folder / "part-00001-bbbb-c000.zstd.parquet"
    write_parquet(
        a,
        [
            filler("paris", GROUP, 2.35, 48.85),
            _pad(list(rows["utah"]), "slcfill", -111.95, 40.70),
            _pad(list(rows["boise"]), "boifill", -116.25, 43.60),
            filler("newyork", GROUP, -74.0, 40.7),
        ],
    )
    write_parquet(b, [filler("tokyo", GROUP, 139.7, 35.7)])
    return {a.name: a, b.name: b}


@dataclass
class FakeBucket:
    """S3 double. releases: {release: {file name: bytes}}."""

    releases: dict[str, dict[str, bytes]] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)
    ranges: list[tuple[str, int, int]] = field(default_factory=list)
    ignore_range: bool = False

    def add_release(self, release: str, files: Mapping[str, Path]) -> None:
        self.releases[release] = {name: p.read_bytes() for name, p in files.items()}

    @staticmethod
    def etag(data: bytes) -> str:
        return '"' + hashlib.md5(data).hexdigest() + '"'  # noqa: S324 - S3 ETag form, not security.

    def _list(self, query: Mapping[str, list[str]]) -> httpx.Response:
        prefix = query.get("prefix", [""])[0]
        delimiter = query.get("delimiter", [None])[0]
        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">',
            "<IsTruncated>false</IsTruncated>",
        ]
        if delimiter == "/" and prefix == "release/":
            for rel in sorted(self.releases):
                parts.append(f"<CommonPrefixes><Prefix>release/{rel}/</Prefix></CommonPrefixes>")
        else:
            m = re.match(r"^release/([^/]+)/theme=places/type=place/$", prefix)
            files = self.releases.get(m.group(1), {}) if m else {}
            for name, data in sorted(files.items()):
                etag = self.etag(data).replace('"', "&quot;")
                parts.append(
                    f"<Contents><Key>{prefix}{name}</Key><Size>{len(data)}</Size><ETag>{etag}</ETag></Contents>"
                )
        parts.append("</ListBucketResult>")
        return httpx.Response(
            200, content="".join(parts).encode(), headers={"content-type": "application/xml"}
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = urlsplit(str(request.url))
        assert url.hostname == HOST, f"The connector sent a request to {url.hostname}."
        if url.path == "/":
            return self._list(parse_qs(url.query))
        m = re.match(r"^/release/([^/]+)/theme=places/type=place/([^/]+)$", url.path)
        data = self.releases.get(m.group(1), {}).get(m.group(2)) if m else None
        if data is None:
            return httpx.Response(404, content=b"<Error><Code>NoSuchKey</Code></Error>")
        if request.headers.get("if-match") and request.headers["if-match"] != self.etag(data):
            return httpx.Response(412)
        rng = request.headers.get("range", "")
        if self.ignore_range or not rng:
            return httpx.Response(200, content=data)
        size = len(data)
        m2 = re.match(r"^bytes=(\d*)-(\d*)$", rng)
        assert m2, rng
        if m2.group(1) == "":
            start, end = max(0, size - int(m2.group(2))), size - 1
        else:
            start, end = int(m2.group(1)), min(size - 1, int(m2.group(2)) if m2.group(2) else size - 1)
        self.ranges.append((m.group(2), start, end + 1))
        return httpx.Response(
            206, content=data[start : end + 1], headers={"content-range": f"bytes {start}-{end}/{size}"}
        )


def row_group_spans(path: Path) -> list[tuple[int, int, int]]:
    """Return (row group, start, end) of each row group of a local Parquet file."""
    con = duckdb.connect(":memory:")
    try:
        rows = con.execute(
            f"""
            SELECT row_group_id,
                   min(CASE WHEN dictionary_page_offset > 0
                            THEN least(dictionary_page_offset, data_page_offset)
                            ELSE data_page_offset END),
                   max(CASE WHEN dictionary_page_offset > 0
                            THEN least(dictionary_page_offset, data_page_offset)
                            ELSE data_page_offset END + total_compressed_size)
              FROM parquet_metadata('{path}') GROUP BY 1 ORDER BY 1
            """
        ).fetchall()
    finally:
        con.close()
    return [(int(a), int(b), int(c)) for a, b, c in rows]
