"""Cluster recompute job and its commands (work package AI-11a, design section 7.7).

clusters.recompute (connector cluster-recompute, each hour, sends no request):
- It writes the stored clusters of each saved rule whose inputs changed (scout.core.clusters.recompute_stale).
- Thus the saved rules get new clusters in the hour after a places load, a status vote of a person,
  a parcel point import or a rule edit. A run with no input change writes nothing.
- It has no provider, so it runs also when the global pause is on.
- The work is one step of the data transaction of the run. A run that stops keeps the old clusters.

The app can queue one run at once after a rule edit: defer_cluster_recompute(app).

Commands for the owner (scout/ops/runbooks/clusters.md), in the worker container:
  python -m scout.jobs.cluster_recompute recompute [--force]
  python -m scout.jobs.cluster_recompute measure
  python -m scout.jobs.cluster_recompute density-report
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Iterable, Sequence
from typing import Any, ClassVar

import procrastinate
from psycopg import AsyncConnection

from scout.core import clusters
from scout.ingest.connector import Candidate, Connector, RawItem
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

CONNECTOR_KEY = "cluster-recompute"
SCHEDULE_KIND = "clusters.recompute"
SOURCE_SLUG = "scout-clusters"
#: Speed target of design section 7.5 for one call of the full function.
TARGET_S = 1.0


@register_connector
class ClusterRecomputeConnector(Connector):
    """Write the stored clusters of each saved rule whose inputs changed. It sends no request."""

    key: ClassVar[str] = CONNECTOR_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = None
    run_kind: ClassVar[str] = "enrich"
    max_duration_s: ClassVar[float] = 900.0

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        return []

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return []

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        force = ctx.params.get("force") is True
        results = await clusters.recompute_stale(conn, force=force, run_id=ctx.run_id)
        ctx.counters.rows_updated += len(results)
        ctx.mark_complete()
        log.info(
            "The cluster recompute wrote %s rules with %s clusters.",
            len(results),
            sum(r.n_clusters for r in results),
        )


register_schedule_kind(SCHEDULE_KIND, CONNECTOR_KEY)


async def defer_cluster_recompute(app: procrastinate.App, *, requested_by: str) -> int | None:
    """Queue one run of the job. Return the job id, or None when a run waits in the queue already."""
    from scout.jobs.tasks import defer_connector_run

    return await defer_connector_run(app, CONNECTOR_KEY, requested_by=requested_by)


# ------------------------------------------------------------------------------------------ commands


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Amenity cluster commands (work package AI-11a). No command sends a request."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser(
        "recompute", help="Write the stored clusters of each saved rule whose inputs changed."
    )
    rec.add_argument("--force", action="store_true", help="Write each rule, also with no input change.")
    sub.add_parser("measure", help="Measure the run time of the full function for both presets (5 runs).")
    sub.add_parser("density-report", help="Print the Markdown table of the cluster densities for test T-C1.")
    return parser


async def _measure(conn: AsyncConnection) -> int:
    code = 0
    for preset in clusters.PRESETS:
        result = await clusters.measure(conn, preset.params)
        times = ", ".join(f"{s:.3f}" for s in result.seconds)
        verdict = "PASS" if result.median_s < TARGET_S else "FAIL"
        code = code if result.median_s < TARGET_S else 1
        print(
            f"{preset.name}: median {result.median_s:.3f} s of {len(result.seconds)} runs ({times}). "
            f"Target: under {TARGET_S:.0f} s. {verdict}. "
            f"Input: {result.input_places} places, {result.res_points} residential parcel points. "
            f"Result: {result.n_clusters} clusters with {result.n_places} places."
        )
    return code


async def _amain(args: argparse.Namespace) -> int:
    from psycopg_pool import AsyncConnectionPool

    from scout.ingest.runner import RunError, execute_run
    from scout.jobs.config import WorkerConfigError, load_worker_settings

    try:
        settings = load_worker_settings()
    except WorkerConfigError as exc:
        log.error("%s", exc)
        return 2
    pool = AsyncConnectionPool(
        settings.conninfo("scout-clusters"), min_size=1, max_size=2, kwargs={"autocommit": True}, open=False
    )
    await pool.open(wait=True, timeout=60)
    try:
        if args.command == "recompute":
            try:
                result = await execute_run(
                    pool,
                    ClusterRecomputeConnector(),
                    params={"force": bool(args.force)},
                    requested_by="command:clusters.recompute",
                )
            except RunError as exc:
                log.error(
                    "The cluster recompute ended with outcome %s: %s", exc.result.outcome, exc.result.error
                )
                return 1
            print(
                f"Run {result.run_id} ended {result.outcome}. Rules written: {result.counters.rows_updated}."
            )
            return 0 if result.outcome == "ok" else 1
        async with pool.connection() as conn:
            if args.command == "measure":
                return await _measure(conn)
            sys.stdout.write(await clusters.density_report(conn))
            return 0
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    raise SystemExit(main())
