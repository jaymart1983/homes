"""Area report requests: limits, favorite hook, review action and the stored report (work package AI-8a).

Sources: subsystem-area-intel.md sections 3.1, 3.4, 3.5 and 8.2, PLAN.md section 13.5 row AI-8a and the
owner MCP decision of 2026-11-14 (no area report through MCP).

Who can create a report request:
1. The "Area report" button of the listing panel (trigger button, or refresh).
2. The "Request area report" accept of a needs_research review item (trigger ai, full report).
3. A new favorite in the Scout app (trigger favorite, part house_permit only).
No MCP tool creates a request. A favorite from a send_to_scout mark item creates no request. It adds one
needs_research review item (scout.core.submission_handlers).

Rules of request_report() (design section 8.2):
1. The function writes one core.listing_report row and queues one job in the queue "interactive".
   It sends no outbound request. Only the worker sends requests.
2. At most DAILY_LIMIT reports each day (America/Denver) for all users.
   - A button, refresh or review request over the limit gets the state refused with daily_limit.
   - A favorite is never refused. Over the limit it gets the state queued_next_day. Its job starts at the
     next midnight. It then counts for the limit of that day.
3. At most one refresh in REFRESH_HOURS hours for each listing. A refresh over the limit gets refused with
   refresh_limit.
4. When the global pause is on, a button, refresh or review request gets refused with global_pause.
   A favorite is queued. The worker then refuses its requests and the report shows each layer as off.
5. A request that an open report or a fresh report already covers creates no row. The function returns
   that report:
   - favorite: a report with the part house_permit that is open, or done or partial within the cache
     time of house_permit (FAVORITE_CACHE_DAYS).
   - button and review: an open report, or a done report within the cache time, with the same parts or
     more, and the same radius or more for the parts activity and plan.
   - refresh: an open report with the same parts or more. A done report does not stop a refresh.
6. One transaction lock serializes the limit checks of all requests.
7. An open report is a cover only inside its age limit, from the request time: OPEN_COVER_HOURS for
   queued and running, NEXT_DAY_COVER_HOURS for queued_next_day. An older open report has a lost queue
   job (the task never retries). It does not stop a new request. recover_reports() of
   scout.jobs.area_report sets the state error on such a report.

The count day of a report: the start day when the report started, the next day for queued_next_day, else
the request day. A refused report does not count.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.ingest.provider_state import read_global_pause

log = logging.getLogger(__name__)

# Values of scout.jobs.area_report. A unit test checks that both modules have the same values.
TASK_NAME = "scout:area_report.run"
QUEUE = "interactive"
CACHE_DAYS: Mapping[str, int] = {"parcel": 30, "house_permit": 30, "activity": 7, "plan": 7}

# Parts in the order of the report (design section 3.1).
PARTS: tuple[str, ...] = ("house_permit", "activity", "plan", "parcel")
FULL_PARTS: tuple[str, ...] = PARTS
FAVORITE_PARTS: tuple[str, ...] = ("house_permit",)
RADIUS_PARTS = frozenset({"activity", "plan"})
# Radius choices of the button: miles to meters. The table check allows 100 to 1,609 m.
RADIUS_M: Mapping[float, int] = {0.25: 402, 0.5: 805, 1.0: 1609}
DEFAULT_RADIUS_M = 1609

# Design values (section 8.2).
DAILY_LIMIT = 20
REFRESH_HOURS = 24
FAVORITE_CACHE_DAYS = CACHE_DAYS["house_permit"]
LOCAL_TZ = "America/Denver"

# Age limits of an open report as a cover (rule 7 of the module text). A report job ends in 5 minutes.
# The job of a queued_next_day report starts at the next midnight, which is 25 hours away at most.
OPEN_COVER_HOURS = 1
NEXT_DAY_COVER_HOURS = 36

TRIGGERS = frozenset({"button", "refresh", "ai", "favorite"})
OPEN_STATES = ("queued", "queued_next_day", "running")
FINISHED_STATES = ("done", "partial")

# One transaction lock for all limit checks (pg_advisory_xact_lock with two int4 keys).
LIMIT_LOCK = (8_100_801, 1)

REFUSED_TEXT: Mapping[str, str] = {
    "daily_limit": f"The daily limit of {DAILY_LIMIT} area reports is reached. Try again tomorrow.",
    "refresh_limit": f"This listing had a refresh in the last {REFRESH_HOURS} hours. Try again later.",
    "global_pause": "The global pause is on. Scout sends no data request now.",
}


class AreaReportError(ValueError):
    """Base class of the request errors. The message is safe to show to a person."""


class ListingMissing(AreaReportError):
    """The listing does not exist or is hidden."""


class InvalidRequest(AreaReportError):
    """A value of the request is not valid."""


@dataclass(frozen=True)
class RequestResult:
    """The result of one request.

    created is False when an open or a fresh report covers the request. Then report_id is that report.
    job_id is the queue job of a new queued report, else None.
    """

    report_id: int
    state: str
    created: bool
    refused_reason: str | None = None
    job_id: int | None = None

    @property
    def refused(self) -> bool:
        return self.state == "refused"

    @property
    def message(self) -> str | None:
        return REFUSED_TEXT.get(self.refused_reason or "")


def normalize_parts(parts: Iterable[str]) -> tuple[str, ...]:
    """Return the parts in report order. The part activity adds the part plan (check box "Activity nearby").

    Raise InvalidRequest for an unknown part or for no part.
    """
    wanted = set()
    for part in parts:
        if part not in PARTS:
            raise InvalidRequest(f"The part {part!r} is not known.")
        wanted.add(part)
    if "activity" in wanted:
        wanted.add("plan")
    if not wanted:
        raise InvalidRequest("Select one part or more.")
    return tuple(p for p in PARTS if p in wanted)


def radius_m_of(radius_mi: float) -> int:
    """Return the radius in meters of a button choice (0.25, 0.5 or 1 mile)."""
    try:
        return RADIUS_M[float(radius_mi)]
    except (KeyError, TypeError, ValueError):
        raise InvalidRequest("The radius must be 0.25, 0.5 or 1 mile.") from None


def cache_days(parts: Sequence[str]) -> int:
    """Return the shortest cache time of the parts in days."""
    return min(CACHE_DAYS[p] for p in parts)


# SQL ----------------------------------------------------------------------------------------------------

# The count day of each report (see the module text). Reports of the last 3 days are enough.
DAY_COUNT_SQL = """
SELECT count(*) FROM core.listing_report
 WHERE state <> 'refused'
   AND requested_at >= now() - interval '3 days'
   AND CASE WHEN started_at IS NOT NULL THEN (started_at AT TIME ZONE %(tz)s)::date
            WHEN state = 'queued_next_day' THEN (requested_at AT TIME ZONE %(tz)s)::date + 1
            ELSE (requested_at AT TIME ZONE %(tz)s)::date END
       = (now() AT TIME ZONE %(tz)s)::date + %(offset)s
"""

NEXT_MIDNIGHT_SQL = "SELECT ((now() AT TIME ZONE %(tz)s)::date + 1)::timestamp AT TIME ZONE %(tz)s"

# Both cover queries accept an open report only inside its age limit (rule 7 of the module text).
_FAVORITE_COVER_SQL = """
SELECT id, state FROM core.listing_report
 WHERE listing_id = %(listing_id)s AND 'house_permit' = ANY (parts)
   AND ((state IN ('queued', 'running') AND requested_at > now() - %(open_hours)s * interval '1 hour')
        OR (state = 'queued_next_day' AND requested_at > now() - %(next_day_hours)s * interval '1 hour')
        OR (state IN ('done', 'partial')
            AND coalesce(finished_at, requested_at) > now() - %(days)s * interval '1 day'))
 ORDER BY requested_at DESC
 LIMIT 1
"""

_COVER_SQL = """
SELECT id, state FROM core.listing_report
 WHERE listing_id = %(listing_id)s AND parts @> %(parts)s::text[]
   AND (NOT %(radius_mode)s OR radius_m >= %(radius_m)s)
   AND ((state IN ('queued', 'running') AND requested_at > now() - %(open_hours)s * interval '1 hour')
        OR (state = 'queued_next_day' AND requested_at > now() - %(next_day_hours)s * interval '1 hour')
        OR (%(fresh_ok)s AND state = 'done'
            AND finished_at > now() - %(days)s * interval '1 day'))
 ORDER BY requested_at DESC
 LIMIT 1
"""

_REFRESH_COUNT_SQL = """
SELECT count(*), max(requested_at) + %(hours)s * interval '1 hour' FROM core.listing_report
 WHERE listing_id = %(listing_id)s AND trigger = 'refresh' AND state <> 'refused'
   AND requested_at > now() - %(hours)s * interval '1 hour'
"""

_DEFER_SQL = (
    "SELECT jobs.procrastinate_defer_jobs_v1(ARRAY[ROW(%s, %s, 0, NULL, %s, %s::jsonb, %s)"
    "::jobs.procrastinate_job_to_defer_v1])"
)


async def day_count(conn: AsyncConnection, *, offset: int = 0) -> int:
    """Return the count of reports of today (offset 0) or of another day, in America/Denver."""
    cur = await conn.execute(DAY_COUNT_SQL, {"offset": int(offset), "tz": LOCAL_TZ})  # type: ignore[arg-type]
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def refresh_available_at(conn: AsyncConnection, listing_id: int) -> Any:
    """Return the time of the next allowed refresh of the listing, or None when a refresh is allowed now."""
    return (await _refresh_state(conn, listing_id))[1]


async def _refresh_state(conn: AsyncConnection, listing_id: int) -> tuple[int, Any]:
    """Return the refresh count of the listing in the last REFRESH_HOURS hours and the next allowed time."""
    cur = await conn.execute(
        _REFRESH_COUNT_SQL,  # type: ignore[arg-type]
        {"listing_id": listing_id, "hours": REFRESH_HOURS},
    )
    row = await cur.fetchone()
    return (int(row[0]), row[1]) if row else (0, None)


async def _cover(
    conn: AsyncConnection, listing_id: int, parts: Sequence[str], radius_m: int, trigger: str
) -> tuple[int, str] | None:
    ages = {"open_hours": OPEN_COVER_HOURS, "next_day_hours": NEXT_DAY_COVER_HOURS}
    if trigger == "favorite":
        cur = await conn.execute(
            _FAVORITE_COVER_SQL,  # type: ignore[arg-type]
            {"listing_id": listing_id, "days": FAVORITE_CACHE_DAYS, **ages},
        )
    else:
        cur = await conn.execute(
            _COVER_SQL,  # type: ignore[arg-type]
            {
                "listing_id": listing_id,
                "parts": list(parts),
                "radius_mode": bool(RADIUS_PARTS & set(parts)),
                "radius_m": radius_m,
                "fresh_ok": trigger != "refresh",
                "days": cache_days(parts),
                **ages,
            },
        )
    row = await cur.fetchone()
    return (int(row[0]), str(row[1])) if row else None


async def _defer(conn: AsyncConnection, report_id: int, *, next_day: bool) -> int:
    """Queue the job of one report in the same transaction. Return the job id."""
    schedule = None
    if next_day:
        cur = await conn.execute(NEXT_MIDNIGHT_SQL, {"tz": LOCAL_TZ})  # type: ignore[arg-type]
        row = await cur.fetchone()
        schedule = row[0] if row else None
    cur = await conn.execute(
        _DEFER_SQL,  # type: ignore[arg-type]
        (QUEUE, TASK_NAME, f"area_report:{report_id}", json.dumps({"report_id": report_id}), schedule),
    )
    row = await cur.fetchone()
    assert row is not None and row[0]
    return int(row[0][0])


async def request_report(
    conn: AsyncConnection,
    *,
    listing_id: int,
    parts: Iterable[str],
    radius_m: int = DEFAULT_RADIUS_M,
    trigger: str,
    requested_by: str,
) -> RequestResult:
    """Create one report request with the limits of the module text. Send no outbound request.

    The function runs in one transaction (a savepoint when the caller has a transaction).
    A refused request keeps its row with the state refused.
    """
    if trigger not in TRIGGERS:
        raise InvalidRequest(f"The trigger {trigger!r} is not known.")
    wanted = normalize_parts(parts)
    if not 100 <= int(radius_m) <= DEFAULT_RADIUS_M:
        raise InvalidRequest("The radius must be 100 to 1,609 m.")
    if not requested_by:
        raise InvalidRequest("The requester is missing.")
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", LIMIT_LOCK)
        cur = await conn.execute(
            "SELECT id FROM core.listing WHERE id = %s AND hidden_at IS NULL", (listing_id,)
        )
        if await cur.fetchone() is None:
            raise ListingMissing(f"The listing {listing_id} does not exist.")
        covered = await _cover(conn, listing_id, wanted, int(radius_m), trigger)
        if covered is not None:
            return RequestResult(covered[0], covered[1], created=False)

        state, reason = "queued", None
        if trigger == "favorite":
            # A favorite is never refused (design section 8.2 item 2).
            if await day_count(conn) >= DAILY_LIMIT:
                state = "queued_next_day"
        elif await read_global_pause(conn):
            state, reason = "refused", "global_pause"
        elif trigger == "refresh" and (await _refresh_state(conn, listing_id))[0] > 0:
            state, reason = "refused", "refresh_limit"
        elif await day_count(conn) >= DAILY_LIMIT:
            state, reason = "refused", "daily_limit"

        cur = await conn.execute(
            """
            INSERT INTO core.listing_report (listing_id, parts, radius_m, trigger, requested_by, state,
                                             refused_reason, finished_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END)
            RETURNING id
            """,
            (
                listing_id,
                list(wanted),
                int(radius_m),
                trigger,
                requested_by,
                state,
                reason,
                state == "refused",
            ),
        )
        row = await cur.fetchone()
        assert row is not None
        report_id = int(row[0])
        job_id = None
        if state != "refused":
            job_id = await _defer(conn, report_id, next_day=state == "queued_next_day")
    if reason is not None:
        log.info("Area report request %s for listing %s is refused: %s.", report_id, listing_id, reason)
    else:
        log.info("Area report %s for listing %s is %s (%s).", report_id, listing_id, state, trigger)
    return RequestResult(report_id, state, created=True, refused_reason=reason, job_id=job_id)


# Hooks -----------------------------------------------------------------------------------------------


async def on_ui_favorite(conn: AsyncConnection, *, user_id: int, entity_type: str, entity_id: int) -> None:
    """Favorite hook of the Scout app: a new favorite of a listing queues the small house-permit job.

    scout.core.marks calls it inside the transaction of the mark change. Other record types get nothing.
    """
    if entity_type != "listing":
        return
    try:
        result = await request_report(
            conn,
            listing_id=entity_id,
            parts=FAVORITE_PARTS,
            trigger="favorite",
            requested_by=f"user:{int(user_id)}",
        )
    except ListingMissing:
        # A hidden listing can keep its marks. It gets no report.
        log.info("Favorite of listing %s: the listing is hidden. No report job.", entity_id)
        return
    if not result.created:
        log.info("Favorite of listing %s: report %s covers it. No new job.", entity_id, result.report_id)


async def request_from_review(conn: AsyncConnection, *, actor: str, target: Any) -> RequestResult:
    """The "Request area report" action of a needs_research review item. It queues one full report.

    The button limits apply. A refused request raises AreaReportError, so the review item stays open.
    """
    if (
        not isinstance(target, dict)
        or target.get("type") != "listing"
        or not isinstance(target.get("id"), int)
        or isinstance(target.get("id"), bool)
    ):
        raise InvalidRequest("The review item has no listing.")
    result = await request_report(
        conn,
        listing_id=int(target["id"]),
        parts=FULL_PARTS,
        trigger="ai",
        requested_by=actor,
    )
    if result.refused:
        raise AreaReportError(result.message or "The area report request is refused.")
    return result


# Read ------------------------------------------------------------------------------------------------

REPORT_COLUMNS = """
r.id AS report_id, r.listing_id, r.state, r.parts, r.radius_m, r.trigger, r.requested_at, r.started_at,
r.finished_at, r.requests_made, r.refused_reason, r.summary
"""

_SOURCES_SQL = """
SELECT x.layer_key, x.outcome, x.http_status, x.error_text, x.item_count, x.duration_ms, x.fetched_at,
       g.state AS layer_state, g.state_note, g.parts AS layer_parts
  FROM core.listing_report_layer x
  JOIN core.gis_layer g ON g.key = x.layer_key
 WHERE x.report_id = %s
 ORDER BY x.layer_key
"""

_ITEMS_SQL = """
SELECT CASE WHEN k.permit_id IS NOT NULL THEN 'permit'
            WHEN k.activity_item_id IS NOT NULL THEN 'activity' ELSE 'plan' END AS item_type,
       coalesce(k.permit_id, k.activity_item_id, k.plan_item_id) AS item_id,
       coalesce(p.layer_key, a.layer_key, q.layer_key) AS layer_key,
       coalesce(p.kind, a.kind, q.kind) AS kind,
       k.relation, round(k.distance_m::numeric, 0)::int AS distance_m, k.band_mi::float8 AS band_mi,
       p.external_id AS permit_number,
       coalesce(a.title, q.title, p.permit_type) AS title,
       coalesce(p.work_desc, a.description, q.description) AS description,
       coalesce(p.status, a.status, q.phase) AS status,
       a.agency, q.plan_name, q.land_use,
       coalesce(p.issued_on, p.applied_on, a.starts_on) AS starts_on,
       coalesce(p.finaled_on, a.ends_on) AS ends_on,
       a.hearing_on, a.full_closure, a.housing_units, q.start_year,
       coalesce(p.job_value, a.value_usd, q.cost_usd)::float8 AS value_usd,
       coalesce(p.link_url, a.link_url, q.plan_url) AS link_url,
       coalesce(p.source_stale, a.source_stale, q.source_stale) AS source_stale
  FROM core.listing_item_link k
  LEFT JOIN core.permit p ON p.id = k.permit_id
  LEFT JOIN core.activity_item a ON a.id = k.activity_item_id
  LEFT JOIN core.plan_item q ON q.id = k.plan_item_id
 WHERE k.report_id = %s AND coalesce(p.hidden_at, a.hidden_at, q.hidden_at) IS NULL
 ORDER BY (k.relation = 'on_parcel') DESC, k.band_mi, k.distance_m, item_type, item_id
 LIMIT %s
"""

_ITEM_COUNT_SQL = """
SELECT count(*)
  FROM core.listing_item_link k
  LEFT JOIN core.permit p ON p.id = k.permit_id
  LEFT JOIN core.activity_item a ON a.id = k.activity_item_id
  LEFT JOIN core.plan_item q ON q.id = k.plan_item_id
 WHERE k.report_id = %s AND coalesce(p.hidden_at, a.hidden_at, q.hidden_at) IS NULL
"""

MAX_ITEMS = 500


async def latest_report(
    conn: AsyncConnection, listing_id: int, *, states: Sequence[str] | None = None
) -> dict[str, Any] | None:
    """Return the newest report row of the listing, or None. states limits the states."""
    where = "r.listing_id = %s"
    params: list[Any] = [listing_id]
    if states is not None:
        where += " AND r.state = ANY (%s)"
        params.append(list(states))
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {REPORT_COLUMNS} FROM core.listing_report r WHERE {where}"  # noqa: S608 - constants.
            " ORDER BY r.requested_at DESC, r.id DESC LIMIT 1",
            params,
        )
        return await cur.fetchone()


async def report_row(conn: AsyncConnection, report_id: int) -> dict[str, Any] | None:
    """Return one report row, or None. A report of a hidden listing gives None."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {REPORT_COLUMNS} FROM core.listing_report r"  # noqa: S608 - constants.
            " JOIN core.listing l ON l.id = r.listing_id AND l.hidden_at IS NULL WHERE r.id = %s",
            (report_id,),
        )
        return await cur.fetchone()


async def report_sources(conn: AsyncConnection, report_id: int) -> list[dict[str, Any]]:
    """Return the source list of a report: each queried layer with its outcome and its stale label."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_SOURCES_SQL, (report_id,))
        rows = await cur.fetchall()
    for row in rows:
        row["stale"] = row["layer_state"] == "stale"
    return rows


async def report_items(
    conn: AsyncConnection, report_id: int, *, limit: int = MAX_ITEMS
) -> list[dict[str, Any]]:
    """Return the items of a report: permits on the parcel first, then by band and distance."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_ITEMS_SQL, (report_id, int(limit)))
        rows = await cur.fetchall()
    for row in rows:
        row["part"] = (
            "house_permit"
            if row["item_type"] == "permit" and row["relation"] == "on_parcel"
            else ("plan" if row["item_type"] == "plan" else "activity")
        )
    return rows


async def item_count(conn: AsyncConnection, report_id: int) -> int:
    """Return the count of visible items of a report."""
    cur = await conn.execute(_ITEM_COUNT_SQL, (report_id,))
    row = await cur.fetchone()
    return int(row[0]) if row else 0


def radius_mi(radius_m: int) -> float:
    """Return the button choice in miles of a radius in meters (the nearest choice)."""
    return min(RADIUS_M, key=lambda mi: abs(RADIUS_M[mi] - int(radius_m)))


_FEATURES_SQL = """
SELECT 'listing' AS item_type, l.id AS item_id, NULL::text AS kind, NULL::text AS title,
       NULL::float8 AS band_mi, NULL::text AS relation, ST_AsGeoJSON(l.geom::geometry, 6) AS geometry
  FROM core.listing l WHERE l.id = %(listing_id)s
UNION ALL
SELECT 'parcel', c.id, c.land_use_code, c.apn_raw, NULL, NULL,
       ST_AsGeoJSON(ST_SimplifyPreserveTopology(c.geom::geometry, 0.000005), 6)
  FROM core.parcel c
 WHERE c.id = %(parcel_id)s AND c.geom IS NOT NULL
UNION ALL
SELECT CASE WHEN k.permit_id IS NOT NULL THEN 'permit'
            WHEN k.activity_item_id IS NOT NULL THEN 'activity' ELSE 'plan' END,
       coalesce(k.permit_id, k.activity_item_id, k.plan_item_id),
       coalesce(p.kind, a.kind, q.kind),
       coalesce(a.title, q.title, p.permit_type),
       k.band_mi::float8, k.relation,
       ST_AsGeoJSON(ST_SimplifyPreserveTopology(coalesce(p.geom, a.geom, q.geom)::geometry, 0.00005), 6)
  FROM core.listing_item_link k
  LEFT JOIN core.permit p ON p.id = k.permit_id
  LEFT JOIN core.activity_item a ON a.id = k.activity_item_id
  LEFT JOIN core.plan_item q ON q.id = k.plan_item_id
 WHERE k.report_id = %(report_id)s AND coalesce(p.geom, a.geom, q.geom) IS NOT NULL
   AND coalesce(p.hidden_at, a.hidden_at, q.hidden_at) IS NULL
 LIMIT %(limit)s
"""


async def report_features(conn: AsyncConnection, report: Mapping[str, Any]) -> dict[str, Any]:
    """Return a GeoJSON FeatureCollection: the listing point, the parcel polygon and the report items."""
    summary = report.get("summary") or {}
    parcel = summary.get("parcel") if isinstance(summary, dict) else None
    parcel_id = parcel.get("parcel_id") if isinstance(parcel, dict) else None
    if not isinstance(parcel_id, int) or isinstance(parcel_id, bool):
        parcel_id = None
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            _FEATURES_SQL,
            {
                "listing_id": report["listing_id"],
                "parcel_id": parcel_id,
                "report_id": report["report_id"],
                "limit": MAX_ITEMS,
            },
        )
        rows = await cur.fetchall()
    features = []
    for row in rows:
        if not row["geometry"]:
            continue
        props = {k: v for k, v in row.items() if k != "geometry" and v is not None}
        features.append({"type": "Feature", "geometry": json.loads(row["geometry"]), "properties": props})
    return {"type": "FeatureCollection", "features": features}
