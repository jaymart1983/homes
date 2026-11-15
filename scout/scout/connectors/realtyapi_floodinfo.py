"""RealtyAPI floodInfo batch for the flood line (work package PC-7).

Source: subsystem-property-context.md section 6.3, step 6 ("floodInfo rule"), section 7 and PLAN.md section 5.

floodInfo rule:
1. A daily worker batch (schedule insurance.floodinfo) selects listings with no floodInfo result that are
   in a FEMA A or V zone, or that a person saved (a favorite mark).
2. The batch takes the APN from the detail response (core.listing_detail.parcel_apn). If there is no detail,
   it takes the APN from the matched county parcel. A listing with no APN or no known county gets no request.
   The batch sends the APN as the source gives it. The APN can have letters, digits, spaces, dots, dashes,
   colons and slashes (Utah County shows a serial as 13:023:0112). The selection refuses another APN in
   the SQL filter, so such a listing does not use a place of the run.
3. Each call costs 1 credit. A monthly cap of FLOOD_INFO_MONTHLY_CAP (200) calls stops the batch.
   The month is the calendar month in America/Denver time. The calls of the month are the requests of the
   runs of the source realtyapi-floodinfo (the same count as the Jobs page, scout.api.jobs).
4. The backfill of zone A or V listings is spread over the month: one run takes at most the room of the cap
   divided by the days that remain in the month. Saved listings go first and do not wait for this pace.
5. A UI tap or an MCP tool never starts a call. Only the schedule or the owner command starts a run.

Run (connector realtyapi-floodinfo, run kind "enrich", provider realtyapi-redfin):
1. prepare() takes the provider lock. It plans no request when another run of the provider holds the lock
   or has not finished (for example the daily search run or the detail run of each hour). The run does not
   wait, because the detail run stops when it sees another open run of the provider. Instead, the run makes
   the schedule insurance.floodinfo due again after BUSY_RETRY_MINUTES, when the schedule is on and is not
   due sooner. Thus a busy provider moves the batch by minutes, not by 1 day. The daily time of the schedule
   then moves to the time of the retry.
   prepare() reads the budget room of the provider, as the detail job does
   (scout.connectors.realtyapi_redfin_detail.run_size()).
2. fetch() sends GET /floodInfo with fipsCode, apn, lat and lng through ctx.http (scout.egress).
   The response of each listing becomes one raw record (external_id listing:<id>:floodinfo). The framework
   commits it at once, so a later stop of the run keeps the paid result.
3. An HTTP 400 or 404 gives a raw record with an error and no data. The listing then has a result and gets
   no new request. Another refused request (budget, pause, server error, network error) stops the batch.
4. normalize() reads the data object. The sink of this connector writes core.listing_context.flood_factor and
   calculates the insurance estimate of the listing again (scout.records.insurance).
5. A reprocess run reads the stored raw records and writes the same rows. It sends 0 requests.

No log line and no error of this module holds a listing value or the key.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

import psycopg

from scout.connectors.realtyapi_redfin_client import (
    BASE_URL,
    PROVIDER_KEY,
    ApiKey,
    http_category,
)
from scout.connectors.realtyapi_redfin_detail import (
    listing_run_open,
    month_search_reserve,
    run_size,
    search_reserve,
    take_provider_lock,
)
from scout.egress import budget
from scout.ingest import sinks
from scout.ingest.connector import Candidate, Connector, RawItem, RejectRecord, SkipRecord
from scout.ingest.errors import RunStopped, is_network_error
from scout.ingest.provider_state import SendRefused
from scout.ingest.registry import register_connector
from scout.ingest.sinks import SinkResult
from scout.jobs import usage
from scout.jobs.kinds import register_schedule_kind
from scout.records import insurance

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.ingest.connector import AreaRef
    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

CONNECTOR_KEY = usage.FLOOD_INFO_SOURCE
SOURCE_SLUG = usage.FLOOD_INFO_SOURCE
SCHEDULE_KIND = "insurance.floodinfo"
FLOOD_PATH = "/floodInfo"
MONTHLY_CAP = usage.FLOOD_INFO_MONTHLY_CAP
TIME_ZONE = budget.BUDGET_TIMEZONE
#: Calls of one run, when the run gives no max_calls parameter. The cap of the month also applies.
DEFAULT_MAX_CALLS = MONTHLY_CAP
#: The data fields of a floodInfo response that the raw record keeps (research/realtyapi-structure.md 8.1).
DATA_KEYS: tuple[str, ...] = (
    "fsid",
    "floodFactor",
    "environmentalRisk",
    "riskDirection",
    "femaZones",
    "lowInsurancePrice",
    "highInsurancePrice",
    "numberOfProviders",
    "ffLink",
)
_EXTERNAL_RE = re.compile(r"^listing:([0-9]{1,18}):floodinfo$")
#: The APN rule (module rule 2). The same pattern is valid in Python and in PostgreSQL.
#: A colon is in the Utah County serial. A slash is in some county forms. Each one is safe in a query value.
APN_PATTERN = r"^[A-Za-z0-9 .:/-]{1,40}$"
_APN_RE = re.compile(APN_PATTERN)
#: Minutes until the schedule is due again, after a run that found the provider busy (module run rule 1).
BUSY_RETRY_MINUTES = 15

# NFHL zone codes of group A (zones A and V). The same rule as scout.records.insurance.zone_group().
ZONE_A_PATTERN = insurance.ZONE_A_PATTERN


# ------------------------------------------------------------------------------------------ data types


@dataclass(frozen=True)
class FloodTask:
    """One planned floodInfo call."""

    listing_id: int
    county_fips: str
    apn: str
    lon: float
    lat: float
    saved: bool

    def params(self) -> dict[str, str]:
        """Return the query parameters of GET /floodInfo (research/realtyapi-test.md 12.2)."""
        return {
            "fipsCode": self.county_fips,
            "apn": self.apn,
            "lat": f"{self.lat:.6f}",
            "lng": f"{self.lon:.6f}",
        }


@dataclass
class FloodStats:
    """Counts of one run. They hold no listing value."""

    used_before: int = 0
    planned_saved: int = 0
    planned_zone: int = 0
    received: int = 0
    no_data: int = 0
    errors: dict[str, int] = field(default_factory=dict)
    stop_reason: str | None = None


# ------------------------------------------------------------------------------------------ pure rules


def external_id(listing_id: int) -> str:
    return insurance.FLOOD_INFO_EXTERNAL_ID.format(listing_id=int(listing_id))


def listing_id_of(external: str) -> int | None:
    match = _EXTERNAL_RE.match(external)
    return int(match.group(1)) if match else None


def apn_valid(apn: str) -> bool:
    """Return True when the APN has only the permitted characters and 1 to 40 of them."""
    return _APN_RE.fullmatch(apn) is not None


def max_calls_param(params: Mapping[str, Any]) -> int:
    """Return the run limit from the parameter max_calls. A bad value raises ValueError."""
    value = params.get("max_calls", DEFAULT_MAX_CALLS)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MONTHLY_CAP:
        raise ValueError(f"The parameter max_calls must be a whole number from 1 to {MONTHLY_CAP}.")
    return value


def cap_room(used: int, cap: int = MONTHLY_CAP) -> int:
    """Return the calls that the monthly cap still permits."""
    return max(0, cap - max(0, used))


def zone_pace(room: int, days_left: int) -> int:
    """Return the zone backfill calls of one daily run: the room divided by the days left, rounded up."""
    if room <= 0:
        return 0
    return math.ceil(room / max(1, days_left))


def plan_limits(
    *, used: int, days_left: int, max_calls: int, budget_room: int, saved_found: int
) -> tuple[int, int]:
    """Return (saved calls, zone calls) of one run.

    Saved listings go first. Each value stays inside the cap, the run limit and the budget room.
    """
    limit = min(cap_room(used), max_calls, max(0, budget_room))
    saved = min(saved_found, limit)
    room_after = cap_room(used + saved)
    zone = min(limit - saved, zone_pace(room_after, days_left))
    return saved, max(0, zone)


def data_subset(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return the kept fields of the data object."""
    return {k: data[k] for k in DATA_KEYS if k in data}


def raw_payload(task: FloodTask, body: Any) -> dict[str, Any]:
    """Return the raw record payload of a 200 response: the query and the kept data fields."""
    query = task.params()
    if not isinstance(body, Mapping):
        return {"query": query, "error": "not_object"}
    data = body.get("data")
    if not isinstance(data, Mapping):
        return {"query": query, "status": body.get("status"), "error": "no_data"}
    return {"query": query, "status": body.get("status"), "data": data_subset(data)}


# ------------------------------------------------------------------------------------------ SQL


#: Listings with no floodInfo result: saved listings, or zone A or V listings (module rule 1).
#: The county FIPS code is the code of the matched parcel, else the code of the state and the county name
#: (the same rule as scout.records.insurance.county_of()).
#: The APN filter is in the query. Thus a refused APN does not use a place of the LIMIT.
_CANDIDATES_SQL = r"""
SELECT l.id, k.fips, k.apn, ST_X(l.geom::geometry), ST_Y(l.geom::geometry), s.saved
  FROM core.listing l
  LEFT JOIN core.listing_context c ON c.listing_id = l.id
  LEFT JOIN core.parcel p ON p.id = c.parcel_id
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
 CROSS JOIN LATERAL (
       SELECT upper(btrim(l.state)) AS st,
              upper(btrim(regexp_replace(l.county, '\s+County$', '', 'i'))) AS name) n
 CROSS JOIN LATERAL (
       SELECT coalesce(p.county_fips,
                       CASE WHEN n.st = 'UT' AND n.name = 'SALT LAKE' THEN '49035'
                            WHEN n.st = 'UT' AND n.name = 'UTAH' THEN '49049'
                            WHEN n.st = 'ID' AND n.name = 'ADA' THEN '16001' END) AS fips,
              coalesce(nullif(btrim(d.parcel_apn), ''), nullif(btrim(p.apn_raw), '')) AS apn) k
 CROSS JOIN LATERAL (
       SELECT EXISTS (SELECT 1 FROM core.note m
                       WHERE m.entity_type = 'listing' AND m.entity_id = l.id
                         AND m.is_favorite AND m.deleted_at IS NULL) AS saved) s
 WHERE k.fips IN ('49035', '49049', '16001')
   AND k.apn IS NOT NULL
   AND k.apn ~ %(apn_re)s
   AND NOT EXISTS (SELECT 1 FROM raw.record r
                    WHERE r.source_id = %(source_id)s AND r.is_current
                      AND r.external_id = 'listing:' || l.id || ':floodinfo')
   AND CASE WHEN %(saved)s THEN s.saved
            ELSE NOT s.saved
                 AND l.hidden_at IS NULL AND l.status NOT IN ('off_market', 'sold')
                 AND (upper(btrim(c.flood_zone)) ~ %(zone_a)s OR c.flood_sfha IS TRUE)
       END
 ORDER BY CASE WHEN %(saved)s THEN 0 ELSE (l.state = 'UT')::int END DESC, l.first_seen_at DESC, l.id DESC
 LIMIT %(limit)s
"""

#: The floodInfo calls of the month (America/Denver): the requests of the runs of the floodInfo source.
_MONTH_USED_SQL = """
SELECT coalesce(sum(r.requests_made), 0),
       (date_trunc('month', now() AT TIME ZONE %(tz)s) + interval '1 month')::date
         - (now() AT TIME ZONE %(tz)s)::date
  FROM jobs.run r
 WHERE r.source_id = %(source_id)s
   AND r.started_at >= date_trunc('month', now() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s
"""


async def month_used(conn: AsyncConnection, source_id: int) -> tuple[int, int]:
    """Return (floodInfo calls of this month, days left in the month with today)."""
    cur = await conn.execute(_MONTH_USED_SQL, {"tz": TIME_ZONE, "source_id": source_id})
    row = await cur.fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


async def candidates(conn: AsyncConnection, source_id: int, *, saved: bool, limit: int) -> list[FloodTask]:
    """Return up to limit listings with no floodInfo result: saved listings, or zone A or V listings."""
    if limit <= 0:
        return []
    cur = await conn.execute(
        _CANDIDATES_SQL,
        {
            "source_id": source_id,
            "saved": saved,
            "limit": int(limit),
            "zone_a": ZONE_A_PATTERN,
            "apn_re": APN_PATTERN,
        },
    )
    out: list[FloodTask] = []
    for lid, fips, apn, lon, lat, is_saved in await cur.fetchall():
        if not apn_valid(str(apn)):
            # The SQL filter applies the same rule. This check is a second guard before a paid call.
            log.warning("Listing %s: the APN has characters that are not valid. No floodInfo call.", lid)
            continue
        out.append(FloodTask(int(lid), str(fips), str(apn), float(lon), float(lat), bool(is_saved)))
    return out


_RETRY_SQL = """
UPDATE jobs.schedule
   SET next_due_at = clock_timestamp() + make_interval(mins => %(minutes)s), updated_at = now()
 WHERE kind = %(kind)s AND area_id IS NULL AND enabled
   AND (next_due_at IS NULL OR next_due_at > clock_timestamp() + make_interval(mins => %(minutes)s))
"""


async def retry_soon(conn: AsyncConnection) -> bool:
    """Make the schedule due again after BUSY_RETRY_MINUTES (module run rule 1). Return True if it moved.

    A schedule that is off, or that is due sooner, does not change.
    """
    cur = await conn.execute(_RETRY_SQL, {"kind": SCHEDULE_KIND, "minutes": BUSY_RETRY_MINUTES})
    return cur.rowcount > 0


# ------------------------------------------------------------------------------------------ sink


_CONTEXT_SQL = """
INSERT INTO core.listing_context AS c (listing_id, flood_factor, value_sources)
VALUES (%(listing_id)s, %(flood_factor)s,
        CASE WHEN %(flood_factor)s::smallint IS NULL THEN '{}'::jsonb
             ELSE jsonb_build_object('flood_factor', %(source_id)s::int) END)
ON CONFLICT (listing_id) DO UPDATE
   SET flood_factor = EXCLUDED.flood_factor,
       value_sources = CASE WHEN EXCLUDED.flood_factor IS NULL THEN c.value_sources - 'flood_factor'
                            ELSE c.value_sources || jsonb_build_object('flood_factor', %(source_id)s::int) END
"""


class FloodInfoSink:
    """Write the flood factor of one listing and calculate its insurance estimate again."""

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        listing_id = int(candidate.data["listing_id"])
        cur = await conn.execute("SELECT 1 FROM core.listing WHERE id = %s", (listing_id,))
        if await cur.fetchone() is None:
            return SinkResult(None)
        await conn.execute(
            _CONTEXT_SQL,
            {
                "listing_id": listing_id,
                "flood_factor": candidate.data.get("flood_factor"),
                "source_id": ctx.source_id,
            },
        )
        try:
            async with conn.transaction():
                await insurance.compute_estimates(conn, [listing_id])
        except (insurance.InsuranceModelError, psycopg.Error) as exc:
            # The flood factor stays. The daily estimate job calculates the estimate later.
            log.warning(
                "Listing %s: the insurance estimate was not calculated (%s). The flood result stays.",
                listing_id,
                type(exc).__name__,
            )
        return SinkResult(listing_id, updated=True)


sinks.register_sink("listing", FloodInfoSink(), connector_key=CONNECTOR_KEY)


# ------------------------------------------------------------------------------------------ connector


@register_connector
class RealtyApiFloodInfoConnector(Connector):
    """The daily floodInfo batch (design section 6.3, floodInfo rule)."""

    key: ClassVar[str] = CONNECTOR_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = PROVIDER_KEY
    run_kind: ClassVar[str] = "enrich"
    max_duration_s: ClassVar[float] = 3600.0

    def __init__(self, *, api_key: ApiKey | None = None) -> None:
        """Give the key only in tests. In a run, fetch() reads the key from the environment."""
        self._api_key = api_key
        self._tasks: list[FloodTask] = []
        self.stats = FloodStats()

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Select the listings of this run (module run rule 1). Send no request and write no row."""
        self._tasks = []
        self.stats = FloodStats()
        if ctx.run_kind == "reprocess":
            return
        max_calls = max_calls_param(ctx.params)
        if not await take_provider_lock(conn, wait=False):
            await self._busy(conn, ctx, "another run of the provider holds the provider lock")
            return
        if await listing_run_open(conn, ctx.run_id):
            await self._busy(conn, ctx, "another run of the provider has not finished")
            return
        used, days_left = await month_used(conn, ctx.source_id)
        self.stats.used_before = used
        if cap_room(used) == 0:
            self.stats.stop_reason = "monthly_cap"
            log.info(
                "Run %s: the floodInfo cap of %s calls this month is used. No call.", ctx.run_id, MONTHLY_CAP
            )
            return
        snapshot = await budget.read_usage(conn, PROVIDER_KEY)
        if snapshot.settings_error is not None:
            log.error("Run %s: the budget settings are not valid. No floodInfo call.", ctx.run_id)
            return
        reserve = await search_reserve(conn)
        room = run_size(
            max_details=max_calls,
            daily_limit=snapshot.daily_credit_limit,
            credits_today=snapshot.credits_today,
            monthly_cap=snapshot.monthly_credit_cap,
            credits_month=snapshot.credits_month,
            search_reserve=reserve,
            month_reserve=month_search_reserve(reserve, snapshot.day, snapshot.period_end),
        )
        saved = await candidates(conn, ctx.source_id, saved=True, limit=min(room, cap_room(used)))
        n_saved, n_zone = plan_limits(
            used=used, days_left=days_left, max_calls=max_calls, budget_room=room, saved_found=len(saved)
        )
        zone = await candidates(conn, ctx.source_id, saved=False, limit=n_zone)
        self._tasks = saved[:n_saved] + zone
        self.stats.planned_saved, self.stats.planned_zone = n_saved, len(zone)
        log.info(
            "Run %s: %s saved and %s zone A or V listings planned. Calls this month before the run: "
            "%s of %s. "
            "Budget room: %s. Days left in the month: %s.",
            ctx.run_id,
            n_saved,
            len(zone),
            used,
            MONTHLY_CAP,
            room,
            days_left,
        )

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[FloodTask]:
        return list(self._tasks)

    async def fetch(self, ctx: RunContext, request: FloodTask) -> list[RawItem]:
        """Send one floodInfo call. Return one raw item, or no item when the call did not complete."""
        task = request
        if self.stats.stop_reason is not None:
            return []
        if self.stats.used_before + ctx.http.requests_made >= MONTHLY_CAP:
            self._stop(ctx, "monthly_cap")
            return []
        headers = {"accept": "application/json", **self._key().header()}
        try:
            response = await ctx.http.request(
                "GET", BASE_URL + FLOOD_PATH, params=task.params(), headers=headers
            )
        except budget.BudgetExceeded as exc:
            self._stop(ctx, f"budget_{exc.limit}")
            return []
        except SendRefused as exc:
            self._stop(ctx, f"refused_{type(exc).__name__}")
            return []
        except RunStopped:
            # The gate stops the run on the fifth HTTP 400 or 404. This listing gave one of them.
            self._stop(ctx, "bad_request_limit")
            return [self._error_item(task, "bad_request")]
        except budget.RunCreditLimitExceeded:
            self._stop(ctx, "run_credit_limit")
            return []
        except Exception as exc:
            if not is_network_error(exc):
                raise
            self._stop(ctx, f"network_{type(exc).__name__}")
            return []
        if response.status_code != 200:
            category = http_category(response.status_code)
            if category == "bad_request":
                self._count(f"http_{response.status_code}")
                return [self._error_item(task, f"http_{response.status_code}")]
            self._stop(ctx, f"http_{category}")
            return []
        try:
            body = json.loads(getattr(response, "content", b"") or b"null")
        except (ValueError, UnicodeDecodeError):
            body = None
        payload = raw_payload(task, body)
        if "data" in payload:
            self.stats.received += 1
        else:
            self.stats.no_data += 1
        return [RawItem(external_id=external_id(task.listing_id), payload=payload)]

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        """Return the flood values of one stored floodInfo record. The function is pure."""
        listing_id = listing_id_of(raw.external_id)
        if listing_id is None:
            raise RejectRecord("floodinfo_external_id_not_valid")
        payload = raw.payload
        if not isinstance(payload, Mapping):
            raise RejectRecord("floodinfo_payload_not_object")
        if not isinstance(payload.get("data"), Mapping):
            error = payload.get("error")
            raise SkipRecord(f"floodinfo_{error}" if isinstance(error, str) else "floodinfo_no_data")
        try:
            info = insurance.parse_flood_info(payload["data"])
        except insurance.FloodInfoError as exc:
            raise RejectRecord(str(exc)) from None
        return [Candidate("listing", {"listing_id": listing_id, "flood_factor": info.flood_factor})]

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        ctx.mark_complete()
        log.info(
            "Run %s: floodInfo planned %s saved and %s zone listings, %s results, %s with no data, "
            "errors %s, stop %s.",
            ctx.run_id,
            self.stats.planned_saved,
            self.stats.planned_zone,
            self.stats.received,
            self.stats.no_data,
            self.stats.errors,
            self.stats.stop_reason,
        )

    # -- helpers

    async def _busy(self, conn: AsyncConnection, ctx: RunContext, cause: str) -> None:
        """Record a busy provider. Make the schedule due again soon (module run rule 1)."""
        self.stats.stop_reason = "provider_busy"
        moved = await retry_soon(conn)
        log.warning(
            "Run %s: %s. No floodInfo call. %s",
            ctx.run_id,
            cause,
            f"The schedule is due again in {BUSY_RETRY_MINUTES} minutes."
            if moved
            else "The schedule did not change.",
        )

    def _error_item(self, task: FloodTask, reason: str) -> RawItem:
        """Return a raw record with no data. The listing then has a result and gets no new call."""
        return RawItem(
            external_id=external_id(task.listing_id), payload={"query": task.params(), "error": reason}
        )

    def _count(self, reason: str) -> None:
        self.stats.errors[reason] = self.stats.errors.get(reason, 0) + 1

    def _stop(self, ctx: RunContext, reason: str) -> None:
        self.stats.stop_reason = reason
        log.warning("Run %s: the floodInfo batch stops (%s). The received results stay.", ctx.run_id, reason)

    def _key(self) -> ApiKey:
        if self._api_key is None:
            self._api_key = ApiKey.from_env()
        return self._api_key


register_schedule_kind(SCHEDULE_KIND, CONNECTOR_KEY)
