"""Reconcile of the Zillow-only listings (work package Z-01).

A Zillow-only listing has a zillow id and no redfin id. Redfin reconcile (work package L7) does not see it.
This step applies the rule of proposal-data-first.md section 3.6, step 7, to these listings:
- Only complete sweeps count (jobs.run.complete_pull).
- The count applies only to listings in the area of the sweep.
- A listing that the last complete sweep did not see gets miss_count 1.
- A listing that the last two complete sweeps did not see gets status off_market and an off_market event.

The connector framework has no step after the last row of a run. Thus the sweep runs this step at its
start, in its own transaction, on the runs that are already complete. The off_market change thus comes
at the start of the next sweep (one day later). A listing with locked status is not changed.

Owner-and-other sweep (owner, 2026-11-20). The sweep reads only FSBO, new construction, foreclosures and
auctions. The search does not return agent listings. The rules for a zpid that the search does not return:
1. A listing with a Redfin id: this step never changes it. Its status, its miss_count and its columns stay
   with Redfin (L7 reconcile). The sink also never changes the status of such a listing. Its Zillow price
   in core.listing_source_price is not refreshed. After STALE_AFTER (7 days, source_price.py) the price
   is not used. Until then a fresher Redfin price change wins (rule 4 of choose_price).
2. A Zillow-only listing: two complete sweeps that do not return it set it off_market. This also applies to
   a Zillow-only agent listing of an earlier full sweep, and to a FSBO home that changed to an agent
   listing. When Redfin lists such a home, the Redfin merge (L6) usually finds the Zillow-only listing by
   its address key and adds the Redfin id. The listing is then a Redfin listing, and Redfin sets its
   status. Rule 2b of sink.py (move the zpid) needs a Zillow row of the zpid, so it does not apply here.
   If L6 makes a second listing instead, the Zillow-only listing stays off_market with its marks and notes.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

ACTOR = "connector:realtyapi-zillow"


@dataclass(frozen=True)
class ReconcileResult:
    """Counts of one reconcile step."""

    runs: tuple[int, ...]
    missed_once: int
    set_off_market: int


async def reconcile_zillow_only(conn: AsyncConnection, *, area_id: int, source_id: int) -> ReconcileResult:
    """Apply the miss rule to the Zillow-only listings of one area. Call it inside a transaction."""
    cur = await conn.execute(
        """
        SELECT id FROM jobs.run
         WHERE source_id = %s AND area_id = %s AND kind = 'pull' AND outcome = 'ok' AND complete_pull
         ORDER BY id DESC LIMIT 2
        """,
        (source_id, area_id),
    )
    runs = tuple(int(r[0]) for r in await cur.fetchall())
    if not runs:
        return ReconcileResult(runs, 0, 0)
    latest, oldest = runs[0], runs[-1]
    # The newest sighting of each Zillow-only active listing in the area.
    base = """
        WITH zonly AS (
          SELECT l.id, max(z.last_run_id) AS seen_run
            FROM core.listing l
            JOIN core.listing_zillow z ON z.listing_id = l.id
            JOIN core.area a ON a.id = %(area)s
           WHERE l.status = 'active'
             AND NOT ('status' = ANY (l.locked_fields))
             AND ST_Intersects(a.geom, l.geom)
             AND NOT EXISTS (SELECT 1 FROM core.listing_external_id e
                              WHERE e.listing_id = l.id AND e.scheme = 'redfin')
           GROUP BY l.id
        )
    """
    cur = await conn.execute(
        base  # noqa: S608 - base is a constant. Each value is a parameter.
        + """
        UPDATE core.listing l SET miss_count = 1
          FROM zonly
         WHERE l.id = zonly.id AND zonly.seen_run < %(latest)s
           AND (%(two)s = false OR zonly.seen_run >= %(oldest)s)
           AND l.miss_count <> 1
        RETURNING l.id
        """,
        {"area": area_id, "latest": latest, "oldest": oldest, "two": len(runs) == 2},
    )
    missed_once = len(await cur.fetchall())
    off = 0
    if len(runs) == 2:
        cur = await conn.execute(
            base  # noqa: S608 - base is a constant. Each value is a parameter.
            + """
            UPDATE core.listing l
               SET status = 'off_market', miss_count = 2,
                   off_market_date = (now() AT TIME ZONE 'America/Denver')::date,
                   field_source = l.field_source || jsonb_build_object('status', %(source)s::int),
                   updated_at = now(), updated_by = %(actor)s
              FROM zonly
             WHERE l.id = zonly.id AND zonly.seen_run < %(oldest)s
            RETURNING l.id, l.list_price
            """,
            {"area": area_id, "oldest": oldest, "source": source_id, "actor": ACTOR},
        )
        gone = await cur.fetchall()
        off = len(gone)
        for listing_id, price in gone:
            await conn.execute(
                """
                INSERT INTO core.listing_event
                       (listing_id, at, kind, price, status, detail, source_id, run_id)
                VALUES (%s, now(), 'off_market', %s, 'off_market', %s, %s, %s)
                """,
                (
                    listing_id,
                    price,
                    Jsonb({"reason": "missing_from_two_complete_zillow_sweeps"}),
                    source_id,
                    latest,
                ),
            )
            await conn.execute(
                """
                INSERT INTO ops.audit_log
                       (actor, channel, table_name, row_id, action, field, old_value, new_value)
                VALUES (%s, 'connector', 'core.listing', %s, 'update', 'status', %s, %s)
                """,
                (ACTOR, str(listing_id), Jsonb("active"), Jsonb("off_market")),
            )
    if missed_once or off:
        log.info(
            "Zillow reconcile of area %s: %s listings missed one sweep, %s listings set off_market.",
            area_id,
            missed_once,
            off,
        )
    return ReconcileResult(runs, missed_once, off)
