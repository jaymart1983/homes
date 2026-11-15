"""The queue job of the mail ingest (work package M3, design subsystem-mail.md section 5.2).

Parts:
1. Settings of the job from the worker environment. The job is off until SCOUT_MAIL_INGEST is "on".
2. The queue task scout:mail.ingest on the queue "mail". The worker has one slot for this queue only,
   so a long listing job never delays the mail.
3. The timer: the worker queues one job each 30 seconds. The queueing lock keeps at most one waiting job.
   The task lock and the advisory lock of scout.mail.ingest keep at most one active run.
4. Owner commands: python -m scout.jobs.mail setup | status | run-once [--retry-held].
5. The watch step (MailWatch). The maintenance loop of the worker calls it each minute. It does not use
   the mail task. It writes the alert mail.ingest_stalled when SCOUT_MAIL_INGEST is on and the job is off
   because of a bad setting, or when no run read the complete R2 list for more than 1 hour.

The worker reads R2 through scout.egress (provider r2-mail-inbound). It reaches Stalwart on the internal
network mail-ingest through scout.egress.mail_smtp and scout.egress.mail_jmap.
No log line and no command output holds a key.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

import procrastinate
from procrastinate.exceptions import AlreadyEnqueued
from psycopg_pool import AsyncConnectionPool

from scout.egress.mail_jmap import JmapTransport, MailJmapError
from scout.egress.mail_smtp import (
    DEFAULT_EHLO_NAME,
    DEFAULT_HOST,
    DEFAULT_PORT,
    SmtpDelivery,
    SmtpEndpointRefused,
)
from scout.ingest.gate import EgressClient
from scout.jobs.config import WorkerConfigError, _read, load_worker_settings
from scout.mail.accounts import SLOTS
from scout.mail.ingest import (
    DEFAULT_ALERTS_ADDRESS,
    STALLED_AFTER,
    IngestConfig,
    JmapMailbox,
    Mailbox,
    Smtp,
    notify_stalled,
    run_ingest,
    utcnow,
)
from scout.mail.jmap import JmapAccount, JmapClient
from scout.mail.r2 import PROVIDER_KEY, ObjectStore, R2ConfigError, R2Store, r2_host

log = logging.getLogger("scout.mail.job")

MAIL_QUEUE = "mail"
TASK_NAME = "mail.ingest"
TASK = f"scout:{TASK_NAME}"
LOCK = "mail.ingest"
MAIL_DEPS_KEY = "scout_mail"
POOL_KEY = "scout_deps"  # Keep it equal to scout.jobs.tasks.DEPS_KEY.
INTERVAL_S = 30.0
# The timer removes finished mail jobs that are older than this. A job runs each 30 seconds.
OLD_MAIL_JOBS_HOURS = 2
OLD_MAIL_JOBS_EVERY_S = 3600.0
DEFAULT_BUCKET = "scout-mail-inbound"
# The JMAP listener of Stalwart on the network mail-ingest (scout/ops/mail/stalwart/README.md).
DEFAULT_JMAP_URL = "http://172.30.240.18:8080/jmap/"

ENV_KEYS = (
    "SCOUT_MAIL_INGEST",
    "SCOUT_MAIL_R2_ACCOUNT_ID",
    "SCOUT_MAIL_R2_BUCKET",
    "SCOUT_MAIL_R2_ACCESS_KEY_ID",
    "SCOUT_MAIL_R2_SECRET_ACCESS_KEY",
    "SCOUT_MAIL_SMTP_HOST",
    "SCOUT_MAIL_SMTP_PORT",
    "SCOUT_MAIL_EHLO_NAME",
    "SCOUT_MAIL_INGEST_JMAP_URL",
    "SCOUT_MAIL_ALERTS_ADDRESS",
    *(f"MAIL_JMAP_KEY_{slot.upper()}" for slot in SLOTS),
    *(f"MAIL_JMAP_ACCOUNT_{slot.upper()}" for slot in SLOTS),
)


class MailConfigError(RuntimeError):
    """A setting of the mail ingest job is missing or not valid. The text names variables, never values."""


@dataclass(frozen=True)
class MailIngestSettings:
    """Validated settings of the job. The repr shows no key."""

    account_id: str
    access_key_id: str = field(repr=False)
    secret_access_key: str = field(repr=False)
    accounts: Mapping[str, JmapAccount] = field(repr=False)
    bucket: str = DEFAULT_BUCKET
    smtp_host: str = DEFAULT_HOST
    smtp_port: int = DEFAULT_PORT
    ehlo_name: str = DEFAULT_EHLO_NAME
    jmap_url: str = DEFAULT_JMAP_URL
    alerts_address: str = DEFAULT_ALERTS_ADDRESS


OFF_WORDS = ("off", "0", "false", "no")


def ingest_wanted(env: Mapping[str, str] | None = None) -> bool:
    """Return True when SCOUT_MAIL_INGEST is not off. A value that is not valid also gives True.

    The watch step uses the result. True means: the owner wants the mail ingest, so a job that does not
    run needs an alert.
    """
    env = os.environ if env is None else env
    try:
        switch = (_read(env, "SCOUT_MAIL_INGEST") or "off").lower()
    except WorkerConfigError:
        return True
    return switch not in OFF_WORDS


def load_mail_settings(env: Mapping[str, str] | None = None) -> MailIngestSettings | None:
    """Return the settings, or None when the job is off. Raise MailConfigError when a value is bad."""
    env = os.environ if env is None else env
    try:
        switch = (_read(env, "SCOUT_MAIL_INGEST") or "off").lower()
        if switch in OFF_WORDS:
            return None
        if switch not in ("on", "1", "true", "yes"):
            raise MailConfigError("SCOUT_MAIL_INGEST must be on or off.")
        required = (
            "SCOUT_MAIL_R2_ACCOUNT_ID",
            "SCOUT_MAIL_R2_ACCESS_KEY_ID",
            "SCOUT_MAIL_R2_SECRET_ACCESS_KEY",
            *(f"MAIL_JMAP_KEY_{slot.upper()}" for slot in SLOTS),
            *(f"MAIL_JMAP_ACCOUNT_{slot.upper()}" for slot in SLOTS),
        )
        values = {name: _read(env, name) for name in ENV_KEYS}
    except WorkerConfigError as exc:
        raise MailConfigError(str(exc)) from None
    missing = [name for name in required if not values[name]]
    if missing:
        raise MailConfigError(
            "SCOUT_MAIL_INGEST is on, but these settings are missing: " + ", ".join(missing) + "."
        )
    try:
        port = int(values["SCOUT_MAIL_SMTP_PORT"] or DEFAULT_PORT)
    except ValueError:
        raise MailConfigError("SCOUT_MAIL_SMTP_PORT must be a number.") from None
    try:
        accounts = {
            slot: JmapAccount(
                account_id=values[f"MAIL_JMAP_ACCOUNT_{slot.upper()}"] or "",
                key=values[f"MAIL_JMAP_KEY_{slot.upper()}"] or "",
                slot=slot,
            )
            for slot in SLOTS
        }
    except ValueError:
        raise MailConfigError("A MAIL_JMAP_ACCOUNT_ value is not a valid JMAP account ID.") from None
    return MailIngestSettings(
        account_id=values["SCOUT_MAIL_R2_ACCOUNT_ID"] or "",
        access_key_id=values["SCOUT_MAIL_R2_ACCESS_KEY_ID"] or "",
        secret_access_key=values["SCOUT_MAIL_R2_SECRET_ACCESS_KEY"] or "",
        accounts=accounts,
        bucket=values["SCOUT_MAIL_R2_BUCKET"] or DEFAULT_BUCKET,
        smtp_host=values["SCOUT_MAIL_SMTP_HOST"] or DEFAULT_HOST,
        smtp_port=port,
        ehlo_name=values["SCOUT_MAIL_EHLO_NAME"] or DEFAULT_EHLO_NAME,
        jmap_url=values["SCOUT_MAIL_INGEST_JMAP_URL"] or DEFAULT_JMAP_URL,
        alerts_address=values["SCOUT_MAIL_ALERTS_ADDRESS"] or DEFAULT_ALERTS_ADDRESS,
    )


@dataclass(frozen=True)
class MailIngestDeps:
    """The objects of one ingest run. The worker gives them to the task. Tests give fakes."""

    store: ObjectStore
    smtp: Smtp
    mailbox: Mailbox
    config: IngestConfig = field(default_factory=IngestConfig)


def build_deps(settings: MailIngestSettings, egress: EgressClient) -> MailIngestDeps:
    """Build the store, the SMTP delivery and the mailbox from the settings."""
    try:
        store = R2Store(
            egress,
            account_id=settings.account_id,
            bucket=settings.bucket,
            access_key_id=settings.access_key_id,
            secret_access_key=settings.secret_access_key,
        )
        smtp = SmtpDelivery(settings.smtp_host, settings.smtp_port, ehlo_name=settings.ehlo_name)
        mailbox = JmapMailbox(JmapClient(JmapTransport(settings.jmap_url)), settings.accounts)
    except (R2ConfigError, SmtpEndpointRefused, MailJmapError) as exc:
        raise MailConfigError(str(exc)) from None
    return MailIngestDeps(store, smtp, mailbox, IngestConfig(alerts_address=settings.alerts_address))


def load_deps(egress: EgressClient | None, env: Mapping[str, str] | None = None) -> MailIngestDeps | None:
    """Return the run objects from the environment. Return None when the job is off or not valid.

    A bad setting writes one error line. The worker then runs with no mail ingest. Its other jobs run.
    """
    try:
        settings = load_mail_settings(env)
        if settings is None:
            return None
        if egress is None:
            raise MailConfigError("The worker has no egress client.")
        return build_deps(settings, egress)
    except MailConfigError as exc:
        log.error("The mail ingest job is off, because its settings are not valid: %s", exc)
        return None


# Queue task -----------------------------------------------------------------------------------------


async def mail_ingest(context: procrastinate.JobContext) -> dict[str, Any]:
    """Run one ingest pass. The task does nothing when the worker has no mail settings."""
    extra = context.additional_context or {}
    deps = extra.get(MAIL_DEPS_KEY)
    worker = extra.get(POOL_KEY)
    pool = getattr(worker, "pool", None)
    if not isinstance(deps, MailIngestDeps) or pool is None:
        return {"skipped": "The mail ingest job is off in this worker."}
    result = await run_ingest(pool, deps.store, deps.smtp, deps.mailbox, config=deps.config)
    return result.as_dict()


def build_blueprint() -> procrastinate.Blueprint:
    """Return a new blueprint with the mail task. No retry: the timer starts a new job after 30 seconds."""
    bp = procrastinate.Blueprint()
    bp.task(name=TASK_NAME, pass_context=True, queue=MAIL_QUEUE, lock=LOCK, queueing_lock=LOCK)(mail_ingest)
    # Work package M9: the alert parser task on the same queue. It is off until SCOUT_MAIL_ALERT_PARSER is on.
    from scout.jobs.mail_alerts import register as register_alert_task

    register_alert_task(bp)
    return bp


async def defer_mail_ingest(app: procrastinate.App) -> int | None:
    """Queue one ingest job. Return None when a job waits in the queue already."""
    task = app.configure_task(TASK, queue=MAIL_QUEUE, lock=LOCK, queueing_lock=LOCK)
    try:
        return await task.defer_async()
    except AlreadyEnqueued:
        return None


async def mail_timer(app: procrastinate.App, *, interval_s: float = INTERVAL_S) -> None:
    """Queue one ingest job each interval, until the task is cancelled."""
    last_clean = 0.0
    next_at = time.monotonic()
    while True:
        try:
            await defer_mail_ingest(app)
            # Work package M9: queue the alert parser each 5 minutes, when it is on.
            from scout.jobs.mail_alerts import timer_step as alert_timer_step

            await alert_timer_step(app)
            if time.monotonic() - last_clean > OLD_MAIL_JOBS_EVERY_S:
                last_clean = time.monotonic()
                await app.job_manager.delete_old_jobs(
                    nb_hours=OLD_MAIL_JOBS_HOURS, queue=MAIL_QUEUE, include_failed=True
                )
        except Exception:  # noqa: BLE001 - one failed step must not stop the timer.
            log.exception("The mail timer step failed. The timer tries again at the next interval.")
        next_at = max(next_at + interval_s, time.monotonic())
        await asyncio.sleep(max(0.0, next_at - time.monotonic()))


# Watch step -----------------------------------------------------------------------------------------

WATCH_OFF_TITLE = "The mail ingest job does not run"
WATCH_OFF_BODY = (
    "SCOUT_MAIL_INGEST is on, but a setting of the job is not valid. New mail waits in R2. "
    "R2 deletes a message after 30 days. Read the worker log. Then correct worker.env "
    "(scout/ops/runbooks/mail-ingest.md, section 3)."
)
WATCH_STALLED_TITLE = "The mail ingest job did not list R2 for more than 1 hour"
WATCH_STALLED_BODY = (
    "New mail waits in R2. R2 deletes a message after 30 days. Run python -m scout.jobs.mail status. "
    "Check the global pause, the provider r2-mail-inbound and the worker log."
)


class MailWatch:
    """The check that the mail ingest runs. The maintenance loop of the worker calls it each minute.

    The check does not use the mail task, the mail queue or the mail timer. Thus it also finds a job
    that never starts, a run that always stops at the advisory lock and a job that never listed R2.
    It writes the alert mail.ingest_stalled one time each day at most (ops.notification).

    config_ok: False when SCOUT_MAIL_INGEST is on and load_deps() returned None.
    """

    def __init__(self, *, config_ok: bool, now: Callable[[], datetime] = utcnow) -> None:
        self.config_ok = config_ok
        self._now = now
        self.started_at = now()

    async def __call__(self, pool: AsyncConnectionPool) -> bool:
        """Run one check. Return True when the job is stalled."""
        now = self._now()
        async with pool.connection() as conn:
            if not self.config_ok:
                await notify_stalled(conn, now, WATCH_OFF_TITLE, WATCH_OFF_BODY)
                return True
            # A new worker gets 1 hour for the first complete list. This prevents an alert at each start.
            if now - self.started_at <= STALLED_AFTER:
                return False
            cur = await conn.execute("SELECT last_list_ok_at FROM ops.mail_ingest_state")
            row = await cur.fetchone()
            last_ok = row[0] if row else None
            if last_ok is not None and now - last_ok <= STALLED_AFTER:
                return False
            await notify_stalled(conn, now, WATCH_STALLED_TITLE, WATCH_STALLED_BODY)
            return True


# Owner commands -------------------------------------------------------------------------------------


async def _setup(pool: AsyncConnectionPool, settings: MailIngestSettings) -> str:
    host = r2_host(settings.account_id)
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            UPDATE jobs.provider
               SET hosts = ARRAY[%s], path_prefixes = ARRAY[%s], enabled = true, updated_at = now()
             WHERE key = %s
            """,
            (host, f"/{settings.bucket}", PROVIDER_KEY),
        )
        if cur.rowcount != 1:
            raise MailConfigError(
                f"The provider row {PROVIDER_KEY} does not exist. Apply migration 0740_m3_mail_ingest.sql."
            )
    return (
        f"The provider {PROVIDER_KEY} is on. Host: <account id>.r2.cloudflarestorage.com. "
        f"Bucket: {settings.bucket}."
    )


async def _status(pool: AsyncConnectionPool) -> list[str]:
    lines = []
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT enabled, cardinality(hosts), paused_until FROM jobs.provider WHERE key = %s",
            (PROVIDER_KEY,),
        )
        row = await cur.fetchone()
        if row is None:
            lines.append(f"provider {PROVIDER_KEY}: MISSING")
        else:
            lines.append(
                f"provider {PROVIDER_KEY}: enabled={row[0]} hosts={row[1]} paused_until={row[2] or '-'}"
            )
        cur = await conn.execute(
            "SELECT last_run_at, last_list_ok_at, objects_listed, last_error FROM ops.mail_ingest_state"
        )
        row = await cur.fetchone()
        if row is not None:
            lines.append(
                f"last_run_at={row[0] or '-'} last_list_ok_at={row[1] or '-'} "
                f"objects_listed={row[2] if row[2] is not None else '-'} last_error={row[3] or '-'}"
            )
        cur = await conn.execute(
            "SELECT status, count(*) FROM ops.mail_ingest GROUP BY status ORDER BY status"
        )
        counts = await cur.fetchall()
        lines.append("messages: " + (", ".join(f"{s}={n}" for s, n in counts) or "none"))
        cur = await conn.execute("SELECT count(*) FROM ops.mail_alert_sender")
        row = await cur.fetchone()
        lines.append(f"alert sender domains: {row[0] if row else 0}")
    return lines


async def _command(cmd: str, *, retry_held: bool = False) -> int:
    from scout.jobs.run_budget import budgeted_worker_egress

    try:
        worker = load_worker_settings()
        settings = load_mail_settings()
    except (WorkerConfigError, MailConfigError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    pool = AsyncConnectionPool(
        worker.conninfo("scout-mail-cli"), min_size=1, max_size=3, kwargs={"autocommit": True}, open=False
    )
    await pool.open(wait=True, timeout=30)
    try:
        if cmd == "status":
            print(f"SCOUT_MAIL_INGEST: {'on' if settings else 'off'}")
            for line in await _status(pool):
                print(line)
            return 0
        if settings is None:
            print("Error: SCOUT_MAIL_INGEST is off. Set it to on in worker.env first.", file=sys.stderr)
            return 2
        if cmd == "setup":
            print(await _setup(pool, settings))
            return 0
        egress = budgeted_worker_egress(pool)
        try:
            deps = build_deps(settings, egress)
            config = deps.config
            if retry_held:
                # The owner corrected the cause of a failed Held import. Do not wait for the hourly attempt.
                config = replace(config, held_retry_s=0.0)
            result = await run_ingest(pool, deps.store, deps.smtp, deps.mailbox, config=config)
        finally:
            await egress.aclose()
        for name, value in result.as_dict().items():
            print(f"{name}={value}")
        return 1 if result.error else 0
    except MailConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scout.jobs.mail", description="Mail ingest commands of the worker."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", help="Write the R2 host into the provider row and turn the provider on.")
    sub.add_parser("status", help="Show the state of the ingest job. The command shows no key.")
    once = sub.add_parser("run-once", help="Run one ingest pass now and print the counts.")
    once.add_argument(
        "--retry-held",
        action="store_true",
        help="Try the Held import of each held_failed message now. Do not wait for the hourly attempt.",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_command(args.cmd, retry_held=getattr(args, "retry_held", False)))


if __name__ == "__main__":
    sys.exit(main())
