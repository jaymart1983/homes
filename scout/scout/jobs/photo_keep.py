"""Keep job: R2 copies of kept photos through the photo Worker (PLAN.md row L10b).

Sources: research/photo-strategy.md 8.1 with fix 1, OWNER-DECISIONS.md (Architecture, photo filter set).

What the job does:
1. The worker runs keep_loop() as its own task "photo keep", beside the queues and the maintenance loop.
   The loop runs one pass (keep_tick()) after the other. It waits IDLE_S seconds when no photo is due.
2. A pass reads the next BATCH_LIMIT photos that the app keeps and that have no R2 copy yet
   (table ops.photo_keep). The app keeps a favorite (a thumb up), a core.candidate row and the photo
   filter set of the setting photos.keep. The rules are in scout.api.photos (keep_reason_sql).
   Favorites go first, then candidates, then the set.
3. For each photo the pass sends one HEAD request with a signed "keep" URL to img.scoutguide.net.
   The request goes through scout.egress with the provider img-proxy-keep (class photo).
   The Worker reads R2, then its cache, then the image host, and writes the image to R2.
   The home IP address thus contacts Cloudflare only. It never contacts the image host.
   HEAD gives no image body, so the home line downloads no photo.
4. The answer header X-Scout-Kept tells the result. The pass writes one ops.photo_keep row for each photo.
   A new pass starts from the first photo with no row. Thus a stop or a restart resumes at the next photo.

Pace and stops:
- photos.keep "concurrency" workers (default 3, ceiling 6) send requests at the same time. One Worker
  answer takes 1 to 3 s, because the Worker downloads the image and writes R2.
- One pacer is shared by all workers. Its rate is the total: photos.keep "rate_per_second" (default 2
  each second, ceiling 5 each second), with a random extra wait of up to 25 percent. The egress gap of
  img-proxy-keep (min_gap_ms) also applies between request starts.
- Each 403 or 429 halves the shared rate. After 50 good answers in sequence the rate doubles again, up
  to the setting.
- A 503 with X-Scout-Origin "paused" means that the block breaker of the Worker is open. Each worker
  stops. Requests in flight end. The job stops for the Retry-After time (1 hour at most). Then it
  resumes at the next photo.
- The job sends nothing when the global pause is on or the provider img-proxy-keep is off or paused.
  The provider is off after install. The owner turns it on with scout/ops/runbooks/photo-keep.md.
- A 403 with no X-Scout-Cache header is a refusal of the Worker (wrong key or bad URL). The job stops
  for 1 hour.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from scout.api import photos
from scout.egress.allowlist import EgressDenied
from scout.ingest.gate import EgressClient
from scout.ingest.provider_state import SendRefused, check_can_send

log = logging.getLogger("scout.photo_keep")

PROVIDER_KEY = "img-proxy-keep"
# Name of the task of the keep loop in the worker process.
TASK_NAME = "photo keep"
# Photos that one pass reads from the database. At 2 each second, one pass takes about 2 minutes.
# A new favorite thus goes first after 2 minutes at most.
BATCH_LIMIT = 250
# Wait of the loop when no photo is due, a switch is off or a pass failed.
IDLE_S = 60.0
# Random extra wait of up to 25 percent of the interval.
JITTER = 0.25
# Slowest pace after many halvings: 1 request each 60 s.
MIN_RATE = 1.0 / 60.0
# Good answers in sequence before the rate doubles again.
RECOVER_AFTER = 50
# Longest pause after a 503 from the open block breaker of the Worker.
MAX_PAUSE = timedelta(hours=1)
# Wait after a refusal of the Worker (wrong key or bad URL) before the next tick tries again.
REFUSED_PAUSE = timedelta(hours=1)
KEPT_HEADER = "x-scout-kept"
CACHE_HEADER = "x-scout-cache"
ORIGIN_HEADER = "x-scout-origin"


def utcnow() -> datetime:
    return datetime.now(UTC)


# Pace -----------------------------------------------------------------------------------------------


@dataclass
class Pacer:
    """The shared pace of the keep requests of all workers. Each 403 or 429 halves the rate.

    rate is the total rate. Each worker calls reserve() before a request. reserve() gives the start time
    of the request and moves the next free start time one interval later. The workers thus start one
    request each interval together, not one each interval each.
    """

    max_rate: float = photos.DEFAULT_KEEP_RATE
    rate: float = photos.DEFAULT_KEEP_RATE
    good: int = 0
    # True after a halving, until the rate is at the setting again.
    slowed: bool = False
    # Next free start time (clock seconds). None: the next request can start at once.
    next_at: float | None = None

    def interval(self) -> float:
        return 1.0 / self.rate

    def set_max(self, max_rate: float) -> None:
        """Apply the setting. A pacer that is not slowed down goes to the new rate at once."""
        self.max_rate = min(max(max_rate, MIN_RATE), photos.MAX_KEEP_RATE)
        self.rate = min(self.rate, self.max_rate) if self.slowed else self.max_rate

    def reserve(self, now: float, rand: float) -> float:
        """Reserve the start time of one request. rand (0 to 1) gives the random extra wait."""
        start = now if self.next_at is None else max(now, self.next_at)
        self.next_at = start + self.interval() * (1.0 + JITTER * rand)
        return start

    def slow_down(self, now: float | None = None) -> None:
        self.rate = max(MIN_RATE, self.rate / 2.0)
        self.good = 0
        self.slowed = True
        if now is not None:
            # The next start of each worker waits at least the new interval.
            self.next_at = max(self.next_at or now, now + self.interval())

    def success(self) -> None:
        self.good += 1
        if self.good >= RECOVER_AFTER and self.rate < self.max_rate:
            self.rate = min(self.max_rate, self.rate * 2.0)
            self.good = 0
        if self.rate >= self.max_rate:
            self.slowed = False


@dataclass
class KeepState:
    """State of the keep job in one worker process."""

    pacer: Pacer = field(default_factory=Pacer)
    paused_until: datetime | None = None
    config: photos.ProxyConfig | None = None
    warned: set[str] = field(default_factory=set)

    def warn_once(self, key: str, message: str, *args: object) -> None:
        if key not in self.warned:
            self.warned.add(key)
            log.error(message, *args)


DEFAULT_STATE = KeepState()


# Answers --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    """What one Worker answer means for the photo and for the job.

    state: kept, missing, failed, or None (no row change).
    slow: halve the rate. pause_s: stop the job for this time. stop: end the tick with this reason.
    """

    state: str | None
    slow: bool = False
    pause_s: float | None = None
    stop: str | None = None


def _header(headers: Mapping[str, str], name: str) -> str | None:
    for key, value in headers.items():
        if key.lower() == name:
            return value.strip()
    return None


def _retry_after(headers: Mapping[str, str]) -> float:
    text = _header(headers, "retry-after") or ""
    try:
        value = float(text)
    except ValueError:
        value = MAX_PAUSE.total_seconds()
    return min(max(value, 1.0), MAX_PAUSE.total_seconds())


def classify(status: int, headers: Mapping[str, str]) -> Outcome:
    """Return the meaning of one Worker answer to a keep request."""
    kept = _header(headers, KEPT_HEADER)
    cache = _header(headers, CACHE_HEADER)
    origin = _header(headers, ORIGIN_HEADER)
    if status == 200:
        if kept in ("stored", "exists"):
            return Outcome("kept")
        if kept == "no_bucket":
            return Outcome(None, stop="no_bucket")
        return Outcome("failed")
    if status == 503 and origin == "paused":
        return Outcome(None, pause_s=_retry_after(headers), stop="breaker_open")
    if status in (403, 404, 410):
        if cache is None:
            # The Worker refused the URL before any fetch: wrong key, expiry or path.
            return Outcome(None, stop="refused")
        return Outcome("missing", slow=status == 403)
    if status == 502 and origin == "429":
        return Outcome("failed", slow=True)
    if status == 429:
        return Outcome("failed", slow=True)
    return Outcome("failed")


# Database -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class KeepItem:
    """One photo size to keep."""

    listing_id: int
    seq: int
    size: str
    url: str
    reason: str


async def pending_items(
    conn: AsyncConnection,
    flt: photos.DetailFilter,
    settings: photos.KeepSettings | None,
    *,
    limit: int = BATCH_LIMIT,
) -> list[KeepItem]:
    """Return the next photos to keep, favorites first. A photo with a current R2 copy is not in the list.

    A photo is due when it has no ops.photo_keep row, when its source URL changed, or when its retry time
    has come.
    """
    with_candidates = await photos.candidate_table_exists(conn)
    sizes = list(settings.filter_sizes) if settings is not None else ["l"]
    query = sql.SQL(
        """
        WITH scope AS (
          SELECT l.id AS listing_id, {reason} AS reason
            FROM core.listing l
           WHERE {detail}
        ), items AS (
          SELECT s.listing_id, s.reason, p.seq, z.size,
                 CASE z.size WHEN 'm' THEN p.url_medium ELSE p.url_large END AS url
            FROM scope s
            JOIN core.listing_photo p
              ON p.listing_id = s.listing_id AND p.gone_at IS NULL AND p.seq < %(max_photos)s
           CROSS JOIN LATERAL unnest(
                 CASE WHEN s.reason = 'filter_set' THEN %(filter_sizes)s::text[] ELSE ARRAY['m', 'l'] END
               ) AS z(size)
           WHERE s.reason IS NOT NULL
        )
        SELECT i.listing_id, i.seq, i.size, i.url, i.reason
          FROM items i
          LEFT JOIN ops.photo_keep k ON k.listing_id = i.listing_id AND k.seq = i.seq AND k.size = i.size
         WHERE i.url IS NOT NULL
           AND (k.listing_id IS NULL
                OR k.url_md5 <> md5(i.url)
                OR (k.state <> 'kept' AND k.next_try_at <= now()))
         ORDER BY array_position(ARRAY['favorite', 'candidate', 'filter_set'], i.reason),
                  i.listing_id, i.seq, i.size
         LIMIT %(limit)s
        """
    ).format(
        reason=photos.keep_reason_sql(settings, with_candidates),
        detail=photos.detail_filter_sql(flt),
    )
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, {"max_photos": photos.MAX_PHOTOS, "filter_sizes": sizes, "limit": limit})
        rows = await cur.fetchall()
    return [KeepItem(**row) for row in rows]


RECORD_SQL = """
INSERT INTO ops.photo_keep AS k
       (listing_id, seq, size, url_md5, reason, state, last_status, attempts, kept_at, next_try_at)
VALUES (%(listing_id)s, %(seq)s, %(size)s, md5(%(url)s), %(reason)s, %(state)s::text, %(status)s,
        CASE WHEN %(state)s::text = 'kept' THEN 0 ELSE 1 END,
        CASE WHEN %(state)s::text = 'kept' THEN now() END,
        CASE %(state)s::text WHEN 'kept' THEN NULL
                             WHEN 'missing' THEN now() + interval '7 days'
                             ELSE now() + interval '1 hour' END)
ON CONFLICT (listing_id, seq, size) DO UPDATE SET
  url_md5 = excluded.url_md5,
  reason = excluded.reason,
  state = excluded.state,
  last_status = excluded.last_status,
  attempts = CASE WHEN excluded.state = 'kept' THEN 0
                  WHEN k.url_md5 = excluded.url_md5 THEN k.attempts + 1
                  ELSE 1 END,
  kept_at = CASE WHEN excluded.state = 'kept' THEN now()
                 WHEN k.url_md5 = excluded.url_md5 THEN k.kept_at END,
  next_try_at = CASE WHEN excluded.state = 'kept' THEN NULL
                     WHEN excluded.state = 'missing' THEN now() + interval '7 days'
                     ELSE now() + least(
                       interval '1 hour' * power(2, least(
                         CASE WHEN k.url_md5 = excluded.url_md5 THEN k.attempts ELSE 0 END, 8)),
                       interval '7 days') END,
  updated_at = now()
"""


async def record(conn: AsyncConnection, item: KeepItem, state: str, status: int | None) -> None:
    """Write the result of one keep request. A kept photo gets no retry time."""
    await conn.execute(
        RECORD_SQL,
        {
            "listing_id": item.listing_id,
            "seq": item.seq,
            "size": item.size,
            "url": item.url,
            "reason": item.reason,
            "state": state,
            "status": status,
        },
    )


# Pass -----------------------------------------------------------------------------------------------


@dataclass
class TickReport:
    """Result of one keep pass.

    batch_full is True when the pass read BATCH_LIMIT photos. More photos are then probably due.
    """

    requests: int = 0
    kept: int = 0
    missing: int = 0
    failed: int = 0
    stopped: str | None = None
    paused_until: datetime | None = None
    batch_full: bool = False


RecordFn = Callable[[KeepItem, str, int | None], Awaitable[None]]


def _process_config(state: KeepState) -> photos.ProxyConfig:
    """Read the proxy key one time for each process. The worker reads it from SCOUT_IMG_PROXY_KEY."""
    if state.config is None:
        state.config = photos.load_proxy_config()
    return state.config


async def keep_tick(
    pool: AsyncConnectionPool,
    egress: EgressClient | None,
    *,
    state: KeepState | None = None,
    config: photos.ProxyConfig | None = None,
    concurrency: int | None = None,
    budget_s: float | None = None,
    limit: int = BATCH_LIMIT,
    stop: asyncio.Event | None = None,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    rand: Callable[[], float] = random.random,
    now: Callable[[], datetime] = utcnow,
) -> TickReport:
    """Run one keep pass over the next photos. Return the counts and the stop reason.

    concurrency replaces the setting (tests). budget_s ends the pass after this time (tests).
    """
    state = DEFAULT_STATE if state is None else state
    report = TickReport()
    if egress is None:
        report.stopped = "no_egress"
        return report
    config = config if config is not None else _process_config(state)
    if config.key is None:
        report.stopped = "no_key"
        return report
    if state.paused_until is not None and now() < state.paused_until:
        report.stopped, report.paused_until = "paused", state.paused_until
        return report
    state.paused_until = None

    # The pass holds a database connection only for each short step, not during the requests.
    async with pool.connection() as conn:
        try:
            await check_can_send(conn, PROVIDER_KEY)
        except SendRefused as exc:
            report.stopped = type(exc).__name__
            return report
        flt = await photos.load_detail_filter(conn)
        if flt is None:
            report.stopped = "filter_not_valid"
            return report
        settings = await photos.load_keep_settings(conn)
        if settings is None:
            state.warn_once(
                "settings",
                "The setting %s is not valid. The job keeps favorites and candidates only.",
                photos.KEEP_SETTING_KEY,
            )
        elif settings.filter_set:
            size = await photos.filter_set_size(conn, flt, settings)
            if size > photos.MAX_FILTER_SET_LISTINGS:
                state.warn_once(
                    "filter_set_size",
                    "The photo filter set has %d listings. The code ceiling is %d. The job keeps "
                    "favorites and candidates only. Check the setting %s.",
                    size,
                    photos.MAX_FILTER_SET_LISTINGS,
                    photos.KEEP_SETTING_KEY,
                )
                settings = settings.model_copy(update={"filter_set": False})
        items = await pending_items(conn, flt, settings, limit=limit)
    report.batch_full = len(items) >= limit
    effective = settings if settings is not None else photos.KeepSettings()
    state.pacer.set_max(effective.rate_per_second)
    workers = concurrency if concurrency is not None else effective.concurrency
    workers = min(max(workers, 1), photos.MAX_KEEP_CONCURRENCY)
    if items:
        log.info(
            "The keep pass has %d photos to copy. Workers: %d. Rate: %.3f each second.",
            len(items),
            workers,
            state.pacer.rate,
        )

    async def record_fn(item: KeepItem, result: str, status: int | None) -> None:
        async with pool.connection() as conn:
            await record(conn, item, result, status)

    await send_items(
        items,
        egress,
        config,
        state,
        report,
        record_fn=record_fn,
        concurrency=workers,
        budget_s=budget_s,
        stop=stop,
        sleep=sleep,
        clock=clock,
        rand=rand,
        now=now,
    )
    if report.requests:
        log.info(
            "The keep pass sent %d requests: %d kept, %d missing, %d failed. Stop reason: %s.",
            report.requests,
            report.kept,
            report.missing,
            report.failed,
            report.stopped or "none",
        )
    return report


async def send_items(
    items: list[KeepItem],
    egress: EgressClient,
    config: photos.ProxyConfig,
    state: KeepState,
    report: TickReport,
    *,
    record_fn: RecordFn,
    concurrency: int,
    budget_s: float | None = None,
    stop: asyncio.Event | None = None,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    rand: Callable[[], float] = random.random,
    now: Callable[[], datetime] = utcnow,
) -> None:
    """Send the keep requests of the items with concurrency workers and the shared pacer of state.

    The workers take the items in list order. A stop answer (breaker, refusal, switch) stops each worker
    before its next request. Requests in flight end and write their rows. The items with no request get
    no row, so the next pass starts at them.
    """
    queue = deque(items)
    halt = asyncio.Event()
    started = clock()

    def done() -> bool:
        return not queue or halt.is_set() or (stop is not None and stop.is_set())

    async def worker() -> None:
        while not done():
            start = state.pacer.reserve(clock(), rand())
            if budget_s is not None and start - started > budget_s:
                halt.set()
                return
            wait = start - clock()
            if wait > 0:
                await sleep(wait)
            if done():
                return
            item = queue.popleft()
            if not await _keep_one(record_fn, egress, config, state, item, report, now, clock):
                halt.set()

    async with asyncio.TaskGroup() as group:
        for _ in range(min(concurrency, len(items))):
            group.create_task(worker())


async def _keep_one(
    record_fn: RecordFn,
    egress: EgressClient,
    config: photos.ProxyConfig,
    state: KeepState,
    item: KeepItem,
    report: TickReport,
    now: Callable[[], datetime],
    clock: Callable[[], float],
) -> bool:
    """Send one keep request and record the result. Return False when the pass must stop."""
    assert config.key is not None
    url = photos.proxy_url(
        config.key, item.size, item.url, photos.expiry_for(now()), config.origin, purpose="keep"
    )
    if url is None:
        # The source URL is outside the photo path rule. No request can keep it.
        await record_fn(item, "failed", None)
        report.failed += 1
        return True
    try:
        response = await egress.request("HEAD", url, provider_key=PROVIDER_KEY, run_id=None)
    except SendRefused as exc:
        report.stopped = type(exc).__name__
        return False
    except EgressDenied:
        state.warn_once(
            "denied", "The egress client refused the keep URL. Check the provider %s.", PROVIDER_KEY
        )
        report.stopped = "denied"
        return False
    except Exception as exc:  # noqa: BLE001 - a network error ends this photo only.
        log.warning(
            "A keep request had no answer (%s). The job tries the photo again later.", type(exc).__name__
        )
        await record_fn(item, "failed", None)
        report.requests += 1
        report.failed += 1
        return True
    report.requests += 1
    outcome = classify(response.status_code, response.headers)
    if outcome.slow:
        state.pacer.slow_down(clock())
        log.warning(
            "The Worker gave HTTP %d. The keep rate of all workers is now %.3f each second.",
            response.status_code,
            state.pacer.rate,
        )
    elif outcome.state == "kept":
        state.pacer.success()
    if outcome.state is not None:
        await record_fn(item, outcome.state, response.status_code)
        if outcome.state == "kept":
            report.kept += 1
        elif outcome.state == "missing":
            report.missing += 1
        else:
            report.failed += 1
    if outcome.stop is None:
        return True
    report.stopped = outcome.stop
    if outcome.pause_s is not None:
        state.paused_until = now() + timedelta(seconds=outcome.pause_s)
        report.paused_until = state.paused_until
        log.warning(
            "The block breaker of the photo Worker is open. The keep job stops until %s.", state.paused_until
        )
    elif outcome.stop == "refused":
        state.paused_until = now() + REFUSED_PAUSE
        report.paused_until = state.paused_until
        log.error(
            "The photo Worker refused a keep URL (HTTP %d). Check that SCOUT_IMG_PROXY_KEY in the worker "
            "is the Worker key. The keep job stops for 1 hour.",
            response.status_code,
        )
    elif outcome.stop == "no_bucket":
        state.paused_until = now() + REFUSED_PAUSE
        report.paused_until = state.paused_until
        log.error(
            "The photo Worker has no R2 binding PHOTOS. Follow scout/ops/runbooks/photo-keep.md. "
            "The keep job stops for 1 hour."
        )
    return False


# Loop -----------------------------------------------------------------------------------------------


def next_wait(report: TickReport | None, now: datetime, idle_s: float) -> float:
    """Return the wait in seconds before the next pass.

    A pause (breaker, refusal) waits until its end. A full batch with no stop continues at once.
    Each other result waits idle_s: no photo is due, a switch is off or the pass failed.
    """
    if report is None:
        return idle_s
    if report.paused_until is not None:
        return max(0.0, (report.paused_until - now).total_seconds())
    if report.stopped is None and report.batch_full:
        return 0.0
    return idle_s


async def keep_loop(
    pool: AsyncConnectionPool,
    egress: EgressClient | None,
    *,
    stop: asyncio.Event,
    state: KeepState | None = None,
    idle_s: float = IDLE_S,
    now: Callable[[], datetime] = utcnow,
) -> None:
    """Run keep passes until stop is set. A failed pass does not end the loop."""
    state = DEFAULT_STATE if state is None else state
    while not stop.is_set():
        report: TickReport | None
        try:
            report = await keep_tick(pool, egress, state=state, stop=stop, now=now)
        except Exception:  # noqa: BLE001 - a failed pass must not stop the worker.
            log.exception("The keep pass failed. The job tries again in %.0f s.", idle_s)
            report = None
        wait = next_wait(report, now(), idle_s)
        if wait > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=wait)
