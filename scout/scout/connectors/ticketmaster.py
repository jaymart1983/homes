"""Ticketmaster Discovery API events (work package EVT-01).

Sources: proposal-data-first.md section 7.3, research/events.md sections 4 and 9 and Verification,
PLAN.md section 5 (row "Ticketmaster Discovery") and row EVT-01, judge must_fix (cost-safety).

What the connector does (daily schedule events.ticketmaster):
1. It sends one query for each region and each month window: Salt Lake County with Lehi, and Ada County.
   Each query uses geoPoint (a geohash) and a radius. The radius covers the full collection polygons.
   Paging: 200 events for each page. The API returns 1,000 events or fewer for one query
   (size * page < 1000). A window with more events is split in two halves (two times or fewer).
2. normalize() makes one event candidate for each event. It is a pure function.
3. The event sink (scout/ingest/event_match.py) keeps only an event with a venue point inside a
   collection polygon. Example: an event in Nampa gives no row.

Limits and terms (judge must_fix, cost-safety):
- 120 calls or fewer each day. The code counts the calls of the day in the ledger before each call.
  The provider row has daily_request_budget 120. At the limit the run stops and keeps the data so far.
- The Ticketmaster terms permit storage only for reasonable periods. The source row has storage_rule
  expire and retention_days 30. The job events.purge deletes the content 30 days after the event end.
- The terms let Ticketmaster limit an app with many calls that no direct user action causes.
  The source row records this clause. The daily sync stays at 2.4 percent of the default quota or less.
- An HTTP 403 or 429 response starts the stop rule: the provider pauses for 24 hours. No retry.

The key: a file secret of the worker. The connector reads it at run time, never at import:
SCOUT_TICKETMASTER_KEY, or the file in SCOUT_TICKETMASTER_KEY_FILE (default /run/secrets/ticketmaster_key).
No log line and no error text holds the key or a URL with the key.
"""

from __future__ import annotations

import calendar
import logging
import math
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from scout.connectors.events_common import DailyLimitReached, check_daily_limit, extend_pause
from scout.egress.http import EgressNetworkError
from scout.ingest import event_match
from scout.ingest.connector import Candidate, Connector, RawItem, RejectRecord, TransientError
from scout.ingest.context import RunContext
from scout.ingest.event_match import EventFacts, event_candidate
from scout.ingest.provider_state import ProviderBlocked
from scout.ingest.registry import register_connector
from scout.ingest.sinks import register_sink
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

CONNECTOR_KEY = "ticketmaster"
SOURCE_SLUG = "ticketmaster"
PROVIDER_KEY = "ticketmaster"
SCHEDULE_KIND = "events.ticketmaster"
EVENTS_URL = "https://app.ticketmaster.com/discovery/v2/events.json"

#: Code limit of calls each day (judge must_fix). A setting can lower it only.
DAILY_LIMIT = 120
PAGE_SIZE = 200
#: Deep paging limit of the API: size * page < 1000.
MAX_ITEMS_PER_QUERY = 1000
MAX_SPLIT_DEPTH = 2
DEFAULT_MONTHS = 6
MAX_MONTHS = 12
HTTP_TIMEOUT_S = 60.0
MAX_RESPONSE_BYTES = 16 * 1024 * 1024

DEFAULT_KEY_FILE = "/run/secrets/ticketmaster_key"
KEY_ENV = "SCOUT_TICKETMASTER_KEY"
KEY_FILE_ENV = "SCOUT_TICKETMASTER_KEY_FILE"
# A key is printable ASCII with no space. This also stops a CR or LF in the query.
_KEY_RE = re.compile(r"^[0-9A-Za-z._-]{8,128}$")
_PARKING = re.compile(r"\bparking\b", re.IGNORECASE)


@dataclass(frozen=True)
class QueryRegion:
    """One query circle. The unit tests prove that the circle covers its collection polygons."""

    key: str
    lat: float
    lon: float
    radius_miles: int
    tz: str
    area_slugs: tuple[str, ...]


REGIONS: tuple[QueryRegion, ...] = (
    QueryRegion("utah", 40.62, -111.92, 30, "America/Denver", ("ut-salt-lake-county", "ut-lehi")),
    QueryRegion("boise", 43.45, -116.24, 35, "America/Boise", ("id-ada-county",)),
)

# Owner, 2026-11-18: a Saved Area that added a collection area (scout.core.area_coverage, kind custom) gets a
# query circle too: the centre and the radius of its box. A circle inside a fixed circle needs no query.
# Each circle adds one query for each month window (DEFAULT_MONTHS a day). MAX_SAVED_CIRCLES keeps the run
# far below DAILY_LIMIT, with room for the pages and the splits of the fixed circles.
MAX_SAVED_CIRCLES = 6
MAX_SAVED_RADIUS_MILES = 50
_MILES_PER_DEG_LAT = 69.05

_SAVED_AREAS_SQL = """
SELECT a.slug, a.region, ST_XMin(b), ST_YMin(b), ST_XMax(b), ST_YMax(b)
  FROM core.area a CROSS JOIN LATERAL (SELECT ST_Envelope(a.geom::geometry) AS b) x
 WHERE a.kind = 'custom' AND a.collect AND NOT a.is_rule_area AND a.hidden_at IS NULL
 ORDER BY a.id
"""


def _miles(lat0: float, lon0: float, lat1: float, lon1: float) -> float:
    k = math.cos(math.radians((lat0 + lat1) / 2))
    return math.hypot((lat1 - lat0) * _MILES_PER_DEG_LAT, (lon1 - lon0) * _MILES_PER_DEG_LAT * k)


def saved_regions(rows: Iterable[Sequence[Any]]) -> tuple[QueryRegion, ...]:
    """Return the query circles of the Saved Area areas. rows: (slug, region, west, south, east, north)."""
    out: list[QueryRegion] = []
    for slug, region, w, s, e, n in rows:
        lat, lon = (float(s) + float(n)) / 2, (float(w) + float(e)) / 2
        radius = math.ceil(_miles(lat, lon, float(n), float(e)) + 0.5)
        if radius > MAX_SAVED_RADIUS_MILES:
            continue
        if any(_miles(lat, lon, r.lat, r.lon) + radius <= r.radius_miles for r in REGIONS):
            continue
        boise = region == "boise"
        out.append(
            QueryRegion(
                f"saved-{'boise' if boise else 'utah'}-{len(out) + 1}",
                round(lat, 5),
                round(lon, 5),
                radius,
                "America/Boise" if boise else "America/Denver",
                (str(slug),),
            )
        )
        if len(out) >= MAX_SAVED_CIRCLES:
            break
    return tuple(out)


# ------------------------------------------------------------------ key


class TicketmasterKeyError(RuntimeError):
    """The key is missing or not valid. The connector sends no request."""


class TicketmasterKey:
    """The API key. repr() and str() never show the value."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        value = value.strip()
        if not _KEY_RE.match(value):
            raise TicketmasterKeyError(
                "The Ticketmaster key has a bad form. Write the key only, on one line."
            )
        self._value = value

    @property
    def value(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "TicketmasterKey(<hidden>)"

    __str__ = __repr__

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> TicketmasterKey:
        """Read the key from SCOUT_TICKETMASTER_KEY, or from the file in SCOUT_TICKETMASTER_KEY_FILE.

        The error text gives the variable name or the file path only. It never gives a value.
        """
        env = os.environ if env is None else env
        value = env.get(KEY_ENV)
        if value and value.strip():
            return cls(value)
        path = env.get(KEY_FILE_ENV) or DEFAULT_KEY_FILE
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError as exc:
            raise TicketmasterKeyError(
                f"Cannot read the Ticketmaster key file {path}: {exc.strerror}. "
                f"Set {KEY_ENV} or {KEY_FILE_ENV}. The runbook events.md gives the steps."
            ) from None
        if not text.strip():
            raise TicketmasterKeyError(
                f"The Ticketmaster key file {path} is empty. The runbook events.md gives the steps."
            )
        return cls(text)


# ------------------------------------------------------------------ plan

_BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz"


def geohash(lat: float, lon: float, precision: int = 7) -> str:
    """Return the geohash of a point (the geoPoint value of the API)."""
    lat_lo, lat_hi, lon_lo, lon_hi = -90.0, 90.0, -180.0, 180.0
    bits, bit, even, out = 0, 0, True, []
    while len(out) < precision:
        if even:
            mid = (lon_lo + lon_hi) / 2
            if lon >= mid:
                bits, lon_lo = (bits << 1) | 1, mid
            else:
                bits, lon_hi = bits << 1, mid
        else:
            mid = (lat_lo + lat_hi) / 2
            if lat >= mid:
                bits, lat_lo = (bits << 1) | 1, mid
            else:
                bits, lat_hi = bits << 1, mid
        even = not even
        bit += 1
        if bit == 5:
            out.append(_BASE32[bits])
            bits, bit = 0, 0
    return "".join(out)


def _add_months(day: date, months: int) -> date:
    month = day.month - 1 + months
    year = day.year + month // 12
    month = month % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


@dataclass(frozen=True)
class TmQuery:
    """One query: a region and a time window [start, end) in UTC."""

    region: QueryRegion
    start: datetime
    end: datetime
    last: bool = False
    depth: int = 0

    @property
    def key(self) -> str:
        return f"{self.region.key}:{self.start:%Y-%m-%d}"

    def halves(self) -> tuple[TmQuery, TmQuery]:
        mid = self.start + (self.end - self.start) / 2
        mid = mid.replace(minute=0, second=0, microsecond=0)
        return (
            TmQuery(self.region, self.start, mid, False, self.depth + 1),
            TmQuery(self.region, mid, self.end, False, self.depth + 1),
        )

    def can_split(self) -> bool:
        return self.depth < MAX_SPLIT_DEPTH and self.end - self.start > timedelta(days=2)


def plan_queries(
    now: datetime, months: int = DEFAULT_MONTHS, extra: Sequence[QueryRegion] = ()
) -> list[TmQuery]:
    """Return one query for each region (extra: the Saved Area circles) and each month window."""
    months = max(1, min(MAX_MONTHS, int(months)))
    start = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    first = start.date().replace(day=1)
    queries: list[TmQuery] = []
    for region in (*REGIONS, *extra):
        for k in range(months):
            lo = datetime.combine(_add_months(first, k), time(0), UTC)
            hi = datetime.combine(_add_months(first, k + 1), time(0), UTC)
            queries.append(TmQuery(region, max(lo, start), hi))
    if queries:
        queries[-1] = TmQuery(queries[-1].region, queries[-1].start, queries[-1].end, True)
    return queries


def query_params(query: TmQuery, key: TicketmasterKey, page: int) -> list[tuple[str, str]]:
    return [
        ("apikey", key.value),
        ("geoPoint", geohash(query.region.lat, query.region.lon)),
        ("radius", str(query.region.radius_miles)),
        ("unit", "miles"),
        ("startDateTime", query.start.strftime("%Y-%m-%dT%H:%M:%SZ")),
        ("endDateTime", query.end.strftime("%Y-%m-%dT%H:%M:%SZ")),
        ("size", str(PAGE_SIZE)),
        ("page", str(page)),
        ("sort", "date,asc"),
    ]


# ------------------------------------------------------------------ normalize

_SEGMENT_CATEGORY: Mapping[str, str] = {
    "music": "music",
    "sports": "sports",
    "arts & theatre": "theatre",
    "family": "family",
    "film": "arts",
    "miscellaneous": "other",
}
_GENRE_CATEGORY: Mapping[str, str] = {
    "fine art": "arts",
    "fairs & festivals": "festival",
    "community/civic": "community",
    "children's theatre": "family",
}
_STATUS: Mapping[str, str] = {"cancelled": "cancelled", "canceled": "cancelled", "postponed": "postponed"}


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:limit] or None


def _https(value: Any) -> str | None:
    if isinstance(value, str) and value.startswith("https://") and len(value) <= 2000 and " " not in value:
        return value
    return None


def _pick_image(images: Any) -> str | None:
    if not isinstance(images, list):
        return None
    best: tuple[int, str] | None = None
    for img in images:
        if not isinstance(img, Mapping):
            continue
        url = _https(img.get("url"))
        if url is None:
            continue
        width = img.get("width") if isinstance(img.get("width"), int) else 0
        score = (1000 if img.get("ratio") == "16_9" else 0) + min(width, 999) if width >= 300 else width
        if best is None or score > best[0]:
            best = (score, url)
    return None if best is None else best[1]


def trim_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """Return the fields of one API event that the store keeps. Other fields stay out."""
    venues = (event.get("_embedded") or {}).get("venues") or []
    venue = venues[0] if venues and isinstance(venues[0], Mapping) else {}
    classes = event.get("classifications") or []
    first = classes[0] if classes and isinstance(classes[0], Mapping) else {}
    return {
        "id": event.get("id"),
        "name": event.get("name"),
        "url": event.get("url"),
        "test": bool(event.get("test")),
        "info": event.get("info"),
        "dates": event.get("dates") or {},
        "segment": (first.get("segment") or {}).get("name"),
        "genre": (first.get("genre") or {}).get("name"),
        "image": _pick_image(event.get("images")),
        "venue": {
            "id": venue.get("id"),
            "name": venue.get("name"),
            "timezone": venue.get("timezone"),
            "address": (venue.get("address") or {}).get("line1"),
            "city": (venue.get("city") or {}).get("name"),
            "state": (venue.get("state") or {}).get("stateCode"),
            "postal_code": venue.get("postalCode"),
            "lat": (venue.get("location") or {}).get("latitude"),
            "lon": (venue.get("location") or {}).get("longitude"),
        },
    }


def _zone(name: Any, fallback: str) -> str:
    if isinstance(name, str):
        try:
            ZoneInfo(name)
            return name
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return fallback


def _float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math_finite(number) else None


def math_finite(number: float) -> bool:
    return number == number and abs(number) != float("inf")


def _parse_when(part: Mapping[str, Any], tz: str) -> tuple[datetime, date, bool] | None:
    """Return (start, local date, all day) of a dates.start or dates.end object."""
    local_date = part.get("localDate")
    try:
        day = date.fromisoformat(local_date) if isinstance(local_date, str) else None
    except ValueError:
        day = None
    no_time = bool(part.get("noSpecificTime") or part.get("timeTBA") or part.get("dateTBA"))
    stamp = part.get("dateTime")
    zone = ZoneInfo(tz)
    if isinstance(stamp, str) and not no_time:
        try:
            moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            moment = None
        if moment is not None and moment.tzinfo is not None:
            return moment, day or moment.astimezone(zone).date(), False
    if day is None:
        return None
    local_time = part.get("localTime")
    if isinstance(local_time, str) and not no_time:
        try:
            clock = time.fromisoformat(local_time)
        except ValueError:
            clock = None
        if clock is not None:
            return datetime.combine(day, clock, zone), day, False
    return datetime.combine(day, time(0), zone), day, True


def normalize_event(raw: RawItem, region_tz: str = "America/Denver") -> list[Candidate]:
    """Return the event candidate of one stored API event. Raise RejectRecord for a bad record."""
    p = raw.payload if isinstance(raw.payload, Mapping) else None
    if p is None or not p.get("id"):
        raise RejectRecord("The Ticketmaster record has no event id.")
    title = _text(p.get("name"), event_match.MAX_TITLE)
    if not title:
        raise RejectRecord("The Ticketmaster event has no name.")
    if p.get("test") or _PARKING.search(title):
        return []
    venue = p.get("venue") if isinstance(p.get("venue"), Mapping) else {}
    dates = p.get("dates") if isinstance(p.get("dates"), Mapping) else {}
    tz = _zone(dates.get("timezone") or venue.get("timezone"), region_tz)
    start = _parse_when(dates.get("start") or {}, tz)
    if start is None:
        raise RejectRecord("The Ticketmaster event has no start date.")
    starts_at, local_date, all_day = start
    ends_at = None
    if isinstance(dates.get("end"), Mapping):
        end = _parse_when(dates["end"], tz)
        if end is not None and end[0] >= starts_at and not end[2]:
            ends_at = end[0]
    status = _STATUS.get(str((dates.get("status") or {}).get("code") or "").lower(), "scheduled")
    genre = str(p.get("genre") or "").lower()
    category = _GENRE_CATEGORY.get(genre) or _SEGMENT_CATEGORY.get(
        str(p.get("segment") or "").lower(), "other"
    )
    lat, lon = _float(venue.get("lat")), _float(venue.get("lon"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        lat = lon = None
    url = _https(p.get("url"))
    state = _text(venue.get("state"), 2)
    try:
        facts = EventFacts(
            title=title,
            starts_at=starts_at,
            ends_at=ends_at,
            tz=tz,
            local_date=local_date,
            all_day=all_day,
            status=status,
            category=category,
            url=url,
            ticket_urls=(url,) if url else (),
            image_url=_https(p.get("image")),
            description=_text(p.get("info"), event_match.MAX_DESCRIPTION),
            lat=lat,
            lon=lon,
            venue_name=_text(venue.get("name"), 200),
            venue_key=f"tm:{venue['id']}" if isinstance(venue.get("id"), str) and venue.get("id") else None,
            address_line=_text(venue.get("address"), 200),
            city=_text(venue.get("city"), 100),
            state=state.upper() if state and len(state) == 2 else None,
            postal_code=_text(venue.get("postal_code"), 10),
        )
    except ValueError as exc:
        raise RejectRecord(f"The Ticketmaster event is not valid: {exc}") from exc
    if facts.lat is None and facts.address_for_geocoder is None:
        raise RejectRecord("The Ticketmaster event has no venue point and no venue address.")
    candidate = event_candidate(facts)
    return [Candidate(entity_type="event", data={**candidate.data, "external_id": raw.external_id})]


# ------------------------------------------------------------------ connector


class _StopPaging(Exception):
    """The daily limit stops the run after one or more requests. The run keeps the data so far."""


@register_connector
class TicketmasterConnector(Connector):
    """Daily Ticketmaster event pull for Salt Lake County with Lehi, and Ada County."""

    key: ClassVar[str] = CONNECTOR_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = PROVIDER_KEY
    max_duration_s: ClassVar[float] = 3600.0

    def __init__(self) -> None:
        self._key: TicketmasterKey | None = None
        self._sent = 0
        self._stopped = False
        self._incomplete = False

    #: The query circles of the Saved Areas of this run (prepare()).
    _saved: tuple[QueryRegion, ...] = ()

    async def prepare(self, conn: Any, ctx: RunContext) -> None:
        cur = await conn.execute(_SAVED_AREAS_SQL)
        self._saved = saved_regions(await cur.fetchall())

    def plan(self, area: Any, params: Mapping[str, Any]) -> Sequence[Any]:
        return plan_queries(datetime.now(UTC), int(params.get("months", DEFAULT_MONTHS)), self._saved)

    async def _page(self, ctx: RunContext, query: TmQuery, page: int) -> Mapping[str, Any]:
        if self._key is None:
            self._key = TicketmasterKey.from_env()
        try:
            await check_daily_limit(ctx.http.pool, PROVIDER_KEY, DAILY_LIMIT)
        except DailyLimitReached:
            if self._sent == 0:
                raise
            raise _StopPaging() from None
        try:
            response = await ctx.http.get(
                EVENTS_URL,
                params=query_params(query, self._key, page),
                headers={"Accept": "application/json"},
                timeout_s=HTTP_TIMEOUT_S,
                max_bytes=MAX_RESPONSE_BYTES,
            )
        except ProviderBlocked:
            await extend_pause(ctx.http.pool, PROVIDER_KEY)
            raise
        except EgressNetworkError as exc:
            raise TransientError(
                f"The Ticketmaster query {query.key} failed ({type(exc).__name__}). "
                "The run kept no partial data."
            ) from exc
        self._sent += 1
        if response.status_code == 401:
            raise TicketmasterKeyError("Ticketmaster refused the key (HTTP 401). Check the key file.")
        if response.status_code >= 500:
            raise TransientError(
                f"Ticketmaster answered HTTP {response.status_code} to the query {query.key}."
            )
        if response.status_code != 200:
            raise RuntimeError(f"Ticketmaster answered HTTP {response.status_code} to the query {query.key}.")
        try:
            body = response.json()
        except ValueError as exc:
            raise RuntimeError(f"The Ticketmaster answer to the query {query.key} is not JSON.") from exc
        if not isinstance(body, Mapping):
            raise RuntimeError(f"The Ticketmaster answer to the query {query.key} is not an object.")
        return body

    async def _window(self, ctx: RunContext, query: TmQuery, items: list[RawItem]) -> None:
        """Add the events of one window to items. A full window is split in two halves."""
        page = 0
        while True:
            body = await self._page(ctx, query, page)
            info = body.get("page") if isinstance(body.get("page"), Mapping) else {}
            total = int(info.get("totalElements") or 0)
            if page == 0 and total > MAX_ITEMS_PER_QUERY and query.can_split():
                log.info(
                    "The Ticketmaster window %s has %s events. The connector splits it.", query.key, total
                )
                for half in query.halves():
                    await self._window(ctx, half, items)
                return
            events = ((body.get("_embedded") or {}).get("events")) or []
            for event in events:
                if not isinstance(event, Mapping) or not isinstance(event.get("id"), str):
                    continue
                payload = trim_event(event)
                payload["region"] = query.region.key
                items.append(
                    RawItem(
                        external_id=f"tm:{event['id']}",
                        payload=payload,
                        source_url=payload["url"] if isinstance(payload.get("url"), str) else None,
                    )
                )
            pages = int(info.get("totalPages") or 0)
            page += 1
            if page >= pages or not events:
                break
            if (page + 1) * PAGE_SIZE > MAX_ITEMS_PER_QUERY:
                self._incomplete = True
                log.warning(
                    "The Ticketmaster window %s has more than %s events.", query.key, MAX_ITEMS_PER_QUERY
                )
                break

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        query: TmQuery = request
        if self._stopped:
            return []
        items: list[RawItem] = []
        try:
            await self._window(ctx, query, items)
        except _StopPaging:
            self._stopped = True
            log.warning(
                "The Ticketmaster connector reached the limit of %s calls today. "
                "The run keeps the data so far.",
                DAILY_LIMIT,
            )
            return items
        if query.last and not self._incomplete:
            ctx.mark_complete()
        return items

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        region = raw.payload.get("region") if isinstance(raw.payload, Mapping) else None
        tz = next((r.tz for r in REGIONS if r.key == region), None)
        if tz is None:
            tz = "America/Boise" if str(region).startswith("saved-boise") else "America/Denver"
        return normalize_event(raw, tz)


register_sink("event", event_match.SINK, connector_key=CONNECTOR_KEY)
register_schedule_kind(SCHEDULE_KIND, CONNECTOR_KEY)
