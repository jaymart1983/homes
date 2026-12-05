"""Worker tasks and the maintenance tick of AiR (AIR-PLAN 3.1 and 3.6).

Tasks (registered through scout.jobs.extensions):
- scout:air.turn      queue interactive, lock air-thread:<id>, args {thread_id, reply_id}.
- scout:air.research  queue default, lock air-run:<id>, args {run_id}.
Neither task retries. A person asks again. A researcher run continues from its pending items.

Tick (each maintenance step of the worker): fail runs with no progress for 30 minutes, release reservations
older than 15 minutes, delete live events older than 24 hours, write the stale File summaries
(scout.air.file_summary).

Worker resources:
- The Claude API key file (scout.egress.claude_api.read_api_key). It is never logged.
- The photo proxy key (SCOUT_IMG_PROXY_KEY) for the agent photo URLs of the researchers.
- Optional: the password of the role scout_readonly (SCOUT_DB_READONLY_PASSWORD or ..._FILE) for
  sql_query and describe_data. Without it, these two tools answer "not set up".

Owner command (runbook scout/ops/runbooks/air.md):
    python -m scout.air.jobs live-check
It sends two tiny Sonnet requests and prints the ops.ai_usage rows that they wrote.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

import procrastinate
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool

from scout.air import cloud, events, file_summary, research, spend, turn

log = logging.getLogger("scout.air.jobs")

TURN_TASK = "air.turn"
RESEARCH_TASK = "air.research"
DEPS_KEY = "scout_deps"


def _read(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value:
        return value.strip()
    path = env.get(f"{name}_FILE")
    if path:
        try:
            return Path(path).read_text(encoding="utf-8").strip() or None
        except OSError:
            log.warning("AiR cannot read the file in %s_FILE.", name)
    return None


def readonly_conninfo(env: Mapping[str, str] | None = None) -> str | None:
    """Return the connection string of the role scout_readonly, or None when the worker has no password."""
    env = os.environ if env is None else env
    password = _read(env, "SCOUT_DB_READONLY_PASSWORD")
    if not password:
        return None
    return make_conninfo(
        host=_read(env, "SCOUT_DB_HOST") or "db",
        port=_read(env, "SCOUT_DB_PORT") or "5432",
        dbname=_read(env, "SCOUT_DB_NAME") or "scoutguide",
        user=_read(env, "SCOUT_DB_READONLY_USER") or "scout_readonly",
        password=password,
        application_name="scout-air-readonly",
        connect_timeout=10,
    )


@cache
def _proxy() -> Any:
    from scout.api import photos

    return photos.load_proxy_config()


def turn_deps() -> turn.TurnDeps:
    return turn.TurnDeps(readonly_conninfo=readonly_conninfo(), proxy=_proxy())


def research_deps() -> research.ResearchDeps:
    return research.ResearchDeps(readonly_conninfo=readonly_conninfo(), proxy=_proxy())


def _pool(context: procrastinate.JobContext) -> AsyncConnectionPool:
    deps = (context.additional_context or {}).get(DEPS_KEY)
    pool = getattr(deps, "pool", None)
    if pool is None:
        raise RuntimeError(
            "The job context has no worker dependencies. Only the Scout worker can run this task."
        )
    return pool


async def turn_task(context: procrastinate.JobContext, *, thread_id: int, reply_id: int) -> dict[str, Any]:
    return await turn.run_turn(_pool(context), int(thread_id), int(reply_id), deps=turn_deps())


async def research_task(context: procrastinate.JobContext, *, run_id: int) -> dict[str, Any]:
    return await research.run_research(_pool(context), int(run_id), deps=research_deps())


def register_tasks(bp: procrastinate.Blueprint) -> None:
    """Add the AiR tasks to the blueprint of scout.jobs.tasks. Neither task retries."""
    bp.task(name=TURN_TASK, pass_context=True, queue="interactive")(turn_task)
    bp.task(name=RESEARCH_TASK, pass_context=True, queue="default")(research_task)


async def tick(pool: AsyncConnectionPool, app: Any = None, egress: Any = None) -> dict[str, int]:
    """Maintenance of AiR. Each step logs its failure and the next step still runs."""
    out = {"stale_runs": 0, "released": 0, "pruned": 0, "cloud_failed": 0}
    try:
        out["stale_runs"] = len(await research.fail_stale(pool))
    except Exception:  # noqa: BLE001 - the other steps still run.
        log.exception("The AiR tick could not check the stale runs.")
    try:
        # Cloud runs (scout.air.cloud): end a run whose agent job failed, cancel the job of a stopped run.
        async with pool.connection() as conn, conn.transaction():
            out["cloud_failed"] = (await cloud.sync(conn))["runs_failed"]
    except Exception:  # noqa: BLE001 - the other steps still run.
        log.exception("The AiR tick could not check the cloud runs.")
    try:
        async with pool.connection() as conn:
            out["released"] = await spend.release_stale(conn)
            out["pruned"] = await events.prune(conn)
    except Exception:  # noqa: BLE001 - the next tick tries again.
        log.exception("The AiR tick could not release reservations or prune events.")
    try:
        # Owner, 2026-11-18: the executive summaries of the Files that AiR or AiF changed
        # (scout.air.file_summary).
        out["summaries"] = await file_summary.refresh_stale(pool, turn.default_client)
    except Exception:  # noqa: BLE001 - the next tick tries again.
        log.exception("The AiR tick could not write the File summaries.")
    if out["stale_runs"] or out["released"] or out["cloud_failed"] or out.get("summaries"):
        log.info("AiR tick: %s", out)
    return out


# ---------------------------------------------------------------- live check (owner runbook)


async def live_check(conninfo: str) -> int:
    """Send two tiny Sonnet requests. Print the cost rows. Write only usage rows."""
    from scout.air import provider

    pool = AsyncConnectionPool(conninfo, min_size=1, max_size=3, kwargs={"autocommit": True}, open=False)
    await pool.open(wait=True, timeout=30)
    try:
        async with turn.default_client(pool) as client:
            for word in ("ready", "warm"):
                request = provider.build_request(
                    provider.Turn(
                        model=provider.CHAT_MODEL,
                        system=turn.system_prompt(),
                        tools=(),
                        messages=[
                            {
                                "role": "user",
                                "content": [provider.text_block(f"Live check. Answer with the word {word}.")],
                            }
                        ],
                        effort=provider.CHAT_EFFORT,
                        max_tokens=50,
                    ),
                    [
                        {
                            "role": "user",
                            "content": [provider.text_block(f"Live check. Answer with the word {word}.")],
                        }
                    ],
                )
                async with pool.connection() as conn:
                    reservation = await spend.reserve(conn, "air_chat", spend.estimate_usd(request))
                message = await provider.stream_once(client, request, None)
                result = provider.read_round(message, provider.CHAT_MODEL)
                async with pool.connection() as conn:
                    cost = await spend.settle(conn, reservation, "air_chat", result.attempts, effort="low")
                for a in result.attempts:
                    print(
                        f"Stop: {result.stop}. Model: {a.model}. Input: {a.input_tokens}. Output: "
                        f"{a.output_tokens}."
                        f" Cache read: {a.cache_read}. Cost: {cost} USD."
                    )
        async with pool.connection() as conn:
            state = await spend.cap_state(conn)
        print(f"Spend this cycle: {state.spent_usd} USD of {state.cap_usd} USD. Resets on {state.resets_on}.")
        return 0
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    from scout.jobs.config import load_worker_settings

    ap = argparse.ArgumentParser(prog="python -m scout.air.jobs")
    ap.add_argument("command", choices=["live-check"])
    ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(live_check(load_worker_settings().conninfo()))


if __name__ == "__main__":
    raise SystemExit(main())
