"""Database tests of the agent queue and fire client (work package AG-6).

Acceptance checks (subsystem-ai-agents.md section 12, row AG-6, and PLAN.md section 13.7):
each request has the anthropic-version and anthropic-beta headers. 200 gives "fired". 429 with
Retry-After 120 gives not_before + 120 s. 400 gives "failed" and a notice. 401, 403 and 404 give
"failed", set agents.paused and send the notice "Trigger token invalid". "fired" without a claim after
30 minutes gives "queued". An expired lease gives "queued". Attempt 3 gives "failed". An unfavorite
before not_before gives "cancelled". The pause switch stops all fires. The weekly limit moves job 11 to the
next Monday. A second-day pool build with an open candidate job sends no fire. The token never appears in
a log line. A NOTIFY goes out on each state change. The setting agents.plan switches the caps.

Each test connects as scout_worker. No test sends a network request: MockFire answers each /fire call.
The tests run when SCOUT_TEST_PG_URL is set (scout/ops/ci/worker.sh).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from scout.jobs import agents_fire as af
from tests.jobs import fakes

# Wednesday 2026-11-18 15:00 UTC is 08:00 local time (MST).
NOW = datetime(2026, 11, 18, 15, 0, tzinfo=UTC)
FAV_TRIGGER = "trig_01FavoriteTest"
CAND_TRIGGER = "trig_01CandidateTest"
FAV_TOKEN = "sk-ant-oat01-fav-" + secrets.token_hex(16)
CAND_TOKEN = "sk-ant-oat01-cand-" + secrets.token_hex(16)

AG6_CLEAN_SQL = """
DELETE FROM jobs.agent_run;
DELETE FROM jobs.agent_job_watch;
DELETE FROM jobs.agent_job;
DELETE FROM jobs.request_log WHERE provider_key = 'anthropic-agents';
DELETE FROM core.note WHERE via = 'ui' AND tags = '{ag6}';
DELETE FROM ops.setting WHERE key IN ('agents.candidates_paused', 'agents.caps');
INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('agents.paused', 'false', 'test'),
  ('agents.plan', '"ultra"', 'test')
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = 'test', updated_at = now();
UPDATE ops.setting SET value = 'false' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, daily_request_budget = 60 WHERE key = 'anthropic-agents';
INSERT INTO auth.app_user (username, display_name, role) VALUES ('ag6-person', 'AG6 person', 'member')
ON CONFLICT (username) DO NOTHING;
"""


# ---------------------------------------------------------------- the mock /fire endpoint


@dataclass
class FireResponse:
    status_code: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)
    body: Any = None

    def json(self) -> Any:
        return self.body


class MockFire:
    """Mock of POST /v1/claude_code/routines/{id}/fire. It checks each request like the real endpoint.

    A request without the bearer token of its trigger, or without anthropic-version, gets 401.
    responses is a script. Each request takes the next item. The last item repeats.
    """

    def __init__(self, responses: Sequence[FireResponse | Exception] | None = None) -> None:
        self.responses = list(responses or [FireResponse()])
        self.calls: list[dict[str, Any]] = []

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> FireResponse:
        self.calls.append({"method": method, "url": url, "provider_key": provider_key, **kwargs})
        item = self.responses[min(len(self.calls), len(self.responses)) - 1]
        if isinstance(item, Exception):
            raise item
        headers = {k.lower(): v for k, v in kwargs.get("headers", {}).items()}
        expected = {FAV_TRIGGER: FAV_TOKEN, CAND_TRIGGER: CAND_TOKEN}
        trig = url.split("/routines/", 1)[1].split("/", 1)[0]
        if (
            headers.get("authorization") != f"Bearer {expected.get(trig)}"
            or "anthropic-version" not in headers
        ):
            return FireResponse(401, body={"type": "error"})
        if item.status_code == 200 and item.body is None:
            n = len(self.calls)
            return FireResponse(
                200,
                body={
                    "claude_code_session_id": f"session_{n}",
                    "claude_code_session_url": f"https://claude.ai/code/session_{n}",
                },
            )
        return item

    def job_texts(self) -> list[str]:
        return [c["json"]["text"] for c in self.calls]


class StaticTokens:
    def __init__(self, tokens: Mapping[str, str | None]) -> None:
        self.tokens = dict(tokens)

    def token_for(self, task: str) -> str | None:
        return self.tokens.get(task)


TOKENS = StaticTokens({"favorite": FAV_TOKEN, "candidates": CAND_TOKEN})


# ---------------------------------------------------------------- fixtures and helpers


@pytest.fixture
def ag6(db: dict[str, str]) -> Iterator[dict[str, str]]:
    triggers = Jsonb({"favorite": FAV_TRIGGER, "candidates": CAND_TRIGGER})
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(AG6_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(
            """
            INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.triggers', %s, 'test')
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = 'test'
            """,
            (triggers,),
        )
    af.reset_warnings()
    yield db


@pytest.fixture
def su(ag6: dict[str, str]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(ag6["dsn"], autocommit=True) as conn:
        yield conn


def one(conn: psycopg.Connection, query: str, *args: object) -> Any:
    row = conn.execute(query, args).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return row[0]


def new_listing(su: psycopg.Connection) -> int:
    key = "ag6-" + secrets.token_hex(6)
    return int(
        one(
            su,
            """
            INSERT INTO core.listing (address_line, address_key, geom, status, list_price, source_id,
                                      created_by, updated_by)
            VALUES (%s, %s, 'SRID=4326;POINT(-111.9 40.7)', 'active', 650000,
                    (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'test', 'test')
            RETURNING id
            """,
            key,
            key + "|84101",
        )
    )


def favorite(su: psycopg.Connection, listing_id: int, on: bool = True) -> None:
    su.execute(
        """
        INSERT INTO core.note (entity_type, entity_id, author_user_id, via, is_favorite, tags)
        VALUES ('listing', %s, (SELECT id FROM auth.app_user WHERE username = 'ag6-person'),
                'ui', %s, '{ag6}')
        ON CONFLICT (entity_type, entity_id, author_user_id) DO UPDATE SET is_favorite = EXCLUDED.is_favorite
        """,
        (listing_id, on),
    )


def add_job(
    su: psycopg.Connection,
    kind: str = "favorite_research",
    *,
    listing_id: int | None = None,
    origin: str | None = None,
    state: str = "queued",
    not_before: datetime | None = None,
    created_at: datetime | None = None,
    attempts: int = 0,
    fired_at: datetime | None = None,
    lease_until: datetime | None = None,
    finished_at: datetime | None = None,
    session_url: str | None = None,
) -> int:
    if origin is None:
        origin = "favorite" if kind == "favorite_research" else "schedule"
    claimed = state == "claimed"
    error = "test failure" if state == "failed" else None
    if state in ("done", "failed", "cancelled") and finished_at is None:
        finished_at = NOW - timedelta(days=1)
    return int(
        one(
            su,
            """
            INSERT INTO jobs.agent_job (kind, listing_id, requested_by, origin, state, not_before, created_at,
                                        attempts, fired_at, claimed_at, lease_until, claim_token_hash,
                                        finished_at, error, session_url)
            VALUES (%s, %s, 'test', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            kind,
            listing_id,
            origin,
            state,
            not_before or NOW - timedelta(minutes=1),
            created_at or NOW - timedelta(minutes=40),
            attempts,
            fired_at,
            (lease_until - timedelta(hours=2)) if claimed and lease_until else None,
            lease_until if claimed else None,
            secrets.token_bytes(32) if claimed else None,
            finished_at,
            error,
            session_url,
        )
    )


def fav_job(su: psycopg.Connection, **kw: Any) -> tuple[int, int]:
    listing = new_listing(su)
    favorite(su, listing)
    return add_job(su, "favorite_research", listing_id=listing, **kw), listing


def job(su: psycopg.Connection, job_id: int) -> dict[str, Any]:
    cur = su.execute("SELECT * FROM jobs.agent_job WHERE id = %s", (job_id,))
    cols = [d.name for d in cur.description or []]
    row = cur.fetchone()
    assert row is not None
    return dict(zip(cols, row, strict=True))


def setting(su: psycopg.Connection, key: str) -> Any:
    row = su.execute("SELECT value FROM ops.setting WHERE key = %s", (key,)).fetchone()
    return None if row is None else row[0]


def notices(su: psycopg.Connection) -> list[dict[str, Any]]:
    cur = su.execute("SELECT kind, severity, title, body, refs FROM ops.notification ORDER BY id")
    return [dict(zip(["kind", "severity", "title", "body", "refs"], r, strict=True)) for r in cur.fetchall()]


def tick(
    dsn: str,
    egress: MockFire | None,
    now: datetime = NOW,
    tokens: af.TriggerTokens = TOKENS,
) -> af.TickReport:
    async def go() -> af.TickReport:
        pool = fakes.worker_pool(dsn)
        await pool.open(wait=True)
        try:
            return await af.agents_tick(pool, egress=egress, tokens=tokens, now=now)  # type: ignore[arg-type]
        finally:
            await pool.close()

    return asyncio.run(go())


def queue(dsn: str, kind: str, now: datetime = NOW, **kw: Any) -> af.QueueResult:
    async def go() -> af.QueueResult:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            return await af.queue_agent_job(conn, kind, now=now, **kw)

    return asyncio.run(go())


# ---------------------------------------------------------------- fire responses


def test_200_fires_with_the_headers_and_only_the_job_id(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fav, _ = fav_job(su)
    cand = add_job(su, "candidate_screen")
    mock = MockFire()
    report = tick(ag6["worker"], mock)

    assert sorted(report.fired) == sorted([fav, cand])
    assert len(mock.calls) == 2
    for call in mock.calls:
        headers = call["headers"]
        assert headers["anthropic-version"] == af.ANTHROPIC_VERSION
        assert headers["anthropic-beta"] == af.ANTHROPIC_BETA
        assert call["method"] == "POST"
        assert call["provider_key"] == "anthropic-agents"
        assert set(call["json"]) == {"text"}
    urls = {c["json"]["text"]: c["url"] for c in mock.calls}
    assert urls[f"job:{fav}"] == f"https://api.anthropic.com/v1/claude_code/routines/{FAV_TRIGGER}/fire"
    assert urls[f"job:{cand}"] == f"https://api.anthropic.com/v1/claude_code/routines/{CAND_TRIGGER}/fire"
    row = job(su, fav)
    assert row["state"] == "fired"
    assert row["fired_at"] == NOW
    assert row["session_url"].startswith("https://claude.ai/code/session_")
    assert row["attempts"] == 0


def test_429_with_retry_after_120_moves_not_before(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fav, _ = fav_job(su)
    tick(ag6["worker"], MockFire([FireResponse(429, {"Retry-After": "120"})]))
    row = job(su, fav)
    assert row["state"] == "queued"
    assert row["not_before"] == NOW + timedelta(seconds=120)
    assert row["attempts"] == 0
    assert notices(su) == []


def test_503_keeps_the_job_queued_and_stops_the_tick(ag6: dict[str, str], su: psycopg.Connection) -> None:
    first, _ = fav_job(su, not_before=NOW - timedelta(minutes=5))
    second, _ = fav_job(su, not_before=NOW - timedelta(minutes=2))
    mock = MockFire([FireResponse(503)])
    tick(ag6["worker"], mock)
    assert mock.job_texts() == [f"job:{first}"]
    assert job(su, first)["not_before"] == NOW + timedelta(minutes=5)
    assert job(su, second)["state"] == "queued"


def test_400_gives_failed_and_a_notice(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fav, _ = fav_job(su)
    tick(ag6["worker"], MockFire([FireResponse(400, body={"type": "error"})]))
    row = job(su, fav)
    assert row["state"] == "failed"
    assert row["finished_at"] == NOW
    assert "HTTP 400" in row["error"]
    (notice,) = notices(su)
    assert notice["kind"] == "agents.fire_refused"
    assert notice["refs"]["job_id"] == fav
    assert setting(su, "agents.paused") is False


@pytest.mark.parametrize("status", [401, 403, 404])
def test_invalid_token_fails_pauses_and_notifies(
    ag6: dict[str, str], su: psycopg.Connection, status: int
) -> None:
    first, _ = fav_job(su, not_before=NOW - timedelta(minutes=5))
    second, _ = fav_job(su, not_before=NOW - timedelta(minutes=2))
    mock = MockFire([FireResponse(status)])
    tick(ag6["worker"], mock)
    assert mock.job_texts() == [f"job:{first}"]
    row = job(su, first)
    assert row["state"] == "failed"
    assert row["error"] == f"Trigger token invalid (HTTP {status})."
    assert setting(su, "agents.paused") is True
    (notice,) = notices(su)
    assert notice["title"] == "Trigger token invalid"
    assert notice["severity"] == "alert"
    assert job(su, second)["state"] == "queued"
    # The pause stops the next tick too.
    tick(ag6["worker"], mock, now=NOW + timedelta(minutes=1))
    assert len(mock.calls) == 1


def test_a_wrong_token_file_gets_401_from_the_mock(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fav, _ = fav_job(su)
    wrong = StaticTokens({"favorite": "sk-ant-oat01-" + "W" * 30})
    tick(ag6["worker"], MockFire(), tokens=wrong)
    assert job(su, fav)["state"] == "failed"
    assert setting(su, "agents.paused") is True


def test_network_error_keeps_the_job_queued(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fav, _ = fav_job(su)
    report = tick(ag6["worker"], MockFire([TimeoutError("read timeout")]))
    row = job(su, fav)
    assert row["state"] == "queued"
    assert row["not_before"] == NOW + af.NETWORK_RETRY
    assert report.deferred[fav] == "network_error"
    # The request can have started a session. The fire counts as an attempt and as a fire.
    assert row["attempts"] == 1
    assert row["fired_at"] == NOW


# ---------------------------------------------------------------- fire limits


@pytest.mark.parametrize(
    "answer", [FireResponse(500), FireResponse(502), FireResponse(503), TimeoutError("read timeout")]
)
def test_a_fire_with_no_clear_answer_repeats_at_most_3_times(
    ag6: dict[str, str], su: psycopg.Connection, answer: FireResponse | Exception
) -> None:
    fav, listing = fav_job(su)
    mock = MockFire([answer])
    reports = [tick(ag6["worker"], mock, now=NOW + timedelta(minutes=6 * i)) for i in range(12)]
    assert mock.job_texts() == [f"job:{fav}"] * af.MAX_ATTEMPTS
    row = job(su, fav)
    assert row["state"] == "failed"
    assert row["attempts"] == af.MAX_ATTEMPTS
    assert row["finished_at"] is not None
    assert "no clear answer" in row["error"]
    assert sum(fav in r.failed for r in reports) == 1
    (notice,) = [n for n in notices(su) if n["kind"] == "agents.job_failed"]
    assert notice["refs"]["job_id"] == fav
    assert notice["refs"]["listing_id"] == listing


def test_429_does_not_count_as_an_attempt(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fav, _ = fav_job(su)
    mock = MockFire([FireResponse(429, {"Retry-After": "60"})])
    for i in range(5):
        tick(ag6["worker"], mock, now=NOW + timedelta(minutes=2 * i))
    row = job(su, fav)
    assert (row["state"], row["attempts"], row["fired_at"]) == ("queued", 0, None)
    assert len(mock.calls) == 5


class LedgerMockFire(MockFire):
    """MockFire that writes one ledger row for each request, as scout.egress does."""

    def __init__(self, su: psycopg.Connection, responses: Sequence[FireResponse | Exception] | None = None):
        super().__init__(responses)
        self.su = su
        self.now = NOW

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> FireResponse:
        self.su.execute(
            """
            INSERT INTO jobs.request_log (at, container, provider_key, host, method, outcome)
            VALUES (%s, 'worker', %s, 'api.anthropic.com', 'POST', 'ok')
            """,
            (self.now, provider_key),
        )
        return await super().request(method, url, provider_key=provider_key, run_id=run_id, **kwargs)


def ledger_row(su: psycopg.Connection, at: datetime, outcome: str = "ok") -> None:
    su.execute(
        """
        INSERT INTO jobs.request_log (at, container, provider_key, host, method, outcome)
        VALUES (%s, 'worker', 'anthropic-agents', 'api.anthropic.com', 'POST', %s)
        """,
        (at, outcome),
    )


def test_the_daily_request_budget_of_the_provider_stops_the_fires(
    ag6: dict[str, str], su: psycopg.Connection
) -> None:
    su.execute("UPDATE jobs.provider SET daily_request_budget = 3 WHERE key = 'anthropic-agents'")
    # Yesterday and refused requests do not count. One request of today counts.
    ledger_row(su, af.day_start(NOW) - timedelta(minutes=1))
    ledger_row(su, NOW - timedelta(hours=1), "budget")
    ledger_row(su, NOW - timedelta(hours=1), "denied")
    ledger_row(su, NOW - timedelta(hours=1), "paused")
    ledger_row(su, NOW - timedelta(hours=1), "timeout")
    jobs = [fav_job(su, not_before=NOW - timedelta(minutes=10 - i))[0] for i in range(4)]
    mock = LedgerMockFire(su)
    report = tick(ag6["worker"], mock)
    assert mock.job_texts() == [f"job:{jobs[0]}", f"job:{jobs[1]}"]
    assert report.skipped == "daily_budget"
    assert report.deferred[jobs[2]] == "daily_budget"
    assert job(su, jobs[2])["state"] == "queued"
    # The next tick of the same day sends nothing and writes no second notice.
    mock.now = NOW + timedelta(minutes=1)
    tick(ag6["worker"], mock, now=mock.now)
    assert len(mock.calls) == 2
    limit_notices = [n for n in notices(su) if n["kind"] == "agents.daily_fire_limit"]
    assert len(limit_notices) == 1
    assert limit_notices[0]["refs"]["limit"] == 3
    # The next local day fires again. The two fired jobs end first, so that no repair fires them again.
    su.execute(
        "UPDATE jobs.agent_job SET state = 'done', finished_at = %s WHERE id = ANY(%s)", (NOW, jobs[:2])
    )
    mock.now = af.day_start(NOW) + timedelta(days=1, minutes=1)
    tick(ag6["worker"], mock, now=mock.now)
    assert mock.job_texts()[2:] == [f"job:{jobs[2]}", f"job:{jobs[3]}"]


def test_the_daily_budget_counts_the_fires_of_the_tick_without_a_ledger(
    ag6: dict[str, str], su: psycopg.Connection
) -> None:
    su.execute("UPDATE jobs.provider SET daily_request_budget = 2 WHERE key = 'anthropic-agents'")
    for i in range(4):
        fav_job(su, not_before=NOW - timedelta(minutes=10 - i))
    mock = MockFire()
    report = tick(ag6["worker"], mock)
    assert len(mock.calls) == 2
    assert report.skipped == "daily_budget"


def test_a_null_daily_budget_uses_the_code_limit(ag6: dict[str, str], su: psycopg.Connection) -> None:
    su.execute("UPDATE jobs.provider SET daily_request_budget = NULL WHERE key = 'anthropic-agents'")
    for _ in range(af.DEFAULT_DAILY_FIRE_LIMIT):
        ledger_row(su, NOW - timedelta(hours=1))
    fav, _ = fav_job(su)
    mock = MockFire()
    report = tick(ag6["worker"], mock)
    assert mock.calls == []
    assert report.deferred[fav] == "daily_budget"


# ---------------------------------------------------------------- fired_at after an early claim


class ClaimingMockFire(MockFire):
    """MockFire whose cloud session claims the job before the 200 response arrives."""

    def __init__(self, su: psycopg.Connection) -> None:
        super().__init__()
        self.su = su

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> FireResponse:
        job_id = int(kwargs["json"]["text"].split(":", 1)[1])
        self.su.execute(
            """
            UPDATE jobs.agent_job SET state = 'claimed', claimed_at = %s, lease_until = %s,
                   claim_token_hash = %s
             WHERE id = %s AND state = 'queued'
            """,
            (NOW, NOW + timedelta(hours=2), secrets.token_bytes(32), job_id),
        )
        return await super().request(method, url, provider_key=provider_key, run_id=run_id, **kwargs)


def test_an_early_claim_keeps_fired_at_and_the_weekly_limit_counts_it(
    ag6: dict[str, str], su: psycopg.Connection
) -> None:
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.caps', %s, 'test')",
        (Jsonb({"favorite_weekly": 1}),),
    )
    first, _ = fav_job(su)
    report = tick(ag6["worker"], ClaimingMockFire(su))
    assert report.fired == [first]
    row = job(su, first)
    assert row["state"] == "claimed"
    assert row["fired_at"] == NOW
    assert row["session_url"].startswith("https://claude.ai/code/session_")
    # The weekly limit of 1 is used. The next favorite job waits until Monday.
    second, _ = fav_job(su)
    mock = MockFire()
    report = tick(ag6["worker"], mock, now=NOW + timedelta(minutes=1))
    assert mock.calls == []
    assert report.deferred[second] == "weekly_limit"


def test_an_early_claim_counts_for_the_daily_candidate_run(
    ag6: dict[str, str], su: psycopg.Connection
) -> None:
    first = add_job(su, "candidate_screen")
    tick(ag6["worker"], ClaimingMockFire(su))
    assert job(su, first)["fired_at"] == NOW
    su.execute("UPDATE jobs.agent_job SET state = 'done', finished_at = %s WHERE id = %s", (NOW, first))
    second = add_job(su, "candidate_screen", not_before=NOW)
    mock = MockFire()
    report = tick(ag6["worker"], mock, now=NOW + timedelta(minutes=1))
    assert mock.calls == []
    assert report.deferred[second] == "daily_run_limit"


# ---------------------------------------------------------------- repair rules


def test_fired_without_a_claim_after_30_minutes_goes_back_to_queued(
    ag6: dict[str, str], su: psycopg.Connection
) -> None:
    late, _ = fav_job(su, state="fired", fired_at=NOW - timedelta(minutes=30))
    recent, _ = fav_job(su, state="fired", fired_at=NOW - timedelta(minutes=29))
    mock = MockFire()
    report = tick(ag6["worker"], mock)
    assert late in report.requeued
    assert job(su, recent)["state"] == "fired"
    # The repaired job fires again in the same tick, because its not_before is now.
    assert mock.job_texts() == [f"job:{late}"]
    row = job(su, late)
    assert row["state"] == "fired"
    assert row["attempts"] == 1


def test_expired_lease_goes_back_to_queued(ag6: dict[str, str], su: psycopg.Connection) -> None:
    jid, _ = fav_job(su, state="claimed", lease_until=NOW - timedelta(seconds=1))
    live, _ = fav_job(su, state="claimed", lease_until=NOW + timedelta(minutes=5))
    su.execute("INSERT INTO jobs.agent_run (job_id, task) VALUES (%s, 'favorite')", (jid,))
    su.execute("UPDATE jobs.agent_job SET not_before = %s WHERE id = %s", (NOW + timedelta(hours=1), jid))
    report = tick(ag6["worker"], None)
    assert report.requeued == [jid]
    row = job(su, jid)
    assert row["state"] == "queued"
    assert row["attempts"] == 1
    assert row["claim_token_hash"] is None
    assert row["lease_until"] is None
    assert row["not_before"] == NOW
    assert one(su, "SELECT outcome FROM jobs.agent_run WHERE job_id = %s", jid) == "lease_expired"
    assert job(su, live)["state"] == "claimed"


def test_attempt_3_gives_failed(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fired, _ = fav_job(
        su,
        state="fired",
        attempts=2,
        fired_at=NOW - timedelta(minutes=31),
        session_url="https://claude.ai/code/session_9",
    )
    leased, _ = fav_job(su, state="claimed", attempts=2, lease_until=NOW - timedelta(minutes=1))
    mock = MockFire()
    report = tick(ag6["worker"], mock)
    assert sorted(report.failed) == sorted([fired, leased])
    for jid in (fired, leased):
        row = job(su, jid)
        assert row["state"] == "failed"
        assert row["attempts"] == 3
        assert row["finished_at"] == NOW
    assert mock.calls == []
    texts = [n["body"] for n in notices(su) if n["kind"] == "agents.job_failed"]
    assert len(texts) == 2
    assert any("https://claude.ai/code/session_9" in t for t in texts)


# ---------------------------------------------------------------- start checks


def test_unfavorite_before_not_before_gives_cancelled(ag6: dict[str, str], su: psycopg.Connection) -> None:
    listing = new_listing(su)
    favorite(su, listing)
    result = queue(
        ag6["worker"], "favorite_research", listing_id=listing, origin="favorite", requested_by="user:1"
    )
    assert result.created
    assert job(su, result.job_id)["not_before"] == NOW + timedelta(minutes=10)
    mock = MockFire()
    # Before not_before: no fire, no change.
    tick(ag6["worker"], mock, now=NOW + timedelta(minutes=5))
    assert job(su, result.job_id)["state"] == "queued"
    favorite(su, listing, on=False)
    report = tick(ag6["worker"], mock, now=NOW + timedelta(minutes=11))
    assert report.cancelled == [result.job_id]
    assert job(su, result.job_id)["state"] == "cancelled"
    assert mock.calls == []


def test_a_chat_job_runs_without_a_favorite(ag6: dict[str, str], su: psycopg.Connection) -> None:
    listing = new_listing(su)
    result = queue(
        ag6["worker"], "favorite_research", listing_id=listing, origin="chat", requested_by="user:1"
    )
    assert job(su, result.job_id)["not_before"] == NOW
    mock = MockFire()
    tick(ag6["worker"], mock)
    assert mock.job_texts() == [f"job:{result.job_id}"]


def test_the_pause_switch_stops_all_fires(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fav_job(su)
    add_job(su, "candidate_screen")
    mock = MockFire()
    for value in ("true", '{"paused": true}', '"off"', "null"):
        su.execute("UPDATE ops.setting SET value = %s::jsonb WHERE key = 'agents.paused'", (value,))
        assert tick(ag6["worker"], mock).skipped == "paused"
    su.execute("DELETE FROM ops.setting WHERE key = 'agents.paused'")
    assert tick(ag6["worker"], mock).skipped == "paused"
    assert mock.calls == []
    su.execute("INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.paused', 'false', 'test')")
    tick(ag6["worker"], mock)
    assert len(mock.calls) == 2


def test_the_egress_switches_stop_all_fires(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fav_job(su)
    mock = MockFire()
    su.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'egress.global_pause'")
    assert tick(ag6["worker"], mock).skipped == "egress_refused"
    su.execute("UPDATE ops.setting SET value = 'false' WHERE key = 'egress.global_pause'")
    su.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'anthropic-agents'")
    assert tick(ag6["worker"], mock).skipped == "egress_refused"
    assert mock.calls == []


def test_provider_row_and_plan_setting(superuser: psycopg.Connection) -> None:
    row = superuser.execute(
        "SELECT hosts, path_prefixes, daily_request_budget FROM jobs.provider WHERE key = 'anthropic-agents'"
    ).fetchone()
    assert row == (["api.anthropic.com"], ["/v1/claude_code/routines/"], 60)
    assert setting(superuser, "agents.plan") in ("ultra", "max")


def test_no_egress_client_fires_nothing_but_repairs_run(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fav, _ = fav_job(su)
    late, _ = fav_job(su, state="fired", fired_at=NOW - timedelta(hours=1))
    report = tick(ag6["worker"], None)
    assert report.skipped == "no_egress"
    assert report.requeued == [late]
    assert job(su, fav)["state"] == "queued"


def test_missing_trigger_or_token_keeps_jobs_queued(ag6: dict[str, str], su: psycopg.Connection) -> None:
    fav, _ = fav_job(su)
    cand = add_job(su, "candidate_screen")
    mock = MockFire()
    su.execute(
        "UPDATE ops.setting SET value = %s WHERE key = 'agents.triggers'",
        (Jsonb({"favorite": FAV_TRIGGER, "candidates": "not a trigger"}),),
    )
    report = tick(ag6["worker"], mock, tokens=StaticTokens({"favorite": None, "candidates": CAND_TOKEN}))
    assert mock.calls == []
    assert report.deferred == {fav: "no_trigger", cand: "no_trigger"}
    assert job(su, fav)["state"] == "queued"


def test_the_weekly_limit_moves_job_11_to_the_next_monday(
    ag6: dict[str, str], su: psycopg.Connection
) -> None:
    monday = af.week_start(NOW)
    for i in range(10):
        fav_job(
            su, state="done", fired_at=monday + timedelta(hours=1 + i), finished_at=NOW - timedelta(hours=1)
        )
    # A fire of the last week does not count.
    fav_job(su, state="done", fired_at=monday - timedelta(hours=1))
    job11, _ = fav_job(su)
    mock = MockFire()
    report = tick(ag6["worker"], mock)
    assert mock.calls == []
    assert report.deferred[job11] == "weekly_limit"
    row = job(su, job11)
    assert row["state"] == "queued"
    assert row["not_before"] == af.next_monday(NOW)
    assert af.next_monday(NOW).isoformat() == "2026-11-23T00:00:00-07:00"
    # On Monday the job fires.
    tick(ag6["worker"], mock, now=af.next_monday(NOW) + timedelta(minutes=1))
    assert mock.job_texts() == [f"job:{job11}"]


def test_collectors_make_a_job_wait_30_minutes_or_less(ag6: dict[str, str], su: psycopg.Connection) -> None:
    calls: list[int] = []

    async def never_ready(conn: object, listing_id: int, created_at: datetime) -> bool:
        calls.append(listing_id)
        return False

    af.register_collector_check("ag6-test", never_ready)
    try:
        fav, listing = fav_job(su, created_at=NOW - timedelta(minutes=12))
        mock = MockFire()
        report = tick(ag6["worker"], mock)
        assert report.deferred[fav] == "collectors"
        assert calls == [listing]
        tick(ag6["worker"], mock, now=NOW + timedelta(minutes=18))
        assert mock.job_texts() == [f"job:{fav}"]
    finally:
        af.unregister_collector_check("ag6-test")


# ---------------------------------------------------------------- candidate jobs


def test_second_day_pool_build_with_an_open_candidate_job_sends_no_fire(
    ag6: dict[str, str], su: psycopg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    mock = MockFire()
    day1 = queue(ag6["worker"], "candidate_screen", origin="schedule", requested_by="schedule")
    assert day1.created
    tick(ag6["worker"], mock)
    assert mock.job_texts() == [f"job:{day1.job_id}"]
    # The cloud session claims the job. The run is still open on the next day.
    day2_now = NOW + timedelta(days=1)
    su.execute(
        """
        UPDATE jobs.agent_job SET state = 'claimed', claimed_at = %s, lease_until = %s, claim_token_hash = %s
         WHERE id = %s
        """,
        (
            day2_now - timedelta(minutes=10),
            day2_now + timedelta(hours=2),
            secrets.token_bytes(32),
            day1.job_id,
        ),
    )
    caplog.set_level(logging.INFO, logger="scout.jobs.agents_fire")
    day2 = queue(ag6["worker"], "candidate_screen", now=day2_now, origin="schedule", requested_by="schedule")
    assert day2 == af.QueueResult(day1.job_id, False)
    assert any("candidate_job_open" in r.getMessage() for r in caplog.records)
    tick(ag6["worker"], mock, now=day2_now)
    assert len(mock.calls) == 1
    assert one(su, "SELECT count(*) FROM jobs.agent_job WHERE kind = 'candidate_screen'") == 1


def test_one_scheduled_and_one_chat_candidate_run_each_day(
    ag6: dict[str, str], su: psycopg.Connection
) -> None:
    add_job(su, "candidate_screen", origin="schedule", state="done", fired_at=NOW - timedelta(hours=2))
    second = add_job(su, "candidate_screen", origin="schedule")
    mock = MockFire()
    report = tick(ag6["worker"], mock)
    assert report.deferred[second] == "daily_run_limit"
    assert job(su, second)["not_before"] == datetime(2026, 11, 19, 7, 0, tzinfo=UTC)
    su.execute("UPDATE jobs.agent_job SET state = 'cancelled', finished_at = %s WHERE id = %s", (NOW, second))
    chat = add_job(su, "candidate_screen", origin="chat")
    tick(ag6["worker"], mock)
    assert mock.job_texts() == [f"job:{chat}"]


def test_plan_max_reduces_the_caps_and_fires_candidates_at_0530(
    ag6: dict[str, str], su: psycopg.Connection
) -> None:
    async def caps() -> af.AgentCaps:
        async with await psycopg.AsyncConnection.connect(ag6["worker"]) as conn:
            return await af.read_caps(conn)

    assert asyncio.run(caps()).main_daily == 30
    su.execute("UPDATE ops.setting SET value = '\"max\"' WHERE key = 'agents.plan'")
    got = asyncio.run(caps())
    assert (got.plan, got.main_daily, got.backlog_daily, got.verify_max) == ("max", 15, 0, 6)
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.caps', %s, 'test')",
        (Jsonb({"main_daily": 10, "verify_max": 9}),),
    )
    got = asyncio.run(caps())
    assert (got.main_daily, got.verify_max) == (10, 6)

    # 04:50 local time: a scheduled candidate job waits until 05:30. A chat job does not wait.
    early = datetime(2026, 11, 18, 11, 50, tzinfo=UTC)
    sched = add_job(su, "candidate_screen", origin="schedule", not_before=early - timedelta(minutes=1))
    mock = MockFire()
    report = tick(ag6["worker"], mock, now=early)
    assert report.deferred[sched] == "plan_start_time"
    assert job(su, sched)["not_before"] == datetime(2026, 11, 18, 12, 30, tzinfo=UTC)
    tick(ag6["worker"], mock, now=datetime(2026, 11, 18, 12, 30, tzinfo=UTC))
    assert mock.job_texts() == [f"job:{sched}"]


def test_three_failed_candidate_jobs_pause_the_candidate_fires(
    ag6: dict[str, str], su: psycopg.Connection
) -> None:
    for h in (5, 4, 3):
        add_job(su, "candidate_screen", state="failed", finished_at=NOW - timedelta(hours=h))
    cand = add_job(su, "candidate_screen")
    fav, _ = fav_job(su)
    mock = MockFire()
    report = tick(ag6["worker"], mock)
    assert setting(su, "agents.candidates_paused") is True
    assert report.deferred[cand] == "candidates_paused"
    assert mock.job_texts() == [f"job:{fav}"]
    assert [n["kind"] for n in notices(su)] == ["agents.candidates_paused"]
    # The owner turns the pause off. The old failures do not count again.
    su.execute(
        "UPDATE ops.setting SET value = 'false', updated_at = %s WHERE key = 'agents.candidates_paused'",
        (NOW - timedelta(minutes=1),),
    )
    tick(ag6["worker"], mock)
    assert mock.job_texts()[-1] == f"job:{cand}"


def test_the_worker_cannot_unpause_or_write_other_settings(ag6: dict[str, str]) -> None:
    with psycopg.connect(ag6["worker"], autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            conn.execute("SELECT jobs.agents_set_pause('egress.global_pause')")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE ops.setting SET value = 'false' WHERE key = 'agents.paused'")
        conn.execute("SELECT jobs.agents_set_pause('agents.paused')")
        assert one(conn, "SELECT value FROM ops.setting WHERE key = 'agents.paused'") is True


# ---------------------------------------------------------------- NOTIFY and secrets


def test_notify_on_each_state_change(ag6: dict[str, str], su: psycopg.Connection) -> None:
    listing = new_listing(su)
    with psycopg.connect(ag6["dsn"], autocommit=True) as listener:
        listener.execute("LISTEN agent_job")
        result = queue(
            ag6["worker"], "favorite_research", listing_id=listing, origin="button", requested_by="u"
        )
        tick(ag6["worker"], MockFire())
        tick(ag6["worker"], MockFire(), now=NOW + timedelta(minutes=31))  # repair, then fire again
        su.execute(
            "UPDATE jobs.agent_job SET session_url = 'https://claude.ai/x' WHERE id = %s", (result.job_id,)
        )
        payloads = [json.loads(n.payload) for n in listener.notifies(timeout=2, stop_after=4)]
    assert [(p["state"], p["old_state"]) for p in payloads] == [
        ("queued", None),
        ("fired", "queued"),
        ("queued", "fired"),
        ("fired", "queued"),
    ]
    assert all(p["id"] == result.job_id and p["origin"] == "button" for p in payloads)
    assert payloads[2]["attempts"] == 1
    assert all(len(json.dumps(p)) < 8000 for p in payloads)


def test_the_token_never_appears_in_a_log_line(
    ag6: dict[str, str], su: psycopg.Connection, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    caplog.set_level(logging.DEBUG)
    with psycopg.connect(ag6["dsn"], autocommit=True) as listener:
        listener.execute("LISTEN agent_job")
        fav_job(su)
        tick(ag6["worker"], MockFire())
        fav_job(su)
        tick(ag6["worker"], MockFire([RuntimeError(f"boom Bearer {FAV_TOKEN}")]))
        fav_job(su)
        fav_job(su, state="fired", fired_at=NOW - timedelta(hours=1), attempts=2)
        tick(ag6["worker"], MockFire([FireResponse(400)]), now=NOW + timedelta(minutes=10))
        fav_job(su)
        tick(ag6["worker"], MockFire([FireResponse(401)]), now=NOW + timedelta(minutes=20))
        payloads = [n.payload for n in listener.notifies(timeout=1)]
    (tmp_path / "agent_trigger_favorite").write_text(FAV_TOKEN)
    texts = [r.getMessage() for r in caplog.records] + [str(r.exc_text or "") for r in caplog.records]
    texts.append(repr(af.FileTriggerTokens(tmp_path)))
    texts += payloads
    texts += [json.dumps(n, default=str) for n in notices(su)]
    texts += [str(r[0]) for r in su.execute("SELECT error FROM jobs.agent_job WHERE error IS NOT NULL")]
    texts += [str(r[0]) for r in su.execute("SELECT value FROM ops.setting WHERE key LIKE 'agents.%%'")]
    assert caplog.records, "The test must capture log lines."
    assert {"fired", "failed"} <= {r[0] for r in su.execute("SELECT state FROM jobs.agent_job")}
    for token in (FAV_TOKEN, CAND_TOKEN):
        hits = [t for t in texts if token in t or token[-20:] in t]
        assert hits == [], f"The token appears in: {hits}"


def test_the_worker_maintenance_step_runs_the_agent_tick(ag6: dict[str, str], su: psycopg.Connection) -> None:
    from tests.jobs.test_runtime import run_worker

    su.execute("UPDATE ops.setting SET value = 'true' WHERE key = 'agents.paused'")
    jid, _ = fav_job(su, state="fired", fired_at=datetime.now(UTC) - timedelta(hours=1))

    async def body(rt: object) -> dict[str, Any]:
        return job(su, jid)

    # The first maintenance step runs before the runtime is ready.
    row = asyncio.run(run_worker(ag6["worker"], body))
    assert (row["state"], row["attempts"]) == ("queued", 1)
