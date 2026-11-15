"""Optional Google place IDs of places (work package OPT-LAYERS, research/poi.md section 8.3).

The connector asks the Google Places API (New), Text Search, for the place ID of a place. It stores
the ID in core.place.google_place_id. The place card uses the ID in the link "Open in Google Maps".

Money guard (the tests of these rules come first, tests/connectors/test_opt_layers_unit.py):
1. The field mask is the constant FIELD_MASK = "places.id". Google bills a request with only this
   mask as "Text Search Essentials (IDs Only)", which has no charge. Another field has a price.
   No param and no setting can change the mask.
2. A response with a field other than "id" in a place stops the requests of the run. The mask did not
   apply. The worker turns off the provider, so that no later run sends a request. The owner turns it on
   again after a check of the billing report.
3. One run sends RUN_LIMIT requests or fewer. One day has DAILY_LIMIT requests or fewer
   (America/Denver day, counted in the ledger). A setting can lower a limit only.
4. A place gets one lookup each LOOKUP_DAYS days at most (jobs.google_place_lookup).
   Thus a place with no Google match does not cost a request each day.
   Exception: a lookup with the outcome "error" gets a new lookup after ERROR_RETRY_DAYS days.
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

Failure rules (the runner writes the sink rows only when the run ends ok):
12. A failure after the first good answer of the run ends the request loop, not the run. The run then
    ends ok and writes the lookups that were done. Thus the next run does not send them again.
    A failure before the first good answer fails the run, as before.
13. HTTP 400, or a 200 response that the connector cannot read, is a failure of one place. The place gets
    a lookup row with the outcome "error" and the loop continues. Thus one bad place does not block the
    places after it.
14. MAX_ERROR_STREAK such failures in sequence end the request loop. A bad key gives HTTP 400 for each
    place. With no good answer in the run, the run then fails and writes no lookup.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from scout.connectors.events_common import DailyLimitReached, requests_left_today
from scout.connectors.optional.common import KeyMissing, read_secret
from scout.connectors.optional.place_fields import set_place_field
from scout.egress.http import EgressNetworkError
from scout.ingest.connector import AreaRef, Candidate, Connector, RawItem, RejectRecord, TransientError
from scout.ingest.context import RunContext
from scout.ingest.provider_state import SendRefused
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
#: A lookup with the outcome "error" gets a new lookup after this number of days.
ERROR_RETRY_DAYS = 30
#: This number of place failures in sequence ends the request loop of the run.
MAX_ERROR_STREAK = 3
# Half edge of the search box in degrees: about 220 m north to south and about 170 m east to west.
BOX_HALF_DEG = 0.002
PAGE_SIZE = 2
#: Place categories that get a lookup. The params value categories can name a part of this list only.
CATEGORIES: tuple[str, ...] = ("restaurant", "coffee", "bar", "wine_bar", "brewery", "winery", "distillery")
OUTCOMES = frozenset({"match", "none", "ambiguous", "error"})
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
   AND (g.place_id IS NULL OR g.looked_up_at < now() - make_interval(
          days => CASE WHEN g.outcome = 'error' THEN %(error_days)s ELSE %(days)s END))
 ORDER BY (g.place_id IS NOT NULL), p.id
 LIMIT %(limit)s
"""

_LOOKUP_UPSERT = """
INSERT INTO jobs.google_place_lookup (place_id, outcome, looked_up_at, run_id)
VALUES (%s, %s, now(), %s)
ON CONFLICT (place_id) DO UPDATE
   SET outcome = EXCLUDED.outcome, looked_up_at = EXCLUDED.looked_up_at, run_id = EXCLUDED.run_id
"""


_DISABLE_SQL = """
UPDATE jobs.provider SET enabled = false, pause_reason = %(reason)s, updated_at = now() WHERE key = %(key)s
"""

_NOTIFY_SQL = """
INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
VALUES (NULL, 'provider.disabled', 'alert', %(title)s, %(body)s, '/jobs', %(refs)s)
"""

FIELD_MASK_REASON = (
    "A Google response had a field other than id. The field mask did not apply. "
    "The worker disabled the provider, because such a request can have a price."
)


class GoogleResponseError(RuntimeError):
    """The Google Places API returned a response that the connector cannot use."""


class FieldMaskError(GoogleResponseError):
    """A place of the response has a field other than "id". The request can have a price."""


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

    Raise GoogleResponseError for a bad body or a bad ID. Raise FieldMaskError for a place with a field
    other than "id".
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
            raise FieldMaskError(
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


def _item(place_id: int, outcome: str, google_id: str | None) -> RawItem:
    """Return the raw record of one lookup. It holds the Scout place id, the outcome and the ID only."""
    return RawItem(
        external_id=f"place:{place_id}",
        payload={"place_id": place_id, "outcome": outcome, "google_place_id": google_id},
    )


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
        #: Count of the answers of the run that gave a lookup result (match, none or ambiguous).
        self._good = 0
        #: Count of the place failures in sequence (rule 13).
        self._error_streak = 0
        #: Reason of the end of the request loop, or None. With a reason, fetch() sends no request.
        self._stopped: str | None = None

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Read the key and the places of the run. A reprocess run needs neither."""
        self._targets = []
        self._sent = 0
        self._good = 0
        self._error_streak = 0
        self._stopped = None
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
            {
                "categories": run_categories(ctx.params),
                "days": LOOKUP_DAYS,
                "error_days": ERROR_RETRY_DAYS,
                "limit": self._limit,
            },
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

    def _stop(self, ctx: RunContext, reason: str) -> None:
        """End the request loop. The run continues and writes the lookups that were done."""
        self._stopped = reason
        ctx.log.warning(
            "The place ID run stops its requests after %s requests with %s lookup results. Cause: %s",
            self._sent,
            self._good,
            reason,
        )

    def _fail_or_stop(self, ctx: RunContext, exc: Exception) -> list[RawItem]:
        """Rule 12: before the first good answer, fail the run. After it, end the request loop only."""
        if self._good == 0:
            raise exc
        self._stop(ctx, str(exc))
        return []

    async def _field_mask_failure(self, ctx: RunContext) -> None:
        """Rule 2: turn off the provider and tell the admin. No later run sends a request."""
        ctx.log.error("%s", FIELD_MASK_REASON)
        await ctx.http.note_failure("field_mask")
        async with ctx.http.pool.connection() as conn, conn.transaction():
            await conn.execute(_DISABLE_SQL, {"key": KEY, "reason": FIELD_MASK_REASON})
            await conn.execute(
                _NOTIFY_SQL,
                {
                    "title": f"Provider {KEY} is disabled",
                    "body": FIELD_MASK_REASON + " Open the Google Cloud billing report. "
                    "Enable the provider again on the Jobs page only when the cost is 0 USD.",
                    "refs": Jsonb({"provider": KEY, "reason": "field_mask"}),
                },
            )

    def _place_error(self, ctx: RunContext, request: Target, detail: str) -> list[RawItem]:
        """Rules 13 and 14: give the place the outcome "error". End the loop after a sequence of them."""
        self._error_streak += 1
        ctx.log.warning("The place %s got no lookup result: %s", request.place_id, detail)
        if self._error_streak >= MAX_ERROR_STREAK:
            message = (
                f"{self._error_streak} places in sequence got no lookup result. Last cause: {detail} "
                "Check the key and its API restriction."
            )
            if self._good == 0:
                raise GoogleResponseError(message)
            self._stop(ctx, message)
        return [_item(request.place_id, "error", None)]

    async def fetch(self, ctx: RunContext, request: Target) -> Iterable[RawItem]:
        if self._stopped is not None:
            return []
        if self._api_key is None:
            raise KeyMissing("No Google Places API key. The run sent no request.")
        if self._sent >= min(self._limit, RUN_LIMIT):
            raise DailyLimitReached(KEY, f"The run reached its limit of {self._limit} requests.")
        self._sent += 1
        try:
            response = await ctx.http.post(
                SEARCH_URL, headers=search_headers(self._api_key), json=search_body(request)
            )
        except (SendRefused, EgressNetworkError) as exc:
            # HTTP 403 or 429 (the gate paused the provider), a pause, or no complete response.
            return self._fail_or_stop(ctx, exc)
        status = response.status_code
        if status >= 500:
            return self._fail_or_stop(
                ctx, TransientError(f"The Google Places API returned HTTP {status}. Try the run again later.")
            )
        if status == 400:
            return self._place_error(ctx, request, "The Google Places API returned HTTP 400.")
        if status != 200:
            return self._fail_or_stop(
                ctx,
                GoogleResponseError(
                    f"The Google Places API returned HTTP {status}. Check the key and its API restriction."
                ),
            )
        try:
            outcome, google_id = read_result(response.json())  # type: ignore[attr-defined]
        except FieldMaskError as exc:
            await self._field_mask_failure(ctx)
            return self._fail_or_stop(ctx, exc)
        except ValueError:
            return self._place_error(ctx, request, "The Google Places API response is not JSON.")
        except GoogleResponseError as exc:
            return self._place_error(ctx, request, str(exc))
        self._good += 1
        self._error_streak = 0
        return [_item(request.place_id, outcome, google_id)]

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
