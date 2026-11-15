"""Child process of the worker tests. It runs one connector run in a new process.

Usage: python -m tests.jobs.child <mode>
  hang   Start a run of 2 pages. Store page 0 in the open transaction. Write the ready file. Wait forever.
         The test kills the process with SIGKILL (a crash of the worker).
  probe  Start one run of 1 page with an egress client that answers 200. Print the result as JSON.
         A test uses it as the first run after a worker restart.
Environment: W01_CHILD_DSN (worker DSN), W01_READY_FILE (hang mode only).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from scout.ingest import sinks
from scout.ingest.registry import get_connector
from scout.ingest.runner import execute_run
from tests.jobs import fakes


async def _main(mode: str) -> int:
    fakes.reset()
    sinks._SINKS["ref_feature"] = fakes.EntitySink()
    pool = fakes.worker_pool(os.environ["W01_CHILD_DSN"])
    await pool.open(wait=True)
    try:
        if mode == "hang":
            ready = Path(os.environ["W01_READY_FILE"])

            async def hang() -> None:
                ready.write_text("ready")
                await asyncio.Event().wait()

            fakes.STATE["hang"] = hang
            egress = fakes.FakeEgress(pool, [fakes.page({"id": "a", "value": 1}, {"id": "b", "value": 2})])
            await execute_run(pool, get_connector("w01-pages"), params={"pages": 2}, egress=egress)
            return 1
        egress = fakes.FakeEgress(pool, [fakes.page({"id": "p", "value": 1}, complete=True)])
        result = await execute_run(pool, get_connector("w01-pages"), params={"pages": 1}, egress=egress)
        print(json.dumps({"run_id": result.run_id, "outcome": result.outcome, "calls": len(egress.calls)}))
        return 0
    finally:
        await pool.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1])))
