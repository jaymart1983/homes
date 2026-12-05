"""Daily insurance estimate job (work package PC-7, subsystem-property-context.md sections 6.3 and 6.6).

insurance.estimate (connector insurance-estimate, each day, sends no request):
- It calculates the estimate of each listing whose estimate is missing or older than an input
  (scout.records.insurance.compute_stale_estimates). Inputs: the listing, the detail, the hazard and parcel
  context, the parcel, the floodInfo record, the calibration setting and the model constants.
- It has no provider, so it runs also when the global pause is on.
- The work is one step of the data transaction of the run. A run that stops keeps the old estimates.

The floodInfo batch (scout.connectors.realtyapi_floodinfo) calculates the estimate of each listing that gets
a floodInfo result at once.

Command for the owner (scout/ops/runbooks/insurance-estimate.md), in the worker container:
  python -m scout.records.insurance [--listing ID ...] [--force]
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from typing import Any, ClassVar

from psycopg import AsyncConnection

from scout.ingest.connector import Candidate, Connector, RawItem
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind
from scout.records import insurance

log = logging.getLogger(__name__)

CONNECTOR_KEY = "insurance-estimate"
SCHEDULE_KIND = "insurance.estimate"
SOURCE_SLUG = "scout-insurance"


@register_connector
class InsuranceEstimateConnector(Connector):
    """Calculate the stale insurance estimates. It sends no request."""

    key: ClassVar[str] = CONNECTOR_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = None
    run_kind: ClassVar[str] = "enrich"
    max_duration_s: ClassVar[float] = 3600.0

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        return []

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return []

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        force = ctx.params.get("force") is True
        stats = await insurance.compute_stale_estimates(conn, force=force)
        ctx.counters.rows_updated += stats.written
        ctx.mark_complete()
        log.info("The insurance estimate job wrote %s estimates. Skipped: %s.", stats.written, stats.skipped)


register_schedule_kind(SCHEDULE_KIND, CONNECTOR_KEY)
