"""RealtyAPI Redfin collector: normalize, area filter, dedupe and price band (work package L5).

Sources: subsystem-listings.md sections 4.3, 5.1, 6.1 to 6.3 and 11 (row L5), PLAN.md section 5
(rules for listings 1 to 5), OWNER-DECISIONS.md (Listings) and research/realtyapi-structure.md.

The connector has the four parts of the framework (scout.ingest):

1. prepare() reads the collection areas, the city and ZIP areas, the stored Redfin ids and the
   enabled search parts from the database. It sends no request.
2. plan() returns the enabled search parts of the run.
3. fetch() sends one search request for each part through the L4 client and scout.egress.
   A full part (nextPage true or 900 rows or more) also gets page 2. The run then is not complete.
   fetch() removes duplicate rows by propertyId. The first row of a property wins.
4. normalize() turns one raw row into one listing candidate. It is pure: it reads only the state
   that prepare() loaded. It sends no request and reads no database.

Rules of normalize():

1. Area filter. A point outside each collection area (collect = true) is skipped with the reason
   "outside_area". The collection areas are Salt Lake County, Lehi and Ada County (PLAN.md section 5, rule 5).
   The city area and the ZIP area come from the polygons, never from the city text (design section 4.3).
2. Price band (OWNER-DECISIONS.md: 225,000 to 1,200,000 USD, both ends in the band).
   - A row with a known price outside the band is skipped with the reason "out_of_band",
     but only when no stored listing has its Redfin id.
   - A stored listing outside the band stays. Its candidate has in_band = false.
   - A row with a hidden or null price is kept with list_price null. The database then sets
     price_known = false. Such a row is in the band. A price of 0 counts as not known (same rule as
     the legacy import).
3. Builder plans. A "FLOOR PLAN" or "Ready to Build" sash, or listing type 5, gives
   is_builder_plan = true and listing_kind "builder_plan". Type 1 is "mls". Type 2 is "fsbo".
   Type 4 and other codes give "other" and a warning.
4. A value outside the range of its column becomes null with a warning. A price outside the int
   range rejects the row. Then no write can fail on a column check.
5. The address key uses the formula of the legacy import (db/migrate_legacy/listings.sql).

A skip and a reject keep the raw record (parse_status "skipped" or "reject" with the reason).
A row that fails the schema check of the page (at most 2 percent of the page) also gets a raw record
when it has a propertyId. normalize() rejects it again, so a reprocess after a model fix can read it.
Its propertyId counts in the part read of the reconcile, so the area count agrees with the source count.
The listing sink of work package L6 (scout.ingest.merge) writes the candidate to core.listing,
core.listing_external_id, core.listing_photo and core.listing_event. This module imports the sink.
finish() reconciles the run after the last item (work package L7, scout.ingest.reconcile): it checks
each collection area, counts the misses and sets off_market.

Snapshot rule (work package L6, subsystem-listings.md section 4.6, rule 2): fetch() gives each raw item a
hash basis. The basis holds only the values that the strict model reads: ids, price, status codes, sashes,
beds, baths, sqft, lot, HOA, open houses, photo URLs, agent, address and coordinates. It holds no day
count and no view count. A row that changes only in such a value thus gives no new raw row.

Error rules (work package L8, scout.ingest.errors): the gate retries, stops and pauses by design section 8.2.
fetch() skips a part with HTTP 400 or 404 (no part read, so the area is not complete). It reports a part
with zero rows that had rows, and a schema failure, to the gate with ctx.http.note_failure().
No text of this module holds a listing value in a log line or an error.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from scout.connectors.models_redfin import (
    DISPLAY_HIDDEN,
    HomeData,
    RedfinSchemaError,
    RowReject,
    SearchRow,
    SearchSchemaFailure,
    amount_to_int,
    parse_row,
    row_property_id,
)
from scout.connectors.realtyapi_redfin_client import (
    PROVIDER_KEY,
    SOURCE_SLUG,
    ApiKey,
    RealtyApiHttpError,
    RealtyApiRedfinClient,
)
from scout.connectors.search_parts import SearchPart, is_full
from scout.core import areas_seed
from scout.ingest import merge as _listing_sink  # noqa: F401 - the import registers the listing sink (L6).
from scout.ingest import reconcile
from scout.ingest.connector import AreaRef, Candidate, Connector, RawItem, RejectRecord, SkipRecord
from scout.ingest.registry import register_connector

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

CONNECTOR_KEY = "realtyapi-redfin"
ID_SCHEME = "redfin"

#: The raw record id prefix of a page that failed the schema check (design section 8.3, rule 5).
#: The full id is "<prefix><part id>:p<page>". The record holds the rows that have no raw record of their own.
SCHEMA_FAILURE_PREFIX = f"{ID_SCHEME}:schema-failure:"

# ------------------------------------------------------------------------------------------ rules

#: The price band of the owner in USD (OWNER-DECISIONS.md, Listings). Both ends are in the band.
PRICE_BAND_MIN = 225_000
PRICE_BAND_MAX = 1_200_000

#: Skip reasons. They go to raw.record.parse_error.
SKIP_OUT_OF_BAND = "out_of_band"
SKIP_OUTSIDE_AREA = "outside_area"

#: Warning codes of this module. A warning never holds a listing value.
WARN_PRICE_ZERO = "price_zero"
WARN_VALUE_RANGE = "value_out_of_range"
WARN_NO_STREET = "no_street_line"
WARN_LOCATION_APPROXIMATE = "location_approximate"
WARN_LISTING_TYPE_OTHER = "listing_type_other"

#: Display text of a row with no street line (research/realtyapi-structure.md section 3.1, item 9).
NO_STREET_TEXT = "Address not shown"

#: Sashes of a builder plan (design section 4.3, research/realtyapi-structure.md section 5.4).
BUILDER_SASH_IDS = frozenset({17, 99})
BUILDER_SASH_NAMES = frozenset({"floor plan", "ready to build"})
LISTING_TYPE_BUILDER = 5
LISTING_KIND_BY_TYPE: Mapping[int, str] = {1: "mls", 2: "fsbo", LISTING_TYPE_BUILDER: "builder_plan"}

#: Property type codes of the search rows (design section 4.3: map only confirmed codes).
#: The check of 2026-11-14 compared the code of 9,441 search rows with the public-records type name
#: of their detail responses (.realtyapi-samples/live-2026-11-14, aggregate counts only):
#:   3 -> Condo/Co-op 751 of 773. 4 -> Multi-Family 127 of 187. 5 -> Multi-Family 6 of 6.
#:   6 -> Single Family 4,275 of 5,332 with a name. 8 -> Vacant Land 258 of 349.
#:   10 -> Mobile/Manufactured 8 of 8. 13 -> Townhouse 879 of 1,383 with a name (395 Condo/Co-op).
#: Codes 1, 2 and 7 had no clear type. They give "other", as each unknown code does.
PROPERTY_TYPE_BY_CODE: Mapping[int, str] = {
    3: "condo",
    4: "multi_family",
    5: "multi_family",
    6: "single_family",
    8: "land",
    10: "manufactured",
    13: "townhouse",
}

#: County text of each collection area. The legacy import writes "Ada" (db/migrate_legacy/listings.sql).
COUNTY_BY_COLLECT_AREA: Mapping[str, str] = {
    "ut-salt-lake-county": "Salt Lake",
    "ut-lehi": "Utah",
    "id-ada-county": "Ada",
}

DEFAULT_TZ = "America/Denver"

# Column ranges (scout/db/migrations/0005_p0_03_listings.sql and the legacy import ranges).
INT_MAX = 2_147_483_647
SMALLINT_MAX = 32_767
BEDS_MAX = 50
BATHS_LIMIT = Decimal(100)  # numeric(3,1): less than 100.
SQFT_MAX = 100_000
LOT_SQFT_MAX = 2_000_000_000
YEAR_MIN, YEAR_MAX = 1700, 2100
HOA_MAX = 100_000

#: A part gets at most this many pages. Page 2 exists only for a full part (design section 5.1, rule 2).
MAX_PAGES = 2

_UNIT_SUFFIX_RE = re.compile(r"(^|\s)(#|apt\.?|unit|ste\.?|suite)\s*([a-z0-9-]+)$", re.I)
_UNIT_PREFIX_RE = re.compile(r"^(?:#|apt\.?|unit|ste\.?|suite)\s*", re.I)
_ZIP_RE = re.compile(r"^\s*(\d{5})(?:-\d{4})?\s*$")
_STATE_RE = re.compile(r"^[A-Za-z]{2}$")


class ConnectorNotPreparedError(RuntimeError):
    """normalize() or plan() ran before prepare() loaded the areas and the search parts."""


# ------------------------------------------------------------------------------------------ price band


def price_in_band(price: int | None) -> bool:
    """Return True if the price is in the band or not known."""
    return price is None or PRICE_BAND_MIN <= price <= PRICE_BAND_MAX


def band_decision(price: int | None, *, stored: bool) -> tuple[bool, str | None]:
    """Return (in_band, skip reason) for one row (PLAN.md section 5, rule 1).

    A new row outside the band gets the skip reason "out_of_band". A stored listing outside the band
    stays with in_band false. A row with no known price is in the band.
    """
    if price_in_band(price):
        return True, None
    if stored:
        return False, None
    return False, SKIP_OUT_OF_BAND


# ------------------------------------------------------------------------------------------ areas

Point = tuple[float, float]  # (longitude, latitude)


class _Ring:
    """One ring of a polygon with a band index of its edges for a fast even-odd test."""

    __slots__ = ("south", "north", "band_h", "bands")

    def __init__(self, points: Sequence[Point]) -> None:
        pts = list(points)
        if len(pts) >= 2 and pts[0] == pts[-1]:
            pts = pts[:-1]
        if len(pts) < 3:
            raise ValueError("A ring needs 3 or more points.")
        ys = [p[1] for p in pts]
        self.south, self.north = min(ys), max(ys)
        count = max(1, min(256, len(pts) // 8))
        span = self.north - self.south
        self.band_h = span / count if span > 0 else 1.0
        self.bands: list[list[tuple[float, float, float, float]]] = [[] for _ in range(count)]
        for i, (xi, yi) in enumerate(pts):
            xj, yj = pts[i - 1]
            if yi == yj:
                continue  # A horizontal edge never changes the count.
            lo, hi = self._band(min(yi, yj)), self._band(max(yi, yj))
            for b in range(lo, hi + 1):
                self.bands[b].append((xi, yi, xj, yj))

    def _band(self, y: float) -> int:
        b = int((y - self.south) / self.band_h)
        return min(max(b, 0), len(self.bands) - 1)

    def crossings(self, x: float, y: float) -> int:
        """Return the count of edges that a ray from the point to the east crosses."""
        if y < self.south or y > self.north:
            return 0
        n = 0
        for xi, yi, xj, yj in self.bands[self._band(y)]:
            if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                n += 1
        return n


def _ring_area(points: Sequence[Point]) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:], strict=False))) / 2.0


@dataclass(eq=False)
class Area:
    """One area polygon of core.area. contains() uses the even-odd rule, so holes are outside."""

    id: int
    slug: str
    name: str
    kind: str
    region: str
    collect: bool
    tz: str
    geometry: Mapping[str, Any] = field(repr=False)
    size: float = field(init=False, repr=False)
    bbox: tuple[float, float, float, float] = field(init=False, repr=False)
    _polygons: list[list[_Ring]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        kind = self.geometry.get("type")
        if kind not in ("Polygon", "MultiPolygon"):
            raise ValueError(f"The area {self.slug} has no Polygon or MultiPolygon geometry.")
        polys = self.geometry["coordinates"] if kind == "MultiPolygon" else [self.geometry["coordinates"]]
        self._polygons = []
        size = 0.0
        xs: list[float] = []
        ys: list[float] = []
        for poly in polys:
            rings = [[(float(p[0]), float(p[1])) for p in ring] for ring in poly]
            if not rings or len(rings[0]) < 4:
                continue
            self._polygons.append([_Ring(ring) for ring in rings if len(ring) >= 4])
            size += _ring_area(rings[0]) - sum(_ring_area(h) for h in rings[1:])
            xs.extend(p[0] for p in rings[0])
            ys.extend(p[1] for p in rings[0])
        if not self._polygons:
            raise ValueError(f"The area {self.slug} has an empty geometry.")
        self.size = size
        self.bbox = (min(xs), min(ys), max(xs), max(ys))

    def contains(self, lon: float, lat: float) -> bool:
        west, south, east, north = self.bbox
        if not (west <= lon <= east and south <= lat <= north):
            return False
        return any(sum(r.crossings(lon, lat) for r in rings) % 2 == 1 for rings in self._polygons)


class AreaIndex:
    """The areas that normalize() needs: collection areas, city and township areas, ZIP areas."""

    CITY_KINDS = frozenset({"city", "township"})
    ZIP_KINDS = frozenset({"zip"})

    def __init__(self, areas: Iterable[Area]) -> None:
        self._all = list(areas)
        self._by_slug = {a.slug: a for a in self._all}
        self.collect_areas = sorted((a for a in self._all if a.collect), key=lambda a: a.slug)
        # The smallest area wins, as in the legacy import (pg_temp.city_area).
        self._cities = sorted((a for a in self._all if a.kind in self.CITY_KINDS), key=lambda a: a.size)
        self._zips = sorted((a for a in self._all if a.kind in self.ZIP_KINDS), key=lambda a: a.size)

    def __len__(self) -> int:
        return len(self._all)

    def by_slug(self, slug: str) -> Area:
        return self._by_slug[slug]

    def collect_area(self, lon: float, lat: float) -> Area | None:
        return next((a for a in self.collect_areas if a.contains(lon, lat)), None)

    def city_area(self, lon: float, lat: float) -> Area | None:
        return next((a for a in self._cities if a.contains(lon, lat)), None)

    def zip_area(self, lon: float, lat: float) -> Area | None:
        return next((a for a in self._zips if a.contains(lon, lat)), None)

    @classmethod
    def from_seed(cls) -> AreaIndex:
        """Build the index from the seed files in scout/data/areas/. The ids are 1, 2, 3 in file order.

        Tests and local checks use this function. A run uses from_db(), which has the real ids.
        """
        _, areas = areas_seed.load()
        return cls(
            Area(i, a.slug, a.name, a.kind, a.region, a.collect, DEFAULT_TZ, a.geometry)
            for i, a in enumerate(areas, start=1)
        )

    @classmethod
    async def from_db(cls, conn: AsyncConnection) -> AreaIndex:
        """Read the areas from core.area. Rule areas are not read."""
        cur = await conn.execute(
            """
            SELECT id, slug, name, kind, region, collect, tz, ST_AsGeoJSON(geom::geometry)::jsonb
              FROM core.area
             WHERE NOT is_rule_area AND (collect OR kind IN ('city', 'township', 'zip'))
             ORDER BY id
            """
        )
        rows = await cur.fetchall()
        return cls(Area(*row) for row in rows)


# ------------------------------------------------------------------------------------------ address


def normalize_unit(text: str | None) -> str | None:
    """Return the unit without a "#", "apt", "unit", "ste" or "suite" prefix, in upper case."""
    if text is None:
        return None
    value = _UNIT_PREFIX_RE.sub("", text.strip()).strip()
    return value.upper() or None


def split_unit(street: str) -> tuple[str, str | None]:
    """Split a unit suffix from a street line. Return (street base, unit or None)."""
    match = _UNIT_SUFFIX_RE.search(street.strip())
    if not match:
        return street.strip(), None
    return street.strip()[: match.start()].strip(), match.group(3).upper()


def address_key(street: str, unit: str | None, zip5: str | None) -> str:
    """Return the address key: street base, unit and ZIP (formula of the legacy import).

    Street base: lower case, only a to z, 0 to 9 and spaces, one space between words.
    """
    base, suffix_unit = split_unit(street)
    base = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", base.lower())).strip()
    unit_text = (unit if unit is not None else suffix_unit) or ""
    return f"{base}|{unit_text.lower()}|{zip5 or ''}"


def zip5(text: str | None) -> str | None:
    if text is None:
        return None
    match = _ZIP_RE.match(text)
    return match.group(1) if match else None


# ------------------------------------------------------------------------------------------ normalize


def _local_date(value: datetime | None, tz: str) -> date | None:
    if value is None:
        return None
    try:
        return value.astimezone(ZoneInfo(tz)).date()
    except ZoneInfoNotFoundError:
        return value.date()  # The source offset is local time for each area of Scout.


def _bounded_int(value: int | None, low: int, high: int, column: str, warnings: list[str]) -> int | None:
    if value is None:
        return None
    if low <= value <= high:
        return value
    warnings.append(f"{WARN_VALUE_RANGE}:{column}")
    return None


def _baths(value: float | None, warnings: list[str]) -> Decimal | None:
    """Return the baths with one decimal place, as numeric(3,1) stores it (half up: 2.75 -> 2.8)."""
    if value is None:
        return None
    if not math.isfinite(value) or value < 0:
        warnings.append(f"{WARN_VALUE_RANGE}:baths")
        return None
    rounded = Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if rounded >= BATHS_LIMIT:
        warnings.append(f"{WARN_VALUE_RANGE}:baths")
        return None
    return rounded


def is_builder_plan(home: HomeData) -> bool:
    """Return True for a builder plan: a builder sash first, then listing type 5 (design section 4.3)."""
    for sash in home.sashes:
        if sash.sash_type_id in BUILDER_SASH_IDS:
            return True
        if sash.sash_type_name and sash.sash_type_name.strip().lower() in BUILDER_SASH_NAMES:
            return True
    return home.listing_metadata.listing_type == LISTING_TYPE_BUILDER


def listing_kind(home: HomeData, warnings: list[str]) -> str:
    if is_builder_plan(home):
        return "builder_plan"
    code = home.listing_metadata.listing_type
    kind = LISTING_KIND_BY_TYPE.get(code)
    if kind is None:
        warnings.append(f"{WARN_LISTING_TYPE_OTHER}:{code}")
        return "other"
    return kind


def property_type(code: int | None) -> str | None:
    if code is None:
        return None
    return PROPERTY_TYPE_BY_CODE.get(code, "other")


def normalize_home(
    home: HomeData,
    *,
    areas: AreaIndex,
    stored_property_ids: Collection[str],
    now: datetime,
    row_warnings: Sequence[str] = (),
) -> dict[str, Any]:
    """Return the listing candidate data of one valid search row.

    Raise SkipRecord for a point outside each collection area or a new row outside the price band.
    Raise RejectRecord for a price outside the int range.
    """
    lon, lat = home.longitude, home.latitude
    collect = areas.collect_area(lon, lat)
    if collect is None:
        raise SkipRecord(SKIP_OUTSIDE_AREA)

    warnings: list[str] = list(row_warnings)
    price = home.list_price
    if price is not None and price > INT_MAX:
        raise RejectRecord("priceInfo.amount: the price is larger than the int column.")
    if price == 0:
        price = None
        warnings.append(WARN_PRICE_ZERO)
    stored = home.property_id in stored_property_ids
    in_band, skip = band_decision(price, stored=stored)
    if skip is not None:
        raise SkipRecord(skip)

    city_area = areas.city_area(lon, lat)
    zip_area = areas.zip_area(lon, lat)

    addr = home.address_info
    street = (addr.formatted_street_line or "").strip()
    if addr.streetline_display_level == DISPLAY_HIDDEN:
        street = ""
    postal = zip5(addr.zip)
    unit = normalize_unit(addr.unit_number)
    if street:
        if unit is None:
            unit = split_unit(street)[1]
        key = address_key(street, unit, postal)
        address_line = street[:200]
    else:
        warnings.append(WARN_NO_STREET)
        key = f"no-street|{home.external_id}"
        address_line = NO_STREET_TEXT

    approximate = addr.centroid.display_level == DISPLAY_HIDDEN
    if approximate:
        warnings.append(WARN_LOCATION_APPROXIMATE)

    status = home.status
    kind = listing_kind(home, warnings)

    open_houses = sorted(
        ((o.open_house_start, o.open_house_end) for o in home.open_houses if o.open_house_start is not None),
        key=lambda pair: pair[0],
    )
    next_open = next((start for start, _ in open_houses if start > now), None)

    photos = home.photos
    hoa = amount_to_int(home.hoa_fee_monthly)

    return {
        "external_id": home.external_id,
        "id_scheme": ID_SCHEME,
        "scheme_external_id": home.property_id,
        "redfin_property_id": home.property_id,
        "listing_ref": home.listing_id,
        "portal_path": home.url if home.url and home.url.startswith("/") else None,
        "mls_number": home.mls_id,
        "address_line": address_line,
        "unit": unit,
        "city": (addr.city or "").strip()[:80] or None,
        "state": addr.state.upper() if addr.state and _STATE_RE.match(addr.state) else None,
        "postal_code": postal,
        "county": COUNTY_BY_COLLECT_AREA.get(collect.slug),
        "address_key": key,
        "lon": lon,
        "lat": lat,
        "location_approximate": approximate,
        "collect_area_id": collect.id,
        "collect_area_slug": collect.slug,
        "city_area_id": city_area.id if city_area else None,
        "zip_area_id": zip_area.id if zip_area else None,
        "status": status.status,
        "status_detail": status.detail,
        "status_code": status.code,
        "list_price": price,
        "price_known": price is not None,
        "in_band": in_band,
        "list_date": _local_date(home.list_date, collect.tz),
        "beds": _bounded_int(home.beds, 0, BEDS_MAX, "beds", warnings),
        "baths": _baths(home.baths, warnings),
        "sqft": _bounded_int(home.sqft, 0, SQFT_MAX, "sqft", warnings),
        "lot_sqft": _bounded_int(home.lot_sqft, 0, LOT_SQFT_MAX, "lot_sqft", warnings),
        "year_built": _bounded_int(home.year_built.value, YEAR_MIN, YEAR_MAX, "year_built", warnings),
        "hoa_fee_monthly": _bounded_int(hoa, 0, HOA_MAX, "hoa_fee_monthly", warnings),
        "property_type": property_type(home.property_type),
        "property_type_code": home.property_type,
        "listing_kind": kind,
        "is_builder_plan": kind == "builder_plan",
        "listing_agent": home.listing_agent,
        "listing_office": home.listing_office,
        "open_house_at": next_open,
        "open_houses": tuple(open_houses),
        "photo_count": min(len(photos), SMALLINT_MAX),
        "photos": photos,
        "sash_names": home.sash_names,
        "warnings": tuple(warnings),
    }


# ------------------------------------------------------------------------------------------ snapshot rule

#: Version of the hash basis. A new version gives one new raw row for each property, one time.
HASH_BASIS_VERSION = 1


def hash_basis(home: HomeData) -> dict[str, Any]:
    """Return the hash basis of one search row (subsystem-listings.md section 4.6, rule 2).

    The strict model reads no day count (daysOnMarket.daysOnMarket, timeOnRedfin) and no view count.
    Its JSON form thus holds only the values that can change a canonical row.
    """
    return {"v": HASH_BASIS_VERSION, "home": home.model_dump(mode="json", by_alias=True)}


# ------------------------------------------------------------------------------------------ connector


@dataclass
class RunStats:
    """Counts of one run. Work package L7 reads them for the reconcile checks. They hold no listing value."""

    rows: int = 0
    unique_rows: int = 0
    duplicates: int = 0
    pages: int = 0
    part_rows: dict[int, int] = field(default_factory=dict)
    full_parts: set[int] = field(default_factory=set)
    parts_done: int = 0
    rejects_on_pages: int = 0
    #: Rows that failed the schema check of the page. Each one with a propertyId gets a raw record.
    reject_rows: int = 0
    skipped: Counter[str] = field(default_factory=Counter)
    warnings: Counter[str] = field(default_factory=Counter)
    #: One read for each part: ids and counts for the reconcile of work package L7.
    part_reads: dict[int, reconcile.PartRead] = field(default_factory=dict)
    #: Parts with an HTTP 400 or 404 response (work package L8). They have no part read.
    #: Thus their area is not complete.
    bad_request_parts: set[int] = field(default_factory=set)
    #: Parts with zero rows that had rows in the last complete run (work package L8).
    #: Each counts as a failure.
    empty_parts: set[int] = field(default_factory=set)


def _source_order(rows: Sequence[SearchRow], rejects: Sequence[RowReject]) -> Iterable[SearchRow | RowReject]:
    """Return the valid rows and the reject rows of one page in the order of searchResults.

    parse_search() puts each element of searchResults in rows or in rejects. A reject keeps its index.
    """
    at = {r.index: r for r in rejects}
    valid = iter(rows)
    for index in range(len(rows) + len(rejects)):
        reject = at.get(index)
        yield reject if reject is not None else next(valid)


async def _note_failure(ctx: RunContext, reason_code: str, detail: Mapping[str, Any]) -> None:
    """Report a failure in a valid response to the error rules of the gate (work package L8)."""
    note = getattr(ctx.http, "note_failure", None)
    if note is not None:
        await note(reason_code, detail)


@register_connector
class RealtyApiRedfinConnector(Connector):
    """The listing collector of RealtyAPI Redfin (design section 6.1)."""

    key = CONNECTOR_KEY
    source_slug = SOURCE_SLUG
    provider_key = PROVIDER_KEY
    run_kind = "pull"

    def __init__(
        self,
        *,
        api_key: ApiKey | None = None,
        areas: AreaIndex | None = None,
        stored_property_ids: Collection[str] | None = None,
        parts: Sequence[SearchPart] | None = None,
        now: datetime | None = None,
    ) -> None:
        """Give the arguments only in tests. In a run, prepare() reads each value from the database."""
        self._api_key = api_key
        self._areas = areas
        self._stored: Collection[str] = stored_property_ids if stored_property_ids is not None else set()
        self._parts = list(parts) if parts is not None else None
        self._now = now
        self._planned = 0
        self.planned_parts: list[SearchPart] = []
        self._seen: set[str] = set()
        #: The propertyIds of the run that have only a raw item of a reject row.
        self._rejected: set[str] = set()
        self.stats = RunStats()
        #: The reconcile result of the last pull run (work package L7). None before finish().
        self.reconcile: reconcile.ReconcileResult | None = None
        #: The schema failure of the run. fetch() sets it after it returns the raw items of the bad page.
        #: Each later call of fetch(), normalize() or finish() raises it, so the run writes no canonical row.
        self._schema_failure: SearchSchemaFailure | None = None

    # -- framework parts

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Read the areas, the stored Redfin ids and the enabled search parts. Send no request."""
        self._areas = await AreaIndex.from_db(conn)
        if not self._areas.collect_areas:
            raise ConnectorNotPreparedError("core.area has no collection area. Load the area seed first.")
        cur = await conn.execute(
            "SELECT external_id FROM core.listing_external_id WHERE scheme = %s", (ID_SCHEME,)
        )
        self._stored = frozenset(str(row[0]) for row in await cur.fetchall())
        cur = await conn.execute(
            """
            SELECT id, provider_key, area_id, kind, query, last_rows, enabled, label
              FROM jobs.search_part
             WHERE provider_key = %s AND enabled
             ORDER BY area_id, label, id
            """,
            (PROVIDER_KEY,),
        )
        names = ("id", "provider_key", "area_id", "kind", "query", "last_rows", "enabled", "label")
        self._parts = [
            SearchPart.from_row(dict(zip(names, row, strict=True))) for row in await cur.fetchall()
        ]
        cur = await conn.execute("SELECT now()")
        row = await cur.fetchone()
        self._now = row[0] if row else datetime.now(UTC)
        self._seen = set()
        self._rejected = set()
        self._planned = 0
        self.planned_parts = []
        self.stats = RunStats()
        self.reconcile = None
        self._schema_failure = None
        log.info(
            "Run %s: %s areas, %s collection areas, %s stored Redfin ids, %s enabled search parts.",
            ctx.run_id,
            len(self._areas),
            len(self._areas.collect_areas),
            len(self._stored),
            len(self._parts),
        )

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[SearchPart]:
        """Return the enabled parts. A run with an area reads only the parts of that collection area.

        The parameter "part_ids" limits the run to the named parts.
        """
        if self._parts is None:
            raise ConnectorNotPreparedError(
                "The connector has no search parts. The framework calls prepare()."
            )
        parts = [p for p in self._parts if p.enabled and p.provider_key == PROVIDER_KEY]
        if area is not None:
            parts = [p for p in parts if p.area_id == area.id]
        wanted = params.get("part_ids")
        if wanted is not None:
            ids = {int(i) for i in wanted}
            parts = [p for p in parts if p.id in ids]
        self._planned = len(parts)
        self.planned_parts = list(parts)
        return parts

    async def fetch(self, ctx: RunContext, request: SearchPart) -> list[RawItem]:
        """Send the search of one part. Return one raw item for each new propertyId of the run.

        Call ctx.mark_complete() after the last part when no part was full.

        A page that fails the schema check does not raise at once. fetch() returns the raw items of the
        page, so the runner commits them. The next call of fetch(), normalize() or finish() then raises
        SearchSchemaFailure and the run stops with no canonical row (design section 8.3, rule 5).
        """
        if self._schema_failure is not None:
            raise self._schema_failure
        part = request
        client = RealtyApiRedfinClient(ctx.http, self._key())
        items: list[RawItem] = []
        rows = 0
        source_rows = 0
        part_ids: list[str] = []
        # The ids of the schema rejects of the part. The reconcile (L7) counts no miss for them.
        reject_ids: list[str] = []
        pages = 0
        for page_no in range(1, MAX_PAGES + 1):
            try:
                result = await client.search(part, page_no)
            except SearchSchemaFailure as exc:
                # Design section 8.3, rule 5: alert at once. The run then stops and writes no canonical row.
                await _note_failure(ctx, "schema_failure", {"part_id": part.id, "page": page_no})
                # Keep the raw response of the paid request. The runner commits the returned items.
                items.extend(self._failure_items(part, page_no, exc))
                if not items:
                    raise
                self._schema_failure = exc
                log.error(
                    "Search part %s (%s) page %s failed the schema check. The run keeps %s raw items "
                    "and then stops.",
                    part.id,
                    part.label,
                    page_no,
                    len(items),
                )
                return items
            except RealtyApiHttpError as exc:
                if exc.category != "bad_request":
                    raise
                # Design section 8.2: no retry. The gate recorded the parameters and stops the run at 5.
                # The part gets no part read, so its area is not complete and counts no miss.
                self.stats.bad_request_parts.add(part.id)
                log.warning(
                    "Search part %s (%s) page %s returned HTTP %s. The run skips the part.",
                    part.id,
                    part.label,
                    page_no,
                    exc.status_code,
                )
                return items
            if page_no == 1 and result.row_count == 0 and (part.last_rows or 0) > 0:
                # Design section 8.2: zero rows for a part that had rows counts as an error.
                # The reconcile (L7) sees the count change, so no listing changes.
                self.stats.empty_parts.add(part.id)
                await _note_failure(ctx, "empty_part", {"part_id": part.id, "last_rows": part.last_rows})
            self.stats.pages += 1
            pages += 1
            source_rows += result.row_count
            self.stats.rejects_on_pages += len(result.rejects)
            for code, count in result.warnings.items():
                self.stats.warnings[f"page:{code}"] += count
            rows += len(result.rows)
            for entry in _source_order(result.rows, result.rejects):
                if isinstance(entry, RowReject):
                    item = self._reject_item(entry)
                    # Only a row with a raw record counts as seen. A row with no id makes count_mismatch (L7).
                    if entry.property_id is not None and entry.payload is not None:
                        part_ids.append(entry.property_id)
                        reject_ids.append(entry.property_id)
                else:
                    item = self._row_item(entry)
                    part_ids.append(entry.home.property_id)
                if item is not None:
                    items.append(item)
            if not is_full(result.row_count, result.next_page):
                break
            self.stats.full_parts.add(part.id)
        self.stats.part_rows[part.id] = self.stats.part_rows.get(part.id, 0) + rows
        self.stats.part_reads[part.id] = reconcile.PartRead(
            part_id=part.id,
            area_id=part.area_id,
            source_rows=source_rows,
            property_ids=tuple(part_ids),
            full=part.id in self.stats.full_parts,
            pages=pages,
            reject_ids=tuple(reject_ids),
        )
        self.stats.parts_done += 1
        if part.id in self.stats.full_parts:
            log.warning(
                "Search part %s (%s) is full. The run reads no further page and is not complete. "
                "Split the part before the next run.",
                part.id,
                part.label,
            )
        if self.stats.parts_done >= self._planned and not self.stats.full_parts:
            ctx.mark_complete()
        return items

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        """Return one listing candidate, or raise SkipRecord or RejectRecord (see the module rules)."""
        if self._schema_failure is not None:
            raise self._schema_failure
        if raw.external_id.startswith(SCHEMA_FAILURE_PREFIX):
            raise RejectRecord("schema_failure_page: the record holds a page that failed the schema check.")
        if self._areas is None or not self._areas.collect_areas:
            raise ConnectorNotPreparedError("The connector has no areas. The framework calls prepare().")
        if not isinstance(raw.payload, Mapping):
            raise RejectRecord("homeData: the payload is not a JSON object.")
        try:
            row = parse_row({"homeData": raw.payload})
        except RedfinSchemaError as exc:
            raise RejectRecord(str(exc)) from None
        if row.external_id != raw.external_id:
            raise RejectRecord("propertyId: the payload id differs from the raw record id.")
        try:
            data = normalize_home(
                row.home,
                areas=self._areas,
                stored_property_ids=self._stored,
                now=self._now or datetime.now(UTC),
                row_warnings=row.warnings,
            )
        except SkipRecord as exc:
            self.stats.skipped[exc.reason] += 1
            raise
        for warning in data["warnings"]:
            self.stats.warnings[warning.split(":", 1)[0]] += 1
        return [Candidate("listing", data)]

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Reconcile the run (work package L7, scout.ingest.reconcile). Send no request."""
        if self._schema_failure is not None:
            raise self._schema_failure
        self.reconcile = await reconcile.reconcile_run(
            conn,
            ctx,
            id_scheme=ID_SCHEME,
            raw_prefix=f"{ID_SCHEME}:",
            area_ids={p.area_id for p in self.planned_parts},
            reads=self.stats.part_reads.values(),
        )

    # -- helpers

    def _row_item(self, row: SearchRow) -> RawItem | None:
        """Return the raw item of one valid row. Return None for a duplicate propertyId of the run.

        A valid row replaces an earlier reject of the same propertyId. The runner then stores a new
        raw record version, and normalize() reads the valid row.
        """
        self.stats.rows += 1
        pid = row.home.property_id
        if pid in self._seen and pid not in self._rejected:
            self.stats.duplicates += 1
            return None
        if pid in self._rejected:
            self._rejected.discard(pid)
            self.stats.duplicates += 1
        else:
            self._seen.add(pid)
            self.stats.unique_rows += 1
        return RawItem(
            external_id=row.external_id, payload=dict(row.payload), hash_basis=hash_basis(row.home)
        )

    def _reject_item(self, reject: RowReject) -> RawItem | None:
        """Return the raw item of one row that failed the schema check of the page.

        The runner stores the row as a raw record. normalize() then raises RejectRecord, and the
        record gets parse_status "reject". A reprocess after a model fix can read the row again.
        A row with no valid propertyId or no homeData object gives no raw item.
        Return None for a propertyId that the run already saw.
        """
        self.stats.reject_rows += 1
        pid = reject.property_id
        if pid is None or reject.payload is None:
            return None
        if pid in self._seen:
            self.stats.duplicates += 1
            return None
        self._seen.add(pid)
        self._rejected.add(pid)
        self.stats.unique_rows += 1
        # The model did not read the row, so no hash basis exists. The hash uses the full payload.
        return RawItem(external_id=f"{ID_SCHEME}:{pid}", payload=dict(reject.payload))

    def _failure_items(self, part: SearchPart, page_no: int, exc: SearchSchemaFailure) -> list[RawItem]:
        """Return the raw items that keep the response of a page that failed the schema check.

        Each row with a propertyId and a homeData object gives one raw item with the id of its listing.
        A reprocess after a model fix can read it. A valid row keeps its hash basis.
        The run stores no second raw item for a propertyId that it already saw.
        One page record keeps the envelope and each other row. It also keeps a response with no row list.
        """
        raw = exc.raw
        results = raw.get("searchResults") if isinstance(raw, Mapping) else None
        items: list[RawItem] = []
        rest: list[Any] = []
        for row in results if isinstance(results, list) else ():
            home = row.get("homeData") if isinstance(row, Mapping) else None
            pid = row_property_id(row)
            if pid is None or not isinstance(home, Mapping):
                rest.append(row)
                continue
            if pid in self._seen:
                continue
            self._seen.add(pid)
            try:
                basis: Any = hash_basis(parse_row(row).home)
            except RedfinSchemaError:
                # The model cannot read the row, so no hash basis exists. The hash uses the full payload.
                basis = None
            items.append(RawItem(external_id=f"{ID_SCHEME}:{pid}", payload=dict(home), hash_basis=basis))
        if isinstance(results, list) and not rest:
            return items
        response: Any = raw
        if isinstance(raw, Mapping) and isinstance(results, list):
            response = {**raw, "searchResults": rest}
        payload = {"part_id": part.id, "page": page_no, "reason": str(exc), "response": response}
        items.append(RawItem(external_id=f"{SCHEMA_FAILURE_PREFIX}{part.id}:p{page_no}", payload=payload))
        return items

    def _key(self) -> ApiKey:
        if self._api_key is None:
            self._api_key = ApiKey.from_env()
        return self._api_key
