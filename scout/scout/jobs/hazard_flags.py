"""Hazard flag job (work package PC-5, subsystem-property-context.md sections 2, 6.2 and 7).

hazards.compute (connector hazard-flags, each 15 minutes, sends no request):
- It calculates the hazard flags of each listing whose flags are missing or older than an input
  (scout.records.hazards.compute_stale_hazards). Inputs: the listing row (a new listing or a listing that
  moved), the parcel match of PC-2 (store_match), and each complete import of a hazard layer whose import
  box contains the listing point (ref_layers.* and ref_layers_idaho.*).
- Thus a new listing gets its flags with no manual step, and a yearly reference import refreshes the flags.
- A run with no input change writes nothing.
- It has no provider, so it runs also when the global pause is on.
- The work is one step of the data transaction of the run. A run that stops keeps the old flags.
- The run parameter {"force": true} calculates each listing again.

The insurance job (PC-7, insurance.estimate) reads hazards_at. It calculates an estimate again after this job.

Command for the owner (scout/ops/runbooks/hazards.md), in the worker container:
  python -m scout.jobs.hazard_flags [--force]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Iterable, Sequence
from typing import Any, ClassVar

from psycopg import AsyncConnection

from scout.ingest.connector import Candidate, Connector, RawItem
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind
from scout.records import hazards

log = logging.getLogger(__name__)

CONNECTOR_KEY = "hazard-flags"
SCHEDULE_KIND = "hazards.compute"
SOURCE_SLUG = "scout-hazards"


@register_connector
class HazardFlagsConnector(Connector):
    """Calculate the missing and the old hazard flags. It sends no request."""

    key: ClassVar[str] = CONNECTOR_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = None
    run_kind: ClassVar[str] = "enrich"
    max_duration_s: ClassVar[float] = 1800.0

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        return []

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return []

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        force = ctx.params.get("force") is True
        count = await hazards.compute_stale_hazards(conn, force=force)
        ctx.counters.rows_updated += count
        ctx.mark_complete()
        log.info("The hazard job calculated the flags of %s listings.", count)


register_schedule_kind(SCHEDULE_KIND, CONNECTOR_KEY)


# ---------------------------------------------------------------- command


async def _command(force: bool) -> int:
    import psycopg

    from scout.jobs.config import load_worker_settings

    conninfo = load_worker_settings().conninfo("pc-5-hazards")
    async with await psycopg.AsyncConnection.connect(conninfo) as conn:
        count = await hazards.compute_stale_hazards(conn, force=force)
        await conn.commit()
    print(f"The command calculated the hazard flags of {count} listings.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Calculate the hazard flags of the listings (work package PC-5). It sends no request."
    )
    parser.add_argument("--force", action="store_true", help="Calculate each listing, also with no change.")
    args = parser.parse_args(argv)
    return asyncio.run(_command(args.force))


if __name__ == "__main__":
    sys.exit(main())
