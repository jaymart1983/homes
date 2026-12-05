"""Owner commands of the Zillow source (work package Z-01). Run them in the worker container.

    python -m scout.connectors.zillow import --folder /import/zillow-2026-11-14
        Import the raw files of the first pull. The command sends 0 requests.
    python -m scout.connectors.zillow schedule
        Write one disabled daily schedule row (listings.zillow_sweep) for each collection area with a
        Zillow search location (connector.LOCATIONS).
    python -m scout.connectors.zillow status
        Print the counts of the Zillow rows, the matches and the Zillow-only listings.

The commands read the database settings of the worker (scout.jobs.config). They print no secret.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from psycopg_pool import AsyncConnectionPool

from scout.connectors.zillow import SCHEDULE_KIND, run_file_import
from scout.connectors.zillow.client import PROVIDER_KEY
from scout.connectors.zillow.connector import LOCATIONS
from scout.jobs.config import WorkerConfigError, load_worker_settings

# Daily sweep at 05:15 America/Denver. The Redfin refresh runs at an other time (L9b).
SWEEP_LOCAL_TIME = "05:15"

SCHEDULE_SQL = """
INSERT INTO jobs.schedule (kind, provider_key, area_id, params, run_interval, enabled, next_due_at)
SELECT %(kind)s, %(provider)s, a.id, '{}'::jsonb, interval '1 day', false,
       ((now() AT TIME ZONE 'America/Denver')::date + 1 + %(at)s::time) AT TIME ZONE 'America/Denver'
  FROM core.area a
 WHERE a.collect AND a.slug = ANY(%(slugs)s)
ON CONFLICT (kind, area_id) DO NOTHING
"""

STATUS_SQL = """
SELECT 'zillow rows' AS item, count(*) FROM core.listing_zillow
UNION ALL SELECT 'match ' || match_method, count(*) FROM core.listing_zillow GROUP BY match_method
UNION ALL SELECT 'skip ' || skip_reason, count(*) FROM core.listing_zillow WHERE skip_reason IS NOT NULL
          GROUP BY skip_reason
UNION ALL SELECT 'zillow-only active ' || z.subtype, count(DISTINCT l.id)
            FROM core.listing l JOIN core.listing_zillow z ON z.listing_id = l.id
           WHERE z.match_method = 'created' AND l.status = 'active'
             AND NOT EXISTS (SELECT 1 FROM core.listing_external_id e
                              WHERE e.listing_id = l.id AND e.scheme = 'redfin')
           GROUP BY z.subtype
UNION ALL SELECT 'search parts', count(*) FROM jobs.search_part WHERE provider_key = %s
"""


async def _main(args: argparse.Namespace) -> int:
    settings = load_worker_settings()
    pool = AsyncConnectionPool(
        settings.conninfo("scout-zillow-cli"), kwargs={"autocommit": True}, min_size=1, max_size=4, open=False
    )
    await pool.open(wait=True, timeout=30)
    try:
        if args.command == "import":
            result = await run_file_import(pool, Path(args.folder), allow_no_redfin=args.allow_no_redfin)
            run = result.run
            print(
                f"Run {run.run_id}: outcome {run.outcome}, {run.counters.records_seen} rows, "
                f"{run.counters.rows_created} listings created, {run.counters.rejects} rejects, "
                f"{run.requests_made} requests. "
                f"Slices stored for: {', '.join(result.areas_with_slices) or 'none'}."
            )
            return 0 if run.outcome == "ok" else 1
        async with pool.connection() as conn:
            if args.command == "schedule":
                cur = await conn.execute(
                    SCHEDULE_SQL,
                    {
                        "kind": SCHEDULE_KIND,
                        "provider": PROVIDER_KEY,
                        "at": SWEEP_LOCAL_TIME,
                        "slugs": sorted(LOCATIONS),
                    },
                )
                print(f"Wrote {cur.rowcount} schedule rows. Each row is off. Turn them on in the Jobs page.")
                return 0
            cur = await conn.execute(STATUS_SQL, (PROVIDER_KEY,))
            for item, count in await cur.fetchall():
                print(f"{item}: {count}")
            return 0
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scout.connectors.zillow")
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="Import the raw files of the first Zillow pull (0 requests).")
    imp.add_argument("--folder", required=True)
    imp.add_argument(
        "--allow-no-redfin",
        action="store_true",
        help="Import also when no listing has a Redfin id (tests only).",
    )
    sub.add_parser("schedule", help="Write the disabled daily schedule rows.")
    sub.add_parser("status", help="Print the Zillow counts.")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(_main(args))
    except WorkerConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
