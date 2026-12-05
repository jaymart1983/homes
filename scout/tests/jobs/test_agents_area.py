"""Database tests of the area research fire gate (work package OPT-RESEARCH, PLAN.md section 13.9).

Checks:
- After install the switch optional.area_research is off. The worker fires no area research job.
- With the switch on, the worker fires the area trigger with the text job:<id> only. The request holds
  no question text.
- Without a trigger id or a token for the task area, the job waits. The other tasks still fire.
- The weekly limit moves job 4 to the next Monday. The override agents.caps.area_weekly lowers the limit.
- The weekly limit counts cloud sessions, not jobs. Each fire of a job counts, also a fire that the repair
  rules put back in the queue. A job with an ended lease does not fire again when the limit is used.
- A job without a request row becomes "cancelled".
- The pause agents.paused stops the area fires. The repair rules apply to area jobs.
- One open area research job at a time. Only the origins button and chat are permitted.
- A done job writes one push message for each person and none for the agent user.
- The role scout_worker cannot write a request, a report or the switch.

Each tick connects as scout_worker. No test sends a network request: AreaMockFire answers each /fire call.
The tests run when SCOUT_TEST_PG_URL is set (scout/ops/ci/worker.sh).
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from scout.core import area_research as ar
from scout.jobs import agents_fire as af
from tests.jobs import test_agents_fire as t

NOW = t.NOW
AREA_TRIGGER = "trig_01AreaTest"
AREA_TOKEN = "sk-ant-oat01-area-" + secrets.token_hex(16)
QUESTION = "What road work is planned near 2100 South? Marker-" + secrets.token_hex(6)
TOKENS = t.StaticTokens({"favorite": t.FAV_TOKEN, "candidates": t.CAND_TOKEN, "area": AREA_TOKEN})

CLEAN_SQL = """
DELETE FROM ops.outbox WHERE dedupe_key LIKE 'area_research_ready:%';
DELETE FROM core.area_research_report;
DELETE FROM core.area_research_request;
"""


class AreaMockFire(t.MockFire):
    """Mock of the /fire endpoint that knows the three triggers."""

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> t.FireResponse:
        self.calls.append({"method": method, "url": url, "provider_key": provider_key, **kwargs})
        headers = {k.lower(): v for k, v in kwargs.get("headers", {}).items()}
        expected = {t.FAV_TRIGGER: t.FAV_TOKEN, t.CAND_TRIGGER: t.CAND_TOKEN, AREA_TRIGGER: AREA_TOKEN}
        trig = url.split("/routines/", 1)[1].split("/", 1)[0]
        if (
            headers.get("authorization") != f"Bearer {expected.get(trig)}"
            or "anthropic-version" not in headers
        ):
            return t.FireResponse(401, body={"type": "error"})
        n = len(self.calls)
        return t.FireResponse(200, body={"claude_code_session_url": f"https://claude.ai/code/session_{n}"})


@pytest.fixture
def area(db: dict[str, str]) -> Iterator[dict[str, str]]:
    triggers = Jsonb({"favorite": t.FAV_TRIGGER, "candidates": t.CAND_TRIGGER, "area": AREA_TRIGGER})
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(t.AG6_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(
            """
            INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.triggers', %s, 'test')
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = 'test'
            """,
            (triggers,),
        )
        conn.execute("UPDATE ops.setting SET value = 'true' WHERE key = %s", (ar.SWITCH_KEY,))
    af.reset_warnings()
    yield db
    # The other test modules delete jobs.agent_job. The request rows refer to it, so they go first.
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute("DELETE FROM jobs.agent_run; DELETE FROM jobs.agent_job;")  # type: ignore[arg-type]
        conn.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (ar.SWITCH_KEY,))


@pytest.fixture
def su(area: dict[str, str]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(area["dsn"], autocommit=True) as conn:
        yield conn


def switch(su: psycopg.Connection, value: str) -> None:
    su.execute("UPDATE ops.setting SET value = %s::jsonb WHERE key = %s", (value, ar.SWITCH_KEY))


def area_job(su: psycopg.Connection, *, request: bool = True, **kw: Any) -> int:
    """Insert one area research job. A finished job gets no request row conflict, because each job is new."""
    job_id = t.add_job(su, ar.KIND, origin="button", **kw)
    if request:
        su.execute(
            """
            INSERT INTO core.area_research_request (job_id, question, requested_by)
            VALUES (%s, %s, (SELECT id FROM auth.app_user WHERE username = 'ag6-person'))
            """,
            (job_id, QUESTION),
        )
    return job_id


def tick(dsn: str, mock: t.MockFire | None, now: datetime = NOW, tokens: Any = TOKENS) -> af.TickReport:
    return t.tick(dsn, mock, now, tokens)


# ---------------------------------------------------------------- the switch


def test_install_default_is_off(db: dict[str, str]) -> None:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        row = conn.execute(
            "SELECT value, updated_by FROM ops.setting WHERE key = %s", (ar.SWITCH_KEY,)
        ).fetchone()
    assert row is not None and row[0] is False


@pytest.mark.parametrize("value", ["false", '"true"', "1", "null", '{"enabled": true}'])
def test_switch_off_sends_no_fire(area: dict[str, str], su: psycopg.Connection, value: str) -> None:
    switch(su, value)
    job_id = area_job(su)
    mock = AreaMockFire()
    report = tick(area["worker"], mock)
    assert mock.calls == []
    assert report.fired == []
    assert report.deferred == {job_id: "switch_off"}
    row = t.job(su, job_id)
    assert row["state"] == "queued" and row["fired_at"] is None


def test_missing_switch_row_sends_no_fire(area: dict[str, str], su: psycopg.Connection) -> None:
    su.execute("DELETE FROM ops.setting WHERE key = %s", (ar.SWITCH_KEY,))
    try:
        job_id = area_job(su)
        mock = AreaMockFire()
        assert tick(area["worker"], mock).deferred == {job_id: "switch_off"}
        assert mock.calls == []
    finally:
        su.execute(
            "INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, 'false', 'test')", (ar.SWITCH_KEY,)
        )


def test_switch_off_does_not_stop_the_other_tasks(area: dict[str, str], su: psycopg.Connection) -> None:
    switch(su, "false")
    job_id = area_job(su, not_before=NOW - timedelta(minutes=9))
    fav, _ = t.fav_job(su)
    mock = AreaMockFire()
    report = tick(area["worker"], mock)
    assert report.fired == [fav]
    assert mock.job_texts() == [f"job:{fav}"]
    assert report.deferred[job_id] == "switch_off"


# ---------------------------------------------------------------- the fire


def test_switch_on_fires_the_area_trigger_with_the_job_id_only(
    area: dict[str, str], su: psycopg.Connection
) -> None:
    job_id = area_job(su)
    mock = AreaMockFire()
    report = tick(area["worker"], mock)
    assert report.fired == [job_id]
    assert len(mock.calls) == 1
    call = mock.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"https://api.anthropic.com/v1/claude_code/routines/{AREA_TRIGGER}/fire"
    assert call["provider_key"] == "anthropic-agents"
    assert call["json"] == {"text": f"job:{job_id}"}
    assert call["headers"]["anthropic-version"] == af.ANTHROPIC_VERSION
    assert call["headers"]["anthropic-beta"] == af.ANTHROPIC_BETA
    # The request holds no question text.
    assert "Marker-" not in repr({k: v for k, v in call.items() if k != "headers"})
    assert "Marker-" not in repr(sorted(call["headers"]))
    row = t.job(su, job_id)
    assert row["state"] == "fired" and row["fired_at"] == NOW
    assert row["session_url"].startswith("https://claude.ai/code/")


def test_no_trigger_or_no_token_keeps_the_job_queued(area: dict[str, str], su: psycopg.Connection) -> None:
    job_id = area_job(su)
    # No token file for the task area.
    mock = AreaMockFire()
    report = tick(area["worker"], mock, tokens=t.TOKENS)
    assert mock.calls == [] and report.deferred == {job_id: "no_trigger"}
    # No trigger id for the task area.
    su.execute(
        "UPDATE ops.setting SET value = value - 'area' WHERE key = 'agents.triggers'",
    )
    report = tick(area["worker"], mock)
    assert mock.calls == [] and report.deferred == {job_id: "no_trigger"}
    assert t.job(su, job_id)["state"] == "queued"


def test_agents_pause_and_egress_switch_stop_the_area_fire(
    area: dict[str, str], su: psycopg.Connection
) -> None:
    job_id = area_job(su)
    su.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'agents.paused'")
    mock = AreaMockFire()
    assert tick(area["worker"], mock).skipped == "paused"
    su.execute("UPDATE ops.setting SET value = 'false' WHERE key = 'agents.paused'")
    su.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'anthropic-agents'")
    assert tick(area["worker"], mock).skipped == "egress_refused"
    assert mock.calls == []
    assert t.job(su, job_id)["state"] == "queued"


def test_invalid_token_fails_the_job_and_pauses_the_agents(
    area: dict[str, str], su: psycopg.Connection
) -> None:
    job_id = area_job(su)
    bad = t.StaticTokens({"area": "sk-ant-oat01-wrong-" + secrets.token_hex(16)})
    report = tick(area["worker"], AreaMockFire(), tokens=bad)
    assert report.failed == [job_id]
    assert t.job(su, job_id)["state"] == "failed"
    assert t.setting(su, "agents.paused") is True
    texts = " ".join(n["title"] + n["body"] for n in t.notices(su))
    assert "Trigger token invalid" in texts and "sk-ant" not in texts


# ---------------------------------------------------------------- limits and repair


def test_weekly_limit_moves_the_next_job_to_monday(area: dict[str, str], su: psycopg.Connection) -> None:
    for n in range(ar.WEEKLY_FIRES):
        area_job(
            su, state="done", fired_at=NOW - timedelta(hours=n + 1), finished_at=NOW - timedelta(minutes=5)
        )
    job_id = area_job(su)
    mock = AreaMockFire()
    report = tick(area["worker"], mock)
    assert mock.calls == []
    assert report.deferred == {job_id: "weekly_limit"}
    assert t.job(su, job_id)["not_before"] == af.next_monday(NOW)
    # On the next Monday the job fires.
    monday = af.next_monday(NOW) + timedelta(minutes=1)
    assert tick(area["worker"], mock, now=monday).fired == [job_id]


def test_fires_of_last_week_and_of_other_kinds_do_not_count(
    area: dict[str, str], su: psycopg.Connection
) -> None:
    last_week = af.week_start(NOW) - timedelta(hours=2)
    for _ in range(ar.WEEKLY_FIRES):
        area_job(su, state="done", fired_at=last_week, finished_at=last_week)
    listing = t.new_listing(su)
    t.add_job(su, "favorite_research", listing_id=listing, origin="button", state="done", fired_at=NOW)
    job_id = area_job(su)
    assert tick(area["worker"], AreaMockFire()).fired == [job_id]


def test_caps_override_lowers_the_weekly_limit(area: dict[str, str], su: psycopg.Connection) -> None:
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.caps', %s, 'test')",
        (Jsonb({"area_weekly": 1}),),
    )
    area_job(su, state="done", fired_at=NOW - timedelta(hours=1), finished_at=NOW)
    job_id = area_job(su)
    assert tick(area["worker"], AreaMockFire()).deferred == {job_id: "weekly_limit"}
    su.execute("UPDATE ops.setting SET value = %s WHERE key = 'agents.caps'", (Jsonb({"area_weekly": 99}),))
    su.execute("UPDATE jobs.agent_job SET not_before = %s WHERE id = %s", (NOW, job_id))
    assert tick(area["worker"], AreaMockFire()).fired == [job_id]


def week_count(dsn: str, now: datetime = NOW) -> int:
    async def go() -> int:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            return await ar.fires_this_week(conn, af.week_start(now))

    return asyncio.run(go())


def test_ended_lease_does_not_fire_again_at_the_weekly_limit(
    area: dict[str, str], su: psycopg.Connection
) -> None:
    # 2 sessions of done jobs and 1 session of the claimed job: the limit of 3 is used.
    for n in range(ar.WEEKLY_FIRES - 1):
        area_job(
            su, state="done", fired_at=NOW - timedelta(hours=n + 3), finished_at=NOW - timedelta(hours=n + 2)
        )
    job_id = area_job(
        su, state="claimed", fired_at=NOW - timedelta(hours=2), lease_until=NOW - timedelta(minutes=1)
    )
    mock = AreaMockFire()
    report = tick(area["worker"], mock)
    # The repair rule puts the job back in the queue. The gate then refuses session 4 of this week.
    assert report.requeued == [job_id]
    assert mock.calls == [] and report.fired == []
    assert report.deferred == {job_id: "weekly_limit"}
    row = t.job(su, job_id)
    assert (row["state"], row["attempts"]) == ("queued", 1)
    assert row["not_before"] == af.next_monday(NOW)
    assert week_count(area["dsn"]) == ar.WEEKLY_FIRES
    # On the next Monday the sessions of last week do not count. The job fires again.
    monday = af.next_monday(NOW) + timedelta(minutes=1)
    assert tick(area["worker"], mock, now=monday).fired == [job_id]


def test_missed_claim_does_not_fire_again_at_the_weekly_limit(
    area: dict[str, str], su: psycopg.Connection
) -> None:
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.caps', %s, 'test')",
        (Jsonb({"area_weekly": 1}),),
    )
    job_id = area_job(su, state="fired", fired_at=NOW - timedelta(minutes=31))
    mock = AreaMockFire()
    report = tick(area["worker"], mock)
    assert report.requeued == [job_id]
    assert mock.calls == []
    assert report.deferred == {job_id: "weekly_limit"}


def test_second_fire_of_a_job_is_permitted_below_the_weekly_limit(
    area: dict[str, str], su: psycopg.Connection
) -> None:
    job_id = area_job(su, state="fired", fired_at=NOW - timedelta(minutes=31))
    mock = AreaMockFire()
    report = tick(area["worker"], mock)
    assert report.requeued == [job_id] and report.fired == [job_id]
    assert len(mock.calls) == 1
    # Session 1 had no claim. Session 2 runs now.
    assert week_count(area["dsn"]) == 2


def test_each_session_of_a_job_counts_for_the_week(area: dict[str, str], su: psycopg.Connection) -> None:
    hour = timedelta(hours=1)
    # A job that failed after 3 sessions without a claim: 3 sessions.
    area_job(su, state="failed", attempts=af.MAX_ATTEMPTS, fired_at=NOW - hour, finished_at=NOW)
    assert week_count(area["dsn"]) == 3
    # A job that is done at attempt 2: 1 session with an ended lease and 1 session with a report.
    area_job(su, state="done", attempts=1, fired_at=NOW - hour, finished_at=NOW)
    assert week_count(area["dsn"]) == 5
    # A run that ended without a report: the job failed with 0 attempts, and 1 session ran.
    area_job(su, state="failed", fired_at=NOW - hour, finished_at=NOW)
    assert week_count(area["dsn"]) == 6
    # A queued job that had 1 session, and then a person cancelled it: 1 session.
    area_job(su, state="cancelled", attempts=1, fired_at=NOW - hour, finished_at=NOW)
    assert week_count(area["dsn"]) == 7
    # A job without a fire does not count. A session of last week does not count.
    area_job(su, state="cancelled", finished_at=NOW)
    area_job(su, state="failed", finished_at=NOW)
    last_week = af.week_start(NOW) - hour
    area_job(su, state="done", attempts=2, fired_at=last_week, finished_at=last_week)
    assert week_count(area["dsn"]) == 7
    # The open job: 1 session.
    area_job(su, state="claimed", fired_at=NOW - hour, lease_until=NOW + hour)
    assert week_count(area["dsn"]) == 8
    # A new job waits, because the week has more sessions than the limit.
    su.execute("UPDATE jobs.agent_job SET state = 'done', finished_at = now() WHERE state = 'claimed'")
    job_id = area_job(su)
    mock = AreaMockFire()
    assert tick(area["worker"], mock).deferred == {job_id: "weekly_limit"}
    assert mock.calls == []


def test_job_without_request_is_cancelled(area: dict[str, str], su: psycopg.Connection) -> None:
    job_id = area_job(su, request=False)
    mock = AreaMockFire()
    report = tick(area["worker"], mock)
    assert mock.calls == [] and report.cancelled == [job_id]
    row = t.job(su, job_id)
    assert row["state"] == "cancelled" and row["finished_at"] == NOW


def test_repair_rules_apply_to_area_jobs(area: dict[str, str], su: psycopg.Connection) -> None:
    switch(su, "false")  # The repair does not need the switch. No fire follows.
    fired = area_job(su, state="fired", fired_at=NOW - timedelta(minutes=31))
    report = tick(area["worker"], AreaMockFire())
    assert report.requeued == [fired]
    assert t.job(su, fired)["attempts"] == 1
    su.execute("UPDATE jobs.agent_job SET state = 'cancelled', finished_at = now() WHERE id = %s", (fired,))
    leased = area_job(su, state="claimed", lease_until=NOW - timedelta(minutes=1), attempts=2)
    report = tick(area["worker"], AreaMockFire())
    assert report.failed == [leased]
    assert t.job(su, leased)["state"] == "failed"


# ---------------------------------------------------------------- queue and schema rules


def test_one_open_area_job_and_no_listing(area: dict[str, str], su: psycopg.Connection) -> None:
    first = t.queue(area["worker"], ar.KIND, requested_by="user:1", origin="button")
    second = t.queue(area["worker"], ar.KIND, requested_by="user:2", origin="button")
    assert first.created and not second.created and second.job_id == first.job_id
    assert t.job(su, first.job_id)["not_before"] == NOW
    with pytest.raises(ValueError):
        t.queue(area["worker"], ar.KIND, requested_by="user:1", origin="button", listing_id=t.new_listing(su))


@pytest.mark.parametrize("origin", ["favorite", "schedule", "mcp"])
def test_only_a_person_in_the_app_can_start_an_area_job(su: psycopg.Connection, origin: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute(
            "INSERT INTO jobs.agent_job (kind, origin, requested_by) VALUES ('area_research', %s, 'test')",
            (origin,),
        )


def test_question_length_check_and_one_request_for_each_job(su: psycopg.Connection) -> None:
    job_id = area_job(su)
    insert = (
        "INSERT INTO core.area_research_request (job_id, question, requested_by) "
        "VALUES (%s, %s, (SELECT id FROM auth.app_user WHERE username = 'ag6-person'))"
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        su.execute(insert, (job_id, QUESTION))
    other = area_job(su, state="cancelled", request=False)
    for text in ("short", "x" * 1001):
        with pytest.raises(psycopg.errors.CheckViolation):
            su.execute(insert, (other, text))


def test_done_job_writes_one_push_message_for_each_person(
    area: dict[str, str], su: psycopg.Connection
) -> None:
    su.execute(
        """
        INSERT INTO auth.app_user (username, display_name, role) VALUES ('optr-agent', 'Agent', 'agent')
        ON CONFLICT (username) DO NOTHING
        """
    )
    job_id = area_job(su, state="fired", fired_at=NOW)
    su.execute("UPDATE jobs.agent_job SET state = 'done', finished_at = now() WHERE id = %s", (job_id,))
    rows = su.execute(
        "SELECT user_id, payload FROM ops.outbox WHERE dedupe_key LIKE %s",
        (f"area_research_ready:{job_id}:%",),
    ).fetchall()
    persons = {
        r[0]
        for r in su.execute(
            "SELECT id FROM auth.app_user WHERE role IN ('admin', 'member') AND disabled_at IS NULL"
        ).fetchall()
    }
    assert persons and {r[0] for r in rows} == persons
    payload = rows[0][1]
    assert payload["title"] == "Area research ready"
    assert payload["link"].startswith("/settings/agents/research?request=")
    assert "Marker-" not in str(payload)
    # A job of another kind writes no area message.
    cand = t.add_job(su, "candidate_screen", state="fired", fired_at=NOW)
    su.execute("UPDATE jobs.agent_job SET state = 'done', finished_at = now() WHERE id = %s", (cand,))
    count = su.execute(
        "SELECT count(*) FROM ops.outbox WHERE dedupe_key LIKE %s", (f"area_research_ready:{cand}:%",)
    ).fetchone()
    assert count is not None and count[0] == 0


def test_worker_role_cannot_write_requests_reports_or_the_switch(
    area: dict[str, str], su: psycopg.Connection
) -> None:
    job_id = area_job(su, request=False)

    async def attempt(query: str, *args: object) -> None:
        async with await psycopg.AsyncConnection.connect(area["worker"], autocommit=True) as conn:
            await conn.execute(query, args)  # type: ignore[arg-type]

    for query, args in [
        (
            "INSERT INTO core.area_research_request (job_id, question, requested_by) VALUES (%s, %s, 1)",
            (job_id, QUESTION),
        ),
        ("UPDATE core.area_research_request SET question = question", ()),
        ("DELETE FROM core.area_research_report", ()),
        ("UPDATE ops.setting SET value = 'true' WHERE key = %s", (ar.SWITCH_KEY,)),
        ("SELECT jobs.agents_set_pause(%s)", (ar.SWITCH_KEY,)),
    ]:
        with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.InvalidParameterValue)):
            asyncio.run(attempt(query, *args))
