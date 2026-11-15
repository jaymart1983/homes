"""Event match, merge, scope and purge rules (work package EVT-01).

Sources: proposal-data-first.md section 7.3, research/events.md sections 8 and Verification,
PLAN.md section 5 (sources) and row EVT-01, judge must_fix (cost-safety, requirements).

Rules of the event sink. The sink runs inside the data transaction of a run:
1. Point. A candidate with a point uses it. A candidate with an address and no point uses the point of
   ops.geocode_cache (geocoder "census"). A cache miss gives no row now. The job events.geocode fills the
   cache, and the next run of the source stores the event.
2. Scope. Only an event with a point inside a collection polygon (core.area.collect, not a rule area) gives
   a row. Example: an event in Nampa (Canyon County) gives no row. A past event gives no row.
3. Venue. A venue is a core.place row with the category venue. The sink finds the venue by the source
   venue key, then by the normalized address, then by the nearest venue place within 150 m, then by a
   place with a similar name within 150 m. Else it adds a venue place.
4. Same event. Two records are the same event if all of these conditions are true:
   - The local date is the same.
   - The venue is the same, or the two points are within 200 m.
   - The start times are within 90 minutes, or one record has no start time (all-day).
   - The title similarity (trigrams, as pg_trgm) is 0.45 or more, or one token set contains the other.
   Two records of one source are never the same event. These thresholds are estimates.
5. Field priority. Start time, coordinates, venue and status: Ticketmaster first, then NowPlayingUtah.
   Title, description, category and event URL: NowPlayingUtah first, then Ticketmaster. Other sources
   come after these two. The value "other" of category never replaces a known category.
   Each ticket link stays. A connector never writes a column in locked_fields.
   The merge never writes an end time that is before the start time. An end time of a second source
   that is before the final start time stays out. An old end time that is before a new start time
   becomes empty. If the old end time is locked, the new start time stays out.
6. Retention. A source with storage_rule "expire" (Ticketmaster) sets raw.record.expires_at to the
   event end plus retention_days. purge_expired() deletes the expired content each day.
   The purge keeps the row of an event that has marks of a person (core.note), a link from a Scouting
   plan note or a locked field. Such a row keeps only the facts: title, date, venue, point and status.

Audit rows of the event connectors hold no old value and no new value. Ticketmaster content must not stay
in ops.audit_log after the purge, and the worker cannot delete audit rows.
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.ingest.connector import Candidate
from scout.ingest.sinks import SinkResult

if TYPE_CHECKING:
    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

# ------------------------------------------------------------------ constants

TICKETMASTER = "ticketmaster"
NOWPLAYINGUTAH = "nowplayingutah"
CENSUS_SOURCE = "census-geocoder"
GEOCODER_KEY = "census"

#: Design values of proposal-data-first.md section 7.3. They are estimates. Tune them with real data.
SAME_EVENT_DISTANCE_M = 200.0
SAME_EVENT_MAX_GAP = timedelta(minutes=90)
MIN_TITLE_SIMILARITY = 0.45
#: research/events.md section 8, step 3 (estimate).
VENUE_RADIUS_M = 150.0
MIN_VENUE_NAME_SIMILARITY = 0.5

CATEGORIES = frozenset(
    {"music", "sports", "theatre", "arts", "festival", "market", "family", "community", "other"}
)
STATUSES = frozenset({"scheduled", "cancelled", "postponed"})
MAX_TITLE = 300
MAX_DESCRIPTION = 4000
MAX_TICKET_URLS = 10

#: Field groups and the source order of each group. A source that is not in the list comes later.
_TIME_FIRST = (TICKETMASTER, NOWPLAYINGUTAH)
_TEXT_FIRST = (NOWPLAYINGUTAH, TICKETMASTER)
FIELD_PRIORITY: Mapping[str, tuple[str, ...]] = {
    "starts_at": _TIME_FIRST,
    "ends_at": _TIME_FIRST,
    "all_day": _TIME_FIRST,
    "tz": _TIME_FIRST,
    "geom": _TIME_FIRST,
    "venue_place_id": _TIME_FIRST,
    "venue_text": _TIME_FIRST,
    "city_area_id": _TIME_FIRST,
    "status": _TIME_FIRST,
    "image_url": _TIME_FIRST,
    "title": _TEXT_FIRST,
    "description": _TEXT_FIRST,
    "category": _TEXT_FIRST,
    "url": _TEXT_FIRST,
    "series_key": _TEXT_FIRST,
}
#: Columns that the merge step writes, in this order. ticket_urls is a union, not a priority column.
MERGE_COLUMNS = tuple(FIELD_PRIORITY)

_FILLER_PHRASES = ("with special guests", "with special guest", "presents", "tickets", "live")
_VERSUS = frozenset({"vs", "v", "versus", "at"})
_YEAR_AT_START = re.compile(r"^(19|20)\d\d\b\s*")
_WORD = re.compile(r"[0-9a-z]+")


# ------------------------------------------------------------------ pure rules


def _fold(text: str) -> str:
    """Return lower case text with no accents."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def normalize_title(title: str) -> str:
    """Normalize a title for the comparison (research/events.md section 8, step 4).

    Steps: lower case, no punctuation, no year at the start, no filler words, one token for "vs" and "at".
    """
    text = " ".join(_WORD.findall(_fold(title)))
    text = _YEAR_AT_START.sub("", text)
    for phrase in _FILLER_PHRASES:
        text = re.sub(rf"\b{phrase}\b", " ", text)
    tokens = ["vs" if t in _VERSUS else t for t in text.split()]
    return " ".join(tokens)


def trigrams(text: str) -> frozenset[str]:
    """Return the trigram set of a text with the rules of pg_trgm.

    Each word gets two spaces in front and one space at the end. Words are runs of letters and digits.
    """
    grams: set[str] = set()
    for word in _WORD.findall(_fold(text)):
        padded = f"  {word} "
        grams.update(padded[i : i + 3] for i in range(len(padded) - 2))
    return frozenset(grams)


def trigram_similarity(a: str, b: str) -> float:
    """Return the trigram similarity of two texts (0 to 1), as pg_trgm similarity()."""
    ta, tb = trigrams(a), trigrams(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def title_match(a: str, b: str) -> bool:
    """Return True if two titles name the same show (similarity 0.45 or more, or token containment)."""
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return False
    if trigram_similarity(na, nb) >= MIN_TITLE_SIMILARITY:
        return True
    sa, sb = set(na.split()), set(nb.split())
    return sa <= sb or sb <= sa


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the great-circle distance in meters (haversine, mean earth radius)."""
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


@dataclass(frozen=True)
class EventKey:
    """The values of one event record that the same-event rule reads."""

    title: str
    starts_at: datetime
    local_date: date
    all_day: bool = False
    venue_id: int | None = None
    lat: float | None = None
    lon: float | None = None


def same_place(a: EventKey, b: EventKey) -> bool:
    """Return True if the venue is the same, or the two points are within 200 m."""
    if a.venue_id is not None and a.venue_id == b.venue_id:
        return True
    if None in (a.lat, a.lon, b.lat, b.lon):
        return False
    assert a.lat is not None and a.lon is not None and b.lat is not None and b.lon is not None
    return distance_m(a.lat, a.lon, b.lat, b.lon) <= SAME_EVENT_DISTANCE_M


def times_match(a: EventKey, b: EventKey) -> bool:
    """Return True if the start times are within 90 minutes, or one record has no start time."""
    if a.all_day or b.all_day:
        return True
    return abs(a.starts_at - b.starts_at) <= SAME_EVENT_MAX_GAP


def same_event(a: EventKey, b: EventKey) -> bool:
    """Apply the same-event rule of proposal-data-first.md section 7.3 (all four conditions)."""
    return (
        a.local_date == b.local_date
        and same_place(a, b)
        and times_match(a, b)
        and title_match(a.title, b.title)
    )


def source_rank(slug: str, column: str, trust_rank: int = 50) -> float:
    """Return the merge rank of a source for a column. A low rank wins."""
    order = FIELD_PRIORITY.get(column, ())
    if slug in order:
        return float(order.index(slug))
    return len(order) + trust_rank / 1000.0


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def may_replace(
    column: str,
    *,
    current: Any,
    new: Any,
    current_slug: str | None,
    current_trust: int,
    new_slug: str,
    new_trust: int,
    locked: Sequence[str],
) -> bool:
    """Return True if the new source can write the column (field priority of section 7.3)."""
    if column in locked or _empty(new) or current == new:
        return False
    if column == "category":
        if new == "other" and current not in (None, "other"):
            return False
        if current in (None, "other") and new != "other":
            return True
    if _empty(current) or current_slug is None or current_slug == new_slug:
        return True
    return source_rank(new_slug, column, new_trust) < source_rank(current_slug, column, current_trust)


def merge_ticket_urls(current: Sequence[str], new: Sequence[str]) -> list[str]:
    """Return the union of the ticket links, in first-seen order, with a limit of 10."""
    out: list[str] = []
    for url in [*current, *new]:
        if url and url not in out:
            out.append(url)
    return out[:MAX_TICKET_URLS]


def address_norm(text: str | None) -> str | None:
    """Return the normalized address text: lower case, letters and digits, single spaces."""
    if not text:
        return None
    norm = " ".join(_WORD.findall(_fold(text)))
    return norm or None


# ------------------------------------------------------------------ candidate data


@dataclass(frozen=True)
class EventFacts:
    """The typed event values of one candidate. normalize() of each event connector builds them."""

    title: str
    starts_at: datetime
    tz: str
    local_date: date
    all_day: bool = False
    ends_at: datetime | None = None
    status: str = "scheduled"
    category: str = "other"
    url: str | None = None
    ticket_urls: tuple[str, ...] = ()
    image_url: str | None = None
    description: str | None = None
    series_key: str | None = None
    lat: float | None = None
    lon: float | None = None
    venue_name: str | None = None
    venue_key: str | None = None
    address_line: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    address_text: str | None = None

    def __post_init__(self) -> None:
        if not self.title:
            raise ValueError("An event needs a title.")
        if self.starts_at.tzinfo is None:
            raise ValueError("The start time of an event needs a time zone.")
        if self.category not in CATEGORIES:
            raise ValueError(f"The event category {self.category!r} is not known.")
        if self.status not in STATUSES:
            raise ValueError(f"The event status {self.status!r} is not known.")
        if self.ends_at is not None and self.ends_at < self.starts_at:
            raise ValueError("The end time of an event is before its start time.")
        if (self.lat is None) != (self.lon is None):
            raise ValueError("An event point needs a latitude and a longitude.")

    @property
    def end_or_start(self) -> datetime:
        return self.ends_at or self.starts_at

    @property
    def address_for_geocoder(self) -> str | None:
        """Return the one-line address that the geocoder gets."""
        if self.address_text:
            return self.address_text
        parts = [p for p in (self.address_line, self.city, self.state, self.postal_code) if p]
        return ", ".join(parts) if self.address_line and len(parts) > 1 else None

    def to_data(self) -> dict[str, Any]:
        """Return the candidate data (JSON values only)."""
        data: dict[str, Any] = {}
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if isinstance(value, datetime | date):
                value = value.isoformat()
            elif isinstance(value, tuple):
                value = list(value)
            data[name] = value
        return data

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> EventFacts:
        values = dict(data)
        for name in ("starts_at", "ends_at"):
            if isinstance(values.get(name), str):
                values[name] = datetime.fromisoformat(values[name])
        if isinstance(values.get("local_date"), str):
            values["local_date"] = date.fromisoformat(values["local_date"])
        values["ticket_urls"] = tuple(values.get("ticket_urls") or ())
        return cls(**{k: v for k, v in values.items() if k in cls.__dataclass_fields__})


def event_candidate(facts: EventFacts) -> Candidate:
    return Candidate(entity_type="event", data=facts.to_data())


def local_date_of(moment: datetime, tz: str) -> date:
    return moment.astimezone(ZoneInfo(tz)).date()


# ------------------------------------------------------------------ database steps

_ACTOR_PREFIX = "connector:"

_SCOPE_SQL = """
WITH pt AS (SELECT ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography AS g)
SELECT EXISTS (SELECT 1 FROM core.area a, pt
                WHERE a.collect AND NOT a.is_rule_area AND ST_Covers(a.geom, pt.g)) AS inside,
       (SELECT a.id FROM core.area a, pt
         WHERE a.kind IN ('city', 'township') AND ST_Covers(a.geom, pt.g)
         ORDER BY ST_Area(a.geom) LIMIT 1) AS city_area_id
"""

_CACHE_SQL = """
SELECT ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lon, geom IS NOT NULL AS found
  FROM ops.geocode_cache
 WHERE geocoder = %s AND query_norm = %s AND (expires_at IS NULL OR expires_at > now())
"""

_LINK_SQL = """
SELECT r.entity_id FROM raw.record r JOIN core.event e ON e.id = r.entity_id
 WHERE r.source_id = %s AND r.external_id = %s AND r.entity_type = 'event' AND r.entity_id IS NOT NULL
 ORDER BY r.id DESC LIMIT 1
"""

# Candidates of the same-event rule: the same local date, and the same venue or a point within 200 m.
# An event with a current record of the same source and another external id is not a candidate.
_MATCH_SQL = """
SELECT e.id, e.title, e.starts_at, e.all_day, e.tz, e.venue_place_id,
       ST_Y(e.geom::geometry) AS lat, ST_X(e.geom::geometry) AS lon
  FROM core.event e
 WHERE e.hidden_at IS NULL
   AND (e.starts_at AT TIME ZONE e.tz)::date = %(local_date)s
   AND ((%(venue)s::bigint IS NOT NULL AND e.venue_place_id = %(venue)s)
        OR (e.geom IS NOT NULL
            AND ST_DWithin(e.geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(dist)s)))
   AND NOT EXISTS (SELECT 1 FROM raw.record r
                    WHERE r.entity_type = 'event' AND r.entity_id = e.id AND r.is_current
                      AND r.source_id = %(source)s AND r.external_id <> %(external_id)s)
 ORDER BY e.id
"""

_AUDIT_SQL = """
INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field, change_set_id)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
"""


@dataclass(frozen=True)
class SourceInfo:
    id: int
    slug: str
    trust_rank: int
    storage_rule: str
    retention_days: int | None


@dataclass
class _RunCache:
    run_id: int
    sources: dict[int, SourceInfo] = field(default_factory=dict)

    def by_slug(self, slug: str) -> SourceInfo | None:
        return next((s for s in self.sources.values() if s.slug == slug), None)


async def read_sources(conn: AsyncConnection) -> dict[int, SourceInfo]:
    cur = await conn.execute("SELECT id, slug, trust_rank, storage_rule, retention_days FROM core.source")
    return {int(r[0]): SourceInfo(int(r[0]), r[1], int(r[2]), r[3], r[4]) for r in await cur.fetchall()}


async def cached_point(conn: AsyncConnection, address: str | None) -> tuple[float, float] | None | bool:
    """Return the cached point (lat, lon) of an address.

    Return None for a cache miss. Return False when the geocoder found no point for the address.
    """
    norm = address_norm(address)
    if norm is None:
        return False
    cur = await conn.execute(_CACHE_SQL, (GEOCODER_KEY, norm))
    row = await cur.fetchone()
    if row is None:
        return None
    if not row[2]:
        return False
    return float(row[0]), float(row[1])


async def scope_of(conn: AsyncConnection, lat: float, lon: float) -> tuple[bool, int | None]:
    """Return (inside a collection polygon, city area id) of a point."""
    cur = await conn.execute(_SCOPE_SQL, {"lat": lat, "lon": lon})
    row = await cur.fetchone()
    assert row is not None
    return bool(row[0]), row[1]


async def audit(
    conn: AsyncConnection,
    *,
    actor: str,
    route: str,
    table: str,
    row_id: int,
    action: str,
    column: str | None = None,
    channel: str = "connector",
    change_set_id: int | None = None,
) -> None:
    """Write one audit row with no values (see the module text)."""
    await conn.execute(_AUDIT_SQL, (actor, channel, route, table, str(row_id), action, column, change_set_id))


async def resolve_venue(
    conn: AsyncConnection,
    facts: EventFacts,
    lat: float,
    lon: float,
    *,
    source_id: int,
    geom_source_id: int,
    actor: str,
    route: str,
    city_area_id: int | None,
) -> tuple[int, bool]:
    """Return (venue place id, created). Add a venue place when no place matches."""
    norm = address_norm(facts.address_for_geocoder)
    params = {"lat": lat, "lon": lon, "radius": VENUE_RADIUS_M}
    row = None
    if facts.venue_key:
        cur = await conn.execute(
            "SELECT id FROM core.place WHERE tags -> 'venue_keys' ? %s AND hidden_at IS NULL "
            "ORDER BY id LIMIT 1",
            (facts.venue_key,),
        )
        row = await cur.fetchone()
    if row is None and norm:
        cur = await conn.execute(
            "SELECT id FROM core.place WHERE tags -> 'address_norms' ? %s AND hidden_at IS NULL "
            "ORDER BY id LIMIT 1",
            (norm,),
        )
        row = await cur.fetchone()
    if row is None:
        cur = await conn.execute(
            """
            SELECT id FROM core.place
             WHERE category = 'venue' AND hidden_at IS NULL AND geom IS NOT NULL
               AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(radius)s)
             ORDER BY ST_Distance(geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography), id
             LIMIT 1
            """,
            params,
        )
        row = await cur.fetchone()
    if row is None and facts.venue_name:
        cur = await conn.execute(
            """
            SELECT id FROM core.place
             WHERE hidden_at IS NULL AND geom IS NOT NULL
               AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(radius)s)
               AND similarity(name, %(name)s) >= %(min_sim)s
             ORDER BY similarity(name, %(name)s) DESC, id
             LIMIT 1
            """,
            {**params, "name": facts.venue_name, "min_sim": MIN_VENUE_NAME_SIMILARITY},
        )
        row = await cur.fetchone()
    if row is not None:
        place_id = int(row[0])
        await _link_venue(conn, place_id, facts, norm, actor=actor, route=route)
        return place_id, False
    name = (facts.venue_name or facts.address_line or facts.address_for_geocoder or "Venue")[:200]
    tags: dict[str, Any] = {"venue_keys": [facts.venue_key] if facts.venue_key else []}
    tags["address_norms"] = [norm] if norm else []
    field_source = {"name": source_id, "geom": geom_source_id, "category": source_id}
    for col in ("address_line", "city", "state", "postal_code"):
        if getattr(facts, col):
            field_source[col] = source_id
    cur = await conn.execute(
        """
        INSERT INTO core.place (category, name, geom, address_line, city, state, postal_code, city_area_id,
                                tags, source_id, created_by, updated_by, field_source)
        VALUES ('venue', %(name)s, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography,
                %(address_line)s, %(city)s, %(state)s, %(postal_code)s, %(city_area_id)s, %(tags)s,
                %(source_id)s, %(actor)s, %(actor)s, %(field_source)s)
        RETURNING id
        """,
        {
            "name": name,
            "lat": lat,
            "lon": lon,
            "address_line": facts.address_line,
            "city": facts.city,
            "state": (facts.state or None) if facts.state and len(facts.state) == 2 else None,
            "postal_code": facts.postal_code,
            "city_area_id": city_area_id,
            "tags": Jsonb(tags),
            "source_id": source_id,
            "actor": actor,
            "field_source": Jsonb(field_source),
        },
    )
    new = await cur.fetchone()
    assert new is not None
    await audit(conn, actor=actor, route=route, table="core.place", row_id=int(new[0]), action="insert")
    return int(new[0]), True


async def _link_venue(
    conn: AsyncConnection, place_id: int, facts: EventFacts, norm: str | None, *, actor: str, route: str
) -> None:
    """Add the venue key and the address to the place tags. Give a placeholder name the real venue name.

    A placeholder name is the street address. NowPlayingUtah gives no venue name.
    """
    cur = await conn.execute(
        """
        UPDATE core.place p
           SET tags = jsonb_set(
                        jsonb_set(p.tags, '{venue_keys}',
                          (SELECT coalesce(jsonb_agg(DISTINCT v), '[]') FROM jsonb_array_elements_text(
                             coalesce(p.tags -> 'venue_keys', '[]') || to_jsonb(%(keys)s::text[])) AS v)),
                        '{address_norms}',
                          (SELECT coalesce(jsonb_agg(DISTINCT v), '[]') FROM jsonb_array_elements_text(
                             coalesce(p.tags -> 'address_norms', '[]') || to_jsonb(%(norms)s::text[])) AS v)),
               name = CASE WHEN %(name)s::text IS NOT NULL AND NOT ('name' = ANY(p.locked_fields))
                                AND p.category = 'venue'
                                AND (p.name = p.address_line OR p.name = %(addr)s)
                           THEN %(name)s ELSE p.name END,
               updated_at = now(), updated_by = %(actor)s
         WHERE p.id = %(id)s
           AND (NOT (coalesce(p.tags -> 'venue_keys', '[]') @> to_jsonb(%(keys)s::text[]))
                OR NOT (coalesce(p.tags -> 'address_norms', '[]') @> to_jsonb(%(norms)s::text[]))
                OR (%(name)s::text IS NOT NULL AND p.category = 'venue' AND p.name <> %(name)s
                    AND (p.name = p.address_line OR p.name = %(addr)s)))
        RETURNING id
        """,
        {
            "id": place_id,
            "keys": [facts.venue_key] if facts.venue_key else [],
            "norms": [norm] if norm else [],
            "name": facts.venue_name,
            "addr": facts.address_for_geocoder,
            "actor": actor,
        },
    )
    if await cur.fetchone():
        await audit(
            conn,
            actor=actor,
            route=route,
            table="core.place",
            row_id=place_id,
            action="update",
            column="tags",
        )


async def find_same_event(
    conn: AsyncConnection,
    facts: EventFacts,
    *,
    lat: float,
    lon: float,
    venue_id: int | None,
    source_id: int,
    external_id: str,
) -> int | None:
    """Return the id of the event that the record is the same as, or None."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        _MATCH_SQL,
        {
            "local_date": facts.local_date,
            "venue": venue_id,
            "lat": lat,
            "lon": lon,
            "dist": SAME_EVENT_DISTANCE_M,
            "source": source_id,
            "external_id": external_id,
        },
    )
    new = EventKey(
        title=facts.title,
        starts_at=facts.starts_at,
        local_date=facts.local_date,
        all_day=facts.all_day,
        venue_id=venue_id,
        lat=lat,
        lon=lon,
    )
    best: tuple[float, int] | None = None
    for row in await cur.fetchall():
        old = EventKey(
            title=row["title"],
            starts_at=row["starts_at"],
            local_date=local_date_of(row["starts_at"], row["tz"]),
            all_day=row["all_day"],
            venue_id=row["venue_place_id"],
            lat=row["lat"],
            lon=row["lon"],
        )
        if same_event(new, old):
            score = trigram_similarity(normalize_title(new.title), normalize_title(old.title))
            if best is None or score > best[0]:
                best = (score, int(row["id"]))
    return None if best is None else best[1]


def _values(facts: EventFacts, *, venue_id: int | None, city_area_id: int | None) -> dict[str, Any]:
    return {
        "title": facts.title[:MAX_TITLE],
        "starts_at": facts.starts_at,
        "ends_at": facts.ends_at,
        "all_day": facts.all_day,
        "tz": facts.tz,
        "venue_place_id": venue_id,
        "venue_text": facts.venue_name or facts.address_for_geocoder,
        "city_area_id": city_area_id,
        "status": facts.status,
        "image_url": facts.image_url,
        "description": facts.description[:MAX_DESCRIPTION] if facts.description else None,
        "category": facts.category,
        "url": facts.url,
        "series_key": facts.series_key,
    }


async def insert_event(
    conn: AsyncConnection,
    facts: EventFacts,
    *,
    lat: float,
    lon: float,
    venue_id: int | None,
    city_area_id: int | None,
    source_id: int,
    run_id: int | None,
    actor: str,
    route: str,
    review_state: str = "accepted",
    channel: str = "connector",
    change_set_id: int | None = None,
) -> int:
    """Insert one event row. Each supplied column gets the source in field_source."""
    values = _values(facts, venue_id=venue_id, city_area_id=city_area_id)
    field_source = {c: source_id for c, v in values.items() if not _empty(v)}
    field_source["geom"] = source_id
    if facts.ticket_urls:
        field_source["ticket_urls"] = source_id
    cur = await conn.execute(
        """
        INSERT INTO core.event (title, category, starts_at, ends_at, all_day, tz, venue_place_id, venue_text,
                                geom, city_area_id, url, ticket_urls, image_url, description, series_key,
                                status, review_state, source_id, last_run_id, created_by, updated_by,
                                field_source)
        VALUES (%(title)s, %(category)s, %(starts_at)s, %(ends_at)s, %(all_day)s, %(tz)s, %(venue_place_id)s,
                %(venue_text)s, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(city_area_id)s,
                %(url)s, %(ticket_urls)s, %(image_url)s, %(description)s, %(series_key)s, %(status)s,
                %(review_state)s, %(source_id)s, %(run_id)s, %(actor)s, %(actor)s, %(field_source)s)
        RETURNING id
        """,
        {
            **values,
            "lat": lat,
            "lon": lon,
            "ticket_urls": merge_ticket_urls([], facts.ticket_urls),
            "review_state": review_state,
            "source_id": source_id,
            "run_id": run_id,
            "actor": actor,
            "field_source": Jsonb(field_source),
        },
    )
    row = await cur.fetchone()
    assert row is not None
    await audit(
        conn,
        actor=actor,
        route=route,
        table="core.event",
        row_id=int(row[0]),
        action="insert",
        channel=channel,
        change_set_id=change_set_id,
    )
    return int(row[0])


async def merge_event(
    conn: AsyncConnection,
    event_id: int,
    facts: EventFacts,
    *,
    lat: float,
    lon: float,
    venue_id: int | None,
    city_area_id: int | None,
    source: SourceInfo,
    sources: Mapping[int, SourceInfo],
    run_id: int | None,
    actor: str,
    route: str,
) -> bool:
    """Merge one record into an event row with the field priority. Return True if a column changed."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT title, category, starts_at, ends_at, all_day, tz, venue_place_id, venue_text, city_area_id,
               url, ticket_urls, image_url, description, series_key, status, field_source, locked_fields,
               ST_Y(geom::geometry) AS lat, ST_X(geom::geometry) AS lon
          FROM core.event WHERE id = %s FOR UPDATE
        """,
        (event_id,),
    )
    row = await cur.fetchone()
    assert row is not None
    field_source: dict[str, Any] = dict(row["field_source"] or {})
    old_field_source = dict(field_source)
    locked = list(row["locked_fields"] or [])
    new_values = _values(facts, venue_id=venue_id, city_area_id=city_area_id)
    changes: dict[str, Any] = {}
    for column in MERGE_COLUMNS:
        if column == "geom":
            current: Any = None if row["lat"] is None else (round(row["lat"], 7), round(row["lon"], 7))
            new: Any = (round(lat, 7), round(lon, 7))
        else:
            current, new = row[column], new_values[column]
        owner = sources.get(int(field_source[column])) if column in field_source else None
        if may_replace(
            column,
            current=current,
            new=new,
            current_slug=owner.slug if owner else None,
            current_trust=owner.trust_rank if owner else 50,
            new_slug=source.slug,
            new_trust=source.trust_rank,
            locked=locked,
        ):
            changes[column] = new
            field_source[column] = source.id
        # An empty new value never clears a column. The old value stays.
    tickets = list(row["ticket_urls"] or [])
    merged = merge_ticket_urls(tickets, facts.ticket_urls)
    if "ticket_urls" not in locked and merged != tickets:
        changes["ticket_urls"] = merged
        field_source.setdefault("ticket_urls", source.id)
    _keep_end_after_start(changes, field_source, row, old_field_source, locked)
    if not changes:
        await conn.execute(
            "UPDATE core.event SET last_seen_at = now(), last_run_id = coalesce(%s, last_run_id) "
            "WHERE id = %s",
            (run_id, event_id),
        )
        return False
    sets = []
    params: dict[str, Any] = {"id": event_id, "actor": actor, "run_id": run_id, "fs": Jsonb(field_source)}
    for column, value in changes.items():
        if column == "geom":
            sets.append("geom = ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography")
            params["lat"], params["lon"] = value
        else:
            sets.append(f"{column} = %({column})s")
            params[column] = value
    await conn.execute(
        f"""
        UPDATE core.event SET {", ".join(sets)}, field_source = %(fs)s, updated_at = now(),
               updated_by = %(actor)s,
               last_seen_at = now(), last_run_id = coalesce(%(run_id)s, last_run_id)
         WHERE id = %(id)s
        """,  # noqa: S608 - the column names come from MERGE_COLUMNS, not from input.
        params,
    )
    for column in changes:
        await audit(
            conn,
            actor=actor,
            route=route,
            table="core.event",
            row_id=event_id,
            action="update",
            column=column,
        )
    return True


def _keep_end_after_start(
    changes: dict[str, Any],
    field_source: dict[str, Any],
    row: Mapping[str, Any],
    old_field_source: Mapping[str, Any],
    locked: Sequence[str],
) -> None:
    """Change the merge result so that the final end time is not before the final start time.

    core.event has the check "ends_at IS NULL OR ends_at >= starts_at". The two columns can come from
    two sources, or one of them can be locked. The values of one record are always in the correct order.
    Thus only these two cases occur:
    1. The record supplies the end time and the row keeps its start time: the new end time stays out.
    2. The record supplies the start time and the row keeps its end time: the old end time becomes empty.
       If the end time is locked, the new start time stays out.
    """

    def restore(column: str) -> None:
        changes.pop(column, None)
        if column in old_field_source:
            field_source[column] = old_field_source[column]
        else:
            field_source.pop(column, None)

    final_start = changes.get("starts_at", row["starts_at"])
    final_end = changes["ends_at"] if "ends_at" in changes else row["ends_at"]
    if final_end is None or final_start is None or final_end >= final_start:
        return
    if "ends_at" in changes:
        restore("ends_at")
        final_end = row["ends_at"]
        if final_end is None or final_end >= final_start:
            return
    # Here the end time is the old value of the row, and the start time is new.
    if "ends_at" in locked:
        restore("starts_at")
        return
    changes["ends_at"] = None
    field_source.pop("ends_at", None)


async def set_raw_expiry(conn: AsyncConnection, raw_id: int, source: SourceInfo, end: datetime) -> None:
    """Set the delete time of a raw record of a source with storage_rule expire."""
    if source.storage_rule != "expire" or not source.retention_days:
        return
    await conn.execute(
        "UPDATE raw.record SET expires_at = %s WHERE id = %s",
        (end + timedelta(days=source.retention_days), raw_id),
    )


class EventSink:
    """Writes event candidates to core.event. The event connectors register it for their keys."""

    def __init__(self) -> None:
        self._cache: _RunCache | None = None

    async def _run_cache(self, conn: AsyncConnection, ctx: RunContext) -> _RunCache:
        if self._cache is None or self._cache.run_id != ctx.run_id:
            self._cache = _RunCache(run_id=ctx.run_id, sources=await read_sources(conn))
        return self._cache

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        cache = await self._run_cache(conn, ctx)
        source = cache.sources[ctx.source_id]
        facts = EventFacts.from_data(candidate.data)
        external_id = str(candidate.data.get("external_id") or "")
        actor = f"{_ACTOR_PREFIX}{source.slug}"
        route = ctx.connector_key
        await set_raw_expiry(conn, raw_id, source, facts.end_or_start)
        now = datetime.now(facts.starts_at.tzinfo)
        if facts.end_or_start < now:
            return SinkResult(entity_id=None)
        geom_source = source
        if facts.lat is not None and facts.lon is not None:
            lat, lon = facts.lat, facts.lon
        else:
            point = await cached_point(conn, facts.address_for_geocoder)
            if not point:
                # A miss waits for the job events.geocode. A failed geocode gives no row.
                return SinkResult(entity_id=None)
            assert isinstance(point, tuple)
            lat, lon = point
            geom_source = cache.by_slug(CENSUS_SOURCE) or source
        inside, city_area_id = await scope_of(conn, lat, lon)
        if not inside:
            return SinkResult(entity_id=None)
        venue_id, _ = await resolve_venue(
            conn,
            facts,
            lat,
            lon,
            source_id=source.id,
            geom_source_id=geom_source.id,
            actor=actor,
            route=route,
            city_area_id=city_area_id,
        )
        cur = await conn.execute(_LINK_SQL, (source.id, external_id))
        row = await cur.fetchone()
        event_id = int(row[0]) if row else None
        if event_id is None:
            event_id = await find_same_event(
                conn, facts, lat=lat, lon=lon, venue_id=venue_id, source_id=source.id, external_id=external_id
            )
        if event_id is None:
            new_id = await insert_event(
                conn,
                facts,
                lat=lat,
                lon=lon,
                venue_id=venue_id,
                city_area_id=city_area_id,
                source_id=source.id,
                run_id=ctx.run_id,
                actor=actor,
                route=route,
            )
            return SinkResult(entity_id=new_id, created=True)
        changed = await merge_event(
            conn,
            event_id,
            facts,
            lat=lat,
            lon=lon,
            venue_id=venue_id,
            city_area_id=city_area_id,
            source=source,
            sources=cache.sources,
            run_id=ctx.run_id,
            actor=actor,
            route=route,
        )
        return SinkResult(entity_id=event_id, updated=changed)


SINK = EventSink()


# ------------------------------------------------------------------ purge


@dataclass(frozen=True)
class PurgeResult:
    events_deleted: int
    events_stripped: int
    raw_deleted: int
    #: Events that the purge kept because a person has data on them. They are also in events_stripped.
    events_kept: int = 0


#: Hosts of ticket links of the expire sources. This is the second filter. The first filter is the exact
#: URL of each expired raw record, which also finds a link on another host (for example an affiliate host).
_TICKET_HOST_PATTERN = (
    r"^https?://([a-z0-9-]+\.)*(ticketmaster|livenation|universe|ticketweb)\.[a-z]{2,3}(\.[a-z]{2})?(/|$)"
)
#: Content columns. The purge clears them. The other columns of an event are facts.
_CONTENT_COLUMNS = ("description", "url", "image_url")
#: Source of an event row that stays only because a person has data on it.
USER_SOURCE = "user"

_STRIP_SQL = """
UPDATE core.event e
   SET ticket_urls = CASE WHEN 'ticket_urls' = ANY(e.locked_fields) THEN e.ticket_urls ELSE
                       coalesce((SELECT array_agg(u ORDER BY n)
                                   FROM unnest(e.ticket_urls) WITH ORDINALITY AS t(u, n)
                                  WHERE u <> ALL(%(urls)s::text[]) AND u !~* %(hosts)s), '{}') END,
       description = CASE WHEN (e.field_source ->> 'description')::int = %(src)s
                               AND NOT ('description' = ANY(e.locked_fields))
                          THEN NULL ELSE e.description END,
       url = CASE WHEN ((e.field_source ->> 'url')::int = %(src)s OR e.url = ANY(%(urls)s::text[]))
                       AND NOT ('url' = ANY(e.locked_fields))
                  THEN NULL ELSE e.url END,
       image_url = CASE WHEN (e.field_source ->> 'image_url')::int = %(src)s
                             AND NOT ('image_url' = ANY(e.locked_fields))
                        THEN NULL ELSE e.image_url END,
       field_source = (SELECT coalesce(jsonb_object_agg(
                                k, CASE WHEN v = to_jsonb(%(src)s::int)
                                        THEN to_jsonb(%(keeper)s::int) ELSE v END), '{}')
                         FROM jsonb_each(e.field_source) AS f(k, v)
                        WHERE NOT (k = ANY(%(content)s::text[]) AND v = to_jsonb(%(src)s::int)
                                   AND NOT (k = ANY(e.locked_fields)))),
       source_id = CASE WHEN e.source_id = %(src)s THEN %(keeper)s ELSE e.source_id END,
       updated_at = now(), updated_by = %(actor)s
 WHERE e.id = %(id)s
"""

# Data of the couple on one event: marks, a link from a Scouting plan note, or a locked field.
_PERSON_DATA_SQL = """
SELECT e.source_id,
       e.locked_fields <> '{}'
       OR EXISTS (SELECT 1 FROM core.note n
                   WHERE n.entity_type = 'event' AND n.entity_id = e.id AND n.deleted_at IS NULL)
       OR EXISTS (SELECT 1 FROM core.scouting_note_link l
                   WHERE l.entity_type = 'event' AND l.entity_id = e.id) AS has_person_data
  FROM core.event e WHERE e.id = %s FOR UPDATE
"""


async def purge_expired(conn: AsyncConnection, *, actor: str = "job:events.purge") -> PurgeResult:
    """Delete the content of each source with storage_rule expire after its retention time.

    Steps for each such source (Ticketmaster: 30 days after the event end):
    1. An event with no current record of a source that keeps data, and with no data of a person:
       delete the event row.
    2. An event that another source also supplies, or an event with data of a person (marks, a link
       from a Scouting plan note, a locked field): keep the row and remove the content of the expired
       source. The content is the description, the event URL, the image and the ticket links.
       The fact columns (title, date, venue, point, status) stay. field_source names the other source
       for them, or the source "user" when no other source exists. A locked column does not change.
    3. Delete each expired raw record of the source. A record with no delete time expires
       retention_days after its last sighting.
    Call the function inside a transaction.
    """
    deleted = stripped = kept = raw_deleted = 0
    cur = await conn.execute("SELECT id FROM core.source WHERE slug = %s", (USER_SOURCE,))
    user_row = await cur.fetchone()
    user_source = int(user_row[0]) if user_row else None
    cur = await conn.execute(
        "SELECT id, slug, retention_days FROM core.source WHERE storage_rule = 'expire' ORDER BY id"
    )
    for source_id, slug, days in await cur.fetchall():
        expired = """
            SELECT id FROM raw.record
             WHERE source_id = %(src)s
               AND (expires_at <= now()
                    OR (expires_at IS NULL AND last_seen_at <= now() - make_interval(days => %(days)s)))
        """
        params = {"src": source_id, "days": int(days)}
        cur = await conn.execute(
            f"""
            SELECT r.entity_id,
                   (SELECT min(o.source_id) FROM raw.record o
                     WHERE o.entity_type = 'event' AND o.entity_id = r.entity_id AND o.is_current
                       AND o.source_id <> %(src)s) AS other_source,
                   EXISTS (SELECT 1 FROM raw.record k
                            WHERE k.entity_type = 'event' AND k.entity_id = r.entity_id
                              AND k.source_id = %(src)s AND k.id NOT IN ({expired})) AS still_live,
                   coalesce(array_agg(DISTINCT u.url) FILTER (WHERE u.url IS NOT NULL), '{{}}') AS urls
              FROM raw.record r
              LEFT JOIN LATERAL (VALUES (r.payload ->> 'url'), (r.source_url)) AS u(url) ON true
             WHERE r.id IN ({expired}) AND r.entity_type = 'event' AND r.entity_id IS NOT NULL
             GROUP BY r.entity_id
             ORDER BY r.entity_id
            """,  # noqa: S608 - the inner query is a constant.
            params,
        )
        for event_id, other_source, still_live, urls in await cur.fetchall():
            if still_live:
                continue
            exists = await conn.execute(_PERSON_DATA_SQL, (event_id,))
            ev = await exists.fetchone()
            if ev is None:
                continue
            event_source, has_person_data = int(ev[0]), bool(ev[1])
            only_this_source = other_source is None and event_source == source_id
            if only_this_source and not has_person_data:
                await conn.execute("DELETE FROM core.event WHERE id = %s", (event_id,))
                await audit(
                    conn,
                    actor=actor,
                    route="events.purge",
                    table="core.event",
                    row_id=event_id,
                    action="delete",
                    channel="job",
                )
                deleted += 1
                continue
            if only_this_source:
                if user_source is None:
                    raise RuntimeError('The source "user" is missing. The purge cannot keep the event row.')
                keeper = user_source
                kept += 1
            else:
                keeper = other_source if other_source is not None else event_source
            await conn.execute(
                _STRIP_SQL,
                {
                    "src": source_id,
                    "keeper": keeper,
                    "id": event_id,
                    "actor": actor,
                    "urls": list(urls),
                    "hosts": _TICKET_HOST_PATTERN,
                    "content": list(_CONTENT_COLUMNS) + ["ticket_urls"],
                },
            )
            await audit(
                conn,
                actor=actor,
                route="events.purge",
                table="core.event",
                row_id=event_id,
                action="update",
                column="ticket_urls",
                channel="job",
            )
            stripped += 1
        cur = await conn.execute(f"DELETE FROM raw.record WHERE id IN ({expired})", params)  # noqa: S608
        raw_deleted += cur.rowcount
        if raw_deleted or deleted or stripped:
            log.info(
                "The purge of source %s deleted %s events and %s raw records. "
                "It removed the content of %s events. %s of them have data of a person.",
                slug,
                deleted,
                raw_deleted,
                stripped,
                kept,
            )
    return PurgeResult(
        events_deleted=deleted, events_stripped=stripped, raw_deleted=raw_deleted, events_kept=kept
    )
