"""OpenStreetMap places, lifecycle tags and campgrounds (work package PLC-02).

Sources: proposal-data-first.md sections 7.1 and 7.2, subsystem-area-intel.md sections 5.3 (B2), 7.1,
7.2 and 8.1, research/poi.md and research/amenity-clusters.md section 4.2.

What the connector does:
1. It sends 3 Overpass queries in each run (weekly schedule places.osm):
   - Utah places: food, drink, shops and entertainment in the box of Salt Lake County and Lehi.
   - Ada County: the same places and tourism=camp_site in the box of Ada County.
   - Utah campgrounds: tourism=camp_site in the part of Utah within 100 miles of Salt Lake County and Lehi.
2. normalize() makes one place candidate for each element. It is a pure function.
   - A current target tag (for example amenity=restaurant) gives status_osm 'open'.
   - A lifecycle tag (disused:, was:, closed:, abandoned: on amenity, shop or craft) or shop=vacant
     gives status_osm 'closed'.
3. The OSM sink (registered for this connector only) writes the candidate to core.place:
   - Scope: a place must be inside Salt Lake County, Lehi or Ada County. A campground must be in Utah
     within 100 miles of Salt Lake County or Lehi, or inside Ada County. Each other point gives no row.
   - Resolve, in this order: the place of the same OSM element from an earlier run, the legacy
     campground row with the same OSM id, a name match (pg_trgm similarity 0.6 or more) within 60 m
     (places) or 250 m (campgrounds). No match: a new row. A lifecycle element with no match gives no row.
   - Link check: a link to a place of another source is good only while the name and the distance
     still match. A mapper can use an element again for the next business. Then the link ends, the old
     place loses the vote of the element, and the element resolves again. A campground link and a link
     to a row of this source always stay.
   - A lifecycle element with no name votes only on the place that it has a link to.
   - Merge: a matched place from another source (for example Overture) gets the OSM status vote,
     opening_hours and cuisine. Empty contact and address columns get the OSM value. A campground row
     and a row of this source get each OSM column by the trust_rank rule. A connector never writes a
     column in locked_fields. Each changed column writes an ops.audit_log row.
4. finish() runs after a complete pull. An element can be absent (deleted, or with no target tag).
   A place that got no element in the run loses its OSM vote. A row of this source is also hidden with
   hidden_by 'rule:osm-gone'. The row shows again when the element comes back. A guard stops this step
   when too many places got no element, because this is usually a source fault.

Limits (subsystem-area-intel.md section 8.1): the provider row osm-overpass has a gap of 30 s between two
requests and a budget of 10 requests each day. The connector also counts the requests of the day in the
ledger before each request, and stops at the code limit of 10. A run sends 3 requests, or 9 at most with
the retries after HTTP 502, 503 or 504.

Attribution: the source row osm has the text "© OpenStreetMap contributors" and the ODbL licence.
The places API sends the attribution of each source of a place.

The connector sends requests only through ctx.http (scout.egress). It never stores an OSM user name.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, ClassVar
from urllib.parse import urlsplit

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.egress.deny import is_denied_host
from scout.egress.http import EgressNetworkError
from scout.ingest.connector import Candidate, Connector, RawItem, RejectRecord, TransientError
from scout.ingest.context import RunContext
from scout.ingest.provider_state import SendRefused
from scout.ingest.registry import register_connector
from scout.ingest.sinks import SinkResult, register_sink
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

CONNECTOR_KEY = "osm-places"
SOURCE_SLUG = "osm"
LEGACY_OSM_SOURCE_SLUG = "legacy-osm"
PROVIDER_KEY = "osm-overpass"
SCHEDULE_KIND = "places.osm"
ACTOR = f"connector:{SOURCE_SLUG}"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"

#: Code limit of requests each day (subsystem-area-intel.md section 8.1). A setting can lower it only.
DAILY_LIMIT = 10
#: Attempts for one query. HTTP 502, 503 and 504 and network errors get a retry after a long wait.
MAX_ATTEMPTS = 3
RETRY_WAITS_S: tuple[float, ...] = (120.0, 300.0)
RETRY_STATUSES = frozenset({502, 503, 504})
#: The Overpass server stops a query after this time. The HTTP timeout is longer.
QUERY_TIMEOUT_S = 180
HTTP_TIMEOUT_S = 240.0
MAX_RESPONSE_BYTES = 64 * 1024 * 1024
#: Outcomes of jobs.request_log that mean "the request left the process".
SENT_OUTCOMES = ("sent", "ok", "http_error", "network_error", "timeout")
DAY_TIMEZONE = "America/Denver"

#: Match rule (PLAN.md row PLC-02, proposal-data-first.md section 3.6 step 3).
MATCH_DISTANCE_M = 60.0
#: Design value for campgrounds. A campground is large, so its OSM center and a legacy point can be far apart.
CAMPGROUND_MATCH_DISTANCE_M = 250.0
MIN_NAME_SIMILARITY = 0.6
#: 100 miles in meters (PLAN.md section 12.3, the same value as the legacy import).
CAMPGROUND_RADIUS_M = 160934.4

#: finish() hides a row of this source with this mark when its element is absent from a complete pull.
RULE_OSM_GONE = "rule:osm-gone"
#: Guard of finish(). More absent places than both limits mean a source fault. Then finish() changes nothing.
GONE_GUARD_MIN = 20
GONE_GUARD_SHARE = 0.2

UTAH_AREA_SLUGS = ("ut-salt-lake-county", "ut-lehi")
ADA_AREA_SLUG = "id-ada-county"
SCOPE_AREA_SLUGS = (*UTAH_AREA_SLUGS, ADA_AREA_SLUG)
#: An outline of the State of Utah (the same polygon as scout/db/migrate_legacy/helpers.sql).
UTAH_OUTLINE_WKT = (
    "POLYGON((-114.053 42.0, -111.047 42.0, -111.047 41.0, -109.041 41.0, "
    "-109.041 37.0, -114.053 37.0, -114.053 42.0))"
)

#: Query boxes as (south, west, north, east). The unit tests prove that each box covers its areas.
UTAH_PLACES_BOX = (40.35, -112.27, 40.93, -111.54)
ADA_BOX = (43.10, -116.52, 43.82, -115.96)
#: Utah within 100 miles of Salt Lake County and Lehi, cut to the Utah outline box.
UTAH_CAMPGROUND_BOX = (38.85, -114.06, 42.0, -109.55)

# ------------------------------------------------------------------ tag rules (subsystem-area-intel.md 7.2)

AMENITY_CATEGORY: Mapping[str, str] = {
    "restaurant": "restaurant",
    "fast_food": "fast_food",
    "cafe": "coffee",
    "bar": "bar",
    "pub": "bar",
    "nightclub": "bar",
    "biergarten": "brewery",
    "cinema": "entertainment",
    "theatre": "entertainment",
    "arts_centre": "entertainment",
}
CRAFT_CATEGORY: Mapping[str, str] = {"brewery": "brewery", "winery": "winery", "distillery": "distillery"}
GROCERY_SHOPS = frozenset(
    {
        "supermarket",
        "grocery",
        "greengrocer",
        "health_food",
        "organic",
        "butcher",
        "cheese",
        "deli",
        "farm",
        "seafood",
        "wholesale",
    }
)
LEISURE_ENTERTAINMENT = frozenset({"bowling_alley", "amusement_arcade", "escape_game", "miniature_golf"})
TOURISM_ENTERTAINMENT = frozenset({"museum", "theme_park", "zoo", "aquarium"})
LIFECYCLE_PREFIXES = ("disused", "was", "closed", "abandoned")
LIFECYCLE_KEYS = ("amenity", "shop", "craft")
CURRENT_KEYS = ("amenity", "shop", "craft", "tourism", "leisure")
WINE_NAME = re.compile(r"\b(wine|vino|enoteca)\b", re.I)
HAS_LETTERS = re.compile(r"[A-Za-z]{3}")
CHECK_DATE = re.compile(r"^(\d{4})-(\d{2})(?:-(\d{2}))?$")
WEBSITE = re.compile(r"^https?://[^\s\"'<>]+$", re.I)


def _amenity_regex() -> str:
    return "^(" + "|".join(sorted(AMENITY_CATEGORY)) + ")$"


def _box(box: tuple[float, float, float, float]) -> str:
    return ",".join(f"{v:.2f}" for v in box)


def places_query_parts(box: tuple[float, float, float, float]) -> list[str]:
    """Return the Overpass statements for food, drink, shops, entertainment and lifecycle tags in a box."""
    b = _box(box)
    lifecycle = "^(" + "|".join(LIFECYCLE_PREFIXES) + "):(" + "|".join(LIFECYCLE_KEYS) + ")$"
    return [
        f'nwr["amenity"~"{_amenity_regex()}"]({b});',
        'nwr["craft"~"^(' + "|".join(sorted(CRAFT_CATEGORY)) + f')$"]({b});',
        f'nwr["microbrewery"="yes"]({b});',
        f'nwr["shop"]({b});',
        'nwr["leisure"~"^(' + "|".join(sorted(LEISURE_ENTERTAINMENT)) + f')$"]({b});',
        'nwr["tourism"~"^(' + "|".join(sorted(TOURISM_ENTERTAINMENT)) + f')$"]({b});',
        f'nwr[~"{lifecycle}"~"."]({b});',
    ]


def campground_query_part(box: tuple[float, float, float, float]) -> str:
    """Return the Overpass statement for campgrounds in a box. Private sites are not in the result."""
    return f'nwr["tourism"="camp_site"]["access"!~"^(private|no)$"]({_box(box)});'


def build_query(parts: Sequence[str]) -> str:
    body = "\n".join(f"  {p}" for p in parts)
    return f"[out:json][timeout:{QUERY_TIMEOUT_S}];\n(\n{body}\n);\nout center meta;"


@dataclass(frozen=True)
class OverpassQuery:
    """One Overpass request of a run. last is true for the final query of the plan."""

    key: str
    text: str
    last: bool = False


#: The most query boxes for the Saved Areas that added a collection area (scout.core.area_coverage).
MAX_SAVED_BOXES = 3
#: A box wider or taller than this (degrees) is not queried. Such a Saved Area adds no listing pull either.
MAX_SAVED_BOX_DEG = 1.0

_SAVED_BOXES_SQL = """
SELECT ST_YMin(g), ST_XMin(g), ST_YMax(g), ST_XMax(g)
  FROM (SELECT ST_Envelope(a.geom::geometry) AS g FROM core.area a
         WHERE a.kind = 'custom' AND a.collect AND NOT a.is_rule_area AND a.hidden_at IS NULL
         ORDER BY a.id) x
"""


def saved_boxes(rows: Iterable[Sequence[float]]) -> list[tuple[float, float, float, float]]:
    """Return the query boxes (south, west, north, east) of the Saved Area collection areas.

    Owner, 2026-11-18: a new Saved Area joins the layer pulls. All boxes go into one box when that box is
    small enough. Else each box is a query, at most MAX_SAVED_BOXES. A box inside a fixed box needs no query.
    """
    fixed = (UTAH_PLACES_BOX, ADA_BOX)
    boxes = []
    for r in rows:
        b = (round(float(r[0]), 5), round(float(r[1]), 5), round(float(r[2]), 5), round(float(r[3]), 5))
        if b[2] - b[0] > MAX_SAVED_BOX_DEG or b[3] - b[1] > MAX_SAVED_BOX_DEG:
            continue
        if any(f[0] <= b[0] and f[1] <= b[1] and f[2] >= b[2] and f[3] >= b[3] for f in fixed):
            continue
        boxes.append(b)
    if not boxes:
        return []
    union = (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )
    if union[2] - union[0] <= MAX_SAVED_BOX_DEG and union[3] - union[1] <= MAX_SAVED_BOX_DEG:
        return [union]
    return boxes[:MAX_SAVED_BOXES]


def plan_queries(extra: Sequence[tuple[float, float, float, float]] = ()) -> list[OverpassQuery]:
    """Return the 3 queries of one run, and one query for each box of the Saved Areas (extra)."""
    queries = [
        OverpassQuery("utah_places", build_query(places_query_parts(UTAH_PLACES_BOX))),
        OverpassQuery(
            "ada_places_campgrounds",
            build_query([*places_query_parts(ADA_BOX), campground_query_part(ADA_BOX)]),
        ),
        OverpassQuery("utah_campgrounds", build_query([campground_query_part(UTAH_CAMPGROUND_BOX)])),
    ]
    for i, box in enumerate(extra, start=1):
        queries.insert(-1, OverpassQuery(f"saved_places_{i}", build_query(places_query_parts(box))))
    last = queries[-1]
    queries[-1] = OverpassQuery(last.key, last.text, last=True)
    return queries


def category_for(tags: Mapping[str, str]) -> str | None:
    """Return the core.place category of a set of current tags, or None for a tag set that is not a target."""
    amenity = tags.get("amenity")
    if tags.get("tourism") == "camp_site":
        return "campground"
    craft = tags.get("craft")
    if craft in CRAFT_CATEGORY:
        return CRAFT_CATEGORY[craft]
    if tags.get("microbrewery") == "yes":
        return "brewery"
    if amenity in ("bar", "pub") and (
        tags.get("drink:wine") in ("served", "yes") or WINE_NAME.search(tags.get("name") or "")
    ):
        return "wine_bar"
    if amenity in AMENITY_CATEGORY:
        return AMENITY_CATEGORY[amenity]
    shop = tags.get("shop")
    if shop and shop != "vacant":
        return "grocery" if shop in GROCERY_SHOPS else "shopping"
    if tags.get("leisure") in LEISURE_ENTERTAINMENT or tags.get("tourism") in TOURISM_ENTERTAINMENT:
        return "entertainment"
    return None


def _lifecycle(tags: Mapping[str, str]) -> tuple[dict[str, str], list[str]] | None:
    """Return the former tags and the former names of a lifecycle element, or None."""
    for prefix in LIFECYCLE_PREFIXES:
        former = {k: tags[f"{prefix}:{k}"] for k in LIFECYCLE_KEYS if tags.get(f"{prefix}:{k}")}
        if former:
            names = [tags[f"{p}:name"] for p in LIFECYCLE_PREFIXES if tags.get(f"{p}:name")]
            return former, names
    return None


def _date(value: str | None) -> date | None:
    if not value:
        return None
    text = value.strip()
    try:
        if "T" in text:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        m = CHECK_DATE.match(text)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3) or 1))
    except ValueError:
        return None
    return None


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:limit] if text else None


def _first(value: str | None) -> str | None:
    return value.split(";")[0].strip() if value else None


def clean_website(value: str | None) -> str | None:
    """Return an http or https URL, or None. A portal host gives None."""
    text = _first(_text(value, 500))
    if not text or not WEBSITE.match(text):
        return None
    try:
        host = urlsplit(text).hostname or ""
    except ValueError:
        return None
    if not host or is_denied_host(host):
        return None
    # The column check of core.place.website is case sensitive. Write the scheme in lower case.
    scheme, rest = text.split(":", 1)
    return scheme.lower() + ":" + rest


def _cuisine(value: str | None) -> list[str]:
    out: list[str] = []
    for part in (value or "").split(";"):
        item = part.strip().lower()[:40]
        if item and item not in out:
            out.append(item)
    return out[:10]


def _stored_tags(tags: Mapping[str, str]) -> dict[str, str]:
    """Return the tags that the place stores: no translated names, short values, 80 keys at most."""
    out: dict[str, str] = {}
    for key in sorted(tags):
        if key.startswith(("name:", "old_name:", "alt_name:")) or len(out) >= 80:
            continue
        value = tags[key]
        if isinstance(value, str):
            out[key[:80]] = value[:255]
    return out


def normalize_element(raw: RawItem) -> list[Candidate]:
    """Return one place candidate for one OSM element, or no candidate for an element that is not a target.

    A lifecycle element with no name gives a candidate with an empty match_names list and no name.
    """
    payload = raw.payload
    if not isinstance(payload, Mapping):
        raise RejectRecord("The OSM record has no JSON object.")
    el_type, el_id = payload.get("type"), payload.get("id")
    if el_type not in ("node", "way", "relation") or not isinstance(el_id, int):
        raise RejectRecord("The OSM record has no valid type and id.")
    lat, lon = payload.get("lat"), payload.get("lon")
    if not isinstance(lat, int | float) or not isinstance(lon, int | float):
        raise RejectRecord("The OSM record has no point.")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise RejectRecord("The OSM record has a point outside the valid range.")
    raw_tags = payload.get("tags") or {}
    if not isinstance(raw_tags, Mapping):
        raise RejectRecord("The OSM record has tags that are not an object.")
    tags = {str(k): str(v) for k, v in raw_tags.items()}

    category = category_for(tags)
    vacant = tags.get("shop") == "vacant"
    name = _text(tags.get("name"), 200)
    if category is not None and not vacant:
        lifecycle = False
        names = [n for n in (name, _text(tags.get("brand"), 200)) if n][:1]
        if category == "campground":
            names = [name] if name and HAS_LETTERS.search(name) else []
    else:
        found = _lifecycle(tags)
        if found is None and not vacant:
            return []
        lifecycle = True
        former, former_names = found if found is not None else ({}, [])
        category = category_for(former) or ("shopping" if vacant else None)
        if category is None:
            return []
        other_current = any(tags.get(k) for k in CURRENT_KEYS) and not vacant
        names = [n for n in former_names if n]
        if tags.get("old_name"):
            names.append(tags["old_name"])
        if name and not other_current:
            names.append(name)
        names = [t for t in (_text(n, 200) for n in names) if t]
    if not names and not lifecycle:
        return []
    match_names = list(dict.fromkeys(names))

    vote_dates = [d for d in (_date(payload.get("timestamp")), _date(tags.get("check_date"))) if d]
    street = _text(tags.get("addr:street"), 150)
    number = _text(tags.get("addr:housenumber"), 20)
    data: dict[str, Any] = {
        "osm_id": f"{el_type}/{el_id}",
        "kind": "campground" if category == "campground" else "place",
        "category": category,
        "name": match_names[0] if match_names else None,
        "match_names": match_names,
        "lat": float(lat),
        "lon": float(lon),
        "lifecycle": lifecycle,
        "status_osm": "closed" if lifecycle else "open",
        "status_osm_at": max(vote_dates).isoformat() if vote_dates else None,
        "address_line": None if lifecycle or not street else (f"{number} {street}" if number else street),
        "city": None if lifecycle else _text(tags.get("addr:city"), 80),
        "postal_code": None if lifecycle else _text(tags.get("addr:postcode"), 10),
        "phone": None if lifecycle else _first(_text(tags.get("phone") or tags.get("contact:phone"), 40)),
        "website": None
        if lifecycle
        else clean_website(tags.get("website") or tags.get("contact:website") or tags.get("url")),
        "opening_hours": None if lifecycle else _text(tags.get("opening_hours"), 255),
        "cuisine": [] if lifecycle else _cuisine(tags.get("cuisine")),
        "brand": None if lifecycle else _text(tags.get("brand"), 100),
        "osm_tags": _stored_tags(tags),
    }
    return [Candidate("place", data)]


# ------------------------------------------------------------------ connector


class OverpassDailyLimit(SendRefused):
    """The provider reached its request limit of the day. The request did not leave.

    The run outcome is "budget".
    """

    outcome = "budget"


_DAY_COUNT_SQL = f"""
SELECT (SELECT count(*) FROM jobs.request_log
         WHERE provider_key = %(key)s
           AND outcome IN ({", ".join(f"'{o}'" for o in SENT_OUTCOMES)})
           AND at >= (date_trunc('day', now() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s)),
       (SELECT daily_request_budget FROM jobs.provider WHERE key = %(key)s)
"""  # noqa: S608 - the IN list is built from constants.


def daily_limit(budget: int | None) -> int:
    """Return the limit of the day: the code limit, or a lower provider setting."""
    return DAILY_LIMIT if budget is None else max(0, min(DAILY_LIMIT, budget))


@register_connector
class OsmPlacesConnector(Connector):
    """Weekly OSM load of places with lifecycle tags and campgrounds (subsystem-area-intel.md B2)."""

    key: ClassVar[str] = CONNECTOR_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = PROVIDER_KEY
    max_duration_s: ClassVar[float] = 2 * 3600.0
    #: Tests replace the waits and the sleep function.
    retry_waits_s: tuple[float, ...] = RETRY_WAITS_S
    sleep: Callable[[float], Awaitable[None]] = staticmethod(asyncio.sleep)

    #: The query boxes of the Saved Areas of this run (prepare()).
    _saved_boxes: tuple[tuple[float, float, float, float], ...] = ()

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        cur = await conn.execute(_SAVED_BOXES_SQL)
        self._saved_boxes = tuple(saved_boxes(await cur.fetchall()))

    def plan(self, area: Any, params: Mapping[str, Any]) -> Sequence[Any]:
        return plan_queries(self._saved_boxes)

    async def _check_daily_limit(self, ctx: RunContext) -> None:
        async with ctx.http.pool.connection() as conn:
            cur = await conn.execute(_DAY_COUNT_SQL, {"key": PROVIDER_KEY, "tz": DAY_TIMEZONE})
            row = await cur.fetchone()
        sent, budget = (int(row[0]), row[1]) if row else (0, None)
        limit = daily_limit(budget)
        if sent >= limit:
            raise OverpassDailyLimit(
                PROVIDER_KEY,
                f"The provider {PROVIDER_KEY} sent {sent} requests today. The limit is {limit}. "
                "The request did not leave. The next run starts from the plan again.",
            )

    async def _send(self, ctx: RunContext, query: OverpassQuery) -> Mapping[str, Any]:
        reason = ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            await self._check_daily_limit(ctx)
            try:
                response = await ctx.http.post(
                    OVERPASS_URL,
                    data={"data": query.text},
                    headers={"Accept": "application/json"},
                    timeout_s=HTTP_TIMEOUT_S,
                    max_bytes=MAX_RESPONSE_BYTES,
                )
            except EgressNetworkError as exc:
                reason = type(exc).__name__
            else:
                if response.status_code == 200:
                    return self._parse(response, query)
                if response.status_code not in RETRY_STATUSES:
                    raise RuntimeError(
                        f"Overpass answered HTTP {response.status_code} to the query {query.key}. "
                        "The run kept no partial data."
                    )
                reason = f"HTTP {response.status_code}"
            if attempt < MAX_ATTEMPTS:
                wait = self.retry_waits_s[min(attempt - 1, len(self.retry_waits_s) - 1)]
                log.warning(
                    "Overpass query %s, attempt %s of %s, failed (%s). The connector waits %.0f s.",
                    query.key,
                    attempt,
                    MAX_ATTEMPTS,
                    reason,
                    wait,
                )
                await self.sleep(wait)
        raise TransientError(
            f"Overpass query {query.key} failed {MAX_ATTEMPTS} times ({reason}). "
            "The run kept no partial data."
        )

    @staticmethod
    def _parse(response: Any, query: OverpassQuery) -> Mapping[str, Any]:
        try:
            body = response.json()
        except ValueError as exc:
            raise RuntimeError(f"The Overpass answer to the query {query.key} is not JSON.") from exc
        if not isinstance(body, Mapping) or not isinstance(body.get("elements"), list):
            raise RuntimeError(f"The Overpass answer to the query {query.key} has no element list.")
        remark = body.get("remark")
        if isinstance(remark, str) and "error" in remark.lower():
            # The server stopped the query. The element list is not complete.
            raise TransientError(
                f"Overpass stopped the query {query.key} before the end. The data is not complete."
            )
        return body

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        query: OverpassQuery = request
        body = await self._send(ctx, query)
        items: list[RawItem] = []
        for el in body["elements"]:
            if not isinstance(el, Mapping) or el.get("type") not in ("node", "way", "relation"):
                continue
            center = el.get("center") if isinstance(el.get("center"), Mapping) else {}
            # Keep only these keys. The user name, the user id and the changeset stay out of the store.
            payload = {
                "type": el.get("type"),
                "id": el.get("id"),
                "lat": el.get("lat", center.get("lat")),
                "lon": el.get("lon", center.get("lon")),
                "timestamp": el.get("timestamp"),
                "version": el.get("version"),
                "tags": el.get("tags") or {},
            }
            items.append(
                RawItem(
                    external_id=f"osm:{el.get('type')}/{el.get('id')}",
                    payload=payload,
                    source_url=f"https://www.openstreetmap.org/{el.get('type')}/{el.get('id')}",
                )
            )
        log.info("Overpass query %s returned %s elements.", query.key, len(items))
        if query.last:
            ctx.mark_complete()
        return items

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Release the votes of the elements that are absent from a complete pull."""
        if not ctx.complete_pull:
            return
        await SINK.release_absent(conn, ctx)

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return normalize_element(raw)


# ------------------------------------------------------------------ sink

#: Columns that OSM can supply, with their SQL type for the audit value.
DATA_COLUMNS = (
    "name",
    "geom",
    "address_line",
    "city",
    "state",
    "postal_code",
    "city_area_id",
    "phone",
    "website",
    "opening_hours",
    "cuisine",
    "brand",
)
VOTE_COLUMNS = ("status_osm", "status_osm_at")
#: Merge into a place of another source (for example Overture): these columns follow the trust rule.
PLACE_MERGE_TRUST = ("opening_hours", "cuisine")
#: Merge into a place of another source: these columns get the OSM value only when they are empty.
PLACE_MERGE_FILL = (
    "phone",
    "website",
    "address_line",
    "city",
    "postal_code",
    "brand",
    "state",
    "city_area_id",
)

_SCOPE_PLACE_SQL = """
WITH pt AS (SELECT ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326) AS g)
SELECT EXISTS (SELECT 1 FROM core.area a
                WHERE (a.slug = ANY(%(utah)s) OR (a.kind = 'custom' AND a.collect AND a.hidden_at IS NULL
                                                  AND a.region = 'utah'))
                  AND ST_Intersects(a.geom::geometry, pt.g)),
       EXISTS (SELECT 1 FROM core.area a
                WHERE (a.slug = %(ada)s OR (a.kind = 'custom' AND a.collect AND a.hidden_at IS NULL
                                            AND a.region = 'boise'))
                  AND ST_Intersects(a.geom::geometry, pt.g)),
       (SELECT a.id FROM core.area a
         WHERE a.kind IN ('city', 'township') AND ST_Intersects(a.geom::geometry, pt.g)
         ORDER BY ST_Area(a.geom), a.id LIMIT 1)
  FROM pt
"""

_SCOPE_CAMPGROUND_SQL = """
WITH pt AS (SELECT ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326) AS g)
SELECT ST_Intersects(ST_GeomFromText(%(outline)s, 4326), pt.g)
         AND EXISTS (SELECT 1 FROM core.area a
                      WHERE a.slug = ANY(%(utah)s) AND ST_DWithin(a.geom, pt.g::geography, %(radius)s)),
       EXISTS (SELECT 1 FROM core.area a WHERE a.slug = %(ada)s AND ST_Intersects(a.geom::geometry, pt.g)),
       (SELECT a.id FROM core.area a
         WHERE a.kind IN ('city', 'township') AND ST_Intersects(a.geom::geometry, pt.g)
         ORDER BY ST_Area(a.geom), a.id LIMIT 1)
  FROM pt
"""

_LINK_SQL = """
SELECT r.entity_id FROM raw.record r JOIN core.place p ON p.id = r.entity_id
 WHERE r.source_id = %s AND r.external_id = %s AND r.entity_type = 'place' AND r.entity_id IS NOT NULL
 ORDER BY r.id DESC LIMIT 1
"""

_MATCH_SQL = """
SELECT p.id
  FROM core.place p
 CROSS JOIN unnest(%(names)s::text[]) AS n(name)
 WHERE p.geom IS NOT NULL
   AND ST_DWithin(p.geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(dist)s)
   AND (p.category = 'campground') = %(campground)s
   AND p.source_id <> %(osm)s
   AND public.similarity(p.name, n.name) >= %(min_sim)s
 ORDER BY p.id = ANY(%(claimed)s),
          p.duplicate_of IS NULL DESC,
          public.similarity(p.name, n.name) DESC,
          ST_Distance(p.geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography),
          p.id
 LIMIT 1
"""

_LINK_CHECK_SQL = """
SELECT p.source_id, p.category, p.tags->'osm'->>'id',
       coalesce(ST_DWithin(p.geom, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography, %(dist)s),
                false),
       EXISTS (SELECT 1 FROM unnest(%(names)s::text[]) AS n(name)
                WHERE public.similarity(p.name, n.name) >= %(min_sim)s)
  FROM core.place p WHERE p.id = %(id)s
"""

_ROW_SQL = """
SELECT id, source_id, category, name, ST_X(geom::geometry) AS lon, ST_Y(geom::geometry) AS lat,
       address_line, city, state, postal_code, city_area_id, phone, website, opening_hours, cuisine, brand,
       status_osm, status_osm_at, tags, field_source, locked_fields, hidden_by
  FROM core.place WHERE id = %s FOR UPDATE
"""

_VOTE_ROW_SQL = """
SELECT source_id, status_osm, status_osm_at, tags->'osm' AS osm, field_source, locked_fields, hidden_at
  FROM core.place WHERE id = %s FOR UPDATE
"""

#: Places that hold a value of this source: a visible row of this source, or an OSM vote.
_TRACKED_SQL = """
SELECT p.id FROM core.place p
 WHERE (p.source_id = %(osm)s AND (p.hidden_at IS NULL OR p.status_osm IS NOT NULL))
    OR (p.status_osm IS NOT NULL AND p.field_source->>'status_osm' = %(osm_text)s)
 ORDER BY p.id
"""

_AUDIT_SQL = """
INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field, old_value, new_value)
VALUES (%s, 'connector', %s, 'core.place', %s, %s, %s, %s, %s)
"""


class AreaSeedMissing(RuntimeError):
    """The scope areas are not in core.area. Load scout/db/seeds/areas.sql first."""


@dataclass
class _RunCache:
    run_id: int
    trust: dict[int, int]
    legacy_osm: int | None
    claimed: set[int] = field(default_factory=set)


def _json_value(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    return value


class OsmPlaceSink:
    """Writes OSM place candidates to core.place. It runs inside the data transaction of the run."""

    def __init__(self) -> None:
        self._cache: _RunCache | None = None

    async def _run_cache(self, conn: AsyncConnection, ctx: RunContext) -> _RunCache:
        if self._cache is not None and self._cache.run_id == ctx.run_id:
            return self._cache
        cur = await conn.execute(
            "SELECT count(DISTINCT slug) FROM core.area WHERE slug = ANY(%s)", (list(SCOPE_AREA_SLUGS),)
        )
        row = await cur.fetchone()
        if not row or int(row[0]) != len(SCOPE_AREA_SLUGS):
            raise AreaSeedMissing(
                "The areas " + ", ".join(SCOPE_AREA_SLUGS) + " are not all in core.area. "
                "Load scout/db/seeds/areas.sql. Then start the run again."
            )
        cur = await conn.execute("SELECT id, trust_rank, slug FROM core.source")
        rows = await cur.fetchall()
        self._cache = _RunCache(
            run_id=ctx.run_id,
            trust={int(r[0]): int(r[1]) for r in rows},
            legacy_osm=next((int(r[0]) for r in rows if r[2] == LEGACY_OSM_SOURCE_SLUG), None),
        )
        return self._cache

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        cache = await self._run_cache(conn, ctx)
        d = candidate.data
        campground = d["kind"] == "campground"
        cur = await conn.execute(
            _SCOPE_CAMPGROUND_SQL if campground else _SCOPE_PLACE_SQL,
            {
                "lon": d["lon"],
                "lat": d["lat"],
                "utah": list(UTAH_AREA_SLUGS),
                "ada": ADA_AREA_SLUG,
                "outline": UTAH_OUTLINE_WKT,
                "radius": CAMPGROUND_RADIUS_M,
            },
        )
        scope = await cur.fetchone()
        assert scope is not None
        in_utah, in_ada, city_area_id = bool(scope[0]), bool(scope[1]), scope[2]
        if not in_utah and not in_ada:
            return SinkResult(entity_id=None)
        values = dict(d)
        values["state"] = "UT" if in_utah else "ID"
        values["city_area_id"] = city_area_id

        place_id = await self._resolve(conn, ctx, cache, d)
        if place_id is None:
            if d["lifecycle"]:
                # A closed place that no other source knows gives no row.
                return SinkResult(entity_id=None)
            new_id = await self._insert(conn, ctx, values)
            cache.claimed.add(new_id)
            return SinkResult(entity_id=new_id, created=True)
        cache.claimed.add(place_id)
        changed = await self._merge(conn, ctx, cache, place_id, values)
        return SinkResult(entity_id=place_id, updated=changed)

    async def _resolve(
        self, conn: AsyncConnection, ctx: RunContext, cache: _RunCache, d: Mapping[str, Any]
    ) -> int | None:
        campground = d["kind"] == "campground"
        cur = await conn.execute(_LINK_SQL, (ctx.source_id, f"osm:{d['osm_id']}"))
        row = await cur.fetchone()
        if row:
            linked = int(row[0])
            if await self._link_is_good(conn, ctx, linked, d):
                return linked
            # The element describes a different business now. The old place loses the vote of this element.
            log.info(
                "The OSM element %s does not match the place %s now. The link ends.", d["osm_id"], linked
            )
            await self._release_vote(conn, ctx, linked, element=d["osm_id"], hide_own=False)
        if campground and cache.legacy_osm is not None:
            cur = await conn.execute(_LINK_SQL, (cache.legacy_osm, f"campgrounds:osm:{d['osm_id']}"))
            row = await cur.fetchone()
            if row:
                return int(row[0])
        if not d["match_names"]:
            # A lifecycle element with no name can vote only through its link.
            return None
        cur = await conn.execute(
            _MATCH_SQL,
            {
                "names": list(d["match_names"]),
                "lon": d["lon"],
                "lat": d["lat"],
                "dist": CAMPGROUND_MATCH_DISTANCE_M if campground else MATCH_DISTANCE_M,
                "campground": campground,
                "osm": ctx.source_id,
                "min_sim": MIN_NAME_SIMILARITY,
                "claimed": sorted(cache.claimed),
            },
        )
        row = await cur.fetchone()
        return int(row[0]) if row else None

    async def _link_is_good(
        self, conn: AsyncConnection, ctx: RunContext, place_id: int, d: Mapping[str, Any]
    ) -> bool:
        """Return True when the place from an earlier run is still the place of the element.

        A row of this source follows its element. A campground keeps its link, because a new name is a
        rename there. A place of another source must still match by name and distance.
        """
        campground = d["kind"] == "campground"
        cur = await conn.execute(
            _LINK_CHECK_SQL,
            {
                "id": place_id,
                "names": list(d["match_names"]),
                "lon": d["lon"],
                "lat": d["lat"],
                "dist": CAMPGROUND_MATCH_DISTANCE_M if campground else MATCH_DISTANCE_M,
                "min_sim": MIN_NAME_SIMILARITY,
            },
        )
        row = await cur.fetchone()
        if row is None:
            return False
        source_id, category, tag_osm_id, near, name_ok = row
        if source_id == ctx.source_id or (campground and category == "campground"):
            return True
        if not near:
            return False
        if not d["match_names"]:
            # No name to compare. The link is good only while the place holds the data of this element.
            return bool(tag_osm_id == d["osm_id"])
        return bool(name_ok)

    async def _release_vote(
        self, conn: AsyncConnection, ctx: RunContext, place_id: int, *, element: str | None, hide_own: bool
    ) -> bool:
        """Remove the OSM vote and the OSM tags of a place. Return True when a column changed.

        element: remove only when the place holds the data of this element. None removes for each element.
        hide_own: also hide a visible row of this source with RULE_OSM_GONE.
        A locked status_osm stays. A row of this source keeps its tags, because they identify the element.
        """
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(_VOTE_ROW_SQL, (place_id,))
        row = await cur.fetchone()
        if row is None:
            return False
        tag: Mapping[str, Any] | None = row["osm"]
        if element is not None and (tag or {}).get("id") != element:
            return False
        own = row["source_id"] == ctx.source_id
        locked = set(row["locked_fields"] or [])
        vote_source = (row["field_source"] or {}).get("status_osm")
        clear_vote = (
            row["status_osm"] is not None
            and "status_osm" not in locked
            and (own or vote_source == ctx.source_id)
        )
        clear_tags = tag is not None and not own and "tags" not in locked
        hide = own and hide_own and row["hidden_at"] is None
        sets: list[str] = []
        audits: list[tuple[str, str, Any, Any]] = []
        if clear_vote:
            sets.append(
                "status_osm = NULL, status_osm_at = NULL, "
                "field_source = field_source - 'status_osm' - 'status_osm_at'"
            )
            audits.append(("update", "status_osm", row["status_osm"], None))
            if row["status_osm_at"] is not None:
                audits.append(("update", "status_osm_at", row["status_osm_at"], None))
        if clear_tags:
            sets.append("tags = tags - 'osm'")
            audits.append(("update", "tags", tag, None))
        if hide:
            sets.append(f"hidden_at = now(), hidden_by = '{RULE_OSM_GONE}'")
            audits.append(("hide", "hidden_by", None, RULE_OSM_GONE))
        if not sets:
            return False
        # The SET list has constant text only. Values are bound.
        await conn.execute(
            f"UPDATE core.place SET {', '.join(sets)}, updated_at = now(), updated_by = %s WHERE id = %s",  # noqa: S608
            (ACTOR, place_id),
        )
        for action, col, old, new in audits:
            await conn.execute(
                _AUDIT_SQL,
                (ACTOR, CONNECTOR_KEY, str(place_id), action, col, Jsonb(_json_value(old)), Jsonb(new)),
            )
        return True

    async def release_absent(self, conn: AsyncConnection, ctx: RunContext) -> int:
        """Release the vote of each place that got no element in this complete pull. Return the count.

        A deleted element and an element with no target tag give no candidate, so their place is not in
        the claimed set of the run. A row of this source is also hidden. The guard stops the step and sets
        complete_pull to false when too many places got no element.
        """
        cache = await self._run_cache(conn, ctx)
        cur = await conn.execute(_TRACKED_SQL, {"osm": ctx.source_id, "osm_text": str(ctx.source_id)})
        tracked = [int(r[0]) for r in await cur.fetchall()]
        absent = [pid for pid in tracked if pid not in cache.claimed]
        if len(absent) > max(GONE_GUARD_MIN, GONE_GUARD_SHARE * len(tracked)):
            log.warning(
                "%s of %s places with OSM data got no element in this run. This is more than the guard "
                "limit. The run released no vote and hid no row. Examine the Overpass answer.",
                len(absent),
                len(tracked),
            )
            ctx.complete_pull = False
            return 0
        released = 0
        for pid in absent:
            released += int(await self._release_vote(conn, ctx, pid, element=None, hide_own=True))
        ctx.counters.rows_updated += released
        if released:
            log.info("%s places lost their OSM vote because their element was absent.", released)
        return released

    async def _insert(self, conn: AsyncConnection, ctx: RunContext, v: Mapping[str, Any]) -> int:
        supplied = [c for c in (*DATA_COLUMNS, "category", *VOTE_COLUMNS) if v.get(c) not in (None, [])]
        field_source = {c: ctx.source_id for c in (*supplied, "geom")}
        cur = await conn.execute(
            """
            INSERT INTO core.place (category, name, geom, address_line, city, state, postal_code,
                                    city_area_id, phone, website, opening_hours, cuisine, brand, tags,
                                    status_osm, status_osm_at, source_id, last_run_id, created_by,
                                    updated_by, field_source)
            VALUES (%(category)s, %(name)s, ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography,
                    %(address_line)s, %(city)s, %(state)s, %(postal_code)s, %(city_area_id)s, %(phone)s,
                    %(website)s, %(opening_hours)s, %(cuisine)s, %(brand)s, %(tags)s, %(status_osm)s,
                    %(status_osm_at)s,
                    %(source_id)s, %(run_id)s, %(actor)s, %(actor)s, %(field_source)s)
            RETURNING id
            """,
            {
                **{c: v.get(c) for c in DATA_COLUMNS if c != "geom"},
                "category": v["category"],
                "lon": v["lon"],
                "lat": v["lat"],
                "cuisine": list(v.get("cuisine") or []),
                "tags": Jsonb({"osm": self._osm_tags(v)}),
                "status_osm": v["status_osm"],
                "status_osm_at": v.get("status_osm_at"),
                "source_id": ctx.source_id,
                "run_id": ctx.run_id,
                "actor": ACTOR,
                "field_source": Jsonb(field_source),
            },
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.execute(_AUDIT_SQL, (ACTOR, CONNECTOR_KEY, str(row[0]), "insert", None, None, None))
        return int(row[0])

    @staticmethod
    def _osm_tags(v: Mapping[str, Any]) -> dict[str, Any]:
        return {"id": v["osm_id"], "tags": v.get("osm_tags") or {}}

    async def _merge(
        self, conn: AsyncConnection, ctx: RunContext, cache: _RunCache, place_id: int, v: Mapping[str, Any]
    ) -> bool:
        """Write the OSM values to an existing place. Return True when a column changed."""
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(_ROW_SQL, (place_id,))
        row = await cur.fetchone()
        assert row is not None
        own = row["source_id"] == ctx.source_id
        locked = set(row["locked_fields"] or [])
        field_source: Mapping[str, Any] = row["field_source"] or {}
        osm_trust = cache.trust.get(ctx.source_id, 60)

        def trust_ok(col: str) -> bool:
            src = field_source.get(col)
            if not isinstance(src, int) or src == ctx.source_id:
                return True
            return cache.trust.get(src, 1000) >= osm_trust

        current = dict(row)
        current["geom"] = (row["lon"], row["lat"]) if row["lon"] is not None else None
        new_values = dict(v)
        new_values["geom"] = (v["lon"], v["lat"])

        if own or row["category"] == "campground":
            trust_cols: tuple[str, ...] = DATA_COLUMNS + (("category",) if own else ())
            fill_cols: tuple[str, ...] = ()
        else:
            trust_cols, fill_cols = PLACE_MERGE_TRUST, PLACE_MERGE_FILL
        if v["lifecycle"]:
            # The data columns of a closed business do not describe the place. Only the vote changes.
            trust_cols, fill_cols = (), ()

        changes: dict[str, Any] = {}
        for col in (*trust_cols, *fill_cols, *VOTE_COLUMNS):
            new = new_values.get(col)
            if col in locked or new in (None, []):
                continue
            old = current.get(col)
            if col in fill_cols and old not in (None, []):
                continue
            if col in trust_cols and not trust_ok(col):
                continue
            if col == "status_osm_at" and isinstance(new, str):
                new = date.fromisoformat(new)
            if col == "geom" and old is not None:
                if abs(old[0] - new[0]) < 5e-6 and abs(old[1] - new[1]) < 5e-6:
                    continue
            elif col == "cuisine":
                if list(old or []) == list(new):
                    continue
            elif old == new:
                continue
            changes[col] = new

        osm_tags = self._osm_tags(v)
        tags_changed = (row["tags"] or {}).get("osm") != osm_tags and "tags" not in locked

        sets: list[str] = []
        params: list[Any] = []
        for col, value in changes.items():
            if col == "geom":
                sets.append("geom = ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography")
                params.extend(value)
            else:
                sets.append(f"{col} = %s")
                params.append(list(value) if col == "cuisine" else value)
        if tags_changed:
            sets.append("tags = tags || jsonb_build_object('osm', %s::jsonb)")
            params.append(Jsonb(osm_tags))
        if changes:
            sets.append("field_source = field_source || %s::jsonb")
            params.append(Jsonb({c: ctx.source_id for c in changes}))
        if sets:
            sets.extend(["updated_at = now()", "updated_by = %s"])
            params.append(ACTOR)
        # The element is back. Remove only the hide of finish(). A hide of a person stays.
        unhide = own and row["hidden_by"] == RULE_OSM_GONE
        if unhide:
            sets.extend(["hidden_at = NULL", "hidden_by = NULL"])
        if own:
            sets.extend(["last_seen_at = now()", "last_run_id = %s"])
            params.append(ctx.run_id)
        if sets:
            # The column names come from the constant lists above. Values are bound.
            await conn.execute(f"UPDATE core.place SET {', '.join(sets)} WHERE id = %s", (*params, place_id))  # noqa: S608
        for col, value in changes.items():
            old = current.get(col)
            if col == "geom":
                old = None if old is None else {"lon": old[0], "lat": old[1]}
                value = {"lon": value[0], "lat": value[1]}
            await conn.execute(
                _AUDIT_SQL,
                (
                    ACTOR,
                    CONNECTOR_KEY,
                    str(place_id),
                    "update",
                    col,
                    Jsonb(_json_value(old)),
                    Jsonb(_json_value(value)),
                ),
            )
        if tags_changed:
            await conn.execute(
                _AUDIT_SQL,
                (
                    ACTOR,
                    CONNECTOR_KEY,
                    str(place_id),
                    "update",
                    "tags",
                    Jsonb((row["tags"] or {}).get("osm")),
                    Jsonb(osm_tags),
                ),
            )
        if unhide:
            await conn.execute(
                _AUDIT_SQL,
                (
                    ACTOR,
                    CONNECTOR_KEY,
                    str(place_id),
                    "unhide",
                    "hidden_by",
                    Jsonb(RULE_OSM_GONE),
                    Jsonb(None),
                ),
            )
        return bool(changes or tags_changed or unhide)


SINK = OsmPlaceSink()
register_sink("place", SINK, connector_key=CONNECTOR_KEY)
register_schedule_kind(SCHEDULE_KIND, CONNECTOR_KEY)
