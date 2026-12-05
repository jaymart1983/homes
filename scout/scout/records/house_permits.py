"""House permit part of the area report (work package AI-6).

Sources: subsystem-area-intel.md sections 3.2, 3.4 (steps 13 and 14), 3.5, 8.1 and row AI-6.
subsystem-property-context.md sections 4.3 and 4.4.

The report job (scout.jobs.area_report) calls this module through one handler, one fetch step and one
post step. install() registers them. scout.jobs.tasks calls install() for the worker.

Layers. The handler serves each core.gis_layer row with the item table permit and the part house_permit:
slc_bldg_permits (Salt Lake City, state stale) and boise_hi_permits (Boise). No other city has a layer.

Rules:
1. The parcel comes from the parcel part (AI-5). A report with the part house_permit and without the
   part parcel runs the primary parcel query only, because only the primary parcel layers have the part
   house_permit. A listing with no parcel number uses the point query of the matcher.
   The job sends no RealtyAPI request. The parcel number comes only from the stored listing.
2. One query for each permit layer and report.
   - With the part activity: the radius query of AI-4. The same result serves "permits nearby".
   - Without the part activity: one box query around the parcel polygon (permit_box()). With no
     parcel, the box is around the listing point.
3. A permit is on the parcel when its normalized parcel number equals the parcel number, or when its
   geometry is inside the parcel polygon. PostGIS applies the rule in the post step (_MATCH_SQL).
   The link gets the relation on_parcel. With no parcel, only the parcel number of the listing applies.
   The Salt Lake City layer uses the dashed form, for example 15-13-428-019-0000 (one query on
   2026-11-15 confirmed it). The normalizer of PC-2 removes the dashes.
4. A report without the part activity links only the permits on the parcel. The other permits of the
   box stay in core.permit with no link.
5. A hidden permit gets no link.
6. The report summary gets the key house_permit: the status, the permits on the parcel, the text of an
   empty result, the source list, the parcel number and the city links (core.city_link).
   The app shows each link. The server never fetches a link.
7. Status values:
   - found: one or more permits.
   - empty: a source gave an answer and no permit links. The text EMPTY_TEXT shows.
   - no_layer: the city has no machine source. The link and the parcel number show.
   - not_checked: each source failed, or the report has no parcel and no parcel number.
   A stale source shows EMPTY_TEXT also with a result (design section 3.2).
   A report without the part activity and with no parcel and no parcel number sends no permit query.
   Its layer row gets the outcome error. Such a result is thus never a source of the 30-day cache.
   The post step applies the same rule to an answer that arrived for a parcel that is not known.

Shovels (optional, subsystem-property-context.md section 4.4). The query is a money guard:
8. The query runs only when the listing is inside an area with a passed test T2. The setting
   permits.shovels_pass_areas holds the area slugs. The install value is an empty list.
9. The limit is SHOVELS_MONTH_CAP (400) credits each calendar month. The constant is in code. The table
   jobs.shovels_usage has the same limit as a CHECK. No setting can raise it.
10. Before each query, reserve_shovels() reserves the largest credit count that one query can use.
    A refused reservation sends no query. After the answer, settle_shovels() corrects the count.
    A failed query keeps its reservation, because the query possibly left.
11. A stored Shovels result of the same listing that is younger than 30 days is used again.
12. This module has no Shovels HTTP client. The API host and the credit rule are not known before
    test T2 (PC-10). set_shovels_source() installs the source. With no source, the state is no_connector.
    A source must send each request through scout.egress.

The module imports no HTTP library. Each layer request goes through the ArcgisClient of the report job.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from psycopg import AsyncConnection

from scout.connectors.arcgis import ArcgisResult, envelope_around, envelope_query, short_text
from scout.jobs.area_report import (
    RESULT_OUTCOMES,
    ActivityHandler,
    FetchContext,
    StoreContext,
    register_fetch_step,
    register_handler,
    register_post_step,
    unregister_fetch_step,
    unregister_handler,
    unregister_post_step,
)
from scout.records import parcel_context
from scout.records.activity import BANDS, LayerSpec, to_text
from scout.records.apn import ApnError, normalize_apn

log = logging.getLogger(__name__)

PART = "house_permit"
# The text of an empty result (design section 3.2). The UI shows it with the city permit link.
EMPTY_TEXT = (
    "No record in this source. This does not prove that no permit exists. Check the city permit search."
)
# Design values of the box query. A permit point can be a little outside the parcel polygon.
PARCEL_MARGIN_M = 25.0
NO_PARCEL_HALF_M = 60.0
MAX_HALF_M = 400.0
SCRATCH_BOX = "house_permit_box"
SCRATCH_APN = "house_permit_apn"
SCRATCH_SHOVELS = "house_permit_shovels"
UNKNOWN_TARGET_TEXT = "The parcel is not known. The permit result is not usable."
LINK_KINDS = ("permit_portal", "permit_report")
MAX_PERMITS = 50

# Shovels free plan: 500 credits each month. The app stops at 400 (hard limit, never a setting).
SHOVELS_MONTH_CAP = 400
SHOVELS_SETTING = "permits.shovels_pass_areas"
SHOVELS_CACHE_DAYS = 30
SHOVELS_MAX_PERMITS = 20
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")

Box = tuple[float, float, float, float]


# Pure rules -------------------------------------------------------------------------------------------------


def is_house_layer(layer: LayerSpec) -> bool:
    """Return True for a permit layer that serves the part house_permit."""
    return layer.item_table == "permit" and PART in layer.parts and layer.fallback_for is None


def geometry_box(geometry: Mapping[str, Any] | None) -> Box | None:
    """Return the box (xmin, ymin, xmax, ymax) of a GeoJSON polygon, or None."""
    points = [p for ring in parcel_context.geojson_rings(geometry) for p in ring]
    if not points:
        return None
    return (
        min(p[0] for p in points),
        min(p[1] for p in points),
        max(p[0] for p in points),
        max(p[1] for p in points),
    )


def permit_box(lon: float, lat: float, parcel: Box | None) -> Box:
    """Return the box of the permit query for a report without the part activity.

    With a parcel: the box of the parcel and the listing point, plus PARCEL_MARGIN_M on each side.
    With no parcel: NO_PARCEL_HALF_M around the listing point.
    The box is never larger than MAX_HALF_M around the listing point.
    """
    if parcel is None:
        return envelope_around(lon, lat, NO_PARCEL_HALF_M)
    margin = envelope_around(lon, lat, PARCEL_MARGIN_M)
    dlon, dlat = lon - margin[0], lat - margin[1]
    limit = envelope_around(lon, lat, MAX_HALF_M)
    box = (
        max(min(parcel[0], lon) - dlon, limit[0]),
        max(min(parcel[1], lat) - dlat, limit[1]),
        min(max(parcel[2], lon) + dlon, limit[2]),
        min(max(parcel[3], lat) + dlat, limit[3]),
    )
    if not (box[0] < box[2] and box[1] < box[3]):
        return envelope_around(lon, lat, NO_PARCEL_HALF_M)
    return box


def permit_status(count: int, *, has_layer: bool, checked: bool, stale: bool) -> tuple[str, str | None]:
    """Return the status of the house permit part and the text that the UI shows with it.

    count: permits on the parcel. has_layer: the city has a machine source. checked: one or more
    sources gave an answer for a known parcel. stale: a source that gave an answer is not current.
    """
    if count > 0:
        return ("found", EMPTY_TEXT if stale else None)
    if not has_layer:
        return ("no_layer", None)
    if not checked:
        return ("not_checked", None)
    return ("empty", EMPTY_TEXT)


def _apn_or_none(value: Any) -> str | None:
    try:
        return normalize_apn(to_text(value))
    except ApnError:
        return None


# Handler ----------------------------------------------------------------------------------------------------

_BOX_SQL = """
SELECT ST_XMin(g.geom), ST_YMin(g.geom), ST_XMax(g.geom), ST_YMax(g.geom), d.parcel_apn, p.apn_norm
  FROM core.listing l
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
  LEFT JOIN core.listing_context c ON c.listing_id = l.id
  LEFT JOIN core.parcel p ON p.id = c.parcel_id
  CROSS JOIN LATERAL (SELECT p.geom::geometry AS geom) g
 WHERE l.id = %s
"""


class UnknownParcelError(Exception):
    """The report has no parcel and no parcel number. No permit query can give a usable result."""


def fetch_target_known(
    ctx: FetchContext, matched: tuple[str | None, Mapping[str, Any] | None] | None
) -> bool:
    """Return True when the fetch step knows a parcel number or a parcel polygon for the report.

    matched is the result of parcel_context.report_parcel(). The stored values come from prepare().
    """
    if matched is not None and (matched[0] is not None or geometry_box(matched[1]) is not None):
        return True
    return ctx.scratch.get(SCRATCH_BOX) is not None or ctx.scratch.get(SCRATCH_APN) is not None


class HousePermitHandler(ActivityHandler):
    """Handler of the permit layers with the part house_permit, when the report asks for that part.

    The store step and the cache copy are the steps of AI-4. The post step apply_house_permits()
    then sets the relation on_parcel.
    """

    def claims(self, layer: LayerSpec, parts: frozenset[str]) -> bool:
        return PART in parts and is_house_layer(layer) and layer.query_mode in ("radius", "point")

    async def prepare(self, conn: AsyncConnection, ctx: FetchContext) -> None:
        """Read the box of the stored parcel. A report with a cached parcel layer uses it.

        Read also the parcel number of the stored parcel, or of the listing.
        """
        cur = await conn.execute(_BOX_SQL, (ctx.job.listing_id,))
        row = await cur.fetchone()
        ctx.scratch[SCRATCH_BOX] = None if row is None or row[0] is None else tuple(float(v) for v in row[:4])
        ctx.scratch[SCRATCH_APN] = None if row is None else (row[5] or _apn_or_none(row[4]))

    async def fetch(self, ctx: FetchContext, layer: LayerSpec) -> ArcgisResult:
        job = ctx.job
        if "activity" in job.parts:
            # The radius query of AI-4 serves the two parts with one request.
            return await super().fetch(ctx, layer)
        matched = await parcel_context.report_parcel(ctx)
        if not fetch_target_known(ctx, matched):
            # An answer for an unknown parcel links no permit. As an "empty" row, it is a false cache source.
            raise UnknownParcelError(UNKNOWN_TARGET_TEXT)
        parcel = ctx.scratch.get(SCRATCH_BOX) if matched is None else geometry_box(matched[1])
        return await ctx.client.query(
            layer.arcgis, envelope_query(permit_box(job.lon, job.lat, parcel), exact=True)
        )


# Post step --------------------------------------------------------------------------------------------------

_TARGET_SQL = """
SELECT d.parcel_apn, p.id, p.apn_norm, p.apn_raw, p.geom IS NOT NULL
  FROM core.listing l
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
  LEFT JOIN core.listing_context c ON c.listing_id = l.id
  LEFT JOIN core.parcel p ON p.id = c.parcel_id
 WHERE l.id = %s
"""

# A candidate is a permit that this run stored, or that this report links (a cached result).
_MATCH_SQL = """
SELECT q.id, q.layer_key, q.external_id,
       CASE WHEN q.apn_norm = %(apn)s::text THEN 'apn' ELSE 'polygon' END
  FROM core.permit q
  LEFT JOIN core.parcel t ON t.id = %(parcel_id)s::bigint
 WHERE q.layer_key = ANY (%(keys)s) AND q.hidden_at IS NULL
   AND (q.last_run_id = %(run_id)s
        OR EXISTS (SELECT 1 FROM core.listing_item_link k
                    WHERE k.report_id = %(report_id)s AND k.permit_id = q.id))
   AND (q.apn_norm = %(apn)s::text
        OR (t.geom IS NOT NULL AND q.geom IS NOT NULL
            AND ST_Covers(t.geom::geometry, q.geom::geometry)))
 ORDER BY q.layer_key, q.external_id
"""

# A permit with no geometry has no distance. It is on the parcel, so the distance is 0.
_LINK_SQL = """
INSERT INTO core.listing_item_link (listing_id, report_id, permit_id, relation, distance_m, band_mi)
SELECT l.id, %(report_id)s, q.id, 'on_parcel', d.m,
       CASE WHEN d.m <= %(b1)s THEN 0.25 WHEN d.m <= %(b2)s THEN 0.50 ELSE 1.00 END
  FROM core.permit q
  JOIN core.listing l ON l.id = %(listing_id)s
  CROSS JOIN LATERAL (SELECT coalesce(ST_Distance(l.geom, q.geom), 0)::real AS m) d
 WHERE q.id = ANY (%(ids)s)
ON CONFLICT (report_id, permit_id, activity_item_id, plan_item_id) DO UPDATE SET relation = 'on_parcel'
"""

_DROP_SQL = """
DELETE FROM core.listing_item_link k
 USING core.permit q
 WHERE k.report_id = %(report_id)s AND q.id = k.permit_id AND q.layer_key = ANY (%(keys)s)
   AND NOT (q.id = ANY (%(ids)s))
"""

_DEMOTE_SQL = """
UPDATE core.listing_item_link k
   SET relation = 'nearby'
  FROM core.permit q
 WHERE k.report_id = %(report_id)s AND q.id = k.permit_id AND q.layer_key = ANY (%(keys)s)
   AND k.relation = 'on_parcel' AND NOT (q.id = ANY (%(ids)s))
"""

_LINKS_SQL = """
SELECT a.slug, a.name, c.kind, c.url, c.search_url, c.software, c.verified, c.public_search
  FROM core.listing l
  JOIN core.area a ON ST_Covers(a.geom, l.geom) AND a.kind IN ('city', 'township', 'county')
  JOIN core.city_link c ON c.area_id = a.id AND c.kind = ANY (%s)
 WHERE l.id = %s
 ORDER BY (a.kind = 'county'), ST_Area(a.geom), array_position(%s, c.kind)
"""


async def _city_links(conn: AsyncConnection, listing_id: int) -> list[dict[str, Any]]:
    """Return the permit links of the city of the listing, then of its county. The server fetches none."""
    kinds = list(LINK_KINDS)
    cur = await conn.execute(_LINKS_SQL, (kinds, listing_id, kinds))
    return [
        {
            "area": row[0],
            "area_name": row[1],
            "kind": row[2],
            "url": row[3],
            "search_url": row[4],
            "software": row[5],
            "verified": bool(row[6]),
            "public_search": row[7],
        }
        for row in await cur.fetchall()
    ]


async def _apply(conn: AsyncConnection, ctx: StoreContext) -> dict[str, Any]:
    job = ctx.job
    layers = [
        layer
        for layer in sorted(ctx.catalog.values(), key=lambda item: item.key)
        if is_house_layer(layer) and layer.state != "off"
    ]
    keys = [layer.key for layer in layers]
    cur = await conn.execute(_TARGET_SQL, (job.listing_id,))
    row = await cur.fetchone()
    listing_apn, parcel_id, parcel_apn, parcel_apn_raw, has_geom = row or (None, None, None, None, False)
    apn = parcel_apn or _apn_or_none(listing_apn)
    target_known = apn is not None or bool(parcel_id and has_geom)
    house_only = "activity" not in job.parts

    matched: list[tuple[int, str, str, str]] = []
    if keys:
        params: dict[str, Any] = {
            "apn": apn,
            "parcel_id": parcel_id,
            "keys": keys,
            "run_id": job.run_id,
            "report_id": job.report_id,
            "listing_id": job.listing_id,
            "b1": BANDS[0][1],
            "b2": BANDS[1][1],
        }
        if target_known:
            cur = await conn.execute(_MATCH_SQL, params)
            matched = [(int(r[0]), str(r[1]), str(r[2]), str(r[3])) for r in await cur.fetchall()]
        params["ids"] = [m[0] for m in matched]
        if matched:
            await conn.execute(_LINK_SQL, params)
        if house_only:
            await conn.execute(_DROP_SQL, params)
        elif target_known:
            await conn.execute(_DEMOTE_SQL, params)

    sources: list[dict[str, Any]] = []
    answered = stale = False
    for layer in layers:
        outcome = ctx.outcomes.get(layer.key)
        count = sum(1 for m in matched if m[1] == layer.key)
        if outcome is not None and house_only and not target_known and outcome.outcome in RESULT_OUTCOMES:
            # The answer links no permit, because the parcel is not known. The outcome "error" keeps
            # the row out of the cache of the next report (_CACHE_SQL of the report job).
            outcome.outcome, outcome.failed, outcome.item_count = "error", True, 0
            outcome.error_text = UNKNOWN_TARGET_TEXT
        usable = outcome is not None and (outcome.outcome in RESULT_OUTCOMES or outcome.outcome == "cached")
        if outcome is not None and usable:
            answered = True
            stale = stale or layer.stale
            if house_only:
                # The layer row counts the permits on the parcel, not the other permits of the box.
                outcome.item_count = count
                if outcome.outcome == "ok" and count == 0:
                    outcome.outcome = "empty"
        sources.append(
            {
                "layer_key": layer.key,
                "outcome": outcome.outcome if outcome is not None else "off",
                "stale": layer.stale,
                "count": count,
            }
        )

    shovels = ctx.scratch.get(SCRATCH_SHOVELS)
    if not isinstance(shovels, dict):
        shovels = {"state": "not_run"}
    shovels_answer = shovels.get("state") in ("ok", "cached")
    shovels_count = len(shovels.get("permits") or ()) if shovels_answer else 0
    status, text = permit_status(
        len(matched) + shovels_count,
        has_layer=bool(keys) or shovels_answer,
        checked=(answered and target_known) or shovels_answer,
        stale=stale,
    )
    return {
        "status": status,
        "count": len(matched) + shovels_count,
        "permits": [
            {"permit_id": m[0], "layer_key": m[1], "external_id": m[2], "matched_by": m[3]}
            for m in matched[:MAX_PERMITS]
        ],
        "text": text,
        "stale": stale,
        "sources": sources,
        "apn": parcel_apn_raw or to_text(listing_apn),
        "parcel_known": parcel_id is not None,
        "links": await _city_links(conn, job.listing_id),
        "shovels": shovels,
    }


async def apply_house_permits(conn: AsyncConnection, ctx: StoreContext) -> None:
    """Post step of the report job: set the relation on_parcel and write the summary key house_permit.

    Register it after the post step of the parcel part, because it reads the parcel of the listing.
    """
    if PART not in ctx.job.parts:
        return
    try:
        # A savepoint. A failed step removes only its own changes.
        async with conn.transaction():
            ctx.summary[PART] = await _apply(conn, ctx)
    except Exception as exc:  # noqa: BLE001 - a failed step must not stop the report.
        log.exception("Report %s: the house permit step failed.", ctx.job.report_id)
        ctx.summary[PART] = {
            "status": "not_checked",
            "count": 0,
            "permits": [],
            "text": None,
            "error": f"The house permit step failed. {type(exc).__name__}: {short_text(exc)}",
        }


# Shovels ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ShovelsQuery:
    """The values of one Shovels permit query. They come only from the stored listing."""

    listing_id: int
    address_line: str | None
    unit: str | None
    city: str | None
    state: str | None
    postal_code: str | None
    lon: float
    lat: float
    apn: str | None


def _iso(value: date | None) -> str | None:
    return None if value is None else value.isoformat()


@dataclass(frozen=True)
class ShovelsPermit:
    """One permit of a Shovels answer. The class has no field for a person or a contractor."""

    number: str
    permit_type: str | None = None
    description: str | None = None
    status: str | None = None
    job_value: Decimal | None = None
    applied_on: date | None = None
    issued_on: date | None = None
    finaled_on: date | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "permit_type": self.permit_type,
            "description": self.description,
            "status": self.status,
            "job_value": None if self.job_value is None else f"{self.job_value:.2f}",
            "applied_on": _iso(self.applied_on),
            "issued_on": _iso(self.issued_on),
            "finaled_on": _iso(self.finaled_on),
        }


@dataclass(frozen=True)
class ShovelsAnswer:
    """The answer of one Shovels query. credits_used is the count that the vendor charged."""

    credits_used: int
    permits: tuple[ShovelsPermit, ...] = ()


class ShovelsSource(Protocol):
    """A Shovels client. max_credits is the largest credit count that one permits() call can use.

    An implementation must send each request through scout.egress.
    """

    max_credits: int

    async def permits(self, query: ShovelsQuery) -> ShovelsAnswer: ...


_SOURCE: ShovelsSource | None = None


def set_shovels_source(source: ShovelsSource | None) -> None:
    """Install the Shovels source, or remove it with None. With no source, no query runs."""
    global _SOURCE  # noqa: PLW0603 - one optional source for the worker process.
    _SOURCE = source


def pass_slugs(value: Any) -> tuple[str, ...]:
    """Return the area slugs of the setting permits.shovels_pass_areas. A wrong value gives no area."""
    if not isinstance(value, list) or not all(isinstance(v, str) and _SLUG_RE.fullmatch(v) for v in value):
        return ()
    return tuple(value)


def shovels_month(today: date) -> date:
    """Return the first day of the month of the counter."""
    return today.replace(day=1)


def check_reservation(credits: int) -> int:
    """Return the credit count of a reservation. Raise ValueError outside 1 to SHOVELS_MONTH_CAP."""
    if isinstance(credits, bool) or not isinstance(credits, int) or not 1 <= credits <= SHOVELS_MONTH_CAP:
        raise ValueError(
            f"A Shovels reservation needs a whole count of credits from 1 to {SHOVELS_MONTH_CAP}."
        )
    return credits


async def reserve_shovels(conn: AsyncConnection, month: date, credits: int) -> bool:
    """Reserve the credits of one query in the month counter. Return False when the cap refuses it.

    One statement adds the credits only when the sum stays at SHOVELS_MONTH_CAP or less. Parallel
    reservations thus never pass the cap. Call it on a connection with no open transaction, so a
    rollback of the report data does not remove the reservation.
    """
    credits = check_reservation(credits)
    cur = await conn.execute(
        """
        INSERT INTO jobs.shovels_usage AS u (month, credits, requests) VALUES (%(month)s, %(credits)s, 1)
        ON CONFLICT (month) DO UPDATE
           SET credits = u.credits + EXCLUDED.credits, requests = u.requests + 1, updated_at = now()
         WHERE u.credits + EXCLUDED.credits <= %(cap)s
        RETURNING credits
        """,
        {"month": month, "credits": credits, "cap": SHOVELS_MONTH_CAP},
    )
    if await cur.fetchone() is not None:
        return True
    await conn.execute(
        "UPDATE jobs.shovels_usage SET refused = refused + 1, updated_at = now() WHERE month = %s", (month,)
    )
    return False


async def settle_shovels(conn: AsyncConnection, month: date, reserved: int, used: int) -> None:
    """Replace the reservation of one query with its real credit count. The count stays in 0 to the cap."""
    if used > reserved:
        log.error(
            "A Shovels query used %s credits. Its reservation was %s credits. Correct max_credits.",
            used,
            reserved,
        )
    await conn.execute(
        """
        UPDATE jobs.shovels_usage
           SET credits = least(greatest(credits + %(delta)s, 0), %(cap)s), updated_at = now()
         WHERE month = %(month)s
        """,
        {"delta": used - reserved, "cap": SHOVELS_MONTH_CAP, "month": month},
    )


async def _pass_area(conn: AsyncConnection, listing_id: int) -> str | None:
    """Return the slug of an area with a T2 pass that contains the listing point, or None."""
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (SHOVELS_SETTING,))
    row = await cur.fetchone()
    slugs = pass_slugs(row[0]) if row is not None else ()
    if not slugs:
        return None
    cur = await conn.execute(
        """
        SELECT a.slug
          FROM core.area a
          JOIN core.listing l ON l.id = %s AND ST_Covers(a.geom, l.geom)
         WHERE a.slug = ANY (%s)
         ORDER BY a.slug
         LIMIT 1
        """,
        (listing_id, list(slugs)),
    )
    row = await cur.fetchone()
    return None if row is None else str(row[0])


def _fresh(shovels: Any, now: datetime) -> bool:
    """Return True for a stored Shovels result whose query is younger than the cache time."""
    if not isinstance(shovels, dict) or not isinstance(shovels.get("permits"), list):
        return False
    try:
        fetched = datetime.fromisoformat(str(shovels.get("fetched_at")))
    except ValueError:
        return False
    if fetched.tzinfo is None:
        return False
    return now - fetched < timedelta(days=SHOVELS_CACHE_DAYS)


async def _shovels_cached(conn: AsyncConnection, ctx: FetchContext) -> dict[str, Any] | None:
    cur = await conn.execute(
        """
        SELECT r.id, r.summary -> 'house_permit' -> 'shovels'
          FROM core.listing_report r
         WHERE r.listing_id = %s AND r.id <> %s AND r.state IN ('done', 'partial')
           AND r.finished_at > now() - %s * interval '1 day'
           AND r.summary -> 'house_permit' -> 'shovels' ->> 'state' IN ('ok', 'cached')
         ORDER BY r.finished_at DESC
         LIMIT 1
        """,
        (ctx.job.listing_id, ctx.job.report_id, SHOVELS_CACHE_DAYS),
    )
    row = await cur.fetchone()
    if row is None or not _fresh(row[1], datetime.now(UTC)):
        return None
    old = row[1]
    return {
        "state": "cached",
        "from_report": int(old.get("from_report") or row[0]),
        "permits": old["permits"],
        "fetched_at": old["fetched_at"],
    }


_QUERY_SQL = """
SELECT l.address_line, l.unit, l.city, l.state, l.postal_code, d.parcel_apn
  FROM core.listing l
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
 WHERE l.id = %s
"""


async def _shovels(conn: AsyncConnection, ctx: FetchContext) -> dict[str, Any]:
    job = ctx.job
    area = await _pass_area(conn, job.listing_id)
    if area is None:
        return {"state": "no_pass"}
    source = _SOURCE
    if source is None:
        return {"state": "no_connector", "area": area}
    if not job.refresh:
        cached = await _shovels_cached(conn, ctx)
        if cached is not None:
            return {**cached, "area": area}
    cur = await conn.execute(_QUERY_SQL, (job.listing_id,))
    row = await cur.fetchone() or (None, None, None, None, None, None)
    query = ShovelsQuery(
        listing_id=job.listing_id,
        address_line=to_text(row[0]),
        unit=to_text(row[1]),
        city=to_text(row[2]),
        state=to_text(row[3]),
        postal_code=to_text(row[4]),
        lon=job.lon,
        lat=job.lat,
        apn=to_text(row[5]),
    )
    month = shovels_month(job.today)
    reserved = check_reservation(source.max_credits)
    if not await reserve_shovels(conn, month, reserved):
        log.warning("The Shovels counter refused a query. The month limit is %s credits.", SHOVELS_MONTH_CAP)
        return {"state": "cap", "area": area, "cap": SHOVELS_MONTH_CAP}
    try:
        answer = await source.permits(query)
    except Exception as exc:  # noqa: BLE001 - the report continues. The reservation stays.
        log.warning("Report %s: the Shovels query failed. %s", job.report_id, short_text(exc))
        return {
            "state": "error",
            "area": area,
            "text": f"The Shovels query failed. {type(exc).__name__}: {short_text(exc)}",
        }
    used = max(0, int(answer.credits_used))
    await settle_shovels(conn, month, reserved, used)
    return {
        "state": "ok",
        "area": area,
        "credits_used": used,
        "permits": [p.to_json() for p in answer.permits[:SHOVELS_MAX_PERMITS]],
        "fetched_at": datetime.now(UTC).isoformat(),
    }


async def shovels_step(conn: AsyncConnection, ctx: FetchContext) -> None:
    """Fetch step of the report job: the optional Shovels query. It keeps its result in the scratch."""
    if PART not in ctx.job.parts:
        return
    try:
        ctx.scratch[SCRATCH_SHOVELS] = await _shovels(conn, ctx)
    except Exception as exc:  # noqa: BLE001 - the report continues without the Shovels result.
        log.exception("Report %s: the Shovels step failed.", ctx.job.report_id)
        ctx.scratch[SCRATCH_SHOVELS] = {
            "state": "error",
            "text": f"The Shovels step failed. {type(exc).__name__}: {short_text(exc)}",
        }


# Registration -----------------------------------------------------------------------------------------------

HANDLER = HousePermitHandler()


def install() -> None:
    """Register the handler, the fetch step and the post step with the report job.

    The parcel part is installed first, so its post step stores the parcel before the permit step.
    A second call changes nothing.
    """
    parcel_context.install()
    register_handler(HANDLER)
    register_fetch_step(shovels_step)
    # Put the permit step after the parcel step, also when it was registered before.
    unregister_post_step(apply_house_permits)
    register_post_step(apply_house_permits)


def uninstall() -> None:
    """Remove the handler and the two steps. The parcel part stays. Tests use this function."""
    unregister_handler(HANDLER)
    unregister_fetch_step(shovels_step)
    unregister_post_step(apply_house_permits)


__all__ = [
    "EMPTY_TEXT",
    "HANDLER",
    "SHOVELS_MONTH_CAP",
    "ShovelsAnswer",
    "ShovelsPermit",
    "ShovelsQuery",
    "ShovelsSource",
    "apply_house_permits",
    "install",
    "set_shovels_source",
    "shovels_step",
    "uninstall",
]
