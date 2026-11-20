"""A new Saved Area drives the data pulls (owner, 2026-11-18).

"If I draw a new area that area will get added to the listings and layers pulls."

Coverage today (before this module):
- Listings: the RealtyAPI Redfin search reads the enabled search tiles (jobs.search_part) of each collection
  area (core.area with collect true): Salt Lake County and Lehi (owner, 2026-11-20). One search for each
  tile each day (a full tile also gets page 2). The daily job listings.refresh reads all enabled tiles.
- Events: the event sinks keep the events inside each collection area (scout.ingest.event_match). A new
  collection area thus gets the events of the feeds that reach it.
- Parcels: the parcel sources cover Salt Lake County, Utah County and Ada County as a whole. An area
  outside them gets no parcel data (the area row says so).
- OSM places: scout.connectors.osm_places adds one query for the collection areas of this module.
- Overture places: each collection area of this module is a load region (saved-<core.area id>). add() queues
  a load of that region at once. The weekly load reads it after that.
- Ticketmaster events: each collection area of this module gets a query circle (its box) in the daily run.

What this module does:
1. plan(): the part of the new area that no collection area covers yet (with a margin of about 100 m).
   A part smaller than 0.05 km2 (or 1 percent of the area) is "covered". Else the part gets search tiles of
   about 10 by 10 km (TILE_LON x TILE_LAT degrees). At most MAX_TILES tiles. The estimate is one search a
   day for each tile.
2. The budget guard: the search tiles of all collection areas may use at most 60 percent of the daily credit
   limit (with the run margin of scout.egress.budget.search_run_credit_limit) and 60 percent of the monthly
   credit cap of the provider. The rest stays for the listing details. Over the guard, no pull is added.
3. add(): a collection area (kind custom, slug zz-saved-<id>) with the uncovered part, its tiles, and one
   listing run for the area at once (jobs.procrastinate_jobs). The daily run reads the tiles after that.
   The slug sorts after the county slugs, so a county stays the collection area of a listing in both.
4. remove(): a deleted or reshaped area turns its tiles off and its collection area off. Each other Saved
   Area that touches it gets its coverage checked again, so a spot that another area still holds stays.

The functions send no request. The egress budget guard still checks each request of the runs.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

PROVIDER_KEY = "realtyapi-redfin"
CONNECTOR_KEY = "realtyapi-redfin"
#: The Overture places loader (scout.connectors.overture_places). It loads one region by itself.
OVERTURE_CONNECTOR_KEY = "overture-places"
RUN_TASK = "scout:connector.run"
QUEUE = "default"
#: The tile size in degrees: about 10 km x 10 km at 41 degrees north.
TILE_LON = 0.12
TILE_LAT = 0.09
#: The most tiles (searches a day) that one Saved Area can add.
MAX_TILES = 12
#: A part smaller than this is covered.
MIN_FREE_KM2 = 0.05
MIN_FREE_SHARE = 0.01
#: The margin around the collection areas, in degrees (about 100 m).
COVER_MARGIN_DEG = 0.001
#: The search tiles may use this share of the daily limit and of the monthly cap.
BUDGET_SHARE = 0.6
#: Days of a month and the share of full tiles (page 2) for the monthly estimate.
MONTH_DAYS = 31
PAGE_FACTOR = 1.25
#: The query polygon of a tile (jobs.search_part_ring): margin in meters and tolerance in degrees.
RING_MARGIN_M = 200.0
RING_TOLERANCE_DEG = 0.001


@dataclass
class Plan:
    """The coverage plan of a shape. tiles: (west, south, east, north) of each new search tile."""

    state: str  # covered, added, too_large, over_budget or off
    tiles: list[tuple[float, float, float, float]] = field(default_factory=list)
    free_geojson: str | None = None
    region: str = "utah"
    note: str | None = None
    credits_per_day: int = 0

    @property
    def searches(self) -> int:
        return len(self.tiles) if self.state == "added" else 0

    def view(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "searches_per_day": self.searches,
            "credits_per_day": self.credits_per_day if self.state == "added" else 0,
            "note": self.note,
        }


_FREE_SQL = """
WITH s AS (SELECT ST_SetSRID(ST_GeomFromGeoJSON(%(geojson)s::text), 4326) AS g),
     cov AS (SELECT ST_Buffer(ST_Union(a.geom::geometry), %(margin)s) AS g
               FROM core.area a
              WHERE a.collect AND NOT a.is_rule_area AND a.hidden_at IS NULL
                AND a.id <> coalesce(%(skip)s::int, -1)),
     d AS (SELECT s.g AS whole,
                  CASE WHEN cov.g IS NULL THEN s.g
                       ELSE ST_CollectionExtract(ST_Difference(s.g, cov.g), 3) END AS g
             FROM s, cov)
SELECT ST_Area(d.whole::geography) / 1e6, coalesce(ST_Area(d.g::geography) / 1e6, 0),
       ST_XMin(d.g), ST_YMin(d.g), ST_XMax(d.g), ST_YMax(d.g),
       CASE WHEN ST_IsEmpty(d.g) THEN NULL ELSE ST_AsGeoJSON(ST_Multi(d.g), 7) END,
       ST_Y(ST_Centroid(d.whole))
  FROM d
"""

_TILES_SQL = """
SELECT t.i
  FROM unnest(%(w)s::float8[], %(s)s::float8[], %(e)s::float8[], %(n)s::float8[])
       WITH ORDINALITY AS t(w, s, e, n, i)
 WHERE ST_Intersects(ST_MakeEnvelope(t.w, t.s, t.e, t.n, 4326),
                     ST_SetSRID(ST_GeomFromGeoJSON(%(free)s::text), 4326))
 ORDER BY t.i
"""


def grid(west: float, south: float, east: float, north: float) -> list[tuple[float, float, float, float]]:
    """Return the equal tiles that cover the box, each TILE_LON x TILE_LAT degrees or smaller."""
    nx = max(1, math.ceil((east - west) / TILE_LON - 1e-9))
    ny = max(1, math.ceil((north - south) / TILE_LAT - 1e-9))
    dx = (east - west) / nx
    dy = (north - south) / ny
    out = []
    for j in range(ny):
        for i in range(nx):
            out.append(
                (
                    round(west + i * dx, 6),
                    round(south + j * dy, 6),
                    round(west + (i + 1) * dx, 6),
                    round(south + (j + 1) * dy, 6),
                )
            )
    return out


def budget_note(
    *,
    parts_now: int,
    new: int,
    credits_per_request: int,
    daily_limit: int | None,
    monthly_cap: int | None,
) -> str | None:
    """Return why the new tiles pass the budget guard, or None when they fit."""
    from scout.egress.budget import search_run_credit_limit

    total = parts_now + new
    daily = search_run_credit_limit(total) * credits_per_request
    if daily_limit is not None and daily > BUDGET_SHARE * daily_limit:
        return (
            f"No pull added: {total} daily searches need about {daily} credits a day. "
            f"The search share of the daily limit is {int(BUDGET_SHARE * daily_limit)}."
        )
    monthly = math.ceil(total * credits_per_request * MONTH_DAYS * PAGE_FACTOR)
    if monthly_cap is not None and monthly > BUDGET_SHARE * monthly_cap:
        return (
            f"No pull added: the searches would use about {monthly} credits a month. "
            f"The search share of the monthly cap is {int(BUDGET_SHARE * monthly_cap)}."
        )
    return None


async def _provider(conn: AsyncConnection) -> tuple[int, int | None, int | None] | None:
    """Return credits per request, the daily credit limit and the monthly credit cap. None: no provider."""
    from scout.egress import budget

    cur = await conn.execute("SELECT credits_per_request FROM jobs.provider WHERE key = %s", (PROVIDER_KEY,))
    row = await cur.fetchone()
    if row is None:
        return None
    cpr = int(row[0] or 1)
    try:
        snap = await budget.read_usage(conn, PROVIDER_KEY)
    except budget.ProviderSettingsInvalid:
        return cpr, None, None
    return cpr, snap.daily_credit_limit, snap.monthly_credit_cap


async def plan(conn: AsyncConnection, geometry: dict[str, Any], *, skip_area: int | None = None) -> Plan:
    """Return the coverage plan of a shape. skip_area: a collection area to leave out (a reshape)."""
    cur = await conn.execute(
        _FREE_SQL, {"geojson": json.dumps(geometry), "margin": COVER_MARGIN_DEG, "skip": skip_area}
    )
    row = await cur.fetchone()
    assert row is not None
    whole, free, w, s, e, n, free_json, lat = row
    region = "utah" if (lat or 0) < 42 else "boise"
    if not free_json or free < MIN_FREE_KM2 or free < MIN_FREE_SHARE * (whole or 0):
        return Plan("covered", region=region)
    boxes = grid(float(w), float(s), float(e), float(n))
    if len(boxes) > 40 * MAX_TILES:
        return Plan("too_large", region=region, note=f"No pull added: the new part is {free:.0f} km2.")
    cur = await conn.execute(
        _TILES_SQL,
        {
            "w": [b[0] for b in boxes],
            "s": [b[1] for b in boxes],
            "e": [b[2] for b in boxes],
            "n": [b[3] for b in boxes],
            "free": free_json,
        },
    )
    tiles = [boxes[int(r[0]) - 1] for r in await cur.fetchall()]
    if not tiles:
        return Plan("covered", region=region)
    if len(tiles) > MAX_TILES:
        return Plan(
            "too_large",
            region=region,
            note=f"No pull added: it needs {len(tiles)} searches a day. The limit is {MAX_TILES}.",
        )
    provider = await _provider(conn)
    if provider is None:
        return Plan("off", region=region, note="No pull added: the listing provider is not set up.")
    cpr, daily_limit, monthly_cap = provider
    cur = await conn.execute(
        "SELECT count(*) FROM jobs.search_part WHERE provider_key = %s AND enabled AND kind = 'polygon'"
        " AND area_id <> coalesce(%s::int, -1)",
        (PROVIDER_KEY, skip_area),
    )
    found = await cur.fetchone()
    parts_now = int(found[0]) if found else 0
    note = budget_note(
        parts_now=parts_now,
        new=len(tiles),
        credits_per_request=cpr,
        daily_limit=daily_limit,
        monthly_cap=monthly_cap,
    )
    if note:
        return Plan("over_budget", region=region, note=note)
    return Plan(
        "added",
        tiles=tiles,
        free_geojson=free_json,
        region=region,
        credits_per_day=math.ceil(len(tiles) * cpr * PAGE_FACTOR),
    )


async def _defer(
    conn: AsyncConnection,
    connector: str,
    queueing_lock: str,
    *,
    area_id: int | None,
    params: dict[str, Any],
    actor: str,
) -> None:
    """Queue one connector run now, as scout.jobs.tasks.defer_connector_run does. A waiting twin wins."""
    await conn.execute(
        """
        INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, lock, queueing_lock, args)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (queueing_lock) WHERE status = 'todo' DO NOTHING
        """,
        (
            QUEUE,
            RUN_TASK,
            f"connector:{connector}",
            queueing_lock,
            Jsonb(
                {
                    "connector": connector,
                    "area_id": area_id,
                    "schedule_id": None,
                    "requested_by": actor[:120],
                    "params": params,
                }
            ),
        ),
    )


async def _queue_run(conn: AsyncConnection, area_id: int, actor: str) -> None:
    """Queue the first pulls of a new collection area: its listing run and its Overture places load.

    The Overture connector loads one region by itself (params regions). The region of the area is
    saved-<core.area id> (scout.connectors.overture_places.saved_regions). Ticketmaster, NowPlayingUtah and
    OSM read the area at their next daily or weekly run.
    """
    await _defer(
        conn, CONNECTOR_KEY, f"run:{CONNECTOR_KEY}:{area_id}", area_id=area_id, params={}, actor=actor
    )
    region = f"saved-{area_id}"
    await _defer(
        conn,
        OVERTURE_CONNECTOR_KEY,
        f"run:{OVERTURE_CONNECTOR_KEY}:{region}",
        area_id=None,
        params={"regions": [region]},
        actor=actor,
    )


async def add(conn: AsyncConnection, saved_area_id: int, actor: str) -> Plan:
    """Add the uncovered part of a Saved Area to the data pulls. Queue its first listing run.

    The caller holds no transaction. The function uses its own.
    """
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT name, ST_AsGeoJSON(geom::geometry, 7) FROM core.saved_area"
            " WHERE id = %s AND deleted_at IS NULL FOR UPDATE",
            (saved_area_id,),
        )
        row = await cur.fetchone()
        if row is None:
            return Plan("covered")
        name, geojson = row
        p = await plan(conn, json.loads(geojson))
        area_id: int | None = None
        if p.state == "added":
            cur = await conn.execute(
                """
                INSERT INTO core.area (slug, name, kind, region, geom, collect, source_id,
                                       created_by, updated_by)
                VALUES (%(slug)s, %(name)s, 'custom', %(region)s,
                        ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%(geojson)s::text), 4326))::geography, true,
                        (SELECT id FROM core.source WHERE slug = 'user'), %(actor)s, %(actor)s)
                ON CONFLICT (slug) DO UPDATE
                   SET geom = EXCLUDED.geom, collect = true, hidden_at = NULL, hidden_by = NULL,
                       name = EXCLUDED.name, updated_by = EXCLUDED.updated_by, updated_at = now()
                RETURNING id
                """,
                {
                    "slug": f"zz-saved-{saved_area_id}",
                    "name": f"Saved area: {name}"[:200],
                    "region": p.region,
                    "geojson": p.free_geojson,
                    "actor": actor[:120],
                },
            )
            found = await cur.fetchone()
            assert found is not None
            area_id = int(found[0])
            await conn.execute(
                "UPDATE jobs.search_part SET enabled = false WHERE provider_key = %s AND area_id = %s",
                (PROVIDER_KEY, area_id),
            )
            for i, (w, s, e, n) in enumerate(p.tiles, start=1):
                await conn.execute(
                    """
                    INSERT INTO jobs.search_part (provider_key, area_id, kind, query, label, enabled)
                    SELECT %(key)s, %(area)s, 'polygon', jsonb_build_object('polygon', r.ring),
                           %(label)s, true
                      FROM (SELECT jobs.search_part_ring(%(area)s, %(w)s, %(s)s, %(e)s, %(n)s,
                                                         %(margin)s, %(tol)s) AS ring) r
                     WHERE r.ring IS NOT NULL
                    ON CONFLICT (provider_key, label) DO UPDATE SET query = EXCLUDED.query, enabled = true,
                                                                   area_id = EXCLUDED.area_id
                    """,
                    {
                        "key": PROVIDER_KEY,
                        "area": area_id,
                        "label": f"zz-saved-{saved_area_id}-t{i:02d}",
                        "w": w,
                        "s": s,
                        "e": e,
                        "n": n,
                        "margin": RING_MARGIN_M,
                        "tol": RING_TOLERANCE_DEG,
                    },
                )
            await _queue_run(conn, area_id, actor)
        await conn.execute(
            """
            UPDATE core.saved_area
               SET coverage_area_id = %s, coverage_state = %s, coverage_searches = %s, coverage_note = %s
             WHERE id = %s
            """,
            (area_id, p.state, p.searches, p.note, saved_area_id),
        )
    log.info("Saved area %s: coverage %s with %s searches a day.", saved_area_id, p.state, p.searches)
    return p


async def remove(conn: AsyncConnection, saved_area_id: int, *, recheck: bool = True) -> None:
    """Take the collection area of a Saved Area out of the data pulls.

    recheck: each other Saved Area that touches the removed part gets its coverage checked again.
    """
    async with conn.transaction():
        cur = await conn.execute(
            "SELECT coverage_area_id FROM core.saved_area WHERE id = %s FOR UPDATE", (saved_area_id,)
        )
        row = await cur.fetchone()
        area_id = row[0] if row else None
        if area_id is None:
            return
        await conn.execute(
            "UPDATE jobs.search_part SET enabled = false WHERE provider_key = %s AND area_id = %s",
            (PROVIDER_KEY, area_id),
        )
        await conn.execute(
            "UPDATE core.area SET collect = false, hidden_at = now(), hidden_by = 'saved-area-delete',"
            " updated_at = now() WHERE id = %s",
            (area_id,),
        )
        await conn.execute(
            "UPDATE core.saved_area SET coverage_area_id = NULL, coverage_state = 'covered',"
            " coverage_searches = 0,"
            " coverage_note = NULL WHERE id = %s",
            (saved_area_id,),
        )
        cur = await conn.execute(
            """
            SELECT s.id FROM core.saved_area s, core.area a
             WHERE a.id = %s AND s.id <> %s AND s.deleted_at IS NULL AND s.coverage_area_id IS NULL
               AND s.source <> 'seed' AND ST_Intersects(s.geom, a.geom)
             ORDER BY s.id
            """,
            (area_id, saved_area_id),
        )
        others = [int(r[0]) for r in await cur.fetchall()]
    if recheck:
        for other in others:
            await safe_add(conn, other, "saved-area-recheck")


async def safe_add(conn: AsyncConnection, saved_area_id: int, actor: str) -> dict[str, Any] | None:
    """add() that never fails the save of the area. Return the plan view, or None after an error."""
    try:
        return (await add(conn, saved_area_id, actor)).view()
    except Exception:  # noqa: BLE001 - the area stays saved. The next save or the person can try again.
        log.exception("Saved area %s: the coverage step failed.", saved_area_id)
        return None


async def safe_remove(conn: AsyncConnection, saved_area_id: int) -> None:
    """remove() that never fails the delete of the area."""
    try:
        await remove(conn, saved_area_id)
    except Exception:  # noqa: BLE001 - the delete stays. A daily run of the old tiles is the worst case.
        log.exception("Saved area %s: the coverage removal failed.", saved_area_id)
