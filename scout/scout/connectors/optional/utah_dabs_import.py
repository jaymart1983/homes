"""Command of the Utah DABS licence import (work package OPT-LAYERS).

    python -m scout.connectors.optional.utah_dabs_import <file.csv> [--allow-shrink]

The rules of the import are in scout.connectors.optional.utah_dabs. This module registers no connector
and no sink. Do not import it in scout/connectors/optional/__init__.py: Python loads the file one more
time as __main__ when it runs the command.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from scout.connectors.optional.utah_dabs import ACTOR, UtahDabsImport

log = logging.getLogger(__name__)


async def _amain(path: Path, allow_shrink: bool) -> int:
    from psycopg_pool import AsyncConnectionPool

    from scout.ingest.runner import RunError, execute_run
    from scout.jobs.config import WorkerConfigError, load_worker_settings

    try:
        settings = load_worker_settings()
    except WorkerConfigError as exc:
        log.error("%s", exc)
        return 2
    pool = AsyncConnectionPool(
        settings.conninfo("scout-dabs-import"),
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True},
        open=False,
    )
    await pool.open(wait=True, timeout=60)
    try:
        result = await execute_run(
            pool,
            UtahDabsImport(path),
            requested_by=ACTOR,
            params={"allow_shrink": True} if allow_shrink else {},
        )
    except RunError as exc:
        log.error("The DABS import ended with outcome %s: %s", exc.result.outcome, exc.result.error)
        return 1
    finally:
        await pool.close()
    if result.outcome != "ok":
        log.error("The DABS import ended with outcome %s: %s", result.outcome, result.error)
        return 1
    log.info(
        "The DABS import ended ok. Run %s. Licence rows %s, place changes %s, rejects %s. Requests: %s.",
        result.run_id,
        result.counters.records_seen,
        result.counters.rows_updated,
        result.counters.rejects,
        result.requests_made,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import a Utah DABS licence export file (CSV). No request.")
    parser.add_argument("file", type=Path, help="CSV export of the DABS licence report.")
    parser.add_argument(
        "--allow-shrink", action="store_true", help="Accept a file that matches far fewer places than before."
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return asyncio.run(_amain(args.file, args.allow_shrink))


if __name__ == "__main__":
    raise SystemExit(main())
