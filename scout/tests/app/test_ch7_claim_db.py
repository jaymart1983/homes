# ruff: noqa: E501 - long SQL lines in the test helpers.
"""CH-7 tests of claim_screen_batch for a scan that a person started in the chat.

Acceptance check (subsystem-shared-chat.md section 11 row CH-7): a chat scan claims only items of its
search_id, up to the remaining quota. The job row holds {"search_id": ..., "reason": "manual"} in params.
The session passes no new input.

The module uses the fixtures and helpers of the AG-4b tool tests (its own database, 41 listings,
search 1 and search 2). Set SCOUT_TEST_PG_URL. scout/ops/ci/app-db-tests.sh runs this module.
"""

from __future__ import annotations

import json

import psycopg

from scout.mcp.tools import agent_jobs
from tests.app.test_ag_4b_tools_db import (  # noqa: F401 - pytest fixtures of the AG-4b tests.
    Agent,
    _clean,
    agent,
    db,
    listing_ids,
    pool_items,
    settings,
    su,
)


def chat_job(su: psycopg.Connection, params: dict, origin: str = "chat") -> int:  # noqa: F811
    return su.execute(
        """
        INSERT INTO jobs.agent_job (kind, origin, requested_by, params, state, fired_at)
        VALUES ('candidate_screen', %s, 'user:1', %s, 'fired', now()) RETURNING id
        """,
        (origin, json.dumps(params)),
    ).fetchone()[0]


def claimed(su: psycopg.Connection, run_id: int) -> dict[tuple[int, str], int]:  # noqa: F811
    rows = su.execute(
        "SELECT saved_search_id, reason, count(*) FROM core.screen_item WHERE run_id = %s GROUP BY 1, 2",
        (run_id,),
    ).fetchall()
    return {(int(r[0]), str(r[1])): int(r[2]) for r in rows}


def test_chat_scan_claims_only_its_search(agent: Agent, su) -> None:  # noqa: F811
    lids = listing_ids(su)
    pool_items(su, lids[:6], 1, "new")
    pool_items(su, lids[6:12], 2, "new")
    job = chat_job(su, {"search_id": 2, "reason": "manual"})
    start = agent.ok(agent_jobs.start_agent_job, job_id=job, task="candidates")
    claim = agent.ok(agent_jobs.claim_screen_batch, claim_token=start["claim_token"], max_items=40)
    assert len(claim["items"]) == 6
    assert claimed(su, start["run_id"]) == {(2, "new"): 6}
    # The items of search 1 stay in the pool for the scheduled run.
    assert su.execute(
        "SELECT count(*) FROM core.screen_item WHERE saved_search_id = 1 AND state = 'pool'"
    ).fetchone() == (6,)


def test_chat_scan_uses_only_the_quota_that_the_day_left(agent: Agent, su) -> None:  # noqa: F811
    lids = listing_ids(su)
    # The scheduled run of today claimed 33 listings: the main cap of 30 and 3 backlog items.
    pool_items(su, lids[:30], 1, "new")
    pool_items(su, lids[30:33], 1, "backlog")
    first = su.execute(
        "INSERT INTO jobs.agent_job (kind, origin, requested_by, state, fired_at)"
        " VALUES ('candidate_screen', 'schedule', 'schedule', 'fired', now()) RETURNING id"
    ).fetchone()[0]
    start = agent.ok(agent_jobs.start_agent_job, job_id=first, task="candidates")
    claim = agent.ok(agent_jobs.claim_screen_batch, claim_token=start["claim_token"], max_items=40)
    assert len(claim["items"]) == 33 and claim["remaining_today"] == 7
    # The run screens each item and ends.
    su.execute(
        "UPDATE core.screen_item SET state = 'screened', result = 'weak' WHERE run_id = %s",
        (start["run_id"],),
    )
    su.execute(
        "UPDATE jobs.agent_run SET finished_at = now(), outcome = 'ok', items_done = items_claimed WHERE id = %s",
        (start["run_id"],),
    )
    su.execute(
        "UPDATE jobs.agent_job SET state = 'done', finished_at = now(), claim_token_hash = NULL WHERE id = %s",
        (first,),
    )

    # New items of both searches. The chat scan of search 2 gets 7 items: the quota that the day left.
    # A scheduled run would get 0 main items here, because the main cap of 30 is used.
    pool_items(su, lids[33:37], 1, "new")
    pool_items(su, lids[33:41], 2, "new")
    job = chat_job(su, {"search_id": 2, "reason": "manual"})
    start2 = agent.ok(agent_jobs.start_agent_job, job_id=job, task="candidates")
    claim2 = agent.ok(agent_jobs.claim_screen_batch, claim_token=start2["claim_token"], max_items=40)
    assert len(claim2["items"]) == 7 and claim2["remaining_today"] == 0
    assert claimed(su, start2["run_id"]) == {(2, "new"): 7}


def test_job_without_params_keeps_the_ag4b_rules(agent: Agent, su) -> None:  # noqa: F811
    lids = listing_ids(su)
    pool_items(su, lids[:3], 1, "new")
    pool_items(su, lids[3:6], 2, "new")
    job = chat_job(su, {}, origin="schedule")
    start = agent.ok(agent_jobs.start_agent_job, job_id=job, task="candidates")
    agent.ok(agent_jobs.claim_screen_batch, claim_token=start["claim_token"], max_items=40)
    assert claimed(su, start["run_id"]) == {(1, "new"): 3, (2, "new"): 3}


def test_bad_params_give_no_search_limit(agent: Agent, su) -> None:  # noqa: F811
    lids = listing_ids(su)
    pool_items(su, lids[:2], 1, "new")
    pool_items(su, lids[2:4], 2, "new")
    job = chat_job(su, {"search_id": "2; DROP", "reason": 7})
    start = agent.ok(agent_jobs.start_agent_job, job_id=job, task="candidates")
    agent.ok(agent_jobs.claim_screen_batch, claim_token=start["claim_token"], max_items=40)
    assert claimed(su, start["run_id"]) == {(1, "new"): 2, (2, "new"): 2}
