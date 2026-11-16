"""The worker job "scout:submissions.parse" (PLAN.md section 7.4, work package SUB-01).

Steps for one submission:
1. Lock the submission. Only a submission in the state queued or parsing goes on.
2. Check the parser cap (scout.ai.budget). A used-up cap sends no request.
3. Find the candidate records and notes in code.
4. Send one parser request through the egress client (scout.egress.claude_api).
5. Write one ops.ai_usage row for each model attempt (purpose parser). A timeout or a lost connection
   after the send gives no usage, but Anthropic can bill it. Then the job writes one estimated row
   (scout.ai.budget rule 6) before the retry. The SDK client sends no retry of its own (max_retries 0).
6. Decide each item in code and apply the auto items as one change set. Put review items on the review
   list. Write the session_summary note of the submitter.

If the parser cannot run (cap, no key, refusal, an error), the job still stores the summary as a
session_summary note with a title from code. The submission then gets the state failed with an outcome code.
A network error or a 5xx status gives the job 2 more attempts, 2 minutes apart.

Pause switches (E-10): the job reads the provider switches before the cap check. If the global pause is on
or the provider "anthropic" is paused, the job sends no request and writes no ledger row. The submission
goes back to the state queued and the job ends. recover_submissions() queues the parse again after the pause.
A disabled provider ends the submission with the code egress_refused.

Stop and crash: if the worker cancels the job, the job writes the usage row of an open request, sets the
state back to queued and raises the cancel again. recover_submissions() runs in each maintenance step of
the worker. It finds each submission in the state queued or parsing that has no queue job. It queues the
parse again. After MAX_INTERRUPTS ended jobs with no result, it ends the submission with the code interrupted.

Command for the owner (runbook scout/ops/runbooks/sub01-parser.md):
    python -m scout.jobs.submission_parse live-check
It sends one small parser request through the egress client and prints the result code and the cost.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import procrastinate
import psycopg
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.ai import budget
from scout.ai import parser as P
from scout.auth import ai_key
from scout.core import changesets, plan_notes
from scout.core import submission_handlers as H
from scout.core import submissions as S
from scout.egress import claude_api
from scout.ingest.provider_state import GlobalPauseOn, ProviderPaused, SendRefused, check_can_send
from scout.jobs.config import ai_key_box_from_env
from scout.jobs.tasks import DEPS_KEY, WorkerDeps

log = logging.getLogger("scout.jobs.submission_parse")

TASK_NAME = "submissions.parse"
MAX_ATTEMPTS = 3
RETRY_WAIT_S = 120
# A stop or a crash of the worker ends a queue job with no result. After this number of such jobs,
# recover_submissions() ends the submission. It does not queue the parse again.
MAX_INTERRUPTS = 3
# Queue job states that are an end with no result: a stalled job (failed), a cancel at a stop (aborted).
INTERRUPT_STATES = ("failed", "aborted", "cancelled")
CAP_GROUP = "parser"
FEATURE = "parser"

ClientFactory = Callable[[AsyncConnectionPool], AbstractAsyncContextManager[Any]]


class TransientParseError(RuntimeError):
    """The Claude API request failed with a network error or a 5xx status. The queue retries the job."""


@asynccontextmanager
async def default_client(pool: AsyncConnectionPool) -> AsyncIterator[Any]:
    """Yield an AsyncAnthropic client on a new egress client. Close both at the end.

    The key from Settings ("AI Service") comes first. The key file is the fallback.
    """
    key = claude_api.read_api_key(db_key=await _stored_key(pool))
    egress = claude_api.parser_egress(pool)
    client = claude_api.make_client(egress, key)
    try:
        yield client
    finally:
        await client.close()
        await egress.aclose()


async def _stored_key(pool: AsyncConnectionPool) -> str | None:
    """Return the Claude API key from Settings, or None. The worker needs SCOUT_AI_KEY_STORE_KEY for it."""
    box = ai_key_box_from_env()
    if box is None:
        return None
    try:
        async with pool.connection() as conn:
            return await ai_key.worker_claude_key(conn, box)
    except psycopg.Error as exc:
        log.warning(
            "The worker cannot read the Claude API key from Settings (%s). It uses the key file.",
            type(exc).__name__,
        )
        return None


def utcnow() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- steps


async def _claim(conn: AsyncConnection, submission_id: int) -> H.Submission | None:
    async with conn.transaction():
        sub = await H.load_submission(conn, submission_id, for_update=True)
        if sub is None or sub.state not in ("queued", "parsing"):
            return None
        await conn.execute("UPDATE core.submission SET state = 'parsing' WHERE id = %s", (submission_id,))
        sub.state = "parsing"
        return sub


async def _fail(
    conn: AsyncConnection,
    sub: H.Submission,
    code: str,
    cands: H.Candidates | None = None,
    usage_id: int | None = None,
) -> dict[str, Any]:
    """Store the summary note, set the state failed and the outcome code."""
    note_id = None
    async with conn.transaction():
        cs = changesets.create(
            conn, sub.parser_actor, "parser", route="submissions.parse", submission_id=sub.id
        )
        try:
            async with conn.transaction():
                note_id = await H.write_summary_note(cs, sub, cands or H.Candidates(), None)
        except plan_notes.PlanNoteError as exc:
            log.warning("Submission %s: Scout cannot store the summary note (%s).", sub.id, exc.code)
        await conn.execute(
            "UPDATE core.submission SET state = 'failed', outcome_code = %s, processed_at = now(),"
            " parser_usage_id = coalesce(%s, parser_usage_id) WHERE id = %s",
            (code, usage_id, sub.id),
        )
    log.info("Submission %s failed with the code %s. Scout stored the summary note.", sub.id, code)
    return {"submission_id": sub.id, "state": "failed", "outcome": code, "summary_note_id": note_id}


async def _store_raw(conn: AsyncConnection, sub: H.Submission, raw: dict[str, Any] | None) -> None:
    """Store the parser output as one raw.record (PLAN.md section 4.3: each AI write keeps its arguments)."""
    if raw is None:
        return
    body = json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str)
    await conn.execute(
        """
        INSERT INTO raw.record (source_id, external_id, content_hash, payload, entity_type, entity_id)
        SELECT s.id, %s, %s, %s, 'submission', %s FROM core.source s WHERE s.slug = 'ai-scout'
        ON CONFLICT (source_id, external_id) WHERE is_current DO NOTHING
        """,
        (f"parser:{sub.id}", hashlib.sha256(body.encode("utf-8")).digest(), Jsonb(raw), sub.id),
    )


async def apply_result(
    conn: AsyncConnection,
    sub: H.Submission,
    result: P.ParseResult,
    cands: H.Candidates,
    *,
    now: datetime,
    usage_id: int | None,
) -> dict[str, Any]:
    """Decide each item and apply the result as one change set. Return a short summary of the job."""
    important = await H.important_fields(conn)
    items = result.items
    data_items = sum(1 for i in items if i is not None and i.action in H.DATA_ACTIONS)
    counts: dict[str, int] = {"auto": 0, "review": 0, "refused": 0}
    async with conn.transaction():
        await _store_raw(conn, sub, result.raw_input)
        cs = changesets.create(
            conn, sub.parser_actor, "parser", route="submissions.parse", submission_id=sub.id
        )
        await cs.ensure()
        summary_note = None
        try:
            async with conn.transaction():
                summary_note = await H.write_summary_note(cs, sub, cands, result.output)
        except plan_notes.PlanNoteError as exc:
            log.warning("Submission %s: Scout cannot store the summary note (%s).", sub.id, exc.code)
        for seq, item in enumerate(items):
            facts = await H.gather_facts(
                conn, sub, item, cands, now=now, data_items=data_items, important=important
            )
            d = H.decide(item, facts)
            decision, code = d.decision, d.code
            review_id = None
            applied_cs = None
            if decision == "auto":
                try:
                    async with conn.transaction():
                        await H.apply_auto(cs, sub, item, cands)  # type: ignore[arg-type]
                    applied_cs = cs.id if code == "applied" else None
                except H.ItemRefused as exc:
                    decision, code = "refused", exc.code
                except plan_notes.PlanNoteError as exc:
                    decision, code = "refused", exc.code
                except changesets.ChangeSetError:
                    decision, code = "refused", "change_refused"
                except psycopg.Error as exc:
                    log.warning(
                        "Submission %s item %s: the database refused the change (%s).",
                        sub.id,
                        seq,
                        type(exc).__name__,
                    )
                    decision, code = "refused", "db_refused"
            elif decision == "review":
                assert item is not None
                review_id = await H.create_review(conn, sub, seq, item, d)
                code = "review"
            counts[decision] += 1
            await _write_item(conn, sub.id, seq, item, decision, code, applied_cs, review_id)
        state = await S.refresh_state(conn, sub.id)
        await conn.execute(
            "UPDATE core.submission SET outcome_code = 'ok', processed_at = now(),"
            " parser_usage_id = coalesce(%s, parser_usage_id) WHERE id = %s",
            (usage_id, sub.id),
        )
    log.info(
        "Submission %s parsed: %s auto, %s review, %s refused. State %s.",
        sub.id,
        counts["auto"],
        counts["review"],
        counts["refused"],
        state,
    )
    return {
        "submission_id": sub.id,
        "state": state,
        "outcome": "ok",
        "change_set_id": cs.id,
        "summary_note_id": summary_note,
        **counts,
    }


async def _write_item(
    conn: AsyncConnection,
    submission_id: int,
    seq: int,
    item: P.ParsedItem | None,
    decision: str,
    code: str,
    cs_id: int | None,
    review_id: int | None,
) -> None:
    if item is None or item.action not in P.ACTIONS:
        action, target_type, target_id, fields, src, conf, reason = (
            "no_change",
            None,
            None,
            {},
            None,
            None,
            None,
        )
    else:
        action = item.action
        target_type = item.target_type if item.target_type in P.TARGET_TYPES else None
        target_id = item.target_id
        fields = item.model_dump(mode="json")
        src = item.source_index if item.source_index is not None and 0 <= item.source_index < 1000 else None
        conf = item.confidence if item.confidence in P.CONFIDENCE else None
        reason = (item.reason or "")[:1000] or None
    result = "applied" if decision == "auto" and code == "applied" else code
    await conn.execute(
        """
        INSERT INTO core.submission_item (submission_id, seq, action, target_type, target_id, fields,
                                          source_index, confidence, reason, decision, change_set_id,
                                          review_item_id, result)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            submission_id,
            seq,
            action,
            target_type,
            target_id,
            Jsonb(fields),
            src,
            conf,
            reason,
            decision,
            cs_id,
            review_id,
            result[:41],
        ),
    )


# ---------------------------------------------------------------- the job


async def record_estimate(pool: AsyncConnectionPool, user_text: str) -> int:
    """Write one estimated ops.ai_usage row for a parser request that gave no usage. Return the row id."""
    body = json.dumps(P.build_request(user_text), ensure_ascii=False, default=str)
    estimate = budget.estimate_attempt(P.MODEL, len(body), P.MAX_TOKENS)
    async with pool.connection() as conn, conn.transaction():
        ids = await budget.record_usage(conn, FEATURE, [estimate], effort=P.EFFORT, estimated=True)
    return ids[0]


@dataclass
class _Spend:
    """The cost state of one job: an open request, the parser result and the usage rows."""

    text: str | None = None
    request_open: bool = False
    result: P.ParseResult | None = None
    recorded: bool = False
    usage_id: int | None = None


async def _settle_usage(pool: AsyncConnectionPool, spend: _Spend) -> int | None:
    """Write the usage rows that are not written yet. Return the id of the first row, or None.

    A result with usage gives one row for each model attempt. An open request with no result gives one
    estimated row, because Anthropic can bill it.
    """
    if spend.recorded:
        return spend.usage_id
    if spend.result is not None:
        async with pool.connection() as conn, conn.transaction():
            ids = await budget.record_usage(conn, FEATURE, spend.result.attempts, effort=P.EFFORT)
        spend.usage_id = ids[0] if ids else None
    elif spend.request_open and spend.text is not None:
        spend.usage_id = await record_estimate(pool, spend.text)
    spend.request_open = False
    spend.recorded = True
    return spend.usage_id


async def _requeue_state(pool: AsyncConnectionPool, submission_id: int) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE core.submission SET state = 'queued' WHERE id = %s AND state = 'parsing'",
            (submission_id,),
        )


async def _on_cancel(pool: AsyncConnectionPool, submission_id: int, spend: _Spend) -> None:
    """Keep the cost and give the submission back to the queue state. The caller shields this call."""
    try:
        await _settle_usage(pool, spend)
    except Exception:  # noqa: BLE001 - the state change below is more important than the usage row.
        log.exception("Submission %s: Scout cannot write the usage row of the cancelled job.", submission_id)
    await _requeue_state(pool, submission_id)
    log.warning(
        "Submission %s: the worker cancelled the parse job. The state is queued again.", submission_id
    )


async def process_submission(
    pool: AsyncConnectionPool,
    submission_id: int,
    *,
    client_factory: ClientFactory = default_client,
    attempt: int = 1,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Parse one submission. Return a short summary. Raise TransientParseError for a retry.

    Each other end sets the state of the submission. A cancel sets the state back to queued.
    An unexpected error ends the submission with the code internal_error.
    """
    async with pool.connection() as conn:
        sub = await _claim(conn, submission_id)
    if sub is None:
        return {"submission_id": submission_id, "skipped": True}
    spend = _Spend()
    try:
        return await _process_claimed(
            pool, sub, spend, client_factory=client_factory, attempt=attempt, now=now
        )
    except TransientParseError:
        raise
    except asyncio.CancelledError:
        # The cleanup must end although the job is cancelled. recover_submissions() is the fallback.
        await asyncio.shield(_on_cancel(pool, submission_id, spend))
        raise
    except Exception:  # noqa: BLE001 - no error can leave the submission in the state parsing.
        log.exception("Submission %s: the parse job failed with an unexpected error.", submission_id)
        usage_id = spend.usage_id
        try:
            usage_id = await _settle_usage(pool, spend)
        except Exception:  # noqa: BLE001 - the end of the state is more important than the usage row.
            log.exception("Submission %s: Scout cannot write the usage row.", submission_id)
        async with pool.connection() as conn:
            return await _fail_safe(conn, sub, "internal_error", usage_id)


async def _fail_safe(
    conn: AsyncConnection, sub: H.Submission, code: str, usage_id: int | None = None
) -> dict[str, Any]:
    """Call _fail(). If the summary note or the change set fails, set only the state and the code."""
    try:
        return await _fail(conn, sub, code, None, usage_id)
    except Exception:  # noqa: BLE001 - the plain update below is the last step.
        log.exception("Submission %s: Scout cannot store the summary note of the failed job.", sub.id)
    await conn.execute(
        "UPDATE core.submission SET state = 'failed', outcome_code = %s, processed_at = now(),"
        " parser_usage_id = coalesce(%s, parser_usage_id) WHERE id = %s",
        (code, usage_id, sub.id),
    )
    return {"submission_id": sub.id, "state": "failed", "outcome": code, "summary_note_id": None}


async def _process_claimed(
    pool: AsyncConnectionPool,
    sub: H.Submission,
    spend: _Spend,
    *,
    client_factory: ClientFactory,
    attempt: int,
    now: datetime | None,
) -> dict[str, Any]:
    submission_id = sub.id
    async with pool.connection() as conn:
        # E-10: read the switches first. A refused job sends no request and writes no ledger row.
        try:
            await check_can_send(conn, claude_api.PROVIDER_KEY)
        except (GlobalPauseOn, ProviderPaused) as exc:
            await conn.execute(
                "UPDATE core.submission SET state = 'queued' WHERE id = %s AND state = 'parsing'",
                (submission_id,),
            )
            log.info(
                "Submission %s: no parser request. %s The submission waits in the state queued.",
                submission_id,
                exc.reason,
            )
            return {"submission_id": submission_id, "state": "queued", "paused": True}
        except SendRefused as exc:
            log.warning("Submission %s: no parser request. %s", submission_id, exc.reason)
            return await _fail(conn, sub, "egress_refused")
        try:
            await budget.require_room(conn, CAP_GROUP)
        except budget.CapReached as exc:
            log.warning("Submission %s: %s", submission_id, exc)
            return await _fail(conn, sub, "parser_cap")
        cands = await H.resolve_candidates(conn, sub)

    when = now or utcnow()
    view = P.SubmissionInput(
        submission_id=sub.id,
        person=sub.person,
        client=sub.client_label,
        summary=sub.text,
        sources=sub.sources,
        about=sub.about,
        location=sub.location,
        kind_hint=sub.kind_hint,
        created_at=sub.created_at,
    )
    text = P.build_user_message(view, cands.records, H.parser_view_notes(cands), now=when)
    spend.text = text
    error_code: str | None = None
    try:
        async with client_factory(pool) as client:
            # A cancel during the request keeps this flag. Then the cancel step writes an estimated row.
            spend.request_open = True
            spend.result = await P.run(client, text)
            spend.request_open = False
    except claude_api.ApiKeyMissing as exc:
        spend.request_open = False
        log.error("Submission %s: %s", submission_id, exc)
        error_code = "no_api_key"
    except Exception as exc:  # noqa: BLE001 - each API error gets a class below.
        kind = claude_api.classify_error(exc)
        log.warning(
            "Submission %s: the parser request failed (%s, %s).", submission_id, kind, type(exc).__name__
        )
        if spend.result is None:
            if not claude_api.maybe_billed(exc):
                spend.request_open = False
                spend.recorded = True
            await _settle_usage(pool, spend)
            if kind == "transient" and attempt < MAX_ATTEMPTS:
                await _requeue_state(pool, submission_id)
                raise TransientParseError(
                    f"The parser request of submission {submission_id} failed."
                ) from exc
            error_code = kind
        spend.request_open = False

    result = spend.result
    if result is None:
        async with pool.connection() as conn:
            return await _fail(conn, sub, error_code or "api_error", cands, spend.usage_id)
    usage_id = await _settle_usage(pool, spend)
    async with pool.connection() as conn:
        if result.outcome != "ok":
            return await _fail(conn, sub, result.outcome, cands, usage_id)
        try:
            return await apply_result(conn, sub, result, cands, now=when, usage_id=usage_id)
        except Exception:  # noqa: BLE001 - the transaction rolled back. Keep the summary and end the state.
            log.exception("Submission %s: the apply step failed. The transaction rolled back.", submission_id)
            return await _fail(conn, sub, "internal_error", cands, usage_id)


# ---------------------------------------------------------------- recovery


@dataclass
class SubmissionRecovery:
    """Result of recover_submissions(): the ids that it queued again and the ids that it ended."""

    queued: list[int]
    failed: list[int]


_ORPHAN_SQL = """
SELECT s.id
  FROM core.submission s
 WHERE s.state IN ('queued', 'parsing')
   AND NOT EXISTS (SELECT 1 FROM jobs.procrastinate_jobs j
                    WHERE j.lock = 'submission:' || s.id AND j.status IN ('todo', 'doing'))
 ORDER BY s.id
"""

_JOB_COUNT_SQL = """
SELECT count(*) FILTER (WHERE status IN ('todo', 'doing')),
       count(*) FILTER (WHERE status = ANY(%s::jobs.procrastinate_job_status[]))
  FROM jobs.procrastinate_jobs WHERE lock = %s
"""


async def recover_submissions(pool: AsyncConnectionPool) -> SubmissionRecovery:
    """Find each submission in the state queued or parsing that has no queue job. Start or end it.

    Such a submission has one of these causes: the pause switches stopped the job, the worker cancelled
    the job at a stop, or the worker process stopped with no cleanup (scout.jobs.recovery ends that job).
    Rules:
    1. After MAX_INTERRUPTS ended jobs with no result, end the submission with the code interrupted.
    2. While the global pause is on or the provider is paused, a queued submission waits. No new job.
    3. In each other condition, set the state queued and add one parse job.
    """
    from scout.core.submissions import defer_parse

    out = SubmissionRecovery(queued=[], failed=[])
    async with pool.connection() as conn:
        cur = await conn.execute(_ORPHAN_SQL)
        ids = [int(r[0]) for r in await cur.fetchall()]
        if not ids:
            return out
        paused = False
        try:
            await check_can_send(conn, claude_api.PROVIDER_KEY)
        except (GlobalPauseOn, ProviderPaused):
            paused = True
        except SendRefused:
            # A disabled provider is not a pause. The new job ends the submission with egress_refused.
            paused = False
        for submission_id in ids:
            async with conn.transaction():
                # The row lock and the second job check make the step safe against a job that starts now.
                sub = await H.load_submission(conn, submission_id, for_update=True)
                if sub is None or sub.state not in ("queued", "parsing"):
                    continue
                cur = await conn.execute(
                    _JOB_COUNT_SQL, (list(INTERRUPT_STATES), f"submission:{submission_id}")
                )
                row = await cur.fetchone()
                assert row is not None
                live, interrupts = int(row[0]), int(row[1])
                if live:
                    continue
                if interrupts >= MAX_INTERRUPTS:
                    await _fail_safe(conn, sub, "interrupted")
                    out.failed.append(submission_id)
                    log.error(
                        "Submission %s: %s parse jobs ended with no result. "
                        "The submission is now failed with the code interrupted.",
                        submission_id,
                        interrupts,
                    )
                    continue
                if paused and sub.state == "queued":
                    continue
                await conn.execute(
                    "UPDATE core.submission SET state = 'queued' WHERE id = %s", (submission_id,)
                )
                await defer_parse(conn, submission_id)
                out.queued.append(submission_id)
                log.warning(
                    "Submission %s had the state %s and no queue job. Scout queued the parse again.",
                    submission_id,
                    sub.state,
                )
    return out


async def parse_task(context: procrastinate.JobContext, *, submission_id: int) -> dict[str, Any]:
    deps = (context.additional_context or {}).get(DEPS_KEY)
    if not isinstance(deps, WorkerDeps):
        raise RuntimeError(
            "The job context has no worker dependencies. Only the Scout worker can run this task."
        )
    attempt = int(getattr(context.job, "attempts", 0) or 0) + 1
    return await process_submission(deps.pool, submission_id, attempt=attempt)


def add_tasks(bp: procrastinate.Blueprint) -> None:
    """Add the parse task to the blueprint of scout.jobs.tasks."""
    bp.task(
        name=TASK_NAME,
        pass_context=True,
        retry=procrastinate.RetryStrategy(
            max_attempts=MAX_ATTEMPTS - 1, wait=RETRY_WAIT_S, retry_exceptions={TransientParseError}
        ),
    )(parse_task)


# ---------------------------------------------------------------- live check (owner runbook)


LIVE_CHECK_TEXT = (
    "We liked the parks near Millcreek. We do not want a house on a busy road. "
    "We decided to look at homes under 700,000 USD."
)


async def live_check(conninfo: str) -> int:
    """Send one parser request through the egress client. Print the outcome and the cost. Write no data."""
    pool = AsyncConnectionPool(conninfo, min_size=1, max_size=2, kwargs={"autocommit": True}, open=False)
    await pool.open(wait=True, timeout=30)
    try:
        async with pool.connection() as conn:
            state = await budget.cap_state(conn, CAP_GROUP)
        if not state.allowed:
            print(
                f"The parser cap is used up: {state.spent_usd} of {state.cap_usd} USD. No request was sent."
            )
            return 1
        view = P.SubmissionInput(
            0, "Owner", "live check", LIVE_CHECK_TEXT, [], [], None, "periodic", utcnow()
        )
        text = P.build_user_message(view, [], [], now=utcnow())
        try:
            async with default_client(pool) as client:
                result = await P.run(client, text)
        except Exception as exc:
            if claude_api.maybe_billed(exc):
                await record_estimate(pool, text)
            raise
        async with pool.connection() as conn, conn.transaction():
            await budget.record_usage(conn, FEATURE, result.attempts, effort=P.EFFORT)
        cost = sum((budget.cost_usd(a)[0] for a in result.attempts), Decimal(0))
        items = len([i for i in result.items if i is not None])
        print(f"Outcome: {result.outcome}. Model: {result.model}. Items: {items}. Cost: {cost} USD.")
        return 0 if result.outcome == "ok" else 1
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    from scout.jobs.config import load_worker_settings

    ap = argparse.ArgumentParser(prog="python -m scout.jobs.submission_parse")
    ap.add_argument("command", choices=["live-check"])
    ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(live_check(load_worker_settings().conninfo()))


if __name__ == "__main__":
    raise SystemExit(main())
