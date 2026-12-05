"""Overture Maps places connector (work package PLC-01).

Sources: proposal-data-first.md section 7.1, subsystem-area-intel.md sections 5.3 (B1), 6.6, 7.1, 7.2
and section 12 item 17, research/poi.md sections 5.3 and 8.1 and its verification.

What the connector does in one run:
1. It reads the release list of the Overture bucket and selects the newest release that is 7 days old
   or more. A release that jobs.overture_load holds already for each region gives no more request.
2. It lists the Parquet files of the places theme. It reads the footer of each file with a Range
   request and writes the footer into a sparse local file of the same size.
3. DuckDB reads the row group statistics of the bbox columns from the footers. The connector downloads
   only the byte ranges of the row groups that touch the box of a region (Range requests).
4. DuckDB reads the local files. It keeps the records with a confidence of 0.7 or more in the target
   groups. Python keeps the points inside the region polygons (scout/data/areas) and gives each
   record a category (scout/data/place_categories.yaml).
5. Each record becomes one raw item (key: GERS id). After the records of a region, one release
   manifest item follows. The sink of this connector (overture_places_sink.py) writes core.place,
   hides BrightQuery-only records, marks a GERS id that is absent in 2 releases as "gone" and runs
   the duplicate merge.

Home IP and egress rules (subsystem-area-intel.md section 12 item 17):
- Each byte comes through ctx.http, the egress module. The provider row overture-s3 allows only the
  host of the Overture bucket.
- DuckDB opens no network connection. locked_duckdb() turns off external access before the first
  query. It allows only the work folder of the run. It turns off the extension autoload and locks
  the configuration. A query for an http, https or s3 path fails (tests).
- The connector stops at MAX_RUN_BYTES. A box that selects too many row groups cannot download the world.

Size of one run (release 2026-10-21.0, measured 2026-11-14): 16 files, footers about 37 MB, about 14
row groups (about 22 MB) for the two regions, about 40 requests.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import struct
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from html import unescape
from pathlib import Path
from typing import Any, ClassVar

import duckdb
import yaml

from scout.connectors.overture_places_sink import OverturePlaceSink
from scout.ingest.connector import Candidate, Connector, RawItem, RejectRecord
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.ingest.sinks import register_sink
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

CONNECTOR_KEY = "overture-places"
SOURCE_SLUG = "overture"
PROVIDER_KEY = "overture-s3"
SCHEDULE_KIND = "places.overture"

BUCKET_HOST = "overturemaps-us-west-2.s3.us-west-2.amazonaws.com"
BUCKET_URL = f"https://{BUCKET_HOST}/"
PLACES_PREFIX = "release/{release}/theme=places/type=place/"

RELEASE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\.(\d{1,3})$")
KEY_RE = re.compile(
    r"^release/\d{4}-\d{2}-\d{2}\.\d{1,3}/theme=places/type=place/[A-Za-z0-9._=-]{1,200}\.parquet$"
)
GERS_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
REGION_KEY_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")

#: The design loads a release about 7 days after it comes out (subsystem-area-intel.md 7.7).
MIN_RELEASE_AGE_DAYS = 7
FOOTER_PROBE_BYTES = 64 * 1024
MAX_FOOTER_BYTES = 32 * 1024 * 1024
MAX_FILES = 64
MAX_LIST_PAGES = 5
LIST_MAX_BYTES = 4 * 1024 * 1024
#: Two row groups closer than this gap go into one Range request.
RANGE_MERGE_GAP = 64 * 1024
#: The largest Range request for row groups.
MAX_RANGE_BYTES = 16 * 1024 * 1024
#: The connector stops when one run would download more than this (footers and row groups).
MAX_RUN_BYTES = 1024 * 1024 * 1024
REQUEST_TIMEOUT_S = 180.0
DUCKDB_MEMORY_LIMIT = "1GB"
DUCKDB_THREADS = 2

#: Datasets that Overture adds to almost each record. The BrightQuery rule ignores them (poi.md verification).
OVERTURE_DATASETS = frozenset({"Overture", "Overture-signals"})
BRIGHTQUERY = "BrightQuery"
STATUS_PROPERTY = "/properties/operating_status"
OPERATING_STATUSES = frozenset({"open", "permanently_closed", "temporarily_closed"})

#: Collection areas of each region (OWNER-DECISIONS.md "Areas"). Slugs of scout/data/areas/*.geojson.
REGION_AREAS: Mapping[str, tuple[str, ...]] = {
    "utah": ("ut-salt-lake-county", "ut-lehi"),
    "boise": ("id-ada-county",),
}
#: Margin around the polygons of a region, in degrees (about 200 m).
BOX_MARGIN_DEG = 0.002
#: Category keys of core.place_category (migration 0006_p0_03_places_events_news.sql).
KNOWN_CATEGORIES = frozenset(
    {
        "restaurant",
        "fast_food",
        "coffee",
        "bar",
        "wine_bar",
        "brewery",
        "winery",
        "distillery",
        "grocery",
        "shopping",
        "entertainment",
        "park",
        "campground",
        "venue",
        "other",
    }
)

Box = tuple[float, float, float, float]
Ring = list[tuple[float, float]]


class OvertureFormatError(RuntimeError):
    """The bucket gave a response with an unexpected form. The run stops and keeps no partial data."""


class OvertureLimitError(RuntimeError):
    """The run would pass a size limit. The run stops and keeps no partial data."""


# ---------------------------------------------------------------- data files


def data_dir() -> Path:
    """Return the data folder: SCOUT_DATA_DIR, the folder scout/data of the project, or /opt/scout/data."""
    folders: list[Path] = []
    env = os.environ.get("SCOUT_DATA_DIR")
    if env:
        folders.append(Path(env))
    folders.append(Path(__file__).resolve().parents[2] / "data")
    folders.append(Path("/opt/scout/data"))
    for folder in folders:
        if (folder / "place_categories.yaml").is_file():
            return folder
    raise FileNotFoundError(
        "The file place_categories.yaml is not in SCOUT_DATA_DIR, scout/data or /opt/scout/data."
    )


@dataclass(frozen=True)
class CategoryRule:
    """One rule of place_categories.yaml. A rule with exclude=True drops the record."""

    category: str | None
    exclude: bool = False
    hierarchy: tuple[str, ...] = ()
    primary: frozenset[str] = frozenset()
    alternates: frozenset[str] = frozenset()
    name_pattern: re.Pattern[str] | None = None

    def matches(
        self, primary: str | None, hierarchy: Sequence[str], alternates: Sequence[str], name: str
    ) -> bool:
        if self.hierarchy and tuple(hierarchy[: len(self.hierarchy)]) != self.hierarchy:
            return False
        if self.primary and primary not in self.primary:
            return False
        if self.alternates and not self.alternates.intersection(alternates):
            return False
        return not (self.name_pattern is not None and not self.name_pattern.search(name))


@dataclass(frozen=True)
class CategoryConfig:
    """The content of place_categories.yaml."""

    groups: tuple[str, ...]
    min_confidence: float
    rules: tuple[CategoryRule, ...]
    merge_groups: Mapping[str, str]

    @property
    def categories(self) -> list[str]:
        """Each category that a rule can give."""
        return sorted({r.category for r in self.rules if r.category})

    def merge_group(self, category: str) -> str:
        return self.merge_groups.get(category, category)

    def group_categories(self, category: str) -> list[str]:
        group = self.merge_group(category)
        return sorted({c for c in KNOWN_CATEGORIES if self.merge_group(c) == group})

    def categorize(
        self,
        primary: str | None,
        hierarchy: Sequence[str] | None,
        alternates: Sequence[str] | None,
        name: str,
    ) -> str | None:
        """Return the core.place category of a record, or None for a record that the loader drops."""
        hier = [h for h in (hierarchy or []) if isinstance(h, str)]
        alts = [a for a in (alternates or []) if isinstance(a, str)]
        if not hier or hier[0] not in self.groups:
            return None
        for rule in self.rules:
            if rule.matches(primary, hier, alts, name or ""):
                return None if rule.exclude else rule.category
        return None


def _str_list(value: Any, what: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"place_categories.yaml: {what} must be a list of texts.")
    return list(value)


def parse_category_config(doc: Mapping[str, Any]) -> CategoryConfig:
    """Check and return the category configuration. Raise ValueError for a bad file."""
    if doc.get("version") != 1:
        raise ValueError("place_categories.yaml: the version must be 1.")
    ov = doc.get("overture")
    if not isinstance(ov, Mapping):
        raise ValueError("place_categories.yaml: the key overture is missing.")
    groups = tuple(_str_list(ov.get("groups"), "overture.groups"))
    if not groups:
        raise ValueError("place_categories.yaml: overture.groups is empty.")
    min_conf = ov.get("min_confidence")
    if not isinstance(min_conf, int | float) or not 0 <= float(min_conf) <= 1:
        raise ValueError("place_categories.yaml: overture.min_confidence must be from 0 to 1.")
    rules: list[CategoryRule] = []
    for i, raw in enumerate(ov.get("rules") or []):
        if not isinstance(raw, Mapping):
            raise ValueError(f"place_categories.yaml: rule {i} is not a mapping.")
        unknown = set(raw) - {"category", "exclude", "hierarchy", "primary", "alternates", "name_pattern"}
        if unknown:
            raise ValueError(f"place_categories.yaml: rule {i} has the unknown keys {sorted(unknown)}.")
        exclude = raw.get("exclude", False) is True
        category = raw.get("category")
        if exclude == (category is not None):
            raise ValueError(f"place_categories.yaml: rule {i} needs a category or exclude: true, not both.")
        if category is not None and category not in KNOWN_CATEGORIES:
            raise ValueError(f"place_categories.yaml: rule {i} has the unknown category {category!r}.")
        hierarchy = tuple(_str_list(raw.get("hierarchy"), f"rule {i} hierarchy"))
        primary = frozenset(_str_list(raw.get("primary"), f"rule {i} primary"))
        alternates = frozenset(_str_list(raw.get("alternates"), f"rule {i} alternates"))
        pattern = raw.get("name_pattern")
        if not (hierarchy or primary or alternates or pattern):
            raise ValueError(f"place_categories.yaml: rule {i} has no match key.")
        rules.append(
            CategoryRule(
                category=category,
                exclude=exclude,
                hierarchy=hierarchy,
                primary=primary,
                alternates=alternates,
                name_pattern=re.compile(pattern) if isinstance(pattern, str) else None,
            )
        )
    if not rules:
        raise ValueError("place_categories.yaml: overture.rules is empty.")
    merge: dict[str, str] = {}
    for group, cats in (doc.get("merge_groups") or {}).items():
        for cat in _str_list(cats, f"merge_groups.{group}"):
            if cat not in KNOWN_CATEGORIES:
                raise ValueError(
                    f"place_categories.yaml: merge group {group} has the unknown category {cat!r}."
                )
            if cat in merge:
                raise ValueError(f"place_categories.yaml: the category {cat} is in two merge groups.")
            merge[cat] = str(group)
    return CategoryConfig(
        groups=groups, min_confidence=float(min_conf), rules=tuple(rules), merge_groups=merge
    )


@lru_cache(maxsize=1)
def category_config() -> CategoryConfig:
    """Read scout/data/place_categories.yaml one time."""
    with (data_dir() / "place_categories.yaml").open(encoding="utf-8") as handle:
        return parse_category_config(yaml.safe_load(handle))


# ---------------------------------------------------------------- regions


@dataclass(frozen=True)
class Region:
    """One load region: a key, a box and the polygons that a point must be inside.

    A region with no polygons keeps each point of the box. Only a measurement run uses such a region.
    """

    key: str
    box: Box
    polygons: tuple[tuple[Ring, ...], ...] = ()

    def contains(self, lon: float, lat: float) -> bool:
        x0, y0, x1, y1 = self.box
        if not (x0 <= lon <= x1 and y0 <= lat <= y1):
            return False
        if not self.polygons:
            return True
        return any(point_in_polygon(lon, lat, rings) for rings in self.polygons)


def point_in_polygon(lon: float, lat: float, rings: Sequence[Ring]) -> bool:
    """Even-odd test over the outer ring and the holes of one polygon. This is a pure function."""
    inside = False
    for ring in rings:
        n = len(ring)
        j = n - 1
        for i in range(n):
            xi, yi = ring[i]
            xj, yj = ring[j]
            if (yi > lat) != (yj > lat):
                x_cross = (xj - xi) * (lat - yi) / (yj - yi) + xi
                if lon < x_cross:
                    inside = not inside
            j = i
    return inside


def _polygons(geometry: Mapping[str, Any]) -> list[tuple[Ring, ...]]:
    kind = geometry.get("type")
    coords = geometry.get("coordinates") or []
    polys = [coords] if kind == "Polygon" else coords if kind == "MultiPolygon" else []
    if not polys:
        raise ValueError("An area of a region needs a Polygon or MultiPolygon geometry.")
    return [tuple([(float(p[0]), float(p[1])) for p in ring] for ring in poly) for poly in polys]


@lru_cache(maxsize=1)
def collection_regions() -> dict[str, Region]:
    """Return the regions utah and boise from the area GeoJSON files. The function opens no connection."""
    wanted = {slug: key for key, slugs in REGION_AREAS.items() for slug in slugs}
    found: dict[str, list[tuple[Ring, ...]]] = {key: [] for key in REGION_AREAS}
    seen: set[str] = set()
    for path in sorted((data_dir() / "areas").glob("*.geojson")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        for feature in doc.get("features") or []:
            slug = (feature.get("properties") or {}).get("slug")
            if slug in wanted and slug not in seen:
                seen.add(slug)
                found[wanted[slug]].extend(_polygons(feature.get("geometry") or {}))
    missing = sorted(set(wanted) - seen)
    if missing:
        raise FileNotFoundError(f"The area files have no polygon for {', '.join(missing)}.")
    regions: dict[str, Region] = {}
    for key, polys in found.items():
        xs = [x for poly in polys for ring in poly for x, _ in ring]
        ys = [y for poly in polys for ring in poly for _, y in ring]
        box = (
            min(xs) - BOX_MARGIN_DEG,
            min(ys) - BOX_MARGIN_DEG,
            max(xs) + BOX_MARGIN_DEG,
            max(ys) + BOX_MARGIN_DEG,
        )
        regions[key] = Region(key=key, box=box, polygons=tuple(polys))
    return regions


#: Owner, 2026-11-18: each Saved Area that added a collection area (scout.core.area_coverage, kind custom)
#: is a load region too. Its key is saved-<core.area id>. The weekly load reads it with the fixed regions.
SAVED_REGION_PREFIX = "saved-"
#: The most Saved Area regions of one run. The run byte limit (MAX_RUN_BYTES) still holds.
MAX_SAVED_REGIONS = 12

_SAVED_REGIONS_SQL = """
SELECT a.id, ST_AsGeoJSON(a.geom::geometry, 6)
  FROM core.area a
 WHERE a.kind = 'custom' AND a.collect AND NOT a.is_rule_area AND a.hidden_at IS NULL
 ORDER BY a.id
"""


def saved_regions(rows: Iterable[Sequence[Any]]) -> dict[str, Region]:
    """Return the load regions of the Saved Area collection areas: rows of (core.area id, GeoJSON)."""
    out: dict[str, Region] = {}
    for area_id, geojson in rows:
        polys = _polygons(json.loads(geojson) if isinstance(geojson, str) else geojson)
        xs = [x for poly in polys for ring in poly for x, _ in ring]
        ys = [y for poly in polys for ring in poly for _, y in ring]
        if not xs:
            continue
        box = (
            min(xs) - BOX_MARGIN_DEG,
            min(ys) - BOX_MARGIN_DEG,
            max(xs) + BOX_MARGIN_DEG,
            max(ys) + BOX_MARGIN_DEG,
        )
        key = f"{SAVED_REGION_PREFIX}{int(area_id)}"
        out[key] = Region(key=key, box=box, polygons=tuple(polys))
        if len(out) >= MAX_SAVED_REGIONS:
            break
    return out


def _box(value: Any) -> Box:
    if (
        not isinstance(value, list | tuple)
        or len(value) != 4
        or not all(isinstance(v, int | float) and not isinstance(v, bool) for v in value)
    ):
        raise ValueError("A box needs four numbers: west, south, east, north.")
    x0, y0, x1, y1 = (float(v) for v in value)
    if not (-180 <= x0 < x1 <= 180 and -90 <= y0 < y1 <= 90):
        raise ValueError("The box is not valid.")
    if (x1 - x0) * (y1 - y0) > 4.0:
        raise ValueError("The box is larger than 4 square degrees. The connector refuses it.")
    return (x0, y0, x1, y1)


# ---------------------------------------------------------------- releases and bucket listing


def release_sort_key(release: str) -> tuple[date, int]:
    match = RELEASE_RE.match(release)
    if not match:
        raise ValueError(f"The release name {release!r} is not valid.")
    y, m, d, seq = (int(g) for g in match.groups())
    return (date(y, m, d), seq)


def release_date(release: str) -> date:
    return release_sort_key(release)[0]


def choose_release(names: Iterable[str], today: date, min_age_days: int = MIN_RELEASE_AGE_DAYS) -> str | None:
    """Return the newest valid release that is min_age_days old or more, or None."""
    limit = today - timedelta(days=min_age_days)
    valid = [n for n in names if RELEASE_RE.match(n) and release_date(n) <= limit]
    return max(valid, key=release_sort_key) if valid else None


_TAG_RE = {
    name: re.compile(rf"<{name}>([^<]*)</{name}>")
    for name in ("Key", "Size", "ETag", "Prefix", "IsTruncated", "NextContinuationToken")
}
_CONTENTS_RE = re.compile(r"<Contents>(.*?)</Contents>", re.S)
_PREFIXES_RE = re.compile(r"<CommonPrefixes>(.*?)</CommonPrefixes>", re.S)


@dataclass(frozen=True)
class BucketObject:
    key: str
    size: int
    etag: str


@dataclass
class ListPage:
    objects: list[BucketObject] = field(default_factory=list)
    prefixes: list[str] = field(default_factory=list)
    next_token: str | None = None


def parse_list_page(text: str) -> ListPage:
    """Parse one S3 ListObjectsV2 page. The function reads only the fields that it needs.

    It uses regular expressions, not an XML parser, so no entity in the response is expanded.
    """
    if "<ListBucketResult" not in text:
        raise OvertureFormatError("The bucket list response is not a ListBucketResult.")
    page = ListPage()
    for block in _CONTENTS_RE.findall(text):
        key = _TAG_RE["Key"].search(block)
        size = _TAG_RE["Size"].search(block)
        etag = _TAG_RE["ETag"].search(block)
        if not (key and size and etag) or not size.group(1).isdigit():
            raise OvertureFormatError("A bucket list entry has no key, size or ETag.")
        page.objects.append(BucketObject(unescape(key.group(1)), int(size.group(1)), unescape(etag.group(1))))
    for block in _PREFIXES_RE.findall(text):
        prefix = _TAG_RE["Prefix"].search(block)
        if prefix:
            page.prefixes.append(unescape(prefix.group(1)))
    truncated = _TAG_RE["IsTruncated"].search(text)
    if truncated and truncated.group(1) == "true":
        token = _TAG_RE["NextContinuationToken"].search(text)
        if not token:
            raise OvertureFormatError("The bucket list is truncated but has no continuation token.")
        page.next_token = unescape(token.group(1))
    return page


# ---------------------------------------------------------------- Parquet byte ranges


def footer_length(tail: bytes) -> int:
    """Return the length of the Parquet footer from the last bytes of a file."""
    if len(tail) < 8 or tail[-4:] != b"PAR1":
        raise OvertureFormatError("The file does not end with the Parquet magic bytes.")
    (length,) = struct.unpack("<I", tail[-8:-4])
    if length <= 0 or length > MAX_FOOTER_BYTES:
        raise OvertureLimitError(f"The Parquet footer has {length} bytes. The limit is {MAX_FOOTER_BYTES}.")
    return int(length)


def merge_ranges(
    ranges: Iterable[tuple[int, int]], *, gap: int = RANGE_MERGE_GAP, max_bytes: int = MAX_RANGE_BYTES
) -> list[tuple[int, int]]:
    """Merge byte ranges [start, end) that are close. A merged range is max_bytes or less.

    A single range that is larger than max_bytes stays one range.
    """
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if merged:
            ms, me = merged[-1]
            if start - me <= gap and max(end, me) - ms <= max_bytes:
                merged[-1] = (ms, max(me, end))
                continue
        merged.append((start, end))
    return merged


def _content_range(headers: Mapping[str, str]) -> tuple[int, int, int] | None:
    value = headers.get("content-range") or ""
    match = re.match(r"^bytes (\d+)-(\d+)/(\d+)$", value.strip())
    if not match:
        return None
    a, b, total = (int(g) for g in match.groups())
    return a, b, total


# ---------------------------------------------------------------- DuckDB with no network


def locked_duckdb(work_dir: Path) -> duckdb.DuckDBPyConnection:
    """Return an in-memory DuckDB connection that can read only the files in work_dir.

    Rules (test: DuckDB opens no network connection):
    - No extension autoload or autoinstall. No community extension.
    - External access is off. Only work_dir is allowed. A path with http, https or s3 fails.
    - The configuration is locked. A later SET cannot turn access on again.
    """
    work = work_dir.resolve()
    temp = work / "duckdb-tmp"
    temp.mkdir(exist_ok=True)
    con = duckdb.connect(
        ":memory:",
        config={
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            "allow_community_extensions": False,
            "threads": DUCKDB_THREADS,
            "memory_limit": DUCKDB_MEMORY_LIMIT,
        },
    )
    try:
        con.execute(f"SET temp_directory = {_sql_text(str(temp))}")
        con.execute(f"SET allowed_directories = [{_sql_text(str(work) + os.sep)}]")
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")
    except Exception:
        con.close()
        raise
    return con


def _sql_text(value: str) -> str:
    """Return a SQL text literal. The connector uses it only for its own file paths."""
    if "\x00" in value:
        raise ValueError("A path has a NUL character.")
    return "'" + value.replace("'", "''") + "'"


def _file_list(paths: Sequence[Path]) -> str:
    return "[" + ", ".join(_sql_text(str(p)) for p in paths) + "]"


@dataclass(frozen=True)
class RowGroup:
    path: Path
    row_group: int
    start: int
    end: int


_ROW_GROUP_SQL = """
WITH m AS (
  SELECT file_name, row_group_id, path_in_schema AS p,
         TRY_CAST(stats_min_value AS DOUBLE) AS mn, TRY_CAST(stats_max_value AS DOUBLE) AS mx,
         CASE WHEN dictionary_page_offset > 0 THEN least(dictionary_page_offset, data_page_offset)
              ELSE data_page_offset END AS chunk_start,
         total_compressed_size AS chunk_size
    FROM parquet_metadata({files})
)
SELECT file_name, row_group_id, min(chunk_start), max(chunk_start + chunk_size)
  FROM m
 GROUP BY file_name, row_group_id
HAVING coalesce(max(CASE WHEN p = 'bbox, xmax' THEN mx END) >= ?, true)
   AND coalesce(min(CASE WHEN p = 'bbox, xmin' THEN mn END) <= ?, true)
   AND coalesce(max(CASE WHEN p = 'bbox, ymax' THEN mx END) >= ?, true)
   AND coalesce(min(CASE WHEN p = 'bbox, ymin' THEN mn END) <= ?, true)
 ORDER BY file_name, row_group_id
"""


def row_groups_for_box(con: duckdb.DuckDBPyConnection, paths: Sequence[Path], box: Box) -> list[RowGroup]:
    """Return the row groups whose bbox statistics touch the box. A row group with no statistics counts.

    DuckDB prunes row groups with the same statistics, so the read touches only these row groups.
    """
    if not paths:
        return []
    x0, y0, x1, y1 = box
    rows = con.execute(_ROW_GROUP_SQL.format(files=_file_list(paths)), [x0, x1, y0, y1]).fetchall()
    by_name = {str(p): p for p in paths}
    out = []
    for name, rg, start, end in rows:
        path = by_name.get(str(name)) or Path(str(name))
        out.append(RowGroup(path=path, row_group=int(rg), start=int(start), end=int(end)))
    return out


_READ_SQL = """
SELECT id,
       names."primary" AS name,
       taxonomy."primary" AS tax_primary,
       taxonomy.hierarchy AS tax_hierarchy,
       taxonomy.alternates AS tax_alternates,
       basic_category,
       confidence,
       operating_status,
       list_transform(sources, s -> {{'dataset': s.dataset, 'property': s.property,
                                      'update_time': s.update_time, 'confidence': s.confidence}}) AS sources,
       brand.names."primary" AS brand_name,
       brand.wikidata AS brand_wikidata,
       websites[1] AS website,
       phones[1] AS phone,
       struct_extract(addresses[1], 'freeform') AS addr_freeform,
       struct_extract(addresses[1], 'locality') AS addr_locality,
       struct_extract(addresses[1], 'postcode') AS addr_postcode,
       struct_extract(addresses[1], 'region') AS addr_region,
       struct_extract(addresses[1], 'country') AS addr_country,
       (bbox.xmin + bbox.xmax) / 2 AS lon,
       (bbox.ymin + bbox.ymax) / 2 AS lat
  FROM read_parquet({files})
 WHERE bbox.xmin <= ? AND bbox.xmax >= ? AND bbox.ymin <= ? AND bbox.ymax >= ?
   AND confidence >= ?
   AND taxonomy.hierarchy[1] IN ({groups})
 ORDER BY id
"""


def read_places(
    con: duckdb.DuckDBPyConnection, paths: Sequence[Path], box: Box, config: CategoryConfig
) -> list[dict[str, Any]]:
    """Read the records of the box from the local files. Return one dict for each record."""
    if not paths:
        return []
    x0, y0, x1, y1 = box
    groups = ", ".join(_sql_text(g) for g in config.groups)
    cur = con.execute(
        _READ_SQL.format(files=_file_list(paths), groups=groups), [x1, x0, y1, y0, config.min_confidence]
    )
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


# ---------------------------------------------------------------- records


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:limit] if text else None


def clean_website(value: Any) -> str | None:
    text = _text(value, 500)
    if text is None or not re.match(r"^https?://[^\s/]+", text, re.I):
        return None
    # The column check of core.place.website is case sensitive. Write the scheme in lower case.
    scheme, rest = text.split(":", 1)
    return scheme.lower() + ":" + rest


def external_datasets(sources: Sequence[Mapping[str, Any]]) -> list[str]:
    """Return the source datasets of a record without the datasets Overture and Overture-signals."""
    return [
        str(s.get("dataset"))
        for s in sources
        if isinstance(s, Mapping) and s.get("dataset") and s.get("dataset") not in OVERTURE_DATASETS
    ]


def is_brightquery_only(sources: Sequence[Mapping[str, Any]]) -> bool:
    """True when BrightQuery is the only external source (subsystem-area-intel.md 7.1, filter 2)."""
    datasets = external_datasets(sources)
    return bool(datasets) and all(d == BRIGHTQUERY for d in datasets)


def status_source(sources: Sequence[Mapping[str, Any]]) -> tuple[str | None, str | None]:
    """Return the dataset and the date (YYYY-MM-DD) of the newest source of the operating status."""
    best: tuple[str, str] | None = None
    for s in sources:
        if not isinstance(s, Mapping) or s.get("property") != STATUS_PROPERTY:
            continue
        when = str(s.get("update_time") or "")[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", when):
            when = ""
        dataset = str(s.get("dataset") or "")[:60] or None
        if dataset and (best is None or when > best[1]):
            best = (dataset, when)
    if best is None:
        return None, None
    return best[0], best[1] or None


def _float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # NaN check


def record_payload(row: Mapping[str, Any], *, release: str, region: str) -> dict[str, Any]:
    """Return the JSON payload of one raw record. Only JSON types. Keys are stable."""
    sources = [
        {
            "dataset": s.get("dataset"),
            "property": s.get("property"),
            "update_time": s.get("update_time"),
            "confidence": _float(s.get("confidence")),
        }
        for s in (row.get("sources") or [])
        if isinstance(s, Mapping)
    ]
    return {
        "id": row.get("id"),
        "release": release,
        "region": region,
        "name": row.get("name"),
        "taxonomy": {
            "primary": row.get("tax_primary"),
            "hierarchy": list(row.get("tax_hierarchy") or []),
            "alternates": list(row.get("tax_alternates") or []),
        },
        "basic_category": row.get("basic_category"),
        "confidence": _float(row.get("confidence")),
        "operating_status": row.get("operating_status"),
        "sources": sources,
        "brand": {"name": row.get("brand_name"), "wikidata": row.get("brand_wikidata")},
        "website": row.get("website"),
        "phone": row.get("phone"),
        "address": {
            "freeform": row.get("addr_freeform"),
            "locality": row.get("addr_locality"),
            "postcode": row.get("addr_postcode"),
            "region": row.get("addr_region"),
            "country": row.get("addr_country"),
        },
        "lon": _float(row.get("lon")),
        "lat": _float(row.get("lat")),
    }


def raw_item(payload: Mapping[str, Any]) -> RawItem:
    """Return the raw item of one record. The release is not part of the hash.

    A record with no change in a new release thus only updates last_seen_at and last_run_id.
    """
    basis = {k: v for k, v in payload.items() if k != "release"}
    return RawItem(
        external_id=str(payload["id"]),
        payload=dict(payload),
        source_url=BUCKET_URL + PLACES_PREFIX.format(release=payload["release"]),
        hash_basis=basis,
    )


def manifest_item(region: Region, release: str, records: int, keys: Sequence[str]) -> RawItem:
    """Return the release manifest of one region. It comes after the records of the region."""
    return RawItem(
        external_id=f"release:{region.key}",
        payload={
            "kind": "release_manifest",
            "release": release,
            "region": region.key,
            "box": list(region.box),
            "clipped": bool(region.polygons),
            "records": records,
            "files": list(keys),
        },
        source_url=BUCKET_URL + PLACES_PREFIX.format(release=release),
    )


def normalize_payload(payload: Mapping[str, Any], config: CategoryConfig) -> list[Candidate]:
    """Return the candidate of one raw payload. A pure function: no network, no database."""
    if payload.get("kind") == "release_manifest":
        release = payload.get("release")
        region = payload.get("region")
        if not (isinstance(release, str) and RELEASE_RE.match(release)):
            raise RejectRecord("The release manifest has no valid release.")
        if not (isinstance(region, str) and REGION_KEY_RE.match(region)):
            raise RejectRecord("The release manifest has no valid region.")
        box = _box(payload.get("box"))
        return [
            Candidate(
                "place",
                {
                    "kind": "release_end",
                    "release": release,
                    "release_date": release_date(release).isoformat(),
                    "release_seq": release_sort_key(release)[1],
                    "region": region,
                    "records": int(payload.get("records") or 0),
                    "box": list(box),
                    "categories": config.categories,
                    "merge_groups": {c: config.merge_group(c) for c in sorted(KNOWN_CATEGORIES)},
                },
            )
        ]

    gers = payload.get("id")
    if not isinstance(gers, str) or not GERS_RE.match(gers):
        raise RejectRecord("The Overture record has no valid GERS id.")
    name = _text(payload.get("name"), 200)
    if not name:
        raise RejectRecord("The Overture record has no primary name.")
    lon, lat = _float(payload.get("lon")), _float(payload.get("lat"))
    if lon is None or lat is None or not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise RejectRecord("The Overture record has no valid point.")
    region = payload.get("region")
    if not (isinstance(region, str) and REGION_KEY_RE.match(region)):
        raise RejectRecord("The Overture record has no valid region.")
    taxonomy = payload.get("taxonomy") if isinstance(payload.get("taxonomy"), Mapping) else {}
    category = config.categorize(
        taxonomy.get("primary"), taxonomy.get("hierarchy"), taxonomy.get("alternates"), name
    )
    if category is None:
        return []
    confidence = _float(payload.get("confidence"))
    if confidence is None or not 0 <= confidence <= 1:
        raise RejectRecord("The Overture record has no valid confidence.")
    sources = [s for s in (payload.get("sources") or []) if isinstance(s, Mapping)]
    status = payload.get("operating_status")
    status = status if status in OPERATING_STATUSES else None
    status_src, status_at = status_source(sources) if status else (None, None)
    address = payload.get("address") if isinstance(payload.get("address"), Mapping) else {}
    state = _text(address.get("region"), 2)
    brand = payload.get("brand") if isinstance(payload.get("brand"), Mapping) else {}
    return [
        Candidate(
            "place",
            {
                "kind": "place",
                "gers_id": gers,
                "region": region,
                "release": payload.get("release"),
                "category": category,
                "group_categories": config.group_categories(category),
                "name": name,
                "lon": lon,
                "lat": lat,
                "address_line": _text(address.get("freeform"), 200),
                "city": _text(address.get("locality"), 80),
                "state": state.upper() if state and len(state) == 2 and state.isalpha() else None,
                "postal_code": _text(address.get("postcode"), 12),
                "phone": _text(payload.get("phone"), 40),
                "website": clean_website(payload.get("website")),
                # Two decimals. A small change of the score in each release writes no audit row.
                "confidence": round(confidence, 2),
                "brand": _text(brand.get("name"), 100),
                "status_overture": status,
                "status_overture_src": status_src,
                "status_overture_at": status_at,
                "brightquery_only": is_brightquery_only(sources),
                "overture_tags": {
                    "id": gers,
                    "taxonomy": taxonomy.get("primary"),
                    "basic_category": payload.get("basic_category"),
                    "datasets": sorted(set(external_datasets(sources))),
                    "brand_wikidata": brand.get("wikidata"),
                },
            },
        )
    ]


# ---------------------------------------------------------------- the load request


@dataclass(frozen=True)
class LoadRequest:
    """The parameters of one run (jobs.schedule.params or a manual run)."""

    regions: tuple[Region, ...]
    release: str | None = None
    force: bool = False
    min_age_days: int = MIN_RELEASE_AGE_DAYS
    today: date | None = None

    @classmethod
    def parse(cls, params: Mapping[str, Any], saved: Mapping[str, Region] | None = None) -> LoadRequest:
        """Parse the parameters. saved: the Saved Area regions (saved_regions()). No regions: all of them."""
        known = {"regions", "release", "force", "min_age_days", "today", "boxes"}
        unknown = set(params) - known
        if unknown:
            raise ValueError(f"The Overture load has the unknown parameters {sorted(unknown)}.")
        all_regions = {**collection_regions(), **(saved or {})}
        names = params.get("regions")
        regions: list[Region] = []
        if names is None and not params.get("boxes"):
            names = sorted(all_regions)
        for name in names or []:
            if name not in all_regions:
                raise ValueError(f"The region {name!r} is not known.")
            regions.append(all_regions[name])
        for key, value in (params.get("boxes") or {}).items():
            # A measurement box: no polygon clip. Not for the schedule.
            if not REGION_KEY_RE.match(str(key)) or key in all_regions:
                raise ValueError(f"The box name {key!r} is not valid.")
            regions.append(Region(key=str(key), box=_box(value)))
        if not regions:
            raise ValueError("The Overture load needs one region or more.")
        release = params.get("release")
        if release is not None and not (isinstance(release, str) and RELEASE_RE.match(release)):
            raise ValueError("The release parameter is not a valid release name.")
        min_age = params.get("min_age_days", MIN_RELEASE_AGE_DAYS)
        if not isinstance(min_age, int) or isinstance(min_age, bool) or not 0 <= min_age <= 60:
            raise ValueError("min_age_days must be a whole number from 0 to 60.")
        today = params.get("today")
        return cls(
            regions=tuple(regions),
            release=release,
            force=params.get("force") is True,
            min_age_days=min_age,
            today=date.fromisoformat(today) if isinstance(today, str) else None,
        )


@dataclass
class _Download:
    """The state of the download in one run."""

    work: Path
    total_bytes: int = 0
    paths: dict[str, Path] = field(default_factory=dict)
    objects: dict[Path, BucketObject] = field(default_factory=dict)
    data_end: dict[Path, int] = field(default_factory=dict)
    fetched: set[tuple[Path, int]] = field(default_factory=set)

    def count(self, nbytes: int) -> None:
        self.total_bytes += nbytes
        if self.total_bytes > MAX_RUN_BYTES:
            raise OvertureLimitError(
                f"The run would download more than {MAX_RUN_BYTES} bytes. The connector stopped."
            )


def _work_root() -> str | None:
    return os.environ.get("SCOUT_OVERTURE_WORK_DIR") or None


# ---------------------------------------------------------------- connector


@register_connector
class OverturePlacesConnector(Connector):
    """Overture places load (subsystem-area-intel.md B1). Monthly release, weekly check."""

    key: ClassVar[str] = CONNECTOR_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = PROVIDER_KEY
    run_kind: ClassVar[str] = "pull"
    max_duration_s: ClassVar[float] = 3 * 3600.0

    #: The Saved Area regions of this run (prepare()).
    _saved: Mapping[str, Region] = {}

    async def prepare(self, conn: Any, ctx: RunContext) -> None:
        cur = await conn.execute(_SAVED_REGIONS_SQL)
        self._saved = saved_regions(await cur.fetchall())

    def plan(self, area: Any, params: Mapping[str, Any]) -> Sequence[Any]:
        LoadRequest.parse(params, self._saved)  # Refuse bad parameters before the first request.
        return [dict(params)]

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        if not isinstance(raw.payload, Mapping):
            raise RejectRecord("The Overture raw record has no JSON object.")
        return normalize_payload(raw.payload, category_config())

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        req = LoadRequest.parse(request if isinstance(request, Mapping) else {}, self._saved)
        config = category_config()
        today = req.today or datetime.now(UTC).date()
        release = req.release or await self._newest_release(ctx, today, req.min_age_days)
        regions = await self._regions_to_load(ctx, req, release)
        if not regions:
            log.info("Overture release %s is loaded already for each region. The run loads nothing.", release)
            return []
        objects = await self._list_files(ctx, release)
        items: list[RawItem] = []
        with tempfile.TemporaryDirectory(prefix="scout-overture-", dir=_work_root()) as tmp:
            dl = _Download(work=Path(tmp))
            await self._fetch_footers(ctx, dl, objects)
            con = await asyncio.to_thread(locked_duckdb, dl.work)
            try:
                for region in regions:
                    items.extend(await self._load_region(ctx, dl, con, region, release, config))
            finally:
                con.close()
        log.info(
            "Overture release %s: %s items for %s regions, %s bytes downloaded.",
            release,
            len(items),
            len(regions),
            dl.total_bytes,
        )
        ctx.mark_complete()
        return items

    # -- steps

    async def _get(self, ctx: RunContext, url: str, **kwargs: Any) -> Any:
        kwargs.setdefault("timeout_s", REQUEST_TIMEOUT_S)
        return await ctx.http.get(url, **kwargs)

    async def _list(self, ctx: RunContext, prefix: str, delimiter: str | None) -> ListPage:
        merged = ListPage()
        token: str | None = None
        for _ in range(MAX_LIST_PAGES):
            params: dict[str, str] = {"list-type": "2", "prefix": prefix}
            if delimiter:
                params["delimiter"] = delimiter
            if token:
                params["continuation-token"] = token
            response = await self._get(ctx, BUCKET_URL, params=params, max_bytes=LIST_MAX_BYTES)
            if response.status_code != 200:
                raise OvertureFormatError(f"The bucket list gave HTTP {response.status_code}.")
            page = parse_list_page(response.content.decode("utf-8", "replace"))
            merged.objects.extend(page.objects)
            merged.prefixes.extend(page.prefixes)
            token = page.next_token
            if token is None:
                return merged
        raise OvertureLimitError(f"The bucket list has more than {MAX_LIST_PAGES} pages.")

    async def _newest_release(self, ctx: RunContext, today: date, min_age_days: int) -> str:
        page = await self._list(ctx, "release/", "/")
        names = [p.removeprefix("release/").rstrip("/") for p in page.prefixes]
        release = choose_release(names, today, min_age_days)
        if release is None:
            raise OvertureFormatError(f"The bucket has no release that is {min_age_days} days old or more.")
        return release

    async def _regions_to_load(self, ctx: RunContext, req: LoadRequest, release: str) -> list[Region]:
        """Return the regions that still need the release. A forced run loads each region."""
        pool = getattr(ctx.http, "pool", None)
        if req.force or pool is None:
            return list(req.regions)
        async with pool.connection() as conn:
            cur = await conn.execute(
                "SELECT region FROM jobs.overture_load WHERE release = %s AND region = ANY(%s)",
                (release, [r.key for r in req.regions]),
            )
            loaded = {row[0] for row in await cur.fetchall()}
        return [r for r in req.regions if r.key not in loaded]

    async def _list_files(self, ctx: RunContext, release: str) -> list[BucketObject]:
        page = await self._list(ctx, PLACES_PREFIX.format(release=release), None)
        objects = [o for o in page.objects if o.key.endswith(".parquet")]
        for obj in objects:
            if not KEY_RE.match(obj.key):
                raise OvertureFormatError("The bucket list has a file key with an unexpected form.")
            if obj.size < 12:
                raise OvertureFormatError("The bucket list has a Parquet file that is too small.")
        if not objects:
            raise OvertureFormatError(f"The release {release} has no places file.")
        if len(objects) > MAX_FILES:
            raise OvertureLimitError(
                f"The release has {len(objects)} places files. The limit is {MAX_FILES}."
            )
        return sorted(objects, key=lambda o: o.key)

    async def _range(
        self, ctx: RunContext, dl: _Download, obj: BucketObject, spec: str, expect: int
    ) -> bytes:
        response = await self._get(
            ctx,
            BUCKET_URL + obj.key,
            headers={"Range": f"bytes={spec}", "If-Match": obj.etag},
            max_bytes=max(expect, 1) + 1024,
        )
        if response.status_code != 206:
            raise OvertureFormatError(f"A Range request gave HTTP {response.status_code}, not 206.")
        body = response.content
        dl.count(len(body))
        rng = _content_range(response.headers)
        if rng is None or rng[2] != obj.size or len(body) != rng[1] - rng[0] + 1 or len(body) != expect:
            raise OvertureFormatError("A Range response has a wrong Content-Range or length.")
        return body

    async def _fetch_footers(self, ctx: RunContext, dl: _Download, objects: Sequence[BucketObject]) -> None:
        for i, obj in enumerate(objects):
            path = dl.work / f"part-{i:03d}.parquet"
            probe = min(FOOTER_PROBE_BYTES, obj.size)
            tail = await self._range(ctx, dl, obj, f"-{probe}", probe)
            length = footer_length(tail)
            need = length + 8
            if need > obj.size - 4:
                raise OvertureFormatError("The Parquet footer is larger than the file.")
            if need > len(tail):
                start = obj.size - need
                more = await self._range(
                    ctx, dl, obj, f"{start}-{obj.size - len(tail) - 1}", need - len(tail)
                )
                tail = more + tail
            with path.open("wb") as handle:
                handle.truncate(obj.size)
                handle.seek(obj.size - len(tail))
                handle.write(tail)
            dl.paths[obj.key] = path
            dl.objects[path] = obj
            dl.data_end[path] = obj.size - need

    async def _load_region(
        self,
        ctx: RunContext,
        dl: _Download,
        con: duckdb.DuckDBPyConnection,
        region: Region,
        release: str,
        config: CategoryConfig,
    ) -> list[RawItem]:
        paths = list(dl.objects)
        groups = await asyncio.to_thread(row_groups_for_box, con, paths, region.box)
        todo: dict[Path, list[tuple[int, int]]] = {}
        for g in groups:
            if not (4 <= g.start < g.end <= dl.data_end[g.path]):
                raise OvertureFormatError("A row group has a byte range outside the data part of the file.")
            if (g.path, g.row_group) not in dl.fetched:
                todo.setdefault(g.path, []).append((g.start, g.end))
                dl.fetched.add((g.path, g.row_group))
        for path, ranges in todo.items():
            obj = dl.objects[path]
            for start, end in merge_ranges(ranges):
                body = await self._range(ctx, dl, obj, f"{start}-{end - 1}", end - start)
                with path.open("r+b") as handle:
                    handle.seek(start)
                    handle.write(body)
        used = sorted({g.path for g in groups})
        rows = await asyncio.to_thread(read_places, con, used, region.box, config)
        items: list[RawItem] = []
        seen: set[str] = set()
        for row in rows:
            gers, lon, lat = row.get("id"), _float(row.get("lon")), _float(row.get("lat"))
            if not isinstance(gers, str) or gers in seen or lon is None or lat is None:
                continue
            if not region.contains(lon, lat):
                continue
            tax_name = row.get("name") if isinstance(row.get("name"), str) else ""
            if (
                config.categorize(
                    row.get("tax_primary"), row.get("tax_hierarchy"), row.get("tax_alternates"), tax_name
                )
                is None
            ):
                continue
            seen.add(gers)
            items.append(raw_item(record_payload(row, release=release, region=region.key)))
        keys = sorted(dl.objects[p].key for p in used)
        items.append(manifest_item(region, release, len(items), keys))
        log.info(
            "Overture region %s: %s row groups, %s records read, %s records kept.",
            region.key,
            len(groups),
            len(rows),
            len(items) - 1,
        )
        return items


SINK = OverturePlaceSink()
register_sink("place", SINK, connector_key=CONNECTOR_KEY)
register_schedule_kind(SCHEDULE_KIND, CONNECTOR_KEY)
