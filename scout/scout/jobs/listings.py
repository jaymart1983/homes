"""Listing jobs: schedule kinds, the refresh end step and the OpenAPI watch (work package L9b).

Sources: subsystem-listings.md sections 5.2, 5.5, 6.3 and 11 (row L9b), PLAN.md section 13.3 (row L9b),
research/realtyapi-source.md (OpenAPI files: no key, no credit).

The worker imports this module at start (scout.jobs.runtime.CONNECTOR_MODULES). The import does these steps:
1. It registers the listing connectors: the search connector (L5), the detail job (L9) and the OpenAPI watch.
2. It registers one schedule kind for each listing job (LISTING_JOBS):
   - listings.refresh: the search connector "realtyapi-redfin", each day at 04:30 America/Denver.
   - listings.details: the detail job "realtyapi-redfin-detail", each hour, and after each refresh.
   - listings.openapi_watch: the OpenAPI watch "realtyapi-openapi-watch", each week.
   The migration 0170_l9b_listing_jobs.sql adds one jobs.schedule row for each job. Each row is off
   (enabled = false) after install. The owner turns them on with scout/ops/runbooks/listing-jobs.md.
3. listings.sold_ada has no kind and no row. Test T5 (subsystem-listings.md section 5.6) decides if the job
   exists. T5 has no result yet.

A disabled provider starts no job. The scheduler checks the provider before it queues a job
(scout.jobs.scheduler, rule 2). The run checks it again before the first request
(scout.ingest.runner, rule 2).
The providers of the jobs:
1. listings.refresh and listings.details use the paid provider realtyapi-redfin.
2. listings.openapi_watch uses the free provider openapi-realtyapi (OPENAPI_PROVIDER_KEY). Thus an error of
   the OpenAPI GET pauses or stops only that provider. The paid jobs do not stop. The OpenAPI run is also not
   a run of realtyapi-redfin for the detail job (realtyapi_redfin_detail.listing_run_open).

Refresh end step (design section 6.3, job listings.refresh, "Queue details for new listings"):
the refresh job uses ListingsRefreshConnector. It is the search connector with the same key, source and
provider, and these additions:
1. plan() sets the credit limit of the run: number of parts x 1.5, plus 2 (design section 5.5,
   scout.jobs.run_budget). At the limit, the run stops with outcome "error".
2. finish() runs the reconcile of L7 first. Then, in the same data transaction:
   - It queues the new listings for a detail request (scout.connectors.realtyapi_redfin_detail.queue_details).
   - When a listing waits in the detail queue, it makes the listings.details row due now. The scheduler
     then queues the detail job at its next tick, after the refresh run has ended.
   - It sets the next due time of the listings.refresh row to the next local time of its parameters
     (local_time, time_zone). The time thus stays at 04:30 in Denver after a daylight saving change and
     after a late start.
   A run that ends with an error keeps none of these changes.

OpenAPI watch (design section 6.3, job listings.openapi_watch):
1. One GET of https://redfin.realtyapi.io/openapi.json through ctx.http (scout.egress). It sends no key.
   The file costs no credit. The provider openapi-realtyapi has billing mode free and no L8 error policy:
   the W-01 block rule applies to it. The budget counts its requests in its own counter rows, not in the
   counter of realtyapi-redfin.
2. The file is one raw item. The raw store keeps a new raw.record row only when the content hash changed.
3. A changed file writes one alert to ops.notification. The first file of the source writes no alert.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg.types.json import Jsonb

from scout.connectors.realtyapi_redfin import CONNECTOR_KEY as SEARCH_CONNECTOR_KEY
from scout.connectors.realtyapi_redfin import RealtyApiRedfinConnector
from scout.connectors.realtyapi_redfin_client import PROVIDER_KEY
from scout.connectors.realtyapi_redfin_detail import CONNECTOR_KEY as DETAIL_CONNECTOR_KEY
from scout.connectors.realtyapi_redfin_detail import queue_details
from scout.egress.budget import search_run_credit_limit
from scout.ingest.connector import AreaRef, Candidate, Connector, RawItem
from scout.ingest.raw_store import content_hash
from scout.ingest.registry import (
    UnknownConnectorError,
    get_connector,
    register_connector,
    unregister_connector,
)
from scout.jobs import run_budget
from scout.jobs.kinds import register_schedule_kind

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.connectors.search_parts import SearchPart
    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

JOB_REFRESH = "listings.refresh"
JOB_DETAILS = "listings.details"
JOB_OPENAPI_WATCH = "listings.openapi_watch"
#: Not registered. Test T5 decides if this job exists (subsystem-listings.md sections 5.2 and 5.6).
JOB_SOLD_ADA = "listings.sold_ada"

OPENAPI_CONNECTOR_KEY = "realtyapi-openapi-watch"
#: The free provider of the OpenAPI watch (migration 0170). It is not realtyapi-redfin. Its key must not start
#: with "realtyapi-": the budget sees each such key as a paid provider (scout.egress.budget.PAID_PREFIX).
OPENAPI_PROVIDER_KEY = "openapi-realtyapi"
OPENAPI_SOURCE_SLUG = "realtyapi-openapi"
OPENAPI_URL = "https://redfin.realtyapi.io/openapi.json"
OPENAPI_EXTERNAL_ID = "redfin:openapi.json"
OPENAPI_ALERT_KIND = "listings.openapi_changed"

#: The daily refresh time (subsystem-listings.md section 5.2).
REFRESH_LOCAL_TIME = "04:30"
REFRESH_TIME_ZONE = "America/Denver"


@dataclass(frozen=True)
class ListingJob:
    """One listing job: its schedule kind, its connector and the values of its jobs.schedule row."""

    kind: str
    connector: str
    run_interval: timedelta
    params: Mapping[str, Any] = field(default_factory=dict)
    provider_key: str = PROVIDER_KEY


#: The schedule rows of migration 0170_l9b_listing_jobs.sql. Each row is off after install.
LISTING_JOBS: tuple[ListingJob, ...] = (
    ListingJob(
        JOB_REFRESH,
        SEARCH_CONNECTOR_KEY,
        timedelta(days=1),
        {"local_time": REFRESH_LOCAL_TIME, "time_zone": REFRESH_TIME_ZONE},
    ),
    ListingJob(JOB_DETAILS, DETAIL_CONNECTOR_KEY, timedelta(hours=1)),
    ListingJob(
        JOB_OPENAPI_WATCH, OPENAPI_CONNECTOR_KEY, timedelta(days=7), provider_key=OPENAPI_PROVIDER_KEY
    ),
)


# ------------------------------------------------------------------------------------------ refresh time


def local_time_params(params: Mapping[str, Any] | None) -> tuple[time, ZoneInfo] | None:
    """Return (local time, time zone) from the schedule parameters local_time ("HH:MM") and time_zone.

    Return None when a value is missing or not valid.
    """
    if not isinstance(params, Mapping):
        return None
    text, zone = params.get("local_time"), params.get("time_zone")
    if not isinstance(text, str) or not isinstance(zone, str) or len(text) != 5 or text[2] != ":":
        return None
    try:
        return time.fromisoformat(text), ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        return None


def next_local_run(after: datetime, local: time, tz: ZoneInfo) -> datetime:
    """Return the first time after "after" when the clock in tz shows local. The result is in UTC."""
    here = after.astimezone(tz)
    due = datetime.combine(here.date(), local, tzinfo=tz)
    if due <= here:
        due = datetime.combine(here.date() + timedelta(days=1), local, tzinfo=tz)
    return due.astimezone(UTC)


async def _db_clock(conn: AsyncConnection) -> datetime:
    cur = await conn.execute("SELECT clock_timestamp()")
    row = await cur.fetchone()
    assert row is not None
    return row[0]


async def anchor_daily_schedule(conn: AsyncConnection, kind: str) -> datetime | None:
    """Set next_due_at of the schedule row of kind to the next local time of its parameters.

    Return the new due time, or None when the row does not exist or its parameters are not valid.
    """
    cur = await conn.execute(
        "SELECT id, params FROM jobs.schedule WHERE kind = %s AND area_id IS NULL", (kind,)
    )
    row = await cur.fetchone()
    if row is None:
        return None
    found = local_time_params(row[1])
    if found is None:
        log.warning(
            "The schedule %s (%s) has no valid local_time and time_zone. Its due time does not change.",
            row[0],
            kind,
        )
        return None
    due = next_local_run(await _db_clock(conn), *found)
    await conn.execute(
        "UPDATE jobs.schedule SET next_due_at = %s, updated_at = now() WHERE id = %s", (due, row[0])
    )
    return due


async def make_details_due(conn: AsyncConnection) -> bool:
    """Make the listings.details row due now when a listing waits in the detail queue. Return True if so."""
    cur = await conn.execute(
        """
        UPDATE jobs.schedule SET next_due_at = clock_timestamp(), updated_at = now()
         WHERE kind = %s AND area_id IS NULL
           AND (next_due_at IS NULL OR next_due_at > clock_timestamp())
           AND EXISTS (SELECT 1 FROM core.listing WHERE detail_state = 'queued')
        """,
        (JOB_DETAILS,),
    )
    return cur.rowcount > 0


# ------------------------------------------------------------------------------------------ refresh job


class ListingsRefreshConnector(RealtyApiRedfinConnector):
    """The search connector with the refresh end step of L9b (job listings.refresh)."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._run_id: int | None = None
        #: The detail queue result of the last pull run. None before finish().
        self.detail_queue: Any = None
        #: The next due time of the listings.refresh row after the last pull run.
        self.next_refresh: datetime | None = None

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        self._run_id = ctx.run_id
        self.detail_queue = None
        self.next_refresh = None
        await super().prepare(conn, ctx)

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[SearchPart]:
        """Return the parts of the run (L5). Set the credit limit of the run (design section 5.5)."""
        parts = super().plan(area, params)
        if parts and self._run_id is not None:
            limit = search_run_credit_limit(len(parts))
            run_budget.set_run_credit_limit(self._run_id, limit)
            log.info(
                "Run %s: %s search parts. The run can use %s credits at most.",
                self._run_id,
                len(parts),
                limit,
            )
        return parts

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Reconcile (L7). Then queue the details, make the detail job due and set the next refresh time."""
        await super().finish(conn, ctx)
        self.detail_queue = await queue_details(conn)
        details_due = await make_details_due(conn)
        self.next_refresh = await anchor_daily_schedule(conn, JOB_REFRESH)
        log.info(
            "Run %s: %s listings queued for details. Detail job due now: %s. Next refresh: %s.",
            ctx.run_id,
            self.detail_queue.queued,
            details_due,
            self.next_refresh.isoformat() if self.next_refresh else "not changed",
        )


# ------------------------------------------------------------------------------------------ OpenAPI watch


class OpenApiWatchError(RuntimeError):
    """The OpenAPI file is not available or not valid. The run ends with outcome "error"."""


class OpenApiWatchConnector(Connector):
    """Weekly check of the RealtyAPI OpenAPI file (job listings.openapi_watch). It costs no credit.

    The provider is openapi-realtyapi, not realtyapi-redfin. An error of this GET thus never pauses or stops
    the paid provider.
    """

    key: ClassVar[str] = OPENAPI_CONNECTOR_KEY
    source_slug: ClassVar[str] = OPENAPI_SOURCE_SLUG
    provider_key: ClassVar[str | None] = OPENAPI_PROVIDER_KEY
    run_kind: ClassVar[str] = "pull"
    max_duration_s: ClassVar[float] = 300.0

    def __init__(self) -> None:
        #: "baseline", "same" or "changed" after the last pull run. None before finish().
        self.result: str | None = None
        self._digest = ""

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[str]:
        return [OPENAPI_URL]

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        """Get the OpenAPI file with no key. Return it as one raw item."""
        response = await ctx.http.get(str(request), headers={"accept": "application/json"})
        if response.status_code != 200:
            raise OpenApiWatchError(
                f"The OpenAPI file request gave HTTP {response.status_code}. The run keeps no data."
            )
        try:
            spec = json.loads(getattr(response, "content", b"") or b"")
        except (ValueError, UnicodeDecodeError):
            raise OpenApiWatchError("The OpenAPI file is not valid JSON. The run keeps no data.") from None
        if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
            raise OpenApiWatchError("The OpenAPI file has no paths object. The run keeps no data.")
        item = RawItem(external_id=OPENAPI_EXTERNAL_ID, payload=spec, source_url=OPENAPI_URL)
        self._digest = content_hash(item).hex()
        ctx.mark_complete()
        return [item]

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        """The file gives no candidate. The raw record keeps it."""
        return []

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Compare the file with the last file of the source. Write an alert when it changed."""
        cur = await conn.execute(
            """
            SELECT count(*), count(*) FILTER (WHERE is_current AND first_run_id = %s)
              FROM raw.record WHERE source_id = %s AND external_id = %s
            """,
            (ctx.run_id, ctx.source_id, OPENAPI_EXTERNAL_ID),
        )
        row = await cur.fetchone()
        versions, new_here = (int(row[0]), int(row[1])) if row else (0, 0)
        if not new_here:
            self.result = "same"
            log.info("Run %s: the OpenAPI file did not change.", ctx.run_id)
            return
        if versions <= 1:
            self.result = "baseline"
            log.info("Run %s: the first OpenAPI file is stored. Hash %s.", ctx.run_id, self._digest[:12])
            return
        self.result = "changed"
        log.warning("Run %s: the OpenAPI file changed. Hash %s.", ctx.run_id, self._digest[:12])
        await conn.execute(
            """
            INSERT INTO ops.notification (user_id, kind, severity, title, body, link, refs)
            VALUES (NULL, %s, 'alert', %s, %s, '/jobs', %s)
            """,
            (
                OPENAPI_ALERT_KIND,
                "The RealtyAPI OpenAPI file changed",
                f"Run {ctx.run_id}: the file {OPENAPI_URL} changed (hash {self._digest[:12]}). "
                "Compare the parameters with the client (scout/scout/connectors/realtyapi_redfin_client.py) "
                "before the next refresh. raw.record keeps the old file and the new file.",
                Jsonb({"run_id": ctx.run_id, "hash": self._digest[:12]}),
            ),
        )


# ------------------------------------------------------------------------------------------ registration


def _registered_class(key: str) -> type[Connector] | None:
    try:
        return type(get_connector(key))
    except UnknownConnectorError:
        return None


def _install_refresh_connector() -> None:
    """Make ListingsRefreshConnector the connector of the key "realtyapi-redfin".

    The search module registers RealtyApiRedfinConnector at its import. The refresh job needs the end step
    of this module, with the same key. The same key keeps the queue lock of the connector: two search runs
    never run at the same time.
    """
    current = _registered_class(SEARCH_CONNECTOR_KEY)
    if current is ListingsRefreshConnector:
        return
    if current is not None and current is not RealtyApiRedfinConnector:
        raise RuntimeError(
            f"The connector key {SEARCH_CONNECTOR_KEY!r} has an unknown class. The listing jobs do not start."
        )
    unregister_connector(SEARCH_CONNECTOR_KEY)
    register_connector(ListingsRefreshConnector)


def register_listing_jobs() -> None:
    """Register the listing connectors and the schedule kinds. A second call changes nothing."""
    _install_refresh_connector()
    if _registered_class(OPENAPI_CONNECTOR_KEY) is not OpenApiWatchConnector:
        register_connector(OpenApiWatchConnector)
    for job in LISTING_JOBS:
        register_schedule_kind(job.kind, job.connector)


register_listing_jobs()
