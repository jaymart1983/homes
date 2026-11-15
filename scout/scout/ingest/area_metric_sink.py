"""Sink of the entity type "area": area measures in core.area_metric (work package OPT-HEAT).

A candidate of type "area" holds measures of one area for one period:
    {"area_slug": "ut-lehi", "period_start": "2020-01-01", "metrics": {"acs_population": 90000, ...}}

Rules:
1. The sink finds the area by its slug. An unknown slug gives no row. The sink logs a warning.
2. Each measure is one row of core.area_metric with the source and the run of the context.
3. A second run with the same value changes no row. A new value replaces the old value.
4. A measure key must exist in core.metric_def. Else the foreign key stops the run with an error.
   The run keeps no partial data.
"""

from __future__ import annotations

import logging
import math
from datetime import date
from typing import TYPE_CHECKING, Any

from psycopg import AsyncConnection

from scout.ingest.connector import Candidate
from scout.ingest.sinks import SinkResult, get_sink, register_sink

if TYPE_CHECKING:
    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

ENTITY_TYPE = "area"

_UPSERT = """
INSERT INTO core.area_metric AS m (area_id, metric_key, period_start, source_id, value, run_id)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (area_id, metric_key, period_start, source_id) DO UPDATE
   SET value = EXCLUDED.value, run_id = EXCLUDED.run_id, loaded_at = now()
 WHERE m.value IS DISTINCT FROM EXCLUDED.value
RETURNING (xmax = 0) AS inserted
"""


class BadAreaCandidate(ValueError):
    """The data of an area candidate is not valid."""


def _period_start(value: Any) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise BadAreaCandidate("The area candidate needs period_start as an ISO date.")


def check_candidate(data: Any) -> tuple[str, date, dict[str, float]]:
    """Return the slug, the period start and the measures. Raise BadAreaCandidate for bad data."""
    if not isinstance(data, dict):
        raise BadAreaCandidate("The area candidate data must be an object.")
    slug = data.get("area_slug")
    if not isinstance(slug, str) or not slug:
        raise BadAreaCandidate("The area candidate needs an area_slug.")
    period = _period_start(data.get("period_start"))
    metrics = data.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        raise BadAreaCandidate("The area candidate needs one or more metrics.")
    out: dict[str, float] = {}
    for key, value in metrics.items():
        if not isinstance(key, str) or not key:
            raise BadAreaCandidate("Each metric key must be a text.")
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            raise BadAreaCandidate(f"The metric {key} must be a finite number.")
        out[key] = float(value)
    return slug, period, out


class AreaMetricSink:
    """Writes the measures of one area candidate to core.area_metric."""

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        slug, period, metrics = check_candidate(dict(candidate.data))
        cur = await conn.execute("SELECT id FROM core.area WHERE slug = %s", (slug,))
        row = await cur.fetchone()
        if row is None:
            log.warning("The area %s does not exist in core.area. The sink skipped its measures.", slug)
            return SinkResult(entity_id=None)
        area_id = int(row[0])
        created = updated = False
        for key in sorted(metrics):
            cur = await conn.execute(_UPSERT, (area_id, key, period, ctx.source_id, metrics[key], ctx.run_id))
            result = await cur.fetchone()
            if result is None:
                continue
            if result[0]:
                created = True
            else:
                updated = True
        return SinkResult(entity_id=area_id, created=created, updated=updated)


SINK = AreaMetricSink()


def register() -> None:
    """Register the sink for the entity type "area". A second call does nothing."""
    try:
        current = get_sink(ENTITY_TYPE)
    except LookupError:
        current = None
    if current is not SINK:
        register_sink(ENTITY_TYPE, SINK)
