"""The queue job of the alert parser (work package M9, design subsystem-mail.md section 10.1).

Parts:
1. The switch SCOUT_MAIL_ALERT_PARSER in the worker environment. The job is off until the value is "on".
   The job also needs the mail ingest settings (scout.jobs.mail), because it uses the JMAP key and the
   account ID of the alerts account and the JMAP address of the mail server.
2. The queue task scout:mail.alerts on the queue "mail". The mail timer of scout.jobs.mail queues one
   job each 5 minutes. The queueing lock keeps at most one waiting job.
3. Owner commands: python -m scout.jobs.mail_alerts status | run-once.

The job reaches only the mail server, through scout.egress.mail_jmap. It never opens a link of a message.
No log line and no command output holds a key.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import procrastinate
from procrastinate.exceptions import AlreadyEnqueued
from psycopg_pool import AsyncConnectionPool

from scout.connectors.alert_mail import run_alert_mail
from scout.egress.mail_jmap import JmapTransport, MailJmapError
from scout.jobs.config import WorkerConfigError, _read, load_worker_settings
from scout.jobs.mail import MAIL_QUEUE, POOL_KEY, MailConfigError, load_mail_settings
from scout.mail.jmap import JmapAccount, JmapClient

log = logging.getLogger("scout.mail.alerts_job")

SWITCH = "SCOUT_MAIL_ALERT_PARSER"
TASK_NAME = "mail.alerts"
TASK = f"scout:{TASK_NAME}"
LOCK = "mail.alerts"
ALERTS_SLOT = "alerts"
INTERVAL_S = 300.0


@dataclass(frozen=True)
class AlertJobDeps:
    """The objects of one alert parser run. Tests give fakes with set_deps()."""

    client: JmapClient = field(repr=False)
    account: JmapAccount = field(repr=False)


# The worker process builds the objects one time, at the first job. None: not built. False: the job is off.
_deps: AlertJobDeps | bool | None = None
_last_defer = 0.0


def switch_on(env: Mapping[str, str] | None = None) -> bool:
    """Return True when SCOUT_MAIL_ALERT_PARSER is on. Raise MailConfigError for a bad value."""
    env = os.environ if env is None else env
    try:
        value = (_read(env, SWITCH) or "off").lower()
    except WorkerConfigError as exc:
        raise MailConfigError(str(exc)) from None
    if value in ("off", "0", "false", "no"):
        return False
    if value in ("on", "1", "true", "yes"):
        return True
    raise MailConfigError(f"{SWITCH} must be on or off.")


def load_deps(env: Mapping[str, str] | None = None) -> AlertJobDeps | None:
    """Return the run objects from the environment. Return None when the job is off or not valid.

    A bad setting writes one error line. The worker then runs with no alert parser. Its other jobs run.
    """
    try:
        if not switch_on(env):
            return None
        settings = load_mail_settings(env)
        if settings is None:
            raise MailConfigError(f"{SWITCH} is on, but SCOUT_MAIL_INGEST is off.")
        account = settings.accounts.get(ALERTS_SLOT)
        if account is None:
            raise MailConfigError("The mail settings have no alerts account.")
        return AlertJobDeps(JmapClient(JmapTransport(settings.jmap_url)), account)
    except (MailConfigError, MailJmapError) as exc:
        log.error("The alert parser job is off, because its settings are not valid: %s", exc)
        return None


def set_deps(deps: AlertJobDeps | None) -> None:
    """Set the run objects of this process. None makes the next job read the environment again."""
    global _deps, _last_defer
    _deps = deps
    _last_defer = 0.0


def _get_deps() -> AlertJobDeps | None:
    global _deps
    if _deps is None:
        _deps = load_deps() or False
    return _deps if isinstance(_deps, AlertJobDeps) else None


# Queue task -----------------------------------------------------------------------------------------


async def mail_alerts(context: procrastinate.JobContext) -> dict[str, Any]:
    """Run one alert parser pass. The task does nothing when the job is off in this worker."""
    worker = (context.additional_context or {}).get(POOL_KEY)
    pool = getattr(worker, "pool", None)
    deps = _get_deps()
    if deps is None or pool is None:
        return {"skipped": "The alert parser job is off in this worker."}
    result = await run_alert_mail(pool, deps.client, deps.account)
    return result.as_dict()


def register(bp: procrastinate.Blueprint) -> None:
    """Add the alert parser task to the mail blueprint. No retry: the timer starts a new job later."""
    bp.task(name=TASK_NAME, pass_context=True, queue=MAIL_QUEUE, lock=LOCK, queueing_lock=LOCK)(mail_alerts)


async def defer_mail_alerts(app: procrastinate.App) -> int | None:
    """Queue one alert parser job. Return None when a job waits in the queue already."""
    task = app.configure_task(TASK, queue=MAIL_QUEUE, lock=LOCK, queueing_lock=LOCK)
    try:
        return await task.defer_async()
    except AlreadyEnqueued:
        return None


async def timer_step(app: procrastinate.App, *, interval_s: float = INTERVAL_S) -> bool:
    """Queue one job when the job is on and the interval is over. Return True when a job was queued.

    The mail timer of scout.jobs.mail calls this function at each of its steps.
    """
    global _last_defer
    if _get_deps() is None:
        return False
    now = time.monotonic()
    if _last_defer and now - _last_defer < interval_s:
        return False
    _last_defer = now
    return await defer_mail_alerts(app) is not None


# Owner commands -------------------------------------------------------------------------------------


async def _status(pool: AsyncConnectionPool) -> list[str]:
    lines = []
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT email_state IS NOT NULL, last_run_at, last_ok_at, last_error FROM ops.mail_alert_state"
        )
        row = await cur.fetchone()
        if row is not None:
            lines.append(
                f"state_saved={row[0]} last_run_at={row[1] or '-'} last_ok_at={row[2] or '-'} "
                f"last_error={row[3] or '-'}"
            )
        cur = await conn.execute(
            "SELECT coalesce(portal, 'unknown'), parse_status, match_status, count(*)"
            " FROM core.mail_alert_item GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        )
        rows = await cur.fetchall()
        lines.extend(f"{p}: parse={ps} match={ms} rows={n}" for p, ps, ms, n in rows)
        if not rows:
            lines.append("rows: none")
    return lines


async def _command(cmd: str) -> int:
    try:
        worker = load_worker_settings()
        on = switch_on()
    except (WorkerConfigError, MailConfigError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    pool = AsyncConnectionPool(
        worker.conninfo("scout-mail-alerts-cli"),
        min_size=1,
        max_size=3,
        kwargs={"autocommit": True},
        open=False,
    )
    await pool.open(wait=True, timeout=30)
    try:
        if cmd == "status":
            print(f"{SWITCH}: {'on' if on else 'off'}")
            for line in await _status(pool):
                print(line)
            return 0
        # run-once works with the switch off, so that the owner can test before the timer starts.
        deps = load_deps({**os.environ, SWITCH: "on"})
        if deps is None:
            print(
                "Error: the mail settings of worker.env are not valid. Read the log line above.",
                file=sys.stderr,
            )
            return 2
        result = await run_alert_mail(pool, deps.client, deps.account)
        for name, value in result.as_dict().items():
            print(f"{name}={value}")
        return 1 if result.error else 0
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scout.jobs.mail_alerts", description="Alert parser commands of the worker."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Show the state of the alert parser and the row counts. No key is shown.")
    sub.add_parser("run-once", help="Run one alert parser pass now and print the counts.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_command(args.cmd))


if __name__ == "__main__":
    sys.exit(main())
