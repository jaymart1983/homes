"""Worker tasks and the maintenance tick of the place card photos (scout.core.place_photos).

Tasks (registered through scout.jobs.extensions), queue "interactive", lock place-photos:<place id>:
- scout:place_photos.search  args {place_id}. One Text Search, then photo 0.
- scout:place_photos.image   args {place_id, index}. One photo.
Neither task retries. A failure gives "no photo". The person can open the card again later.

Tick: delete the expired hand-off rows (Google content stays 10 minutes at most).
"""

from __future__ import annotations

import logging
from typing import Any

import procrastinate
from psycopg_pool import AsyncConnectionPool

from scout.core import place_photos as pp

log = logging.getLogger("scout.jobs.place_photos")

DEPS_KEY = "scout_deps"


def _deps(context: procrastinate.JobContext) -> tuple[AsyncConnectionPool, Any]:
    deps = (context.additional_context or {}).get(DEPS_KEY)
    pool = getattr(deps, "pool", None)
    if pool is None:
        raise RuntimeError(
            "The job context has no worker dependencies. Only the Scout worker can run this task."
        )
    return pool, getattr(deps, "egress", None)


async def search_task(context: procrastinate.JobContext, *, place_id: int) -> dict[str, Any]:
    pool, egress = _deps(context)
    return {"result": await pp.run_search(pool, egress, int(place_id))}


async def image_task(context: procrastinate.JobContext, *, place_id: int, index: int) -> dict[str, Any]:
    pool, egress = _deps(context)
    return {"result": await pp.run_image(pool, egress, int(place_id), int(index))}


def register_tasks(bp: procrastinate.Blueprint) -> None:
    """Add the two tasks to the blueprint of scout.jobs.tasks (namespace "scout")."""
    bp.task(name="place_photos.search", pass_context=True, queue=pp.QUEUE)(search_task)
    bp.task(name="place_photos.image", pass_context=True, queue=pp.QUEUE)(image_task)


async def tick(pool: AsyncConnectionPool, app: Any = None, egress: Any = None) -> int:
    """Delete the expired sets and their images. A failure is logged. The next tick tries again."""
    try:
        async with pool.connection() as conn:
            n = await pp.purge(conn)
    except Exception:  # noqa: BLE001 - the other ticks still run.
        log.exception("The place photo tick could not delete the expired rows.")
        return 0
    if n:
        log.info("The place photo tick deleted %s expired sets.", n)
    return n
