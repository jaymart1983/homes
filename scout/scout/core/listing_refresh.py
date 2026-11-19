"""Listing detail refresh: settings, trigger rules, money guards and the on-demand request (2026-11-18).

Problem: the detail job (scout.connectors.realtyapi_redfin_detail) sends one detail request for each new
listing and never again. A builder adds photos and facts later. This module and scout.jobs.listing_refresh
send a new Redfin detail request for a listing that needs one. The refresh writes the detail columns, new
history events and the photos of the detail response (realtyapi_redfin_detail.apply_detail_photos()).

Queue: jobs.listing_refresh holds one row for each listing. A queued row waits for a refresh run.
Priority 0 is a person (on demand). 1 and 2 are the one-off backfill. 3 is the daily watched set.
4 is the weekly few-photos set.

On demand (a person opens a listing, POST /api/listings/{id}/refresh): the row is queued when the listing
can get a detail request and one of these conditions is true:
1. The listing has no detail row.
2. The listing has fewer than min_photos live photos.
3. The detail is older than stale_days and the status is active, pending or coming_soon.
4. The price or the status changed after the detail (a search event after core.listing_detail.fetched_at).
A listing gets at most one refresh in min_gap_hours (24 hours or more). The on-demand row goes to the
interactive queue (connector realtyapi-redfin-refresh-now). On-demand rows do not need the detail filter.

Money guards (the owner talks to the lead before the RealtyAPI total of a month passes 30,000 credits):
- The month total is the sum of the credits of each provider "realtyapi-*" in the billing period of
  realtyapi-redfin.
- At month_alert_credits (default 15,000) the bulk run writes one alert each period.
- At month_stop_credits (default 20,000) the bulk run sends no request for priorities 1 to 4.
  On-demand rows still run. The provider limits of scout.egress.budget still apply to each request.
- MONTH_STOP_MAX is the code ceiling. A setting can lower the two thresholds. It cannot raise them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any

from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError

log = logging.getLogger(__name__)

SETTING_KEY = "listings.refresh"

#: Code ceiling of the monthly RealtyAPI total for the refresh. A setting can only lower it.
MONTH_STOP_MAX = 20_000
PAID_PREFIX = "realtyapi-"

NOW_CONNECTOR_KEY = "realtyapi-redfin-refresh-now"
BULK_CONNECTOR_KEY = "realtyapi-redfin-refresh"
SCHEDULE_KIND = "listings.detail_refresh"
RUN_TASK = "scout:connector.run"
NOW_QUEUE = "interactive"

ACTIVE_STATUSES = ("active", "pending", "coming_soon")
CLOSED_STATUSES = ("off_market", "sold")

PRIORITY_ON_DEMAND = 0
PRIORITY_BACKFILL_EMPTY = 1
PRIORITY_BACKFILL_FEW = 2
PRIORITY_WATCHED = 3
PRIORITY_WEEKLY = 4

ALERT_KIND = "listings.refresh_budget"


class RefreshSettings(BaseModel):
    """Value of the setting listings.refresh. A missing key gets its default."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    on_demand: bool = True
    min_photos: Annotated[int, Field(ge=1, le=100, strict=True)] = 10
    stale_days: Annotated[int, Field(ge=1, le=60, strict=True)] = 3
    #: At most one refresh of a listing in this time. 24 hours is the floor.
    min_gap_hours: Annotated[int, Field(ge=24, le=720, strict=True)] = 24
    watched_days: Annotated[int, Field(ge=1, le=60, strict=True)] = 2
    weekly_days: Annotated[int, Field(ge=1, le=90, strict=True)] = 7
    #: A listing whose last refresh gave no new photo waits this long for the next weekly refresh.
    slow_days: Annotated[int, Field(ge=7, le=180, strict=True)] = 28
    run_max: Annotated[int, Field(ge=1, le=200, strict=True)] = 60
    now_run_max: Annotated[int, Field(ge=1, le=20, strict=True)] = 10
    #: Credits of each day that the bulk run leaves for on-demand refreshes and new-listing details.
    daily_reserve: Annotated[int, Field(ge=0, le=2000, strict=True)] = 100
    month_alert_credits: Annotated[int, Field(ge=0, le=MONTH_STOP_MAX, strict=True)] = 15_000
    month_stop_credits: Annotated[int, Field(ge=0, le=MONTH_STOP_MAX, strict=True)] = MONTH_STOP_MAX


async def load_settings(conn: Any) -> RefreshSettings | None:
    """Read the setting. Return the defaults when no row exists. Return None when the value is not valid."""
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (SETTING_KEY,))
    row = await cur.fetchone()
    if row is None:
        return RefreshSettings()
    try:
        return RefreshSettings.model_validate(row[0])
    except ValidationError:
        log.error("The setting %s is not valid. The listing refresh sends no request.", SETTING_KEY)
        return None


# ------------------------------------------------------------------------------------------ pure rules


@dataclass(frozen=True)
class MonthGuard:
    """Result of the monthly RealtyAPI guard."""

    total: int
    alert: bool
    stop: bool
    #: Credits that the bulk run can still use before the stop threshold.
    room: int


def month_guard(total: int, settings: RefreshSettings) -> MonthGuard:
    """Return the guard state for the RealtyAPI credits of this period (all realtyapi-* providers)."""
    stop_at = min(settings.month_stop_credits, MONTH_STOP_MAX)
    alert_at = min(settings.month_alert_credits, stop_at)
    return MonthGuard(
        total=total, alert=total >= alert_at, stop=total >= stop_at, room=max(0, stop_at - total)
    )


@dataclass(frozen=True)
class ListingFacts:
    """The values of one listing that the on-demand rule reads."""

    status: str | None
    refreshable: bool
    has_detail: bool
    detail_at: datetime | None
    live_photos: int
    changed_since_detail: bool
    queued: bool
    last_at: datetime | None


def on_demand_reason(f: ListingFacts, settings: RefreshSettings, now: datetime) -> str | None:
    """Return the reason of an on-demand refresh, or None when the listing needs none or cannot get one."""
    if not settings.on_demand or not f.refreshable or f.status in CLOSED_STATUSES:
        return None
    if f.last_at is not None and now - f.last_at < timedelta(hours=settings.min_gap_hours):
        return None
    if not f.has_detail:
        return "no_detail"
    if f.live_photos < settings.min_photos:
        return "few_photos"
    if f.changed_since_detail:
        return "changed"
    if (
        f.status in ACTIVE_STATUSES
        and f.detail_at is not None
        and now - f.detail_at > timedelta(days=settings.stale_days)
    ):
        return "stale"
    return None


# ------------------------------------------------------------------------------------------ SQL parts

_DIGITS = "^[0-9]{1,20}$"


def refreshable_sql(alias: str = "l") -> sql.Composable:
    """Return the SQL condition of a listing that can get a Redfin detail request at all."""
    lid = sql.Identifier(alias, "id")
    return sql.SQL(
        """({hidden} IS NULL AND NOT {builder} AND {kind} IS DISTINCT FROM 'builder_plan'
        AND {status} NOT IN ('off_market', 'sold')
        AND EXISTS (SELECT 1 FROM core.listing_external_id x
                     WHERE x.listing_id = {lid} AND x.scheme = 'redfin'
                       AND x.external_id ~ {digits} AND x.listing_ref ~ {digits}))"""
    ).format(
        hidden=sql.Identifier(alias, "hidden_at"),
        builder=sql.Identifier(alias, "is_builder_plan"),
        kind=sql.Identifier(alias, "listing_kind"),
        status=sql.Identifier(alias, "status"),
        lid=lid,
        digits=sql.Literal(_DIGITS),
    )


def live_photos_sql(alias: str = "l") -> sql.Composable:
    return sql.SQL(
        "(SELECT count(*) FROM core.listing_photo p WHERE p.listing_id = {} AND p.gone_at IS NULL)"
    ).format(sql.Identifier(alias, "id"))


def changed_since_sql(listing: str = "l", detail: str = "d") -> sql.Composable:
    """Return the SQL condition: a search price or status event after the detail fetch time."""
    return sql.SQL(
        """({fetched} IS NOT NULL AND EXISTS (
             SELECT 1 FROM core.listing_event e
              WHERE e.listing_id = {lid} AND e.kind IN ('price_change', 'status_change', 'relisted')
                AND e.at > {fetched} AND coalesce(e.detail->>'origin', '') <> 'detail_history'))"""
    ).format(fetched=sql.Identifier(detail, "fetched_at"), lid=sql.Identifier(listing, "id"))


def last_at_sql(alias: str = "r") -> sql.Composable:
    """Return the time of the last request or the last end of a refresh row."""
    return sql.SQL("greatest({req}, coalesce({fin}, {req}))").format(
        req=sql.Identifier(alias, "requested_at"), fin=sql.Identifier(alias, "finished_at")
    )


def upsert_sql(select: sql.Composable) -> sql.Composable:
    """Return an INSERT of queued rows from a SELECT of (listing_id, reason, mode, priority, requested_by).

    A row that is not queued gets queued again only after min_gap_hours (the parameter %(gap_h)s).
    A queued row gets the better priority. Each other row stays as it is.
    """
    return sql.SQL(
        """
        INSERT INTO jobs.listing_refresh AS r (listing_id, reason, mode, priority, requested_by)
        {select}
        ON CONFLICT (listing_id) DO UPDATE
           SET state = 'queued', reason = EXCLUDED.reason, mode = EXCLUDED.mode, priority = EXCLUDED.priority,
               requested_at = now(), requested_by = EXCLUDED.requested_by, finished_at = NULL,
               photos_before = NULL, photos_after = NULL, error = NULL, updated_at = now()
         WHERE (r.state <> 'queued' AND {last} < now() - make_interval(hours => %(gap_h)s))
            OR (r.state = 'queued' AND r.priority > EXCLUDED.priority)
        """
    ).format(select=select, last=last_at_sql("r"))


# ------------------------------------------------------------------------------------------ on demand


_FACTS_SQL = sql.SQL(
    """
    SELECT l.status, {refreshable} AS refreshable, d.listing_id IS NOT NULL AS has_detail,
           d.fetched_at AS detail_at, {photos} AS live_photos, {changed} AS changed,
           coalesce(r.state = 'queued', false) AS queued,
           CASE WHEN r.listing_id IS NULL THEN NULL ELSE {last} END AS last_at, now() AS now
      FROM core.listing l
      LEFT JOIN core.listing_detail d ON d.listing_id = l.id
      LEFT JOIN jobs.listing_refresh r ON r.listing_id = l.id
     WHERE l.id = %s AND l.hidden_at IS NULL
    """
).format(
    refreshable=refreshable_sql("l"),
    photos=live_photos_sql("l"),
    changed=changed_since_sql(),
    last=last_at_sql(),
)


async def read_state(conn: Any, listing_id: int) -> dict[str, Any]:
    """Return the refresh row of the listing for the listing panel. State null means no row."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT state, reason, requested_at, finished_at, photos_before, photos_after
              FROM jobs.listing_refresh WHERE listing_id = %s
            """,
            (listing_id,),
        )
        row = await cur.fetchone()
    out: dict[str, Any] = {
        "listing_id": listing_id,
        "state": None,
        "reason": None,
        "requested_at": None,
        "finished_at": None,
        "photos_before": None,
        "photos_after": None,
    }
    if row is not None:
        out.update(row)
        for key in ("requested_at", "finished_at"):
            if out[key] is not None:
                out[key] = out[key].isoformat()
    return out


async def request_on_demand(conn: Any, listing_id: int, actor: str) -> dict[str, Any] | None:
    """Queue one on-demand refresh when the listing needs it. Return the state, or None for no listing.

    Call it with an autocommit connection. The function uses its own transaction.
    """
    settings = await load_settings(conn)
    async with conn.transaction():
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_FACTS_SQL, (listing_id,))
            row = await cur.fetchone()
        if row is None:
            return None
        facts = ListingFacts(
            status=row["status"],
            refreshable=bool(row["refreshable"]),
            has_detail=bool(row["has_detail"]),
            detail_at=row["detail_at"],
            live_photos=int(row["live_photos"]),
            changed_since_detail=bool(row["changed"]),
            queued=bool(row["queued"]),
            last_at=row["last_at"],
        )
        queued = False
        reason = None if settings is None else on_demand_reason(facts, settings, row["now"])
        if facts.queued or reason is not None:
            gap = settings.min_gap_hours if settings is not None else 24
            select = sql.SQL("VALUES (%(lid)s::bigint, %(reason)s, 'on_demand', 0, %(actor)s)")
            await conn.execute(
                upsert_sql(select),
                {"lid": listing_id, "reason": reason or "on_demand", "actor": actor[:120], "gap_h": gap},
            )
            cur = await conn.execute(
                "SELECT state = 'queued' AND priority = 0 FROM jobs.listing_refresh WHERE listing_id = %s",
                (listing_id,),
            )
            found = await cur.fetchone()
            queued = bool(found and found[0])
            if queued:
                await defer_now_run(conn, actor)
    state = await read_state(conn, listing_id)
    state["queued_now"] = queued
    return state


async def defer_now_run(conn: Any, actor: str) -> bool:
    """Queue one run of the on-demand connector in the interactive queue. Return False when one waits."""
    cur = await conn.execute(
        """
        INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, lock, queueing_lock, args)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (queueing_lock) WHERE status = 'todo' DO NOTHING RETURNING id
        """,
        (
            NOW_QUEUE,
            RUN_TASK,
            f"connector:{NOW_CONNECTOR_KEY}",
            f"run:{NOW_CONNECTOR_KEY}:-",
            Jsonb(
                {
                    "connector": NOW_CONNECTOR_KEY,
                    "area_id": None,
                    "schedule_id": None,
                    "requested_by": actor[:120],
                    "params": {},
                }
            ),
        ),
    )
    return await cur.fetchone() is not None
