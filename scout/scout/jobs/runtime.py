"""The worker process (PLAN.md section 3.1, compose service "worker", command "python -m scout.worker").

The process runs these parts at the same time:
1. A Procrastinate worker on the queue "interactive" with concurrency 1. This is the reserved slot.
   A long job never runs there, because long jobs use the queue "default".
2. A Procrastinate worker on the queue "default" with DEFAULT_CONCURRENCY slots.
3. A maintenance loop each minute: heartbeat row, recovery, scheduler tick, agent queue tick (AG-6),
   journal tick (JRN-01), key state (L12: each hour, the state of the RealtyAPI key file for the Jobs page),
   alert step (L8: the push of alerts, and each hour the ledger checks E-5 and E-6), push rules (CH-10),
   push step (MOB-01), one time each day the iPhone build age (MOB-02: a system alert at day 60, 80 and 90
   of the build), one time each day the removal of old finished queue jobs, and last the photo keep step
   (L10b). The first step runs before the queues start. It does not include the push step and the photo
   keep step.
4. Only when the mail ingest is on (work package M3, scout.jobs.mail): a Procrastinate worker on the queue
   "mail" with one slot, and a timer that queues one ingest job each 30 seconds.
   When SCOUT_MAIL_INGEST is on, the maintenance loop also runs the mail watch step. That step writes an
   alert when the mail ingest does not run or does not list R2 for 1 hour. It does not use the mail task.

SIGTERM and SIGINT start a graceful stop. Running jobs get SHUTDOWN_GRACE_S seconds. Then the worker
cancels them. A cancelled run ends with outcome "error". It keeps its raw records and no canonical row.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import logging
import signal
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from functools import partial

import procrastinate
from procrastinate.worker import Worker
from psycopg_pool import AsyncConnectionPool

from scout.core.chat.cloud_jobs import cards_tick
from scout.ingest.connector import QUEUE_DEFAULT, QUEUE_INTERACTIVE
from scout.ingest.gate import EgressClient
from scout.jobs.agents_fire import agents_tick
from scout.jobs.alerts import AlertTick
from scout.jobs.build_reminder import BuildReminderTick
from scout.jobs.config import WorkerConfigError, load_worker_settings
from scout.jobs.extensions import extension_ticks
from scout.jobs.heartbeat import HEARTBEAT_INTERVAL_S, WorkerIdentity, write_heartbeat
from scout.jobs.journal import journal_tick
from scout.jobs.key_state import KeyStateTick
from scout.jobs.mail import INTERVAL_S as MAIL_INTERVAL_S
from scout.jobs.mail import (
    MAIL_DEPS_KEY,
    MAIL_QUEUE,
    MailIngestDeps,
    MailWatch,
    ingest_wanted,
    load_deps,
    mail_timer,
)
from scout.jobs.photo_keep import keep_tick
from scout.jobs.push import PushTick
from scout.jobs.push_rules import rules_tick as push_rules_tick
from scout.jobs.queue import BlueprintFactory, make_app
from scout.jobs.recovery import STALLED_AFTER_S, recover
from scout.jobs.run_budget import budgeted_worker_egress
from scout.jobs.scheduler import schedule_tick
from scout.jobs.tasks import DEPS_KEY, WorkerDeps
from scout.mail.listener import MailListener, load_listener

log = logging.getLogger("scout.worker")

DEFAULT_CONCURRENCY = 2
INTERACTIVE_CONCURRENCY = 1
# Compose gives the worker 60 s to stop (stop_grace_period). The jobs get 45 s of that time.
SHUTDOWN_GRACE_S = 45.0
# NOTIFY starts a job at once. The poll is the fallback when a notification is lost.
FETCH_POLL_S = 1.0
OLD_JOBS_HOURS = 30 * 24
OLD_JOBS_EVERY_S = 24 * 3600.0

# Modules that register connectors and schedule kinds. Each connector package adds its module here.
CONNECTOR_MODULES: tuple[str, ...] = (
    # Work package L9b: the listing jobs (search refresh, details, OpenAPI watch).
    "scout.jobs.listings",
    # OPT-HEAT: Census ACS demographics for areas. The provider row stays disabled after install.
    "scout.connectors.census_acs",
    # OPT-LAYERS: crime, air quality, weather, Google place IDs and Utah DABS.
    # Each provider is off after install.
    "scout.connectors.optional",
    # CMP-01: market files (Realtor.com, Redfin disabled) and the Scout listing statistics.
    "scout.connectors.market_files",
    # Z-01: Zillow daily sweep and the first-pull import. The provider row stays disabled after install.
    "scout.connectors.zillow",
    "scout.connectors.osm_places",  # PLC-02
    "scout.connectors.overture_places",  # PLC-01
    "scout.connectors.ref_layers_utah",  # REF-01
    "scout.connectors.ref_layers_idaho",  # PC-5
    "scout.jobs.hazard_flags",  # PC-5
    "scout.connectors.news_rss",  # NEWS-01
    "scout.connectors.ticketmaster",  # EVT-01
    "scout.connectors.nowplayingutah",  # EVT-01
    "scout.connectors.events_maintain",  # EVT-01
    "scout.connectors.parcel_points",  # AI-9
    "scout.jobs.cluster_recompute",  # AI-11a
    "scout.connectors.realtyapi_floodinfo",  # PC-7
    "scout.jobs.insurance_estimate",  # PC-7
    "scout.jobs.db_backup",  # DB-BACKUP: the database backup (off until the admin turns it on).
)


@dataclass
class RuntimeOptions:
    """Settings of one worker process. Tests use short intervals."""

    default_concurrency: int = DEFAULT_CONCURRENCY
    heartbeat_interval_s: float = HEARTBEAT_INTERVAL_S
    stalled_after_s: float = STALLED_AFTER_S
    shutdown_grace_s: float = SHUTDOWN_GRACE_S
    fetch_poll_s: float = FETCH_POLL_S
    run_scheduler: bool = True
    # Work package L8: queue the push of new alerts, and each hour run the ledger checks E-5 and E-6.
    run_alerts: bool = True
    # Work package L12: write the state of the RealtyAPI key file to jobs.provider at start and each hour.
    run_key_state: bool = True
    # Work package MOB-02: one time each day, write a system alert when the iPhone build is 60 days old.
    run_build_reminder: bool = True
    # Work package MOB-01: queue and send Web Push messages for saved searches in each maintenance step.
    run_push: bool = True
    # Work package L10b: R2 copies of kept photos. The step runs last and ends after 40 s at most.
    run_photo_keep: bool = True
    # Work package M3: the mail ingest job on its own queue "mail" with one slot, each 30 s.
    # It runs only when SCOUT_MAIL_INGEST is on (scout.jobs.mail). Tests give mail_ingest directly.
    run_mail_ingest: bool = True
    mail_ingest: MailIngestDeps | None = None
    mail_interval_s: float = MAIL_INTERVAL_S
    # Work package M8a: the mail push listener. It runs only when SCOUT_MAIL_LISTENER is on
    # (scout.mail.listener). Tests give mail_listener directly.
    run_mail_listener: bool = True
    mail_listener: MailListener | None = None
    blueprints: Sequence[BlueprintFactory] = ()
    connector_modules: Iterable[str] = field(default_factory=lambda: CONNECTOR_MODULES)


class WorkerRuntime:
    """One worker process: two queue workers and the maintenance loop."""

    def __init__(
        self,
        conninfo: str,
        *,
        egress: EgressClient | None = None,
        options: RuntimeOptions | None = None,
        egress_factory: Callable[[AsyncConnectionPool], EgressClient] | None = None,
    ):
        self.conninfo = conninfo
        self.egress = egress
        # Work package L3: the factory builds the egress client on the pool of the worker.
        self.egress_factory = egress_factory
        self._own_egress = False
        self.options = options or RuntimeOptions()
        self.ident = WorkerIdentity()
        self.ready = asyncio.Event()
        self.pool: AsyncConnectionPool | None = None
        self.app: procrastinate.App | None = None
        self._last_old_jobs = 0.0
        self._push: PushTick | None = None
        self._alerts = AlertTick()
        self._key_state = KeyStateTick()
        self._build_reminder = BuildReminderTick()
        # Work package M3: set in run() when the mail ingest is wanted.
        self._mail_watch: MailWatch | None = None

    async def _maintenance_step(self, *, initial: bool = False) -> None:
        """Run one maintenance step.

        The initial step runs before the queues start. It skips the push step and the photo keep step.
        These steps send requests and can take up to 40 s. They must not delay the start of the queues.
        """
        pool, app = self.pool, self.app
        assert pool is not None and app is not None
        steps: list[tuple[str, Callable[[], Awaitable[object]]]] = [
            # Recovery runs before the heartbeat, so that the first heartbeat counts no stalled job.
            ("recovery", partial(recover, pool, app, stalled_after_s=self.options.stalled_after_s)),
            ("heartbeat", partial(write_heartbeat, pool, self.ident)),
        ]
        if self.options.run_scheduler:
            steps.append(("scheduler", partial(schedule_tick, pool, app)))
            # AG-6: the repair rules and the fires of the agent queue.
            steps.append(("agents", partial(agents_tick, pool, egress=self.egress)))
            # CH-7: update the job cards of the chat. Write the result message of each done job.
            steps.append(("chat job cards", partial(cards_tick, pool)))
            # JRN-01: queue the Scouting journal from 21:30 local time.
            steps.append(("journal", partial(journal_tick, pool, app)))
        if self.options.run_scheduler and not initial:
            # AIR-PLAN 3.1: the maintenance ticks of the optional extension modules (notify, AiR).
            for tick_name, tick in extension_ticks():
                steps.append((tick_name, partial(tick, pool, app, self.egress)))
        if self.options.run_key_state:
            steps.append(("key state", partial(self._key_state, pool)))
        if self.options.run_build_reminder:
            steps.append(("iPhone build age", partial(self._build_reminder, pool)))
        if self._mail_watch is not None:
            # Before the alert step and the push step, so that a new alert gets its push at once.
            steps.append(("mail watch", partial(self._mail_watch, pool)))
        if self.options.run_alerts:
            # Before the push step, so that the push step sends the new alert messages at once.
            steps.append(("alerts", partial(self._alerts, pool)))
        if self.options.run_push and not initial:
            if self._push is None:
                self._push = PushTick.from_env()
            # CH-10: the push rules of the chat write the push rows. The push step then sends them.
            steps.append(("push rules", partial(push_rules_tick, pool)))
            steps.append(("push", partial(self._push, pool, self.egress)))
        if time.monotonic() - self._last_old_jobs > OLD_JOBS_EVERY_S or self._last_old_jobs == 0.0:
            steps.append(
                (
                    "old jobs",
                    partial(app.job_manager.delete_old_jobs, nb_hours=OLD_JOBS_HOURS, include_failed=True),
                )
            )
            self._last_old_jobs = time.monotonic()
        if self.options.run_photo_keep and not initial:
            steps.append(("photo keep", partial(keep_tick, pool, self.egress)))
        for name, step in steps:
            try:
                await step()
            except Exception:  # noqa: BLE001 - one failed step must not stop the worker.
                log.exception(
                    "The maintenance step %r failed. The worker tries again at the next interval.", name
                )

    async def _send_push_now(self) -> None:
        """Send the due push rows at once (M8a). A new mail notification does not wait for the loop."""
        if self.pool is None:
            return
        if self._push is None:
            self._push = PushTick.from_env()
        # M8b: Web Push, APNs and FCM. Each sender has its own key and provider row.
        await self._push.send(self.pool, self.egress)

    async def _maintenance_loop(self) -> None:
        # A fixed time grid keeps one heartbeat in each interval. A slow step does not move the grid.
        next_at = time.monotonic()
        while True:
            next_at += self.options.heartbeat_interval_s
            await asyncio.sleep(max(0.0, next_at - time.monotonic()))
            await self._maintenance_step()

    def _worker(
        self, name: str, queue: str, concurrency: int, deps: WorkerDeps, mail: MailIngestDeps | None = None
    ) -> Worker:
        assert self.app is not None
        return Worker(
            self.app,
            queues=[queue],
            name=name,
            concurrency=concurrency,
            fetch_job_polling_interval=self.options.fetch_poll_s,
            shutdown_graceful_timeout=self.options.shutdown_grace_s,
            additional_context={DEPS_KEY: deps} if mail is None else {DEPS_KEY: deps, MAIL_DEPS_KEY: mail},
            install_signal_handlers=False,
        )

    async def run(self, stop: asyncio.Event) -> None:
        """Run until stop is set or a part fails. Then stop the parts in order."""
        for module in self.options.connector_modules:
            importlib.import_module(module)
        self.pool = AsyncConnectionPool(
            self.conninfo,
            min_size=1,
            max_size=self.options.default_concurrency + INTERACTIVE_CONCURRENCY + 4,
            kwargs={"autocommit": True},
            open=False,
            name="scout-worker",
        )
        await self.pool.open(wait=True, timeout=60)
        if self.egress is None and self.egress_factory is not None:
            self.egress = self.egress_factory(self.pool)
            self._own_egress = True
        self.app = make_app(self.conninfo, blueprints=self.options.blueprints)
        try:
            async with self.app.open_async():
                deps = WorkerDeps(pool=self.pool, egress=self.egress)
                workers = [
                    self._worker("interactive", QUEUE_INTERACTIVE, INTERACTIVE_CONCURRENCY, deps),
                    self._worker("default", QUEUE_DEFAULT, self.options.default_concurrency, deps),
                ]
                # Work package M3: one more queue worker and a timer, only when the mail ingest is on.
                mail = self.options.mail_ingest
                mail_wanted = mail is not None
                if mail is None and self.options.run_mail_ingest:
                    mail_wanted = ingest_wanted()
                    mail = load_deps(self.egress)
                if mail_wanted:
                    # The watch step writes an alert when the switch is on and the job does not run.
                    self._mail_watch = MailWatch(config_ok=mail is not None)
                if mail is not None:
                    workers.append(self._worker("mail", MAIL_QUEUE, 1, deps, mail))
                # The first maintenance step runs before the queues start: recovery, heartbeat, scheduler.
                # It skips the push step and the photo keep step. The maintenance loop runs them later.
                await self._maintenance_step(initial=True)
                tasks = [asyncio.create_task(w.run(), name=f"queue {w.worker_name}") for w in workers]
                maintenance = asyncio.create_task(self._maintenance_loop(), name="maintenance")
                stopper = asyncio.create_task(stop.wait(), name="stop")
                timers = [maintenance]
                if mail is not None:
                    timers.append(
                        asyncio.create_task(
                            mail_timer(self.app, interval_s=self.options.mail_interval_s), name="mail timer"
                        )
                    )
                    log.info("The mail ingest job is on: queue %s with 1 slot.", MAIL_QUEUE)
                # Work package M8a: one task holds the JMAP event streams of the personal mail accounts.
                listener = self.options.mail_listener
                if listener is None and self.options.run_mail_listener:
                    listener = await load_listener(self.pool, self._send_push_now)
                if listener is not None:
                    timers.append(asyncio.create_task(listener.run(), name="mail listener"))
                log.info(
                    "The worker %s started: queue %s with %s slot, queue %s with %s slots.",
                    self.ident.instance,
                    QUEUE_INTERACTIVE,
                    INTERACTIVE_CONCURRENCY,
                    QUEUE_DEFAULT,
                    self.options.default_concurrency,
                )
                self.ready.set()
                done, _ = await asyncio.wait([*tasks, *timers, stopper], return_when=asyncio.FIRST_COMPLETED)
                failed = [t for t in done if t is not stopper and not t.cancelled() and t.exception()]
                for t in failed:
                    log.error("The part %s of the worker stopped: %r", t.get_name(), t.exception())
                log.info(
                    "The worker %s stops. Running jobs get %s s.",
                    self.ident.instance,
                    self.options.shutdown_grace_s,
                )
                for w in workers:
                    w.stop()
                await asyncio.gather(*tasks, return_exceptions=True)
                for t in (*timers, stopper):
                    t.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await t
                if failed:
                    raise RuntimeError("A part of the worker failed. Read the log lines above.")
        finally:
            aclose = getattr(self.egress, "aclose", None)
            if self._own_egress and aclose is not None:
                await aclose()
                self.egress, self._own_egress = None, False
            await self.pool.close()
            log.info("The worker %s stopped.", self.ident.instance)


async def _amain() -> int:
    try:
        settings = load_worker_settings()
    except WorkerConfigError as exc:
        log.error("%s", exc)
        return 2
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    # Work package L3: the egress client of the worker container (scout.egress.http).
    # Work package L9b: each run gets the budget of scout.egress.budget first (scout.jobs.run_budget).
    runtime = WorkerRuntime(settings.conninfo(), egress_factory=budgeted_worker_egress)
    await runtime.run(stop)
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_amain())
