"""Daily market rate job of the mortgage feature (owner, 2026-11-18). scout.jobs.extensions registers it.

Task "scout:mortgage_rates.run" (queue default, lock mortgage-rates), no args. One run:
1. It reads the derived terms (core.mortgage_terms, no private data) and builds the CFPB queries
   (scout.core.mortgage_rates.query_specs): the loan type of the household, and jumbo when it can apply.
2. Provider cfpb-rates on: one request for each query. The median goes to core.mortgage_rate.
3. No CFPB row of today: one request for the Freddie Mac PMMS file (provider freddie-pmms), the fallback.
4. A refusal or a bad answer stops that provider for the run. The other source still runs.

Money and rate guards (tests: tests/egress/test_mortgage_rates_db.py):
- Both providers are free (billing mode free). check_run() thus never needs a run budget.
- Each request goes through GatedHttp (switches, W-01 block rule) -> BudgetedClient (daily_request_budget of
  the provider row) -> EgressHttpClient (allowlist, path prefixes, a gap of 5 s, the ledger).
- The setting mortgage.rates_daily_cap (default 6, at most 24) caps the requests of 24 hours (both providers).
- The tick queues a run only after mortgage.rates_interval_hours (default 24, 6 to 168) since the last run.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import procrastinate
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.core import mortgage_rates as mr
from scout.core import mortgage_store as store
from scout.ingest.provider_state import read_global_pause

log = logging.getLogger("scout.jobs.mortgage_rates")

DEPS_KEY = "scout_deps"
QUEUE = "default"
TASK_NAME = "mortgage_rates.run"
TASK = f"scout:{TASK_NAME}"
LOCK = "mortgage-rates"
SOURCE_SLUG = "mortgage-rates"
REQUESTED_BY = "tick:mortgage-rates"
PROVIDERS = (mr.CFPB_PROVIDER, mr.PMMS_PROVIDER)
SETTING_INTERVAL = "mortgage.rates_interval_hours"
SETTING_DAILY_CAP = "mortgage.rates_daily_cap"
#: (default, minimum, maximum). A bad value gives the default.
LIMITS = {SETTING_INTERVAL: (24, 6, 168), SETTING_DAILY_CAP: (6, 0, 24)}


@dataclass(frozen=True)
class JobSettings:
    interval_hours: int
    daily_cap: int


def _int(value: Any, key: str) -> int:
    default, low, high = LIMITS[key]
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return default
    return value


def settings_from(values: Mapping[str, Any]) -> JobSettings:
    """Return the job settings. A pure function."""
    return JobSettings(
        interval_hours=_int(values.get(SETTING_INTERVAL), SETTING_INTERVAL),
        daily_cap=_int(values.get(SETTING_DAILY_CAP), SETTING_DAILY_CAP),
    )


def is_due(now: datetime, last_start: datetime | None, interval_hours: int) -> bool:
    return last_start is None or now - last_start >= timedelta(hours=interval_hours)


async def read_settings(conn: AsyncConnection) -> JobSettings:
    cur = await conn.execute("SELECT key, value FROM ops.setting WHERE key = ANY(%s)", (list(LIMITS),))
    return settings_from({str(k): v for k, v in await cur.fetchall()})


async def enabled_providers(conn: AsyncConnection) -> set[str]:
    """Return the rate providers that can send now. Empty when the global pause is on."""
    if await read_global_pause(conn):
        return set()
    cur = await conn.execute(
        "SELECT key FROM jobs.provider WHERE key = ANY(%s) AND enabled"
        " AND (paused_until IS NULL OR paused_until <= now())",
        (list(PROVIDERS),),
    )
    return {str(r[0]) for r in await cur.fetchall()}


_LAST_RUN_SQL = """
SELECT max(r.started_at) FROM jobs.run r JOIN core.source s ON s.id = r.source_id
 WHERE s.slug = %s AND r.requested_by = %s
"""

_USED_SQL = """
SELECT coalesce(sum(r.requests_made), 0) FROM jobs.run r JOIN core.source s ON s.id = r.source_id
 WHERE s.slug = %s AND r.started_at > now() - interval '24 hours'
"""


async def tick(pool: AsyncConnectionPool, app: Any = None, egress: Any = None) -> bool:
    """Queue one run when it is due. Return True when it queued a run. A failure is logged."""
    try:
        async with pool.connection() as conn:
            if not await enabled_providers(conn):
                return False
            cur = await conn.execute(
                "SELECT 1 FROM jobs.procrastinate_jobs WHERE task_name = %s AND status IN ('todo', 'doing')",
                (TASK,),
            )
            if await cur.fetchone() is not None:
                return False
            cur = await conn.execute(_LAST_RUN_SQL, (SOURCE_SLUG, REQUESTED_BY))
            last_start = (await cur.fetchone() or (None,))[0]
            cur = await conn.execute("SELECT now()")
            now = (await cur.fetchone() or (None,))[0]
            settings = await read_settings(conn)
            if now is None or not is_due(now, last_start, settings.interval_hours):
                return False
            await conn.execute(
                "INSERT INTO jobs.procrastinate_jobs (queue_name, task_name, lock, args)"
                " VALUES (%s, %s, %s, %s)",
                (QUEUE, TASK, LOCK, Jsonb({})),
            )
        log.info("The mortgage rate tick queued a run.")
        return True
    except Exception:  # noqa: BLE001 - the other ticks still run.
        log.exception("The mortgage rate tick failed.")
        return False


# ---------------------------------------------------------------- run


@dataclass
class JobResult:
    run_id: int
    sent: int = 0
    stored: int = 0
    errors: list[str] = field(default_factory=list)


async def _store(
    conn: AsyncConnection,
    *,
    source: str,
    key: str,
    as_of: date,
    loan_type: str,
    term: int,
    ltv: float | None,
    query: Mapping[str, Any],
    distribution: Mapping[str, int],
    median: float,
    run_id: int,
) -> None:
    await conn.execute(
        """
        INSERT INTO core.mortgage_rate (source, query_key, as_of, loan_type, term_years, ltv_pct, query,
                                        distribution, median_rate, run_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (source, query_key, as_of) DO UPDATE
           SET fetched_at = now(), distribution = EXCLUDED.distribution, median_rate = EXCLUDED.median_rate,
               query = EXCLUDED.query, run_id = EXCLUDED.run_id
        """,
        (
            source,
            key,
            as_of,
            loan_type,
            term,
            ltv,
            Jsonb(dict(query)),
            Jsonb(dict(distribution)),
            median,
            run_id,
        ),
    )


async def run_job(
    pool: AsyncConnectionPool, http_for: Any, *, run_id: int, today: date | None = None
) -> JobResult:
    """One run. http_for(provider_key) gives an object with request(), or None with no egress."""
    day = today or date.today()
    res = JobResult(run_id)
    async with pool.connection() as conn:
        settings = await read_settings(conn)
        cur = await conn.execute(_USED_SQL, (SOURCE_SLUG,))
        used = int((await cur.fetchone() or (0,))[0])
        providers = await enabled_providers(conn)
        terms = await store.load_terms(conn)
    budget = max(0, settings.daily_cap - used)
    cfpb_ok = False
    if mr.CFPB_PROVIDER in providers:
        http = http_for(mr.CFPB_PROVIDER)
        for spec in mr.query_specs(terms):
            if http is None or budget <= 0:
                break
            budget -= 1
            res.sent += 1
            try:
                dist, as_of, median = await mr.fetch_cfpb(http, spec, today=day)
            except Exception as exc:  # noqa: BLE001 - a refusal or a bad answer stops this provider only.
                res.errors.append(f"cfpb: {type(exc).__name__}")
                log.warning("The CFPB rate request failed (%s).", type(exc).__name__)
                break
            query = {
                "band": spec.band,
                "ltv": spec.ltv,
                "price": spec.price,
                "loan_amount": spec.loan_amount,
                "state": mr.STATE,
                "loan_type": spec.rate_type,
                "term": spec.term_years,
            }
            async with pool.connection() as conn:
                await _store(
                    conn,
                    source="cfpb",
                    key=spec.key,
                    as_of=as_of,
                    loan_type=spec.rate_type,
                    term=spec.term_years,
                    ltv=spec.ltv,
                    query=query,
                    distribution=dist,
                    median=median,
                    run_id=run_id,
                )
            res.stored += 1
            cfpb_ok = True
    if not cfpb_ok and mr.PMMS_PROVIDER in providers and budget > 0:
        http = http_for(mr.PMMS_PROVIDER)
        if http is not None:
            res.sent += 1
            try:
                rows = await mr.fetch_pmms(http)
            except Exception as exc:  # noqa: BLE001
                res.errors.append(f"pmms: {type(exc).__name__}")
                log.warning("The PMMS request failed (%s).", type(exc).__name__)
                rows = []
            async with pool.connection() as conn:
                for row in rows:
                    await _store(
                        conn,
                        source="pmms",
                        key=f"pmms:{row['term_years']}",
                        as_of=row["as_of"],
                        loan_type="any",
                        term=row["term_years"],
                        ltv=None,
                        query={"series": "PMMS"},
                        distribution={},
                        median=row["rate_pct"],
                        run_id=run_id,
                    )
                    res.stored += 1
    return res


async def _start_run(conn: AsyncConnection) -> int:
    cur = await conn.execute(
        "INSERT INTO jobs.run (source_id, kind, requested_by)"
        " SELECT id, 'enrich', %s FROM core.source WHERE slug = %s RETURNING id",
        (REQUESTED_BY, SOURCE_SLUG),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("The source mortgage-rates does not exist. Apply migration 1370 first.")
    return int(row[0])


async def _finish(pool: AsyncConnectionPool, res: JobResult, outcome: str) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE jobs.run SET finished_at = now(), outcome = %s, records_seen = %s, rows_updated = %s,"
            " error = %s WHERE id = %s",
            (outcome, res.stored, res.stored, "; ".join(res.errors)[:300] or None, res.run_id),
        )


def _deps(context: procrastinate.JobContext) -> tuple[AsyncConnectionPool, Any]:
    deps = (context.additional_context or {}).get(DEPS_KEY)
    pool = getattr(deps, "pool", None)
    if pool is None:
        raise RuntimeError(
            "The job context has no worker dependencies. Only the Scout worker can run this task."
        )
    return pool, getattr(deps, "egress", None)


def gated_factory(pool: AsyncConnectionPool, egress: Any, run_id: int) -> Any:
    """Return http_for(provider): GatedHttp -> BudgetedClient -> the egress client. None with no egress."""
    from scout.egress.budget import BudgetedClient
    from scout.ingest.gate import GatedHttp

    if egress is None:
        return lambda key: None
    budgeted = BudgetedClient(pool, egress)
    return lambda key: GatedHttp(pool, provider_key=key, run_id=run_id, client=budgeted)


async def run_task(context: procrastinate.JobContext) -> dict[str, Any]:
    pool, egress = _deps(context)
    async with pool.connection() as conn:
        run_id = await _start_run(conn)
    try:
        res = await run_job(pool, gated_factory(pool, egress, run_id), run_id=run_id)
    except Exception as exc:
        await _finish(pool, JobResult(run_id, errors=[type(exc).__name__]), "error")
        raise
    await _finish(pool, res, "ok" if res.stored else ("blocked" if res.errors else "ok"))
    return {"sent": res.sent, "stored": res.stored, "errors": res.errors}


def register_tasks(bp: procrastinate.Blueprint) -> None:
    """Add the task to the blueprint of scout.jobs.tasks (namespace "scout")."""
    bp.task(name=TASK_NAME, pass_context=True, queue=QUEUE)(run_task)
