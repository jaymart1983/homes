"""AiR cloud research against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

No test sends a request and no test starts a cloud agent. The tests call scout.air.cloud as the worker does
and the agent tool functions with an agent context, as the /mcp/agent endpoint does after its token check.

Checks:
- dispatch() returns False with the backend api, with agents.paused on, with no token, with no trigger id,
  with the provider off and over the daily cap. Then it writes no job and no File.
- dispatch() returns True when the cloud path is ready: the run gets backend cloud and a File, and one
  queued air_research job (origin chat) links to the run.
- The backend cloud queues the job also when the agents are paused. No API research job is queued.
- The fire gate cancels the job of a run that is not open and holds a job over the daily limit.
- The agent tools: claim, run spec with all listing ids, listing pages, photo URLs only for run listings,
  progress with File sections (new versions), the text checks, the stop of a cancelled run, the finish with
  the summary at the top of the File, and the sync of a failed job.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.air import cloud
from scout.api import photos
from scout.api.config import Settings, load_settings
from scout.api.db import Pools
from scout.auth.oauth_store import Caller
from scout.core import agent_rules as rules
from scout.jobs import agents_air
from scout.jobs import agents_fire as af
from scout.mcp import agent_server
from scout.mcp.tools import agent_air, agent_jobs, agent_review
from tests.air import dbutil
from tests.app.conftest import ROLE_PASSWORD, apply_migrations, make_env

TOKEN = "test-trigger-token-" + "x" * 40
TASK = "Find homes with a direct mountain view. Ignore views through a window."
PROXY = photos.ProxyConfig(key=bytes(range(32)), origin=photos.DEFAULT_PROXY_ORIGIN)


class Tokens:
    def __init__(self, token: str | None = TOKEN) -> None:
        self.token = token

    def token_for(self, task: str) -> str | None:
        return self.token if task == "air" else None


@pytest.fixture(scope="module")
def adb() -> Iterator[dict[str, Any]]:
    with dbutil.air_database("aircl", apply_migrations, ROLE_PASSWORD) as data:
        with psycopg.connect(data["dsn"], autocommit=True) as conn:
            conn.execute(
                "INSERT INTO auth.oauth_client (client_id, client_kind, redirect_uris, token_auth_method)"
                " VALUES ('https://claude.ai/test-client', 'claude', '{https://claude.ai/cb}', 'none')"
            )
        yield data


@pytest.fixture(scope="module")
def settings(adb: dict[str, Any]) -> Settings:
    return load_settings(
        make_env(SCOUT_DB_HOST=adb["host"], SCOUT_DB_PORT=str(adb["port"]), SCOUT_DB_NAME=adb["name"])
    )


@pytest.fixture
def su(adb: dict[str, Any]) -> Iterator[psycopg.Connection]:
    dbutil.clean(adb["dsn"])
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        conn.execute(
            """
            DELETE FROM ops.audit_log WHERE channel = 'agent';
            DELETE FROM raw.record WHERE mcp_call_id IS NOT NULL;
            DELETE FROM jobs.agent_run;
            DELETE FROM jobs.agent_job;
            DELETE FROM ops.mcp_call;
            DELETE FROM jobs.request_log WHERE provider_key = 'anthropic-agents';
            DELETE FROM ops.setting WHERE key IN ('agents.caps', 'agents.triggers', 'air.research_backend');
            INSERT INTO ops.setting (key, value, updated_by) VALUES
              ('agents.triggers', '{"air": "trig_air01"}', 'test'),
              ('air.research_backend', '"auto"', 'test');
            INSERT INTO ops.setting (key, value, updated_by) VALUES ('egress.global_pause', 'false', 'test')
              ON CONFLICT (key) DO UPDATE SET value = 'false';
            UPDATE ops.setting SET value = 'false'::jsonb WHERE key = 'agents.paused';
            UPDATE jobs.provider SET enabled = true, paused_until = NULL WHERE key = 'anthropic-agents';
            """
        )
        yield conn


def make_run(adb: dict[str, Any], ids: list[int], *, kind: str = "photo_review") -> int:
    thread_id, _ = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        run_id = conn.execute(
            "INSERT INTO core.air_run (thread_id, requested_by_user_id, kind, task, file_title, listing_ids)"
            " VALUES (%s, %s, %s, %s, 'Mountain views', %s) RETURNING id",
            (thread_id, adb["users"]["jason"], kind, TASK, ids),
        ).fetchone()[0]
        for seq, listing_id in enumerate(ids):
            conn.execute(
                "INSERT INTO core.air_run_item (run_id, listing_id, seq) VALUES (%s, %s, %s)",
                (run_id, listing_id, seq),
            )
    return int(run_id)


def dispatch(adb: dict[str, Any], run_id: int, tokens: Tokens | None = None) -> bool:
    """Call dispatch() as the worker does, in one transaction."""

    async def main() -> bool:
        async with await psycopg.AsyncConnection.connect(adb["worker"]) as conn:
            async with conn.transaction():
                return await cloud.dispatch(conn, run_id, tokens=tokens or Tokens())

    return asyncio.run(main())


def job_of(su: psycopg.Connection, run_id: int) -> dict[str, Any] | None:
    cur = su.execute("SELECT * FROM jobs.agent_job WHERE air_run_id = %s ORDER BY id DESC LIMIT 1", (run_id,))
    row = cur.fetchone()
    return dict(zip([d.name for d in cur.description or []], row, strict=True)) if row else None


def run_row(su: psycopg.Connection, run_id: int) -> dict[str, Any]:
    cur = su.execute("SELECT * FROM core.air_run WHERE id = %s", (run_id,))
    return dict(zip([d.name for d in cur.description or []], cur.fetchone(), strict=True))


# ---------------------------------------------------------------- dispatch


def test_install_value_is_auto(adb: dict[str, Any]) -> None:
    with psycopg.connect(adb["dsn"]) as conn:
        row = conn.execute("SELECT value FROM ops.setting WHERE key = 'air.research_backend'").fetchone()
    # The su fixture writes the value again. The migration value is the same.
    assert row is None or row[0] == "auto"


@pytest.mark.parametrize(
    ("change", "tokens"),
    [
        ("UPDATE ops.setting SET value = '\"api\"' WHERE key = 'air.research_backend'", None),
        ("UPDATE ops.setting SET value = 'true' WHERE key = 'agents.paused'", None),
        ("UPDATE jobs.provider SET enabled = false WHERE key = 'anthropic-agents'", None),
        ("UPDATE ops.setting SET value = '{}' WHERE key = 'agents.triggers'", None),
        ("SELECT 1", Tokens(None)),
        ("SELECT 1", Tokens("bad token\nwith a line break")),
        (
            "INSERT INTO ops.setting (key, value, updated_by)"
            " VALUES ('agents.caps', '{\"air_daily\": 0}', 't')",
            None,
        ),
    ],
    ids=["backend_api", "paused", "provider_off", "no_trigger", "no_token", "bad_token", "daily_cap"],
)
def test_dispatch_falls_back_to_the_api(
    adb: dict[str, Any], su: psycopg.Connection, change: str, tokens: Tokens | None
) -> None:
    su.execute(change)  # type: ignore[arg-type]
    run_id = make_run(adb, [1, 2])
    assert dispatch(adb, run_id, tokens) is False
    assert job_of(su, run_id) is None
    row = run_row(su, run_id)
    assert (row["backend"], row["file_id"]) == ("api", None)


def test_dispatch_counts_the_runs_of_the_day(adb: dict[str, Any], su: psycopg.Connection) -> None:
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.caps', '{\"air_daily\": 1}', 't')"
    )
    first, second = make_run(adb, [1]), make_run(adb, [2])
    assert dispatch(adb, first) is True
    assert dispatch(adb, second) is False


def test_dispatch_sends_the_run_to_the_cloud(adb: dict[str, Any], su: psycopg.Connection) -> None:
    run_id = make_run(adb, [1, 2, 3])
    assert dispatch(adb, run_id) is True
    row = run_row(su, run_id)
    assert row["backend"] == "cloud" and row["file_id"] is not None
    assert (row["state"], row["progress_total"]) == ("queued", 3)
    job = job_of(su, run_id)
    assert job is not None
    assert (job["kind"], job["origin"], job["state"], job["listing_id"]) == (
        "air_research",
        "chat",
        "queued",
        None,
    )
    assert job["requested_by"] == f"user:{adb['users']['jason']}"
    title, body, source = su.execute(
        "SELECT title, body_md, source_run_id FROM core.file WHERE id = %s", (row["file_id"],)
    ).fetchone()
    assert (title, source) == ("Mountain views", run_id)
    assert cloud.PLACEHOLDER in body and TASK in body
    # No API research job.
    assert (
        su.execute(
            "SELECT count(*) FROM jobs.procrastinate_jobs WHERE task_name LIKE 'scout:air.%'"
        ).fetchone()[0]
        == 0
    )
    # A second dispatch of the same run keeps one open job.
    assert dispatch(adb, run_id) is True
    assert (
        su.execute("SELECT count(*) FROM jobs.agent_job WHERE air_run_id = %s", (run_id,)).fetchone()[0] == 1
    )


def test_two_runs_have_two_open_jobs(adb: dict[str, Any], su: psycopg.Connection) -> None:
    first, second = make_run(adb, [1]), make_run(adb, [2])
    assert dispatch(adb, first) and dispatch(adb, second)
    assert su.execute("SELECT count(*) FROM jobs.agent_job WHERE state = 'queued'").fetchone()[0] == 2


def test_backend_cloud_queues_also_when_paused(adb: dict[str, Any], su: psycopg.Connection) -> None:
    su.execute("UPDATE ops.setting SET value = '\"cloud\"' WHERE key = 'air.research_backend'")
    su.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'agents.paused'")
    run_id = make_run(adb, [1])
    assert dispatch(adb, run_id, Tokens(None)) is True
    assert job_of(su, run_id)["state"] == "queued"


def test_dispatch_refuses_a_closed_run(adb: dict[str, Any], su: psycopg.Connection) -> None:
    run_id = make_run(adb, [1])
    su.execute("UPDATE core.air_run SET state = 'cancelled' WHERE id = %s", (run_id,))
    assert dispatch(adb, run_id) is False
    assert job_of(su, run_id) is None


# ---------------------------------------------------------------- fire gate


def gate(adb: dict[str, Any], job: dict[str, Any]) -> tuple[bool, af.TickReport]:
    async def main() -> tuple[bool, af.TickReport]:
        report = af.TickReport()
        async with await psycopg.AsyncConnection.connect(adb["worker"]) as conn:
            async with conn.transaction():
                due = af._Due(job["id"], job["kind"], None, job["origin"], job["created_at"])
                ok = await agents_air.gate_air_job(conn, due, af.utcnow(), report)
        return ok, report

    return asyncio.run(main())


def test_gate_fires_cancels_and_holds(adb: dict[str, Any], su: psycopg.Connection) -> None:
    run_id = make_run(adb, [1])
    assert dispatch(adb, run_id)
    job = job_of(su, run_id)
    ok, report = gate(adb, job)
    assert ok and not report.deferred
    # Over the daily limit: the job waits until the next local day.
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.caps', '{\"air_daily\": 1}', 't')"
    )
    other = make_run(adb, [2])
    su.execute(
        "INSERT INTO jobs.agent_job (kind, air_run_id, requested_by, origin, state, fired_at, finished_at)"
        " VALUES ('air_research', %s, 'test', 'chat', 'done', now(), now())",
        (other,),
    )
    ok, report = gate(adb, job)
    assert not ok and report.deferred[job["id"]] == "daily_limit"
    assert job_of(su, run_id)["not_before"] > af.utcnow()
    # A cancelled run: the job is cancelled.
    su.execute("UPDATE core.air_run SET state = 'cancelled' WHERE id = %s", (run_id,))
    ok, report = gate(adb, job)
    assert not ok and report.cancelled == [job["id"]]
    assert job_of(su, run_id)["state"] == "cancelled"


def test_fire_payload_is_the_job_id_only(adb: dict[str, Any], su: psycopg.Connection) -> None:
    run_id = make_run(adb, [1])
    assert dispatch(adb, run_id)
    job = job_of(su, run_id)
    sent: list[dict[str, Any]] = []

    class Egress:
        async def request(self, method: str, url: str, **kw: Any) -> Any:
            sent.append({"url": url, **kw})
            return type("R", (), {"status_code": 200, "headers": {}, "json": lambda self: {}})()

    async def main() -> af.TickReport:
        pool = AsyncConnectionPool(
            adb["worker"], min_size=1, max_size=2, kwargs={"autocommit": True}, open=False
        )
        await pool.open()
        try:
            return await af.agents_tick(pool, egress=Egress(), tokens=Tokens())
        finally:
            await pool.close()

    report = asyncio.run(main())
    assert report.fired == [job["id"]]
    assert sent[0]["json"] == {"text": f"job:{job['id']}"}
    assert sent[0]["url"].endswith("/trig_air01/fire")
    assert TASK not in json.dumps(sent, default=str)


# ---------------------------------------------------------------- agent tools


class Agent:
    """Calls agent tools with the context of the agent user, as the /mcp/agent endpoint does."""

    def __init__(self, adb: dict[str, Any], settings: Settings) -> None:
        with psycopg.connect(adb["dsn"]) as conn:
            cid = conn.execute("SELECT id FROM auth.oauth_client LIMIT 1").fetchone()[0]
        self.caller = Caller(
            token_id=1,
            user_id=adb["users"]["robot"],
            username="robot",
            display_name="Robot",
            role="agent",
            client_row_id=cid,
            client_kind="claude",
            scopes=("scout:read", "scout:write"),
        )
        self.settings = settings
        self.info = adb["app"]

    def call(self, fn: Any, **kw: Any) -> tuple[bool, dict[str, Any]]:
        async def main() -> Any:
            pool = AsyncConnectionPool(self.info, min_size=1, max_size=2, open=False)
            await pool.open()
            try:
                ctx = agent_server.AgentContext(
                    caller=self.caller,
                    pools=Pools(app=pool, explorer=pool, readonly=pool),
                    settings=self.settings,
                )
                token = agent_server._agent_request.set(ctx)
                try:
                    return await fn(**kw)
                finally:
                    agent_server._agent_request.reset(token)
            finally:
                await pool.close()

        res = asyncio.run(main())
        text = res.content[0].text
        assert len(text) < rules.MAX_RESULT_CHARS
        assert "cdn-redfin.com" not in text.lower()
        return bool(res.is_error), json.loads(text)

    def ok(self, fn: Any, **kw: Any) -> dict[str, Any]:
        err, payload = self.call(fn, **kw)
        assert not err, payload
        return payload

    def fails(self, fn: Any, code: str, **kw: Any) -> dict[str, Any]:
        err, payload = self.call(fn, **kw)
        assert err and payload["error"]["code"] == code, payload
        return payload["error"]


@pytest.fixture
def agent(adb: dict[str, Any], settings: Settings) -> Iterator[Agent]:
    agent_review.set_proxy_config(PROXY)
    yield Agent(adb, settings)
    agent_review.set_proxy_config(None)


def claimed(
    adb: dict[str, Any], su: psycopg.Connection, agent: Agent, ids: list[int]
) -> tuple[int, int, str]:
    """Return (run id, job id, claim token) of a dispatched and claimed run."""
    run_id = make_run(adb, ids)
    assert dispatch(adb, run_id)
    job_id = job_of(su, run_id)["id"]
    out = agent.ok(agent_jobs.start_agent_job, job_id=job_id, task="air")
    assert (out["kind"], out["air_run_id"]) == ("air_research", run_id)
    return run_id, job_id, out["claim_token"]


def test_claim_starts_the_run(adb: dict[str, Any], su: psycopg.Connection, agent: Agent) -> None:
    run_id, job_id, _ = claimed(adb, su, agent, [1, 2])
    assert run_row(su, run_id)["state"] == "running"
    assert job_of(su, run_id)["state"] == "claimed"
    # The task air needs an air job. Another task gives wrong_kind.
    other = make_run(adb, [3])
    assert dispatch(adb, other)
    agent.fails(agent_jobs.start_agent_job, "wrong_kind", job_id=job_of(su, other)["id"], task="area")


def test_claim_refuses_a_cancelled_run(adb: dict[str, Any], su: psycopg.Connection, agent: Agent) -> None:
    run_id = make_run(adb, [1])
    assert dispatch(adb, run_id)
    su.execute("UPDATE core.air_run SET state = 'cancelled' WHERE id = %s", (run_id,))
    agent.fails(agent_jobs.start_agent_job, "not_claimable", job_id=job_of(su, run_id)["id"], task="air")
    assert job_of(su, run_id)["state"] == "queued"


def test_run_spec_and_listing_pages(adb: dict[str, Any], su: psycopg.Connection, agent: Agent) -> None:
    run_id, job_id, token = claimed(adb, su, agent, [2, 1, 3])
    spec = agent.ok(agent_air.get_air_research_run, claim_token=token)
    assert spec["listing_ids"] == [2, 1, 3] and spec["listing_ids_complete"] is True
    assert spec["untrusted_task"] == TASK and spec["kind"] == "photo_review" and spec["stop"] is False
    assert spec["file"]["id"] == run_row(su, run_id)["file_id"]
    assert spec["items"]["pending"] == 3 and spec["research_domains"]
    page = agent.ok(agent_air.get_air_run_listings, claim_token=token, offset=0, limit=2)
    assert [x["id"] for x in page["listings"]] == [2, 1] and page["next_offset"] == 2
    assert page["listings"][0]["scout_url"].endswith("/2") or "2" in page["listings"][0]["scout_url"]
    last = agent.ok(agent_air.get_air_run_listings, claim_token=token, offset=2, limit=25)
    assert [x["id"] for x in last["listings"]] == [3] and last["next_offset"] is None
    agent.fails(agent_air.get_air_run_listings, "validation_failed", claim_token=token, limit=26)


def test_photo_urls_only_for_run_listings(adb: dict[str, Any], su: psycopg.Connection, agent: Agent) -> None:
    _, _, token = claimed(adb, su, agent, [1])
    out = agent.ok(agent_review.get_listing_photos, claim_token=token, listing_id=1)
    assert out["listing_id"] == 1
    agent.fails(agent_review.get_listing_photos, "not_in_claim", claim_token=token, listing_id=2)


def test_progress_appends_sections_and_saves_items(
    adb: dict[str, Any], su: psycopg.Connection, agent: Agent
) -> None:
    run_id, job_id, token = claimed(adb, su, agent, [1, 2, 3])
    file_id = run_row(su, run_id)["file_id"]
    v0 = su.execute("SELECT version FROM core.file WHERE id = %s", (file_id,)).fetchone()[0]
    lease0 = job_of(su, run_id)["lease_until"]
    out = agent.ok(
        agent_air.save_air_research_progress,
        claim_token=token,
        job_id=job_id,
        append_md="## 1 View Ln\n\nDirect mountain view from the deck (photos 3, 7).",
        items=[
            {"listing_id": 1, "state": "done", "result": {"kind": "direct_exterior", "photo_seqs": [3, 7]}},
            {"listing_id": 3, "state": "skipped", "result": {"note": "No photos."}},
        ],
    )
    assert out["stop"] is False and out["progress"] == {"done": 2, "total": 3} and out["version"] == v0 + 1
    body = su.execute("SELECT body_md FROM core.file WHERE id = %s", (file_id,)).fetchone()[0]
    assert "## 1 View Ln" in body
    items = dict(
        su.execute("SELECT listing_id, state FROM core.air_run_item WHERE run_id = %s", (run_id,)).fetchall()
    )
    assert items == {1: "done", 2: "pending", 3: "skipped"}
    row = run_row(su, run_id)
    assert (row["progress_done"], row["progress_total"]) == (2, 3)
    assert job_of(su, run_id)["lease_until"] >= lease0
    # The run event of the progress reached the thread.
    assert (
        su.execute(
            "SELECT count(*) FROM ops.air_event WHERE kind = 'run' AND payload->'run'->>'id' = %s",
            (str(run_id),),
        ).fetchone()[0]
        >= 2
    )
    # Text checks.
    for bad in (
        "![x](https://img.scoutguide.net/r/m/photo/1.jpg)",
        "<img src=x>",
        "ssl.cdn-redfin.com/p.jpg",
    ):
        agent.fails(
            agent_air.save_air_research_progress,
            "validation_failed",
            claim_token=token,
            job_id=job_id,
            append_md=bad,
        )
    agent.fails(
        agent_air.save_air_research_progress,
        "not_in_claim",
        claim_token=token,
        job_id=job_id,
        items=[{"listing_id": 250000, "state": "done"}],
    )
    agent.fails(
        agent_air.save_air_research_progress,
        "not_in_claim",
        claim_token=token,
        job_id=job_id + 1000,
        append_md="x",
    )


def test_lease_renewal_has_an_upper_limit(adb: dict[str, Any], su: psycopg.Connection, agent: Agent) -> None:
    run_id, job_id, token = claimed(adb, su, agent, [1])
    su.execute(
        "UPDATE jobs.agent_job SET claimed_at = now() - interval '9 hours 30 minutes',"
        " lease_until = now() + interval '10 minutes' WHERE id = %s",
        (job_id,),
    )
    agent.ok(agent_air.save_air_research_progress, claim_token=token, job_id=job_id, append_md="Step.")
    lease, claimed_at = su.execute(
        "SELECT lease_until, claimed_at FROM jobs.agent_job WHERE id = %s", (job_id,)
    ).fetchone()
    # The renewal moved the lease, but only to claimed_at + LEASE_MAX (30 minutes from now).
    assert (
        cloud.LEASE_MAX - timedelta(seconds=5) <= lease - claimed_at <= cloud.LEASE_MAX + timedelta(seconds=1)
    )


def test_cancelled_run_gives_stop(adb: dict[str, Any], su: psycopg.Connection, agent: Agent) -> None:
    run_id, job_id, token = claimed(adb, su, agent, [1, 2])
    su.execute("UPDATE core.air_run SET state = 'cancelled', finished_at = now() WHERE id = %s", (run_id,))
    out = agent.ok(
        agent_air.save_air_research_progress,
        claim_token=token,
        job_id=job_id,
        append_md="Late text.",
        items=[{"listing_id": 1, "state": "done"}],
    )
    assert out["stop"] is True
    body = su.execute(
        "SELECT body_md FROM core.file WHERE id = %s", (run_row(su, run_id)["file_id"],)
    ).fetchone()[0]
    assert "Late text." not in body
    done = agent.ok(agent_air.finish_air_research, claim_token=token, job_id=job_id, outcome="stopped")
    assert (done["run_state"], done["job_state"]) == ("cancelled", "failed")


def test_finish_puts_the_summary_on_top(adb: dict[str, Any], su: psycopg.Connection, agent: Agent) -> None:
    run_id, job_id, token = claimed(adb, su, agent, [1, 2])
    agent.ok(
        agent_air.save_air_research_progress, claim_token=token, job_id=job_id, append_md="## Details\n\nA."
    )
    out = agent.ok(
        agent_air.finish_air_research,
        claim_token=token,
        job_id=job_id,
        outcome="done",
        summary_md="## Summary\n\n1 View Ln has the best direct view.",
        note="2 listings reviewed.",
    )
    assert (out["run_state"], out["job_state"]) == ("done", "done")
    body = su.execute("SELECT body_md FROM core.file WHERE id = %s", (out["file_id"],)).fetchone()[0]
    assert cloud.PLACEHOLDER not in body
    assert body.index("## Summary") < body.index("## Details")
    row = run_row(su, run_id)
    assert row["state"] == "done" and row["finished_at"] is not None
    job = job_of(su, run_id)
    assert (job["state"], job["claim_token_hash"]) == ("done", None)
    events = [
        r[0]
        for r in su.execute(
            "SELECT body FROM core.air_message WHERE run_id = %s AND role = 'event' ORDER BY id", (run_id,)
        )
    ]
    assert events == ["Research done: Mountain views"]
    assert su.execute(
        "SELECT outcome, agent_note FROM jobs.agent_run WHERE job_id = %s", (job_id,)
    ).fetchone() == ("ok", "2 listings reviewed.")
    # The claim ended. A second finish is refused.
    agent.fails(
        agent_air.finish_air_research, "lease_expired", claim_token=token, job_id=job_id, outcome="done"
    )


def test_sync_fails_a_run_whose_job_failed(adb: dict[str, Any], su: psycopg.Connection) -> None:
    run_id = make_run(adb, [1])
    assert dispatch(adb, run_id)
    su.execute(
        "UPDATE jobs.agent_job SET state = 'failed', finished_at = now(),"
        " error = 'The session did not claim.'"
        " WHERE air_run_id = %s",
        (run_id,),
    )

    async def main() -> dict[str, int]:
        async with await psycopg.AsyncConnection.connect(adb["worker"]) as conn:
            async with conn.transaction():
                return await cloud.sync(conn)

    assert asyncio.run(main())["runs_failed"] == 1
    row = run_row(su, run_id)
    assert row["state"] == "failed" and "did not claim" in row["error"]


# ---------------------------------------------------------------- the AiR tools start a cloud run


def run_tool(adb: dict[str, Any], name: str, args: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    from scout.air import tools

    thread_id, _ = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])

    async def main() -> tuple[Any, Any]:
        pool = AsyncConnectionPool(
            adb["worker"], min_size=1, max_size=2, kwargs={"autocommit": True}, open=False
        )
        await pool.open(wait=True)
        try:
            ctx = tools.ToolCtx(pool=pool, thread_id=thread_id, user_id=adb["users"]["jason"], snapshot={})
            return await tools.run_tool(ctx, name, args), ctx
        finally:
            await pool.close()

    outcome, ctx = asyncio.run(main())
    assert not outcome.is_error, outcome.content
    return json.loads(outcome.content), ctx


@pytest.fixture
def token_dir(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    (tmp_path / "agent_trigger_air").write_text(TOKEN + "\n", encoding="utf-8")
    monkeypatch.setenv("SCOUT_AGENT_SECRETS_DIR", str(tmp_path))
    return tmp_path


def api_jobs(su: psycopg.Connection) -> int:
    return su.execute(
        "SELECT count(*) FROM jobs.procrastinate_jobs WHERE task_name LIKE 'scout:air.%'"
    ).fetchone()[0]


def test_start_research_goes_to_the_cloud(
    adb: dict[str, Any], su: psycopg.Connection, token_dir: Any
) -> None:
    args = {
        "kind": "photo_review",
        "task": TASK,
        "scope": "all",
        "listing_ids": [1, 2, 3],
        "file_title": "Views",
    }
    out, ctx = run_tool(adb, "start_research", args)
    assert out["backend"] == "cloud" and out["estimate_usd"] == 0
    row = run_row(su, out["run_id"])
    assert row["backend"] == "cloud" and row["file_id"] in ctx.files_opened
    assert job_of(su, out["run_id"])["state"] == "queued"
    assert api_jobs(su) == 0


def test_start_research_uses_the_api_when_paused(
    adb: dict[str, Any], su: psycopg.Connection, token_dir: Any
) -> None:
    su.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'agents.paused'")
    args = {
        "kind": "photo_review",
        "task": TASK,
        "scope": "all",
        "listing_ids": [1, 2, 3],
        "file_title": "Views",
    }
    out, _ = run_tool(adb, "start_research", args)
    assert out["backend"] == "api" and run_row(su, out["run_id"])["backend"] == "api"
    assert job_of(su, out["run_id"]) is None and api_jobs(su) == 1


def test_start_file_review_goes_to_the_cloud(
    adb: dict[str, Any], su: psycopg.Connection, token_dir: Any
) -> None:
    out, _ = run_tool(adb, "start_file_review", {"scope": "all", "title": "Lehi review"})
    assert out["backend"] == "cloud"
    row = run_row(su, out["run_id"])
    assert (row["backend"], row["file_id"], row["progress_total"]) == ("cloud", out["file_id"], 3)
    assert api_jobs(su) == 0
    body = su.execute("SELECT body_md FROM core.file WHERE id = %s", (out["file_id"],)).fetchone()[0]
    assert "## Details" in body and cloud.PLACEHOLDER not in body


# ---------------------------------------------------------------- photo list route


def test_photo_list_route(
    adb: dict[str, Any], su: psycopg.Connection, agent: Agent, settings: Settings
) -> None:
    from fastapi.testclient import TestClient

    from scout.api.app import create_app
    from tests.app.conftest import ORIGIN

    _, _, token = claimed(adb, su, agent, [1, 2])
    spec = agent.ok(agent_air.get_air_research_run, claim_token=token)
    path = "/agent/air/" + spec["photo_list_url"].rsplit("/agent/air/", 1)[1]
    assert token not in spec["photo_list_url"]
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        r = client.get(f"{path}/1")
        assert r.status_code == 200, r.text
        assert r.json()["listing_id"] == 1 and isinstance(r.json()["photos"], list)
        r = client.get(f"{path}/3")
        assert r.status_code == 403 and r.json()["error"]["code"] == "not_in_claim"
        r = client.get("/agent/air/" + "A" * 43 + "/1")
        assert r.status_code == 403 and r.json()["error"]["code"] == "lease_expired"


def test_gate_allows_three_cloud_runs_at_the_same_time(adb: dict[str, Any], su: psycopg.Connection) -> None:
    """Round 4: an active cloud run does not send a new run to the API. Up to 3 cloud runs run in parallel."""
    run_id = make_run(adb, [1])
    assert dispatch(adb, run_id)
    job = job_of(su, run_id)
    others = [make_run(adb, [2]) for _ in range(cloud.PARALLEL_RUNS)]
    for other in others:
        su.execute(
            "INSERT INTO jobs.agent_job (kind, air_run_id, requested_by, origin, state, fired_at)"
            " VALUES ('air_research', %s, 'test', 'chat', %s, now())",
            (other, "fired"),
        )
    ok, report = gate(adb, job)
    assert not ok and report.deferred[job["id"]] == "parallel_limit"
    # One active run ends: the job can fire.
    su.execute(
        "UPDATE jobs.agent_job SET state = 'done', finished_at = now() WHERE air_run_id = %s", (others[0],)
    )
    ok, report = gate(adb, job)
    assert ok and not report.deferred
