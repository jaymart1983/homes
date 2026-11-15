"""Optional Google place IDs of places (work package OPT-LAYERS, research/poi.md section 8.3).

The connector asks the Google Places API (New), Text Search, for the place ID of a place. It stores
the ID in core.place.google_place_id. The place card uses the ID in the link "Open in Google Maps".

Money guard (the tests of these rules come first, tests/connectors/test_opt_layers_unit.py):
1. The field mask is the constant FIELD_MASK = "places.id". Google bills a request with only this
   mask as "Text Search Essentials (IDs Only)", which has no charge. Another field has a price.
   No param and no setting can change the mask.
2. A response with a field other than "id" in a place stops the run. The mask did not apply.
3. One run sends RUN_LIMIT requests or fewer. One day has DAILY_LIMIT requests or fewer
   (America/Denver day, counted in the ledger). A setting can lower a limit only.
4. A place gets one lookup each LOOKUP_DAYS days at most (jobs.google_place_lookup).
   Thus a place with no Google match does not cost a request each day.
5. Without a key the run stops before the first request.

Other rules:
6. The provider row google-place-ids is off after install. The schedule row is off too.
7. The key comes from SCOUT_GOOGLE_PLACES_API_KEY or from the file in SCOUT_GOOGLE_PLACES_API_KEY_FILE
   (default /run/secrets/google_places_key). The key goes only in the header X-Goog-Api-Key.
8. The search text is the name and the address of the place. The search box is about 200 m around
   the point of the place. One result is a match. Two or more results are "ambiguous" and give no ID.
9. Storage: only the place ID (Google policy). The raw record holds the Scout place id, the outcome
   and the ID. It holds no other Google content.
10. A locked column google_place_id never changes. A lookup with no match never removes a stored ID.
11. Places with a closed status get no lookup.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from scout.connectors.events_common import DailyLimitReached, requests_left_today
from scout.connectors.optional.common import KeyMissing, read_secret
from scout.connectors.optional.place_fields import set_place_field
from scout.ingest.connector import AreaRef, Candidate, Connector, RawItem, RejectRecord, TransientError
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.ingest.sinks import SinkResult, register_sink
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

KEY = "google-place-ids"
SCHEDULE_KIND = "optional.google_place_ids"
API_HOST = "places.googleapis.com"
SEARCH_URL = f"https://{API_HOST}/v1/places:searchText"
#: The only field of each request. Do not add a field: each other field has a price.
FIELD_MASK = "places.id"
KEY_ENV = "SCOUT_GOOGLE_PLACES_API_KEY"
KEY_FILE_ENV = "SCOUT_GOOGLE_PLACES_API_KEY_FILE"
DEFAULT_KEY_FILE = "/run/secrets/google_places_key"
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_PLACE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,300}$")
RUN_LIMIT = 100
DAILY_LIMIT = 300
LOOKUP_DAYS = 365
# Half edge of the search box in degrees: about 220 m north to south and about 170 m east to west.
BOX_HALF_DEG = 0.002
PAGE_SIZE = 2
#: Place categories that get a lookup. The params value categories can name a part of this list only.
CATEGORIES: tuple[str, ...] = ("restaurant", "coffee", "bar", "wine_bar", "brewery", "winery", "distillery")
OUTCOMES = frozenset({"match", "none", "ambiguous"})
MAX_QUERY_CHARS = 200

_TARGETS_SQL = """
SELECT p.id, p.name, p.address_line, p.city, p.state,
       ST_Y(p.geom::geometry) AS lat, ST_X(p.geom::geometry) AS lon
  FROM core.place p
  LEFT JOIN jobs.google_place_lookup g ON g.place_id = p.id
 WHERE p.google_place_id IS NULL
   AND p.hidden_at IS NULL AND p.duplicate_of IS NULL AND p.review_state = 'accepted'
   AND p.geom IS NOT NULL AND p.status <> 'closed'
   AND p.category = ANY (%(categories)s)
   AND NOT 'google_place_id' = ANY (p.locked_fields)
   AND (g.place_id IS NULL OR g.looked_up_at < now() - make_interval(days => %(days)s))
 ORDER BY (g.place_id IS NOT NULL), p.id
 LIMIT %(limit)s
"""

_LOOKUP_UPSERT = """
INSERT INTO jobs.google_place_lookup (place_id, outcome, looked_up_at, run_id)
VALUES (%s, %s, now(), %s)
ON CONFLICT (place_id) DO UPDATE
   SET outcome = EXCLUDED.outcome, looked_up_at = EXCLUDED.looked_up_at, run_id = EXCLUDED.run_id
"""


class GoogleResponseError(RuntimeError):
    """The Google Places API returned a response that the connector cannot use."""


@dataclass(frozen=True)
class Target:
    """One place that needs a lookup."""

    place_id: int
    name: str
    address_line: str | None
    city: str | None
    state: str | None
    lat: float
    lon: float


def run_limit(params: Mapping[str, Any]) -> int:
    """Return the request limit of the run. The params value limit can lower RUN_LIMIT only."""
    value = params.get("limit")
    if value is None:
        return RUN_LIMIT
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError("The params value limit must be a whole number of 1 or more.")
    return min(value, RUN_LIMIT)


def run_categories(params: Mapping[str, Any]) -> list[str]:
    """Return the categories of the run. The params value categories can name a part of CATEGORIES only."""
    value = params.get("categories")
    if value is None:
        return list(CATEGORIES)
    if not isinstance(value, list) or not value or not all(isinstance(c, str) for c in value):
        raise ValueError("The params value categories must be a list of category keys.")
    unknown = sorted(set(value) - set(CATEGORIES))
    if unknown:
        raise ValueError(f"The place ID lookup does not cover the category {', '.join(unknown)}.")
    return sorted(set(value))


def search_text(target: Target) -> str:
    """Return the search text: name, address, city and state of the place."""
    parts = [target.name, target.address_line, target.city, target.state]
    text = ", ".join(" ".join(p.split()) for p in parts if isinstance(p, str) and p.strip())
    return text[:MAX_QUERY_CHARS]


def search_headers(key: str) -> dict[str, str]:
    """Return the request headers. The field mask is always FIELD_MASK."""
    return {"X-Goog-Api-Key": key, "X-Goog-FieldMask": FIELD_MASK}


def search_body(target: Target) -> dict[str, Any]:
    """Return the JSON body of one Text Search request."""
    return {
        "textQuery": search_text(target),
        "pageSize": PAGE_SIZE,
        "locationRestriction": {
            "rectangle": {
                "low": {
                    "latitude": round(target.lat - BOX_HALF_DEG, 6),
                    "longitude": round(target.lon - BOX_HALF_DEG, 6),
                },
                "high": {
                    "latitude": round(target.lat + BOX_HALF_DEG, 6),
                    "longitude": round(target.lon + BOX_HALF_DEG, 6),
                },
            }
        },
    }


def read_result(body: Any) -> tuple[str, str | None]:
    """Return (outcome, place ID) of a Text Search response.

    Raise GoogleResponseError for a bad body, a bad ID or a place with a field other than "id".
    """
    if not isinstance(body, Mapping):
        raise GoogleResponseError("The Google response is not a JSON object.")
    places = body.get("places", [])
    if not isinstance(places, list):
        raise GoogleResponseError("The value places of the Google response is not a list.")
    ids: list[str] = []
    for place in places:
        if not isinstance(place, Mapping):
            raise GoogleResponseError("A place of the Google response is not an object.")
        if set(place) != {"id"}:
            raise GoogleResponseError(
                "A place of the Google response has a field other than id. The field mask did not apply. "
                "The run stops, because such a request can have a price."
            )
        place_id = place["id"]
        if not isinstance(place_id, str) or not _PLACE_ID_RE.match(place_id):
            raise GoogleResponseError("A place ID of the Google response has a form that is not valid.")
        ids.append(place_id)
    if not ids:
        return "none", None
    if len(set(ids)) > 1:
        return "ambiguous", None
    return "match", ids[0]


@register_connector
class GooglePlaceIdConnector(Connector):
    """Place IDs for places with no ID. One run sends one request for each place, RUN_LIMIT at most."""

    key = KEY
    source_slug = KEY
    provider_key = KEY
    run_kind = "enrich"
    max_duration_s = 1800.0

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env = env
        self._api_key: str | None = None
        self._targets: list[Target] = []
        self._sent = 0
        self._limit = 0

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Read the key and the places of the run. A reprocess run needs neither."""
        self._targets = []
        self._sent = 0
        if ctx.run_kind == "reprocess":
            return
        self._api_key = read_secret(KEY_ENV, KEY_FILE_ENV, DEFAULT_KEY_FILE, _KEY_RE, self._env)
        if self._api_key is None:
            raise KeyMissing(
                f"No Google Places API key. Set {KEY_ENV} or put the key in the file of {KEY_FILE_ENV} "
                f"(default {DEFAULT_KEY_FILE}). The run sent no request."
            )
        left, limit = await requests_left_today(ctx.http.pool, KEY, DAILY_LIMIT)
        if left <= 0:
            raise DailyLimitReached(
                KEY, f"The provider {KEY} sent {limit} requests today. The limit is {limit}. No request left."
            )
        self._limit = min(run_limit(ctx.params), left)
        cur = await conn.execute(
            _TARGETS_SQL,
            {"categories": run_categories(ctx.params), "days": LOOKUP_DAYS, "limit": self._limit},
        )
        self._targets = [
            Target(int(r[0]), str(r[1]), r[2], r[3], r[4], float(r[5]), float(r[6]))
            for r in await cur.fetchall()
        ]
        ctx.log.info(
            "The place ID run has %s places. The limit of the run is %s.", len(self._targets), self._limit
        )

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[Target]:
        return list(self._targets)

    async def fetch(self, ctx: RunContext, request: Target) -> Iterable[RawItem]:
        if self._api_key is None:
            raise KeyMissing("No Google Places API key. The run sent no request.")
        if self._sent >= min(self._limit, RUN_LIMIT):
            raise DailyLimitReached(KEY, f"The run reached its limit of {self._limit} requests.")
        self._sent += 1
        response = await ctx.http.post(
            SEARCH_URL, headers=search_headers(self._api_key), json=search_body(request)
        )
        status = response.status_code
        if status >= 500:
            raise TransientError(f"The Google Places API returned HTTP {status}. Try the run again later.")
        if status != 200:
            raise GoogleResponseError(
                f"The Google Places API returned HTTP {status}. Check the key and its API restriction."
            )
        try:
            body = response.json()  # type: ignore[attr-defined]
        except ValueError:
            raise GoogleResponseError("The Google Places API response is not JSON.") from None
        outcome, google_id = read_result(body)
        return [
            RawItem(
                external_id=f"place:{request.place_id}",
                payload={"place_id": request.place_id, "outcome": outcome, "google_place_id": google_id},
            )
        ]

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        payload = raw.payload
        if not isinstance(payload, Mapping):
            raise RejectRecord("The raw record has no JSON object.")
        place_id, outcome, google_id = (
            payload.get("place_id"),
            payload.get("outcome"),
            payload.get("google_place_id"),
        )
        if not isinstance(place_id, int) or isinstance(place_id, bool) or place_id < 1:
            raise RejectRecord("The raw record has no Scout place id.")
        if outcome not in OUTCOMES:
            raise RejectRecord("The raw record has no valid outcome.")
        if outcome == "match":
            if not isinstance(google_id, str) or not _PLACE_ID_RE.match(google_id):
                raise RejectRecord("The raw record has no valid Google place ID.")
        else:
            google_id = None
        return [Candidate("place", {"place_id": place_id, "outcome": outcome, "google_place_id": google_id})]


class GooglePlaceIdSink:
    """Writes the place ID of a match and the lookup state of each lookup."""

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        data = candidate.data
        place_id = int(data["place_id"])
        cur = await conn.execute("SELECT 1 FROM core.place WHERE id = %s", (place_id,))
        if await cur.fetchone() is None:
            # The place was removed after the lookup.
            return SinkResult(entity_id=None)
        if ctx.run_kind != "reprocess":
            # A reprocess run sends no request. It must not move the lookup time.
            await conn.execute(_LOOKUP_UPSERT, (place_id, data["outcome"], ctx.run_id))
        changed = False
        if data["outcome"] == "match":
            changed = await set_place_field(conn, ctx, place_id, "google_place_id", data["google_place_id"])
        return SinkResult(entity_id=place_id, updated=changed)


SINK = GooglePlaceIdSink()
register_sink("place", SINK, connector_key=KEY)
register_schedule_kind(SCHEDULE_KIND, KEY)
