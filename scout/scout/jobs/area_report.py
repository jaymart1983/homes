"""The area report job (work package AI-4, the job core).

Sources: subsystem-area-intel.md sections 3.4, 3.5, 3.6, 8.2 and row AI-4.

The app container writes one core.listing_report row with state "queued" (or "queued_next_day") and
defers one job to the queue "interactive" (defer_area_report). The worker runs run_report():

1. Claim. One transaction changes the report to "running", makes the jobs.run row (kind "enrich") and
   takes the advisory lock of the run. A report that is not queued is not run a second time.
2. Select. The job finds the areas (core.area) that contain the listing point. It selects each
   core.gis_layer row whose area_slugs name one of these areas and whose parts overlap the requested parts.
   A fallback layer (fallback_for is set) is not in the plan. Its handler can query it.
3. Decide for each layer, with no request:
   - state "off": outcome "off".
   - no handler for the layer and the requested parts: outcome "off" with a text.
   - a result of the same listing that is younger than the cache time: outcome "cached".
     A refresh skips the cache. The cache is valid only when the earlier report had the same parts of
     the layer and, for a radius layer, a radius that is not smaller.
4. Fetch. Requests to different hosts run in parallel. Requests to one host run in sequence, with a gap
   of 2 s or more between the request starts (HostPacer). scout.egress keeps the same gap for all
   processes with its advisory lock for each host, so two reports at the same time keep the gap too.
   One host gets at most 12 requests for one report, pages included (RequestCap). The other layers of
   that host get the outcome "budget". A failed layer never stops the other layers.
5. Store. One transaction writes the raw records, the items, the links, one core.listing_report_layer
   row for each layer, the layer health (last_ok_at, last_error_at, fail_streak), the summary, the
   report state and the end of the run. Then it sends NOTIFY. A report that stops before this
   transaction keeps no partial data.
6. State: "done" (no failed layer), "partial" (one or more failed layers) or "error" (no layer gave a
   result). A layer with outcome "off" because of its state does not count as failed.

Handlers. AI-4 supplies the handler of the activity, plan and nearby permit layers (ActivityHandler).
AI-5 (parcel part) and AI-6 (house permits) add their handlers with register_handler() and their
post steps with register_post_step(). The handler that was registered last is asked first.
Before the fetch step, the job calls prepare() of each handler one time with the database connection.
A handler keeps the values of one report in the scratch object of the fetch context. The store context
gets the same object. The post steps run in the order of their registration.
A fetch step (register_fetch_step(), AI-6) runs after the layer queries and before the data transaction.
It is for a source that is not a catalog layer. It keeps its result in the scratch object.

recover_reports() sets the state "error" on each "running" report whose run ended (a worker stop or
crash). It also sets the state "error" on each queued report that is older than 2 minutes and has no
queue job with the status "todo" or "doing". Such a job failed before the claim, and the task never
retries. Without this step, the report stays open and the listing gets no new report.
scout.jobs.recovery calls it each minute.

This module imports no HTTP library. Each request goes through scout.egress.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import procrastinate
from procrastinate.exceptions import AlreadyEnqueued
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.connectors.arcgis import (
    HOST_REQUEST_CAP,
    NO_DISTANCE_HOSTS,
    ArcgisClient,
    ArcgisHttp,
    ArcgisLayer,
    ArcgisResult,
    EgressArcgisHttp,
    RequestCap,
    envelope_around,
    envelope_query,
    point_query,
    radius_query,
    short_text,
)
from scout.egress.budget import BudgetedClient
from scout.ingest.connector import QUEUE_INTERACTIVE
from scout.ingest.gate import EgressClient
from scout.ingest.runner import NOTIFY_CHANNEL, RUN_LOCK_NS, run_lock_key
from scout.records.activity import (
    ITEM_TABLES,
    LONG_RANGE_YEARS,
    LayerSpec,
    copy_cached_links,
    map_layer_features,
    store_items,
)

log = logging.getLogger(__name__)

TASK_NAME = "area_report.run"
AREA_REPORT_TASK = f"scout:{TASK_NAME}"
# Design values (subsystem-area-intel.md sections 3.4, 3.5 and 8.2).
HOST_GAP_S = 2.0
REPORT_TIMEOUT_S = 300.0
CACHE_DAYS: Mapping[str, int] = {"parcel": 30, "house_permit": 30, "activity": 7, "plan": 7}
PARTS = frozenset(CACHE_DAYS)
# Outcomes of a layer that gave a result from the server.
RESULT_OUTCOMES = frozenset({"ok", "empty", "truncated"})
REPORT_TIMEZONE = ZoneInfo("America/Denver")
MAX_ERROR_TEXT = 2000
MAX_UNPLACED = 50
INTERRUPTED_TEXT = "The report stopped before the end (worker stop or crash). It kept no partial data."
LOST_JOB_TEXT = "The queue job of the report failed before the report started. Request the report again."
# recover_reports() does not touch a queued report that is younger than this time.
QUEUED_ORPHAN_AGE_S = 120.0


def local_today() -> date:
    """Return the date in Mountain Time. All report areas use this time zone."""
    return datetime.now(REPORT_TIMEZONE).date()


# Pacing -----------------------------------------------------------------------------------------------------


class HostPacer:
    """Keeps a gap between the request starts of one host inside one report (design section 3.4 step 6).

    clock and sleep are parameters, so a test can use a clock mock.
    """

    def __init__(
        self,
        gap_s: float = HOST_GAP_S,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if gap_s < 0:
            raise ValueError("The gap must be 0 s or more.")
        self._gap = gap_s
        self._clock = clock
        self._sleep = sleep
        self._last: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def wait(self, host: str) -> None:
        """Return when the host can get its next request. Record the start time of that request."""
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            last = self._last.get(host)
            while last is not None:
                remaining = self._gap - (self._clock() - last)
                if remaining <= 0:
                    break
                await self._sleep(remaining)
            self._last[host] = self._clock()


class PacedHttp:
    """An ArcgisHttp that waits for the pacer before each request, pages included."""

    def __init__(self, inner: ArcgisHttp, pacer: HostPacer) -> None:
        self._inner = inner
        self._pacer = pacer

    async def get(self, layer: ArcgisLayer, params: Sequence[tuple[str, str]]) -> tuple[int, bytes]:
        await self._pacer.wait(layer.host)
        return await self._inner.get(layer, params)


# Job data ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportJob:
    """The values of one claimed report."""

    report_id: int
    listing_id: int
    parts: frozenset[str]
    radius_m: int
    trigger: str
    requested_by: str
    lon: float
    lat: float
    run_id: int
    today: date

    @property
    def refresh(self) -> bool:
        return self.trigger == "refresh"


@dataclass
class LayerOutcome:
    """The result of one layer in one report. It becomes one core.listing_report_layer row."""

    layer_key: str
    outcome: str
    failed: bool = False
    http_status: int | None = None
    error_text: str | None = None
    item_count: int = 0
    duration_ms: int | None = None
    fetched_at: datetime | None = None
    requests_made: int = 0
    result: ArcgisResult | None = None
    cached_from: int | None = None


@dataclass
class FetchContext:
    """Values that a handler gets for its queries. catalog holds each layer of the listing areas."""

    job: ReportJob
    client: ArcgisClient
    catalog: Mapping[str, LayerSpec]
    # Results of layers outside the plan, for example a fallback layer. Each one gets a report row.
    extra: dict[str, ArcgisResult] = field(default_factory=dict)
    # Keys of the layers that this report fetches. A cached layer and an off layer are not in the set.
    planned: frozenset[str] = frozenset()
    # Values that a handler keeps for one report. The store context gets the same object.
    scratch: dict[str, Any] = field(default_factory=dict)


@dataclass
class StoreContext:
    """Values that a handler gets inside the data transaction."""

    job: ReportJob
    catalog: Mapping[str, LayerSpec]
    outcomes: dict[str, LayerOutcome]
    extra: Mapping[str, ArcgisResult]
    summary: dict[str, Any] = field(default_factory=dict)
    # The scratch object of the fetch context.
    scratch: dict[str, Any] = field(default_factory=dict)
    records_seen: int = 0
    records_changed: int = 0
    rows_created: int = 0
    rows_updated: int = 0
    rejects: int = 0


@dataclass(frozen=True)
class ReportResult:
    """The end of one report run."""

    report_id: int
    run_id: int
    state: str
    requests_made: int
    outcomes: Mapping[str, str]


# Handlers ---------------------------------------------------------------------------------------------------


class LayerHandler:
    """Fetches and stores the layers of one kind. A work package makes a subclass and registers it."""

    def claims(self, layer: LayerSpec, parts: frozenset[str]) -> bool:
        """Return True when this handler serves the layer for the requested parts."""
        raise NotImplementedError

    async def prepare(self, conn: AsyncConnection, ctx: FetchContext) -> None:  # noqa: B027
        """Read the stored values that the queries need. Send no request. The job calls it one time."""

    async def fetch(self, ctx: FetchContext, layer: LayerSpec) -> ArcgisResult:
        """Send the queries of the layer through ctx.client. Send no request in an other way."""
        raise NotImplementedError

    async def store(
        self, conn: AsyncConnection, ctx: StoreContext, layer: LayerSpec, result: ArcgisResult
    ) -> int:
        """Store the result inside the data transaction. Return the count of items."""
        raise NotImplementedError

    async def copy_cached(
        self, conn: AsyncConnection, ctx: StoreContext, layer: LayerSpec, source_report_id: int
    ) -> None:
        """Give the new report the stored result of an earlier report of the same listing."""
        await copy_cached_links(
            conn,
            layer.key,
            listing_id=ctx.job.listing_id,
            report_id=ctx.job.report_id,
            source_report_id=source_report_id,
            radius_m=ctx.job.radius_m,
            today=ctx.job.today,
        )


def default_query(layer: LayerSpec, job: ReportJob) -> Any:
    """Return the query of a radius layer or a point layer (design section 3.3)."""
    if layer.query_mode == "point":
        return point_query(job.lon, job.lat)
    if layer.query_mode == "radius":
        host = (urlsplit(layer.url).hostname or "").lower()
        if host in NO_DISTANCE_HOSTS:
            # The host ignores the distance parameter. The link step removes the items outside the radius.
            return envelope_query(envelope_around(job.lon, job.lat, float(job.radius_m)))
        return radius_query(job.lon, job.lat, float(job.radius_m))
    raise ValueError(f"The query mode {layer.query_mode} has no default query.")


class ActivityHandler(LayerHandler):
    """Handler of the layers with the item tables permit, activity_item and plan_item.

    A permit layer is claimed only when the part "activity" is requested (permits nearby).
    A report with only the part "house_permit" needs the handler of work package AI-6.
    """

    def claims(self, layer: LayerSpec, parts: frozenset[str]) -> bool:
        if layer.item_table not in ITEM_TABLES or layer.query_mode not in ("radius", "point"):
            return False
        return layer.item_table != "permit" or "activity" in parts

    async def fetch(self, ctx: FetchContext, layer: LayerSpec) -> ArcgisResult:
        return await ctx.client.query(layer.arcgis, default_query(layer, ctx.job))

    async def store(
        self, conn: AsyncConnection, ctx: StoreContext, layer: LayerSpec, result: ArcgisResult
    ) -> int:
        mapped = map_layer_features(layer, result.features, today=ctx.job.today)
        count = await store_items(
            conn,
            layer,
            mapped,
            listing_id=ctx.job.listing_id,
            report_id=ctx.job.report_id,
            run_id=ctx.job.run_id,
            radius_m=ctx.job.radius_m,
        )
        ctx.records_seen += mapped.features
        ctx.records_changed += count.raw_changed
        ctx.rows_created += count.created
        ctx.rows_updated += count.updated
        ctx.rejects += count.rejects
        dropped = ctx.summary.setdefault("dropped", {})
        for reason, n in mapped.dropped.items():
            if n:
                dropped[reason] = dropped.get(reason, 0) + n
        unplaced = ctx.summary.setdefault("unplaced", [])
        unplaced.extend(item.summary() for item in mapped.unplaced)
        return len(mapped.items) + len(mapped.unplaced)

    async def copy_cached(
        self, conn: AsyncConnection, ctx: StoreContext, layer: LayerSpec, source_report_id: int
    ) -> None:
        await super().copy_cached(conn, ctx, layer, source_report_id)
        cur = await conn.execute(
            "SELECT summary -> 'unplaced' FROM core.listing_report WHERE id = %s", (source_report_id,)
        )
        row = await cur.fetchone()
        old = row[0] if row and isinstance(row[0], list) else []
        unplaced = ctx.summary.setdefault("unplaced", [])
        unplaced.extend(i for i in old if isinstance(i, dict) and i.get("layer_key") == layer.key)


PostStep = Callable[[AsyncConnection, StoreContext], Awaitable[None]]
FetchStep = Callable[[AsyncConnection, FetchContext], Awaitable[None]]

_HANDLERS: list[LayerHandler] = [ActivityHandler()]
_POST_STEPS: list[PostStep] = []
_FETCH_STEPS: list[FetchStep] = []


def register_handler(handler: LayerHandler) -> None:
    """Add a handler. The handler that was registered last is asked first."""
    if handler not in _HANDLERS:
        _HANDLERS.append(handler)


def unregister_handler(handler: LayerHandler) -> None:
    """Remove a handler. Tests use this function."""
    if handler in _HANDLERS:
        _HANDLERS.remove(handler)


def register_post_step(step: PostStep) -> None:
    """Add a step that runs inside the data transaction after each layer is stored (AI-5, AI-6)."""
    if step not in _POST_STEPS:
        _POST_STEPS.append(step)


def unregister_post_step(step: PostStep) -> None:
    if step in _POST_STEPS:
        _POST_STEPS.remove(step)


def register_fetch_step(step: FetchStep) -> None:
    """Add a step that runs after the layer queries and before the data transaction (AI-6).

    The step gets the connection of the report with no open transaction. A failed step does not stop
    the report.
    """
    if step not in _FETCH_STEPS:
        _FETCH_STEPS.append(step)


def unregister_fetch_step(step: FetchStep) -> None:
    if step in _FETCH_STEPS:
        _FETCH_STEPS.remove(step)


def handler_for(layer: LayerSpec, parts: frozenset[str]) -> LayerHandler | None:
    for handler in reversed(_HANDLERS):
        if handler.claims(layer, parts):
            return handler
    return None


# Select and cache -------------------------------------------------------------------------------------------

_CATALOG_SQL = """
SELECT g.key, g.provider_key, g.source_slug, s.id AS source_id, g.parts, g.item_table, g.item_kind, g.url,
       g.geometry_type, g.area_slugs, g.query_mode, g.out_fields, g.strip_fields, g.where_filter,
       g.deny_ids, g.field_map, g.group_field, g.state, g.fallback_for
  FROM core.gis_layer g
  LEFT JOIN core.source s ON s.slug = g.source_slug
 WHERE g.area_slugs && ARRAY(
         SELECT a.slug::text FROM core.area a JOIN core.listing l ON l.id = %s AND ST_Covers(a.geom, l.geom))
 ORDER BY g.key
"""


async def load_catalog(conn: AsyncConnection, listing_id: int) -> dict[str, LayerSpec]:
    """Return each layer whose areas contain the listing point, by key. This step sends no request."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_CATALOG_SQL, (listing_id,))
    return {row["key"]: LayerSpec.from_row(row) for row in await cur.fetchall()}


def plan_layers(catalog: Mapping[str, LayerSpec], parts: frozenset[str]) -> list[LayerSpec]:
    """Return the layers of the report: the parts overlap and the layer is not a fallback layer.

    A layer that serves two requested parts is in the list one time.
    """
    return [
        layer
        for layer in sorted(catalog.values(), key=lambda item: item.key)
        if layer.parts & parts and layer.fallback_for is None
    ]


async def select_layers(conn: AsyncConnection, listing_id: int, parts: frozenset[str]) -> list[LayerSpec]:
    """Return the layers that a report of the listing with these parts uses (design section 3.4 step 4)."""
    return plan_layers(await load_catalog(conn, listing_id), parts)


def cache_days(layer: LayerSpec, parts: frozenset[str]) -> int:
    """Return the cache time of the layer in days: the shortest time of its requested parts."""
    needed = layer.parts & parts
    return min((CACHE_DAYS[p] for p in needed), default=0)


_CACHE_SQL = """
SELECT x.report_id, x.fetched_at, x.item_count, x.outcome, x.error_text
  FROM core.listing_report_layer x
  JOIN core.listing_report r ON r.id = x.report_id
 WHERE r.listing_id = %(listing_id)s AND x.layer_key = %(layer_key)s AND r.id <> %(report_id)s
   AND x.outcome IN ('ok', 'empty', 'truncated') AND r.state IN ('done', 'partial')
   AND x.fetched_at > now() - %(days)s * interval '1 day'
   AND r.parts @> %(needed)s::text[]
   AND (NOT %(radius_mode)s OR r.radius_m >= %(radius_m)s)
 ORDER BY x.fetched_at DESC
 LIMIT 1
"""


async def cached_outcome(conn: AsyncConnection, job: ReportJob, layer: LayerSpec) -> LayerOutcome | None:
    """Return the outcome "cached" when a stored result of the listing is young enough, else None."""
    days = cache_days(layer, job.parts)
    if job.refresh or days <= 0:
        return None
    cur = await conn.execute(
        _CACHE_SQL,
        {
            "listing_id": job.listing_id,
            "layer_key": layer.key,
            "report_id": job.report_id,
            "days": days,
            "needed": sorted(layer.parts & job.parts),
            "radius_mode": layer.query_mode == "radius",
            "radius_m": job.radius_m,
        },
    )
    row = await cur.fetchone()
    if row is None:
        return None
    text = None
    if row[3] == "truncated":
        text = f"The cached result was truncated. {row[4] or ''}".strip()[:MAX_ERROR_TEXT]
    return LayerOutcome(
        layer.key,
        "cached",
        item_count=int(row[2]),
        fetched_at=row[1],
        error_text=text,
        cached_from=int(row[0]),
    )


# Fetch ------------------------------------------------------------------------------------------------------

# A refused request (provider off, global pause) gives the outcome "off". It counts as a failed layer.
_FAILED_OUTCOMES = frozenset({"error", "denied", "blocked", "budget", "off"})


def _outcome_of(result: ArcgisResult) -> LayerOutcome:
    return LayerOutcome(
        result.layer_key,
        result.outcome,
        failed=result.outcome in _FAILED_OUTCOMES,
        http_status=result.http_status if result.http_status and 100 <= result.http_status <= 599 else None,
        error_text=(result.error_text or None) and str(result.error_text)[:MAX_ERROR_TEXT],
        item_count=result.item_count,
        duration_ms=max(0, int(result.duration_ms)),
        fetched_at=result.fetched_at,
        requests_made=result.requests_made,
        result=result,
    )


async def _fetch_one(ctx: FetchContext, layer: LayerSpec, handler: LayerHandler) -> ArcgisResult:
    started = time.monotonic()
    try:
        return await handler.fetch(ctx, layer)
    except Exception as exc:  # noqa: BLE001 - one failed layer must not stop the report.
        text = f"The query did not run. {type(exc).__name__}: {short_text(exc)}"
        log.warning("Report %s, layer %s: %s", ctx.job.report_id, layer.key, text)
        return ArcgisResult(
            layer.key, "error", error_text=text, duration_ms=int((time.monotonic() - started) * 1000)
        )


async def fetch_layers(
    ctx: FetchContext, plans: Sequence[tuple[LayerSpec, LayerHandler]]
) -> dict[str, ArcgisResult]:
    """Run the queries. Hosts run in parallel. The layers of one host run in sequence."""
    by_host: dict[str, list[tuple[LayerSpec, LayerHandler]]] = {}
    for layer, handler in plans:
        by_host.setdefault((urlsplit(layer.url).hostname or "").lower(), []).append((layer, handler))
    results: dict[str, ArcgisResult] = {}

    async def run_host(items: Sequence[tuple[LayerSpec, LayerHandler]]) -> None:
        for layer, handler in items:
            results[layer.key] = await _fetch_one(ctx, layer, handler)

    await asyncio.gather(*(run_host(items) for items in by_host.values()))
    return results


# Run --------------------------------------------------------------------------------------------------------


def report_state(outcomes: Sequence[LayerOutcome]) -> str:
    """Return "done", "partial" or "error" (design section 3.4 step 15)."""
    good = sum(1 for o in outcomes if o.outcome in RESULT_OUTCOMES or o.outcome == "cached")
    failed = sum(1 for o in outcomes if o.failed)
    if good == 0:
        return "error"
    return "partial" if failed else "done"


def _notify_payload(job: ReportJob, state: str) -> str:
    return json.dumps(
        {
            "type": "listing_report",
            "report_id": job.report_id,
            "listing_id": job.listing_id,
            "run_id": job.run_id,
            "state": state,
        }
    )


async def _claim(conn: AsyncConnection, report_id: int, today: date) -> ReportJob | None:
    """Change a queued report to "running" and make its run. Return None when the report is not queued."""
    async with conn.transaction():
        cur = await conn.execute(
            """
            SELECT r.listing_id, r.parts, r.radius_m, r.trigger, r.requested_by,
                   ST_X(l.geom::geometry), ST_Y(l.geom::geometry), l.city_area_id
              FROM core.listing_report r JOIN core.listing l ON l.id = r.listing_id
             WHERE r.id = %s AND r.state IN ('queued', 'queued_next_day')
               FOR UPDATE OF r
            """,
            (report_id,),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        cur = await conn.execute(
            "INSERT INTO jobs.run (area_id, kind, requested_by) VALUES (%s, 'enrich', %s) RETURNING id",
            (row[7], row[4]),
        )
        run = await cur.fetchone()
        assert run is not None
        run_id = int(run[0])
        await conn.execute("SELECT pg_advisory_lock(%s, %s)", (RUN_LOCK_NS, run_lock_key(run_id)))
        await conn.execute(
            """
            UPDATE core.listing_report
               SET state = 'running', started_at = now(), finished_at = NULL, run_id = %s
             WHERE id = %s
            """,
            (run_id, report_id),
        )
        job = ReportJob(
            report_id=report_id,
            listing_id=int(row[0]),
            parts=frozenset(row[1]) & PARTS,
            radius_m=int(row[2]),
            trigger=str(row[3]),
            requested_by=str(row[4]),
            lon=float(row[5]),
            lat=float(row[6]),
            run_id=run_id,
            today=today,
        )
        await conn.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, _notify_payload(job, "running")))
    return job


async def _fail(conn: AsyncConnection, job: ReportJob, text: str) -> None:
    """End the report and its run with an error. The report keeps no partial data."""
    text = text[:500]
    async with conn.transaction():
        await conn.execute(
            """
            UPDATE core.listing_report
               SET state = 'error', finished_at = greatest(now(), started_at), summary = %s
             WHERE id = %s AND state = 'running'
            """,
            (Jsonb({"error": text}), job.report_id),
        )
        await conn.execute(
            """
            UPDATE jobs.run SET finished_at = now(), outcome = 'error', error = %s
             WHERE id = %s AND finished_at IS NULL
            """,
            (text, job.run_id),
        )
        await conn.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, _notify_payload(job, "error")))


_COUNT_SQL = """
SELECT CASE WHEN k.permit_id IS NOT NULL AND k.relation = 'on_parcel' THEN 'house_permit'
            WHEN k.plan_item_id IS NOT NULL THEN 'plan' ELSE 'activity' END AS part,
       coalesce(p.kind, a.kind, q.kind) AS kind,
       k.band_mi::text AS band,
       count(*) AS n,
       count(*) FILTER (WHERE q.start_year > %(last_year)s) AS long_range
  FROM core.listing_item_link k
  LEFT JOIN core.permit p ON p.id = k.permit_id
  LEFT JOIN core.activity_item a ON a.id = k.activity_item_id
  LEFT JOIN core.plan_item q ON q.id = k.plan_item_id
 WHERE k.report_id = %(report_id)s
 GROUP BY 1, 2, 3
"""


async def _write_summary(conn: AsyncConnection, ctx: StoreContext) -> dict[str, Any]:
    """Return the summary: counts for each part, kind and band, plan groups and layer outcomes."""
    cur = await conn.execute(
        _COUNT_SQL, {"report_id": ctx.job.report_id, "last_year": ctx.job.today.year + LONG_RANGE_YEARS}
    )
    counts: dict[str, dict[str, dict[str, int]]] = {}
    plan_total = long_range = 0
    for part, kind, band, n, far in await cur.fetchall():
        counts.setdefault(part, {}).setdefault(kind, {})[band] = int(n)
        if part == "plan":
            plan_total += int(n)
            long_range += int(far)
    layers: dict[str, int] = {}
    for outcome in ctx.outcomes.values():
        layers[outcome.outcome] = layers.get(outcome.outcome, 0) + 1
    summary = dict(ctx.summary)
    unplaced = summary.get("unplaced") or []
    summary["unplaced"] = unplaced[:MAX_UNPLACED]
    summary["unplaced_count"] = len(unplaced)
    summary.update(
        counts=counts,
        plan_groups={"default": plan_total - long_range, "long_range": long_range},
        long_range_after_year=ctx.job.today.year + LONG_RANGE_YEARS,
        layers=layers,
        failed_layers=sorted(o.layer_key for o in ctx.outcomes.values() if o.failed),
    )
    return summary


async def _store(conn: AsyncConnection, ctx: StoreContext, handlers: Mapping[str, LayerHandler]) -> str:
    """The data transaction of the report. Return the report state."""
    job = ctx.job
    async with conn.transaction():
        for key, outcome in ctx.outcomes.items():
            layer, handler = ctx.catalog[key], handlers.get(key)
            if handler is None:
                continue
            try:
                # A savepoint for each layer. A failed store step removes only the rows of that layer.
                async with conn.transaction():
                    if outcome.cached_from is not None:
                        await handler.copy_cached(conn, ctx, layer, outcome.cached_from)
                    elif outcome.result is not None and outcome.outcome in RESULT_OUTCOMES:
                        outcome.item_count = await handler.store(conn, ctx, layer, outcome.result)
                        if outcome.outcome == "ok" and outcome.item_count == 0:
                            outcome.outcome = "empty"
            except Exception as exc:  # noqa: BLE001 - one failed layer must not stop the report.
                log.exception("Report %s, layer %s: the store step failed.", job.report_id, key)
                outcome.outcome, outcome.failed, outcome.item_count = "error", True, 0
                outcome.error_text = f"The store step failed. {type(exc).__name__}: {short_text(exc)}"
        for step in list(_POST_STEPS):
            await step(conn, ctx)
        for result in ctx.extra.values():
            if result.layer_key in ctx.catalog and result.layer_key not in ctx.outcomes:
                ctx.outcomes[result.layer_key] = _outcome_of(result)
        for outcome in ctx.outcomes.values():
            await conn.execute(
                """
                INSERT INTO core.listing_report_layer (report_id, layer_key, outcome, http_status, error_text,
                                                       item_count, duration_ms, fetched_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    job.report_id,
                    outcome.layer_key,
                    outcome.outcome,
                    outcome.http_status,
                    outcome.error_text,
                    outcome.item_count,
                    outcome.duration_ms,
                    outcome.fetched_at,
                ),
            )
        good = [o.layer_key for o in ctx.outcomes.values() if o.outcome in RESULT_OUTCOMES]
        # Only an answer from the server counts for the fail streak. A refused request does not.
        bad = [
            o.layer_key
            for o in ctx.outcomes.values()
            if o.outcome in ("error", "blocked") and o.requests_made > 0
        ]
        await conn.execute(
            "UPDATE core.gis_layer SET last_ok_at = now(), fail_streak = 0 WHERE key = ANY (%s)", (good,)
        )
        await conn.execute(
            """
            UPDATE core.gis_layer SET last_error_at = now(), fail_streak = least(fail_streak + 1, 32767)
             WHERE key = ANY (%s)
            """,
            (bad,),
        )
        state = report_state(list(ctx.outcomes.values()))
        requests = sum(o.requests_made for o in ctx.outcomes.values())
        summary = await _write_summary(conn, ctx)
        await conn.execute(
            """
            UPDATE core.listing_report
               SET state = %s, finished_at = greatest(now(), started_at), requests_made = %s, summary = %s
             WHERE id = %s
            """,
            (state, min(requests, 32767), Jsonb(summary), job.report_id),
        )
        await conn.execute(
            """
            UPDATE jobs.run
               SET finished_at = now(), outcome = %s, error = %s, records_seen = %s, records_changed = %s,
                   rows_created = %s, rows_updated = %s, rejects = %s
             WHERE id = %s
            """,
            (
                "error" if state == "error" else "ok",
                "No layer gave a result." if state == "error" else None,
                ctx.records_seen,
                ctx.records_changed,
                ctx.rows_created,
                ctx.rows_updated,
                ctx.rejects,
                job.run_id,
            ),
        )
        await conn.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, _notify_payload(job, state)))
    return state


async def _run(
    conn: AsyncConnection,
    pool: AsyncConnectionPool,
    egress: EgressClient | None,
    job: ReportJob,
    pacer: HostPacer,
) -> ReportResult:
    catalog = await load_catalog(conn, job.listing_id)
    outcomes: dict[str, LayerOutcome] = {}
    handlers: dict[str, LayerHandler] = {}
    plans: list[tuple[LayerSpec, LayerHandler]] = []
    for layer in plan_layers(catalog, job.parts):
        if layer.state == "off":
            outcomes[layer.key] = LayerOutcome(layer.key, "off", error_text="The layer state is off.")
            continue
        handler = handler_for(layer, job.parts)
        if handler is None:
            text = "No handler is installed for this layer and the requested parts."
            outcomes[layer.key] = LayerOutcome(layer.key, "off", error_text=text)
            continue
        handlers[layer.key] = handler
        cached = await cached_outcome(conn, job, layer)
        if cached is not None:
            outcomes[layer.key] = cached
        else:
            plans.append((layer, handler))

    budgeted = None if egress is None else BudgetedClient(pool, egress)
    http = PacedHttp(EgressArcgisHttp(pool, budgeted, run_id=job.run_id), pacer)  # type: ignore[arg-type]
    fetch_ctx = FetchContext(
        job,
        ArcgisClient(http, cap=RequestCap(HOST_REQUEST_CAP)),
        catalog,
        planned=frozenset(layer.key for layer, _ in plans),
    )
    seen: list[LayerHandler] = []
    for handler in handlers.values():
        if handler not in seen:
            seen.append(handler)
            await handler.prepare(conn, fetch_ctx)
    for key, result in (await fetch_layers(fetch_ctx, plans)).items():
        outcomes[key] = _outcome_of(result)
    for step in list(_FETCH_STEPS):
        try:
            await step(conn, fetch_ctx)
        except Exception:  # noqa: BLE001 - a failed step must not stop the report.
            log.exception("Report %s: a fetch step failed. The report continues.", job.report_id)

    ordered = {key: outcomes[key] for key in sorted(outcomes)}
    ctx = StoreContext(job, catalog, ordered, fetch_ctx.extra, scratch=fetch_ctx.scratch)
    state = await _store(conn, ctx, handlers)
    requests = sum(o.requests_made for o in ctx.outcomes.values())
    log.info(
        "Report %s of listing %s ended %s: %s layers, %s requests.",
        job.report_id,
        job.listing_id,
        state,
        len(ctx.outcomes),
        requests,
    )
    return ReportResult(
        job.report_id, job.run_id, state, requests, {k: o.outcome for k, o in ctx.outcomes.items()}
    )


async def run_report(
    pool: AsyncConnectionPool,
    egress: EgressClient | None,
    report_id: int,
    *,
    pacer: HostPacer | None = None,
    today: date | None = None,
    timeout_s: float = REPORT_TIMEOUT_S,
) -> ReportResult | None:
    """Run one queued report. Return None when the report is not queued (for example a second job).

    The pool must give autocommit connections. egress is the egress client of the worker.
    """
    async with pool.connection() as conn:
        job = await _claim(conn, report_id, today or local_today())
        if job is None:
            log.warning("Report %s is not queued. The job does nothing.", report_id)
            return None
        try:
            async with asyncio.timeout(timeout_s):
                return await _run(conn, pool, egress, job, pacer or HostPacer())
        except TimeoutError:
            text = f"The report took more than {timeout_s:.0f} s. It kept no partial data."
            await asyncio.shield(_fail(conn, job, text))
            log.error("Report %s: %s", report_id, text)
            raise
        except asyncio.CancelledError:
            await asyncio.shield(_fail(conn, job, INTERRUPTED_TEXT))
            raise
        except Exception as exc:
            await asyncio.shield(_fail(conn, job, f"{type(exc).__name__}: {short_text(exc)}"))
            log.exception("Report %s ended with an error. It kept no partial data.", report_id)
            raise
        finally:
            try:
                await asyncio.shield(
                    conn.execute("SELECT pg_advisory_unlock(%s, %s)", (RUN_LOCK_NS, run_lock_key(job.run_id)))
                )
            except Exception:  # noqa: BLE001 - a broken session ends the lock too.
                log.warning("The worker could not release the lock of run %s.", job.run_id)


_RECOVER_RUNNING_SQL = """
UPDATE core.listing_report r
   SET state = 'error', finished_at = greatest(now(), r.started_at), summary = %(summary)s
  FROM jobs.run u
 WHERE r.state = 'running' AND u.id = r.run_id AND u.finished_at IS NOT NULL
RETURNING r.id, r.listing_id
"""

# A queued report with no job that waits or runs. The age guard keeps a report whose job is not in the
# queue yet (defer_area_report() in a second transaction).
_RECOVER_QUEUED_SQL = """
UPDATE core.listing_report r
   SET state = 'error', finished_at = greatest(now(), r.started_at), summary = %(summary)s
 WHERE r.state IN ('queued', 'queued_next_day')
   AND r.requested_at < now() - %(age_s)s * interval '1 second'
   AND NOT EXISTS (SELECT 1 FROM jobs.procrastinate_jobs j
                    WHERE j.task_name = %(task)s AND j.status IN ('todo', 'doing')
                      AND j.args ->> 'report_id' = r.id::text)
RETURNING r.id, r.listing_id
"""


async def recover_reports(
    pool: AsyncConnectionPool, *, queued_age_s: float = QUEUED_ORPHAN_AGE_S
) -> list[int]:
    """Set the state "error" on each report that cannot end by itself. Return the report ids.

    1. A running report whose run ended. Call this function after recover_interrupted_runs(), which ends
       the run of a stopped worker.
    2. A queued report (also "queued_next_day") that is older than queued_age_s and has no queue job with
       the status "todo" or "doing". Its job failed before the claim. The task never retries.
    """
    summary = Jsonb({"error": INTERRUPTED_TEXT})
    lost = Jsonb({"error": LOST_JOB_TEXT})
    async with pool.connection() as conn:
        cur = await conn.execute(_RECOVER_RUNNING_SQL, {"summary": summary})
        rows = await cur.fetchall()
        cur = await conn.execute(
            _RECOVER_QUEUED_SQL, {"summary": lost, "age_s": queued_age_s, "task": AREA_REPORT_TASK}
        )
        orphans = await cur.fetchall()
        for report_id, listing_id in (*rows, *orphans):
            payload = json.dumps(
                {"type": "listing_report", "report_id": report_id, "listing_id": listing_id, "state": "error"}
            )
            await conn.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, payload))
    if rows:
        log.warning("The worker set the state error on %s interrupted reports.", len(rows))
    if orphans:
        log.warning(
            "The worker set the state error on %s queued reports that had no queue job.", len(orphans)
        )
    return [int(r[0]) for r in (*rows, *orphans)]


# Queue ------------------------------------------------------------------------------------------------------


async def area_report_task(context: procrastinate.JobContext, *, report_id: int) -> dict[str, Any]:
    """The queue task. It runs one report with the pool and the egress client of the worker."""
    from scout.jobs.tasks import _deps

    deps = _deps(context)
    result = await run_report(deps.pool, deps.egress, report_id)
    if result is None:
        return {"report_id": report_id, "state": "skipped"}
    return {
        "report_id": report_id,
        "run_id": result.run_id,
        "state": result.state,
        "requests_made": result.requests_made,
    }


def register_tasks(blueprint: procrastinate.Blueprint) -> None:
    """Add the report task to the blueprint of the Scout tasks. The task never retries."""
    blueprint.task(name=TASK_NAME, pass_context=True, queue=QUEUE_INTERACTIVE)(area_report_task)


async def defer_area_report(
    app: procrastinate.App, report_id: int, *, schedule_at: datetime | None = None
) -> int | None:
    """Queue the job of one report in the queue "interactive". Return the job id.

    Return None when a job of the same report waits in the queue already. schedule_at delays the job,
    for example to the next day for the state "queued_next_day". This function sends no request.
    """
    options: dict[str, Any] = {"queue": QUEUE_INTERACTIVE, "queueing_lock": f"area_report:{report_id}"}
    if schedule_at is not None:
        options["schedule_at"] = schedule_at
    try:
        return await app.configure_task(AREA_REPORT_TASK, **options).defer_async(report_id=report_id)
    except AlreadyEnqueued:
        return None
