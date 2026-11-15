# ruff: noqa: E501 - long SQL lines in the test helpers.
"""CH-7 tests of the cloud job bridge of the chat against a real database.

Set SCOUT_TEST_PG_URL (see tests/app/conftest.py). scout/ops/ci/app-db-tests.sh runs this module.
The module makes its own database with the CH-0 fixture rows (tests/plan/conftest.py): the persons Jason
(admin) and Anna (member), four listings and the AI-screened saved search "SLC 4 bed".

Acceptance checks (subsystem-shared-chat.md section 11 row CH-7, PLAN.md section 13.7 row CH-7):
- start_cloud_job writes a proposal card and no job.
- Start writes one job row with origin chat and not_before = now, and one watch row.
- The tap never calls /fire. Only the worker fires.
- Start on a listing with no favorite note gives a claimed job, not cancelled (mock session).
- Cancel on a queued card gives cancelled.
- A second Start for the same listing attaches a watch and writes no job.
- Job 11 of a week shows the Monday text.
- With a used daily quota or an empty pool, the tool returns not_possible, writes no card and fires nothing.
- A second chat scan in one day is refused.
- A job that is queued again after a fire shows "Waiting for plan limit".
- Each state change updates the card.
- done writes one job_result for each watching thread, built without an AI call.
- failed shows Try again.
PLAN.md delta: the tool is not on /mcp. tests/core/test_ch7_unit.py has that test.
The claim of a chat scan (only items of its search) is in tests/app/test_ch7_claim_db.py.
No test sends a network request. The fire endpoint is a mock object.
"""

from __future__ import annotations

import asyncio
import os
import secrets
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth.passwords import hash_password
from scout.core.chat import cloud_jobs as cj
from scout.core.chat.threads import ChatError
from scout.jobs import agents_fire
from tests.app.conftest import ORIGIN, PASSWORD, ROLE_PASSWORD, apply_migrations, make_env
from tests.app.test_ch2_threads_db import Person, _csrf, _login
from tests.plan.conftest import NOTES_SQL, SEED_SQL, _fixture_ids

FAV_TRIGGER = "trig_ch7_favorite"
CAND_TRIGGER = "trig_ch7_candidates"
TOKEN = "ch7-test-token-" + secrets.token_hex(12)

CH7_SEED_SQL = """
INSERT INTO core.saved_search (user_id, name, entity_type, filters, created_via)
SELECT id, 'SLC 4 bed', 'listing', '{}'::jsonb, 'ui' FROM auth.app_user WHERE username = 'jason';
INSERT INTO core.saved_search (user_id, name, entity_type, filters, created_via)
SELECT id, 'No criteria', 'listing', '{}'::jsonb, 'ui' FROM auth.app_user WHERE username = 'jason';
INSERT INTO core.photo_criterion (saved_search_id, key, label, definition, importance, weight, where_visible,
                                  keywords, photo_tags, sort, source_id, created_by, updated_by)
SELECT s.id, 'big_windows', 'Big windows', 'The living room has large windows.', 'must', 3, 'interior',
       '{windows}', '{Living}', 1, (SELECT id FROM core.source WHERE slug = 'ch0-test'), 'test', 'test'
  FROM core.saved_search s WHERE s.name = 'SLC 4 bed';
"""

CLEAN_SQL = """
DELETE FROM ops.outbox;
DELETE FROM core.research_report;
DELETE FROM core.candidate;
DELETE FROM core.screen_item;
DELETE FROM jobs.agent_job_watch;
DELETE FROM jobs.agent_run;
DELETE FROM ops.setting WHERE key IN ('agents.caps', 'agents.candidates_paused');
INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('agents.paused', 'false', 'test'), ('agents.plan', '"ultra"', 'test')
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_by = 'test', updated_at = now();
UPDATE ops.setting SET value = 'false' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true WHERE key = 'anthropic-agents';
UPDATE core.listing SET status = 'active', first_seen_at = now();
"""


@pytest.fixture(scope="module")
def ch7_db() -> Iterator[dict[str, Any]]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "ch7_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_worker", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            with conn.transaction():
                conn.execute(SEED_SQL)  # type: ignore[arg-type]
                conn.execute(NOTES_SQL)  # type: ignore[arg-type]
                conn.execute(CH7_SEED_SQL)  # type: ignore[arg-type]
                conn.execute(
                    "UPDATE auth.app_user SET pw_hash = %s WHERE username IN ('jason', 'anna', 'agent')",
                    (hash_password(PASSWORD),),
                )
            ids = _fixture_ids(conn)
            for key, search in (("search", "SLC 4 bed"), ("search_plain", "No criteria")):
                row = conn.execute("SELECT id FROM core.saved_search WHERE name = %s", (search,)).fetchone()
                assert row
                ids[key] = int(row[0])
        yield {
            "dsn": dsn,
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
            "ids": ids,
            "app": make_conninfo(**dict(params, user="scout_app", password=ROLE_PASSWORD)),
            "worker": make_conninfo(**dict(params, user="scout_worker", password=ROLE_PASSWORD)),
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def ch7_settings(ch7_db: dict) -> Settings:
    return load_settings(
        make_env(
            SCOUT_DB_HOST=ch7_db["host"], SCOUT_DB_PORT=str(ch7_db["port"]), SCOUT_DB_NAME=ch7_db["name"]
        )
    )


@pytest.fixture
def su(ch7_db: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(ch7_db["dsn"], autocommit=True) as conn:
        # Chat messages point to jobs. Remove the job links, then the jobs. No role deletes a chat row.
        conn.execute("UPDATE core.chat_message SET job_id = NULL WHERE job_id IS NOT NULL")
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute("DELETE FROM jobs.agent_pool_build")
        conn.execute("DELETE FROM jobs.agent_job")
        conn.execute(
            "INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.triggers', %s, 'test')"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (Jsonb({"favorite": FAV_TRIGGER, "candidates": CAND_TRIGGER}),),
        )
        yield conn


@pytest.fixture
def ids(ch7_db: dict) -> dict[str, int]:
    return ch7_db["ids"]


def _person(settings: Settings, ids: dict, username: str) -> Iterator[Person]:
    with TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        _login(c, username)
        yield Person(c, ids[username])


@pytest.fixture(scope="module")
def jason(ch7_settings: Settings, ch7_db: dict) -> Iterator[Person]:
    yield from _person(ch7_settings, ch7_db["ids"], "jason")


@pytest.fixture(scope="module")
def anna(ch7_settings: Settings, ch7_db: dict) -> Iterator[Person]:
    yield from _person(ch7_settings, ch7_db["ids"], "anna")


# Helpers ----------------------------------------------------------------------------------------------


def arun(dsn: str, fn: Callable[[psycopg.AsyncConnection], Any]) -> Any:
    """Run fn(conn) on a connection of the role of dsn. Commit at the end."""

    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(dsn) as conn:
            out = await fn(conn)
            await conn.commit()
            return out

    return asyncio.run(main())


def propose(db: dict, thread_id: int, **kw: Any) -> dict[str, Any]:
    """Run the chat tool as the worker, as the AI turn of CH-4 does."""
    return arun(db["worker"], lambda conn: cj.propose(conn, thread_id=thread_id, **kw))


def sync(db: dict, role: str = "worker") -> cj.SyncReport:
    return arun(db[role], lambda conn: cj.sync_cards(conn))


def message(su: psycopg.Connection, message_id: int) -> dict[str, Any]:
    row = su.execute(
        "SELECT kind, author_kind, body, proposal, proposal_state, job_id, state, refs FROM core.chat_message"
        " WHERE id = %s",
        (message_id,),
    ).fetchone()
    assert row is not None
    return dict(
        zip(
            ("kind", "author_kind", "body", "proposal", "proposal_state", "job_id", "state", "refs"),
            row,
            strict=True,
        )
    )


def jobs(su: psycopg.Connection) -> list[dict[str, Any]]:
    cur = su.execute(
        "SELECT id, kind, listing_id, origin, params, requested_by, state, not_before, created_at, attempts"
        " FROM jobs.agent_job ORDER BY id"
    )
    names = [d.name for d in cur.description or ()]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def watches(su: psycopg.Connection) -> list[tuple]:
    return su.execute(
        "SELECT job_id, thread_id, message_id, created_by FROM jobs.agent_job_watch ORDER BY job_id, thread_id"
    ).fetchall()


def url(thread_id: int, message_id: int, action: str = "") -> str:
    return f"/api/threads/{thread_id}/messages/{message_id}/cloud-job" + (f"/{action}" if action else "")


def start(person: Person, thread_id: int, message_id: int) -> dict[str, Any]:
    r = person.post(url(thread_id, message_id, "start"))
    assert r.status_code == 200, r.text
    return r.json()


def research_card(db: dict, person: Person, listing_id: int, title: str = "Research") -> tuple[int, int]:
    """Return (thread id, proposal message id) of a new house research card."""
    thread_id = person.thread(title)
    out = propose(db, thread_id, kind="house_research", listing_id=listing_id, reason="The person asked.")
    assert out["status"] == "proposed", out
    return thread_id, int(out["proposal_message_id"])


class MockFire:
    """Mock of the fire endpoint. It records each request and returns 200 with a session URL."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": method, "url": url, **kwargs})
        n = len(self.calls)

        class Response:
            status_code = 200
            headers: dict[str, str] = {}

            def json(self) -> Any:
                return {"claude_code_session_url": f"https://claude.ai/code/session_{n}"}

        return Response()


class Tokens:
    def token_for(self, task: str) -> str | None:
        return TOKEN


def tick(db: dict, fire: MockFire, now: datetime | None = None) -> agents_fire.TickReport:
    """Run one tick of the agent queue as the worker."""

    async def main() -> agents_fire.TickReport:
        pool = AsyncConnectionPool(db["worker"], min_size=1, max_size=2, open=False)
        await pool.open()
        try:
            return await agents_fire.agents_tick(pool, egress=fire, tokens=Tokens(), now=now)  # type: ignore[arg-type]
        finally:
            await pool.close()

    return asyncio.run(main())


def claim(su: psycopg.Connection, job_id: int) -> int:
    """Claim a job as a mock cloud session does through start_agent_job. Return the run id."""
    su.execute(
        "UPDATE jobs.agent_job SET state = 'claimed', claimed_at = now(), lease_until = now() + interval '2 hours',"
        " claim_token_hash = sha256(%s::bytea) WHERE id = %s",
        (secrets.token_bytes(16), job_id),
    )
    row = su.execute(
        "INSERT INTO jobs.agent_run (job_id, task) SELECT id, CASE kind WHEN 'favorite_research' THEN 'favorite'"
        " ELSE 'candidates' END FROM jobs.agent_job WHERE id = %s RETURNING id",
        (job_id,),
    ).fetchone()
    assert row
    return int(row[0])


def finish(su: psycopg.Connection, job_id: int, state: str = "done", error: str | None = None) -> None:
    su.execute(
        "UPDATE jobs.agent_job SET state = %s, finished_at = now(), error = %s, lease_until = now(),"
        " claim_token_hash = NULL WHERE id = %s",
        (state, error, job_id),
    )


def fired_research_jobs(su: psycopg.Connection, count: int) -> None:
    """Insert done research jobs that fired in this week."""
    monday = agents_fire.week_start(datetime.now(UTC))
    for _ in range(count):
        su.execute(
            "INSERT INTO jobs.agent_job (kind, listing_id, origin, requested_by, state, fired_at, finished_at)"
            " VALUES ('favorite_research', (SELECT id FROM core.listing WHERE address_line = '400 N Boise St'),"
            " 'button', 'user:1', 'done', %s, %s)",
            (monday + timedelta(minutes=1), monday + timedelta(minutes=2)),
        )


# The proposal card ------------------------------------------------------------------------------------


def test_tool_writes_a_proposal_card_and_no_job(ch7_db: dict, su, jason: Person, ids: dict) -> None:
    thread_id = jason.thread("Example Ave")
    out = propose(
        ch7_db, thread_id, kind="house_research", listing_id=ids["listing_school"], reason="Anna asked.\nNow"
    )
    assert out["status"] == "proposed" and out["state"] == "waiting_for_tap"
    assert "Do not say that the action is done" in out["tell_user"]
    msg = message(su, out["proposal_message_id"])
    assert (msg["kind"], msg["author_kind"], msg["proposal_state"]) == ("proposal", "ai", "open")
    assert msg["proposal"]["tool"] == "start_cloud_job"
    assert msg["proposal"]["args"] == {
        "kind": "house_research",
        "listing_id": ids["listing_school"],
        "search_id": None,
        "reason": "Anna asked. Now",
    }
    assert [b["label"] for b in msg["proposal"]["buttons"]] == ["Start", "Not now"]
    assert msg["body"].startswith(
        "Start house research for 1234 E Example Ave, Millcreek? It runs in the cloud"
    )
    assert "Jason's Claude plan" in msg["body"]
    assert msg["refs"] == [{"entity_type": "listing", "entity_id": ids["listing_school"]}]
    assert jobs(su) == [] and watches(su) == []
    # The REST page of the thread shows the card.
    page = jason.get(f"/api/threads/{thread_id}/messages").json()["messages"]
    assert page[-1]["kind"] == "proposal" and page[-1]["proposal_state"] == "open"


def test_tool_refuses_bad_arguments(ch7_db: dict, su, jason: Person, ids: dict) -> None:
    thread_id = jason.thread("Bad arguments")
    for kw in (
        {"kind": "area_question"},
        {"kind": "house_research"},
        {"kind": "house_research", "listing_id": 999999},
        {"kind": "house_research", "listing_id": True},
        {"kind": "candidate_scan", "search_id": ids["search_plain"]},
        {"kind": "candidate_scan", "search_id": 999999},
    ):
        with pytest.raises(ChatError):
            propose(ch7_db, thread_id, **kw)
    journal = su.execute("SELECT id FROM core.chat_thread WHERE kind = 'journal'").fetchone()[0]
    with pytest.raises(ChatError) as exc:
        propose(ch7_db, journal, kind="house_research", listing_id=ids["listing_school"])
    assert exc.value.code == "read_only"
    assert su.execute(
        "SELECT count(*) FROM core.chat_message WHERE thread_id = %s", (thread_id,)
    ).fetchone() == (0,)
    assert jobs(su) == []


def test_not_now_closes_the_card_and_writes_no_job(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    thread_id, card = research_card(ch7_db, anna, ids["listing_plain"])
    r = anna.post(url(thread_id, card, "dismiss"))
    assert r.status_code == 200 and r.json() == {"status": "dismissed"}
    assert message(su, card)["proposal_state"] == "dismissed"
    assert jobs(su) == []
    r = anna.post(url(thread_id, card, "start"))
    assert r.status_code == 409 and r.headers["X-Scout-Error"] == "card_closed"
    assert jobs(su) == []


# Start ------------------------------------------------------------------------------------------------


def test_start_writes_one_job_one_watch_and_never_fires(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    before = datetime.now(UTC)
    requests_before = su.execute("SELECT count(*) FROM jobs.request_log").fetchone()
    out = start(anna, thread_id, card)
    assert out["status"] == "queued" and out["job_created"] is True
    rows = jobs(su)
    assert len(rows) == 1
    job = rows[0]
    assert (job["kind"], job["origin"], job["state"]) == ("favorite_research", "chat", "queued")
    assert job["listing_id"] == ids["listing_school"] and job["requested_by"] == f"user:{anna.id}"
    assert job["not_before"] == job["created_at"]
    assert before - timedelta(seconds=5) <= job["not_before"] <= datetime.now(UTC)
    assert job["id"] == out["job_id"]
    # One watch row. Its message is the live job card of the thread.
    assert watches(su) == [(job["id"], thread_id, out["status_message_id"], anna.id)]
    status_msg = message(su, out["status_message_id"])
    assert (status_msg["kind"], status_msg["author_kind"], status_msg["job_id"]) == (
        "job_status",
        "system",
        job["id"],
    )
    assert (status_msg["body"], status_msg["state"]) == ("Queued", "pending")
    closed = message(su, card)
    assert closed["proposal_state"] == "done"
    assert closed["proposal"]["result"]["job_id"] == job["id"] and closed["proposal"]["tapped_by"] == anna.id
    # The tap sends no request. The job is not fired.
    assert su.execute("SELECT count(*) FROM jobs.request_log").fetchone() == requests_before
    assert su.execute("SELECT fired_at FROM jobs.agent_job WHERE id = %s", (job["id"],)).fetchone() == (None,)
    # Audit rows of the tap, with ids only.
    audit = su.execute(
        "SELECT actor, channel, action, new_value FROM ops.audit_log WHERE table_name = 'jobs.agent_job'"
        " AND row_id = %s",
        (str(job["id"]),),
    ).fetchall()
    assert len(audit) == 1 and audit[0][:3] == (f"user:{anna.id}", "ui", "insert")
    assert audit[0][3]["origin"] == "chat" and audit[0][3]["thread_id"] == thread_id
    # A second tap on the same card is refused.
    r = anna.post(url(thread_id, card, "start"))
    assert r.status_code == 409
    assert len(jobs(su)) == 1 and len(watches(su)) == 1


def test_the_service_module_cannot_fire() -> None:
    """The bridge has no egress client and no fire call. Only scout.jobs.agents_fire sends the request."""
    from pathlib import Path

    import scout.api.cloud_jobs as api_module

    for module in (cj, api_module):
        text = Path(module.__file__ or "").read_text(encoding="utf-8")
        for word in (
            "_send_fire",
            "EgressClient",
            "scout.egress",
            "agents_tick",
            "fire_due_jobs",
            "FIRE_URL",
        ):
            assert word not in text, (module.__name__, word)


def test_chat_job_without_favorite_fires_and_is_claimed(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    listing = ids["listing_near"]
    assert su.execute(
        "SELECT count(*) FROM core.note WHERE entity_type = 'listing' AND entity_id = %s AND is_favorite",
        (listing,),
    ).fetchone() == (0,)
    thread_id, card = research_card(ch7_db, anna, listing)
    out = start(anna, thread_id, card)
    fire = MockFire()
    report = tick(ch7_db, fire, now=datetime.now(UTC) + timedelta(seconds=5))
    assert report.cancelled == [] and report.fired == [out["job_id"]]
    assert [c["json"] for c in fire.calls] == [{"text": f"job:{out['job_id']}"}]
    sync(ch7_db)
    assert message(su, out["status_message_id"])["body"] == "Starting in the cloud"
    claim(su, out["job_id"])
    assert su.execute("SELECT state FROM jobs.agent_job WHERE id = %s", (out["job_id"],)).fetchone() == (
        "claimed",
    )
    report = sync(ch7_db)
    assert report.updated == [out["status_message_id"]]
    assert message(su, out["status_message_id"])["body"] == "Running"
    # The admin sees the cloud session URL. The member does not.
    view = anna.get(url(thread_id, out["status_message_id"])).json()["card"]
    assert view["job_state"] == "claimed" and view["buttons"] == [] and "session_url" not in view


def test_admin_sees_the_session_url(ch7_db: dict, su, jason: Person, ids: dict) -> None:
    thread_id, card = research_card(ch7_db, jason, ids["listing_plain"])
    out = start(jason, thread_id, card)
    tick(ch7_db, MockFire(), now=datetime.now(UTC) + timedelta(seconds=5))
    view = jason.get(url(thread_id, out["status_message_id"])).json()["card"]
    assert view["session_url"] == "https://claude.ai/code/session_1"


def test_cancel_on_a_queued_card(ch7_db: dict, su, anna: Person, jason: Person, ids: dict) -> None:
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    out = start(anna, thread_id, card)
    view = anna.get(url(thread_id, out["status_message_id"])).json()["card"]
    assert view["text"] == "Queued" and view["buttons"] == [{"id": "cancel", "label": "Cancel"}]
    # The other person can also cancel. Both persons see each thread.
    r = jason.post(url(thread_id, out["status_message_id"], "cancel"))
    assert r.status_code == 200, r.text
    assert r.json()["card"]["job_state"] == "cancelled" and r.json()["card"]["buttons"] == []
    assert jobs(su)[0]["state"] == "cancelled"
    msg = message(su, out["status_message_id"])
    assert (msg["body"], msg["state"]) == ("Cancelled", "stopped")
    # A cancelled job never fires. A second cancel is refused.
    fire = MockFire()
    tick(ch7_db, fire, now=datetime.now(UTC) + timedelta(seconds=5))
    assert fire.calls == []
    r = jason.post(url(thread_id, out["status_message_id"], "cancel"))
    assert r.status_code == 409 and r.headers["X-Scout-Error"] == "not_queued"


def test_cancel_is_refused_for_a_started_job_and_for_another_origin(
    ch7_db: dict, su, anna: Person, ids: dict
) -> None:
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    out = start(anna, thread_id, card)
    tick(ch7_db, MockFire(), now=datetime.now(UTC) + timedelta(seconds=5))
    r = anna.post(url(thread_id, out["status_message_id"], "cancel"))
    assert r.status_code == 409 and r.headers["X-Scout-Error"] == "not_queued"
    # A favorite job of the UI: the chat card only watches it.
    su.execute(
        "INSERT INTO jobs.agent_job (kind, listing_id, origin, requested_by) VALUES"
        " ('favorite_research', %s, 'favorite', 'user:1')",
        (ids["listing_plain"],),
    )
    thread2, card2 = research_card(ch7_db, anna, ids["listing_plain"])
    out2 = start(anna, thread2, card2)
    assert out2["status"] == "watching" and out2["job_created"] is False
    view = anna.get(url(thread2, out2["status_message_id"])).json()["card"]
    assert view["buttons"] == []
    r = anna.post(url(thread2, out2["status_message_id"], "cancel"))
    assert r.status_code == 409 and r.headers["X-Scout-Error"] == "not_chat_job"


def test_second_start_attaches_a_watch_and_writes_no_job(
    ch7_db: dict, su, anna: Person, jason: Person, ids: dict
) -> None:
    listing = ids["listing_school"]
    thread1, card1 = research_card(ch7_db, anna, listing, "First")
    first = start(anna, thread1, card1)
    thread2, card2 = research_card(ch7_db, jason, listing, "Second")
    second = start(jason, thread2, card2)
    assert second["status"] == "watching" and second["job_created"] is False
    assert second["job_id"] == first["job_id"]
    assert len(jobs(su)) == 1
    assert [(w[0], w[1], w[3]) for w in watches(su)] == sorted(
        [(first["job_id"], thread1, anna.id), (first["job_id"], thread2, jason.id)]
    )
    # A second card in a thread that watches the job already adds no watch and no card.
    out = propose(ch7_db, thread2, kind="house_research", listing_id=listing)
    third = start(jason, thread2, out["proposal_message_id"])
    assert third["status"] == "watching" and third["status_message_id"] == second["status_message_id"]
    assert len(jobs(su)) == 1 and len(watches(su)) == 2


def test_job_11_of_a_week_shows_the_monday_text(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    fired_research_jobs(su, 10)
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    assert "Waits for the weekly research limit until Monday" in message(su, card)["body"]
    out = start(anna, thread_id, card)
    assert out["status"] == "queued"
    assert message(su, out["status_message_id"])["body"] == "Waits for the weekly research limit until Monday"
    # The worker does not fire the job. It moves the start to the next Monday. The card keeps the text.
    fire = MockFire()
    now = datetime.now(UTC) + timedelta(seconds=5)
    report = tick(ch7_db, fire, now=now)
    assert fire.calls == [] and report.deferred == {out["job_id"]: "weekly_limit"}
    job = [j for j in jobs(su) if j["id"] == out["job_id"]][0]
    assert job["not_before"] == agents_fire.next_monday(now)
    sync(ch7_db)
    assert message(su, out["status_message_id"])["body"] == "Waits for the weekly research limit until Monday"


def test_requeue_after_a_fire_shows_waiting_for_plan_limit(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    out = start(anna, thread_id, card)
    now = datetime.now(UTC) + timedelta(seconds=5)
    tick(ch7_db, MockFire(), now=now)
    # No session claims the job. After 30 minutes the repair rule puts it back in the queue.
    su.execute("UPDATE jobs.provider SET enabled = false WHERE key = 'anthropic-agents'")
    report = tick(ch7_db, MockFire(), now=now + timedelta(minutes=31))
    assert report.requeued == [out["job_id"]]
    sync(ch7_db)
    msg = message(su, out["status_message_id"])
    assert (msg["body"], msg["state"]) == ("Waiting for plan limit", "pending")
    view = anna.get(url(thread_id, out["status_message_id"])).json()["card"]
    assert view["buttons"] == []


# Results ----------------------------------------------------------------------------------------------


def test_done_writes_one_result_for_each_watching_thread(
    ch7_db: dict, su, anna: Person, jason: Person, ids: dict
) -> None:
    listing = ids["listing_school"]
    thread1, card1 = research_card(ch7_db, anna, listing, "First")
    first = start(anna, thread1, card1)
    thread2, card2 = research_card(ch7_db, jason, listing, "Second")
    second = start(jason, thread2, card2)
    job_id = first["job_id"]
    claim(su, job_id)
    items = [
        {"key": f"s{n}", "section": "summary", "type": "interpretation", "text": f"Summary point {n}."}
        for n in range(1, 8)
    ]
    items += [
        {"key": "q1", "section": "questions", "type": "question", "text": "Ask about the roof age."},
        {"key": "g1", "section": "gaps", "type": "gap", "text": "No HOA documents."},
        {"key": "g2", "section": "gaps", "type": "gap", "text": "No sewer record."},
    ]
    su.execute(
        "INSERT INTO core.research_report (listing_id, job_id, model, photo_set, items, word_count, source_count)"
        " VALUES (%s, %s, 'claude-opus-5-5', 'sha256:x', %s, 100, 0)",
        (listing, job_id, Jsonb(items)),
    )
    finish(su, job_id)
    usage_before = su.execute("SELECT count(*) FROM ops.ai_usage").fetchone()
    report = sync(ch7_db)
    assert len(report.results) == 2
    for thread_id, status_id in (
        (thread1, first["status_message_id"]),
        (thread2, second["status_message_id"]),
    ):
        card = message(su, status_id)
        assert (card["body"], card["state"]) == ("Done", "done")
        rows = su.execute(
            "SELECT body, author_kind, refs, state FROM core.chat_message WHERE thread_id = %s"
            " AND kind = 'job_result' AND job_id = %s",
            (thread_id, job_id),
        ).fetchall()
        assert len(rows) == 1
        body, author_kind, refs, state = rows[0]
        assert author_kind == "system" and state == "done"
        assert refs == [{"entity_type": "listing", "entity_id": listing}]
        lines = body.split("\n")
        assert lines[0] == "House research done: 1234 E Example Ave, Millcreek."
        assert lines[1:6] == [f"- Summary point {n}." for n in range(1, 6)]
        assert lines[6].startswith("Questions: 1. Gaps: 2.")
    # No AI call. A second sync adds nothing.
    assert su.execute("SELECT count(*) FROM ops.ai_usage").fetchone() == usage_before
    again = sync(ch7_db)
    assert again.results == [] and again.updated == []
    assert su.execute(
        "SELECT count(*) FROM core.chat_message WHERE kind = 'job_result' AND job_id = %s", (job_id,)
    ).fetchone() == (2,)
    # The next AI turn learns the state of the card from the server.
    cards = arun(ch7_db["worker"], lambda conn: cj.open_cards(conn, thread1))
    assert cards == [
        {"proposal_message_id": card1, "tool": "start_cloud_job", "state": "done", "job_state": "done"}
    ]


def test_failed_shows_try_again_and_retry_queues_a_new_job(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    out = start(anna, thread_id, card)
    claim(su, out["job_id"])
    finish(su, out["job_id"], "failed", "The research run ended without a report. More text follows here.")
    sync(ch7_db)
    msg = message(su, out["status_message_id"])
    assert (msg["body"], msg["state"]) == ("Failed: The research run ended without a report.", "failed")
    view = anna.get(url(thread_id, out["status_message_id"])).json()["card"]
    assert view["buttons"] == [{"id": "retry", "label": "Try again"}]
    assert su.execute(
        "SELECT count(*) FROM core.chat_message WHERE kind = 'job_result' AND thread_id = %s", (thread_id,)
    ).fetchone() == (0,)

    r = anna.post(url(thread_id, out["status_message_id"], "retry"))
    assert r.status_code == 200, r.text
    again = r.json()
    assert again["status"] == "queued" and again["job_id"] != out["job_id"]
    assert again["status_message_id"] != out["status_message_id"]
    new_job = [j for j in jobs(su) if j["id"] == again["job_id"]][0]
    assert (new_job["origin"], new_job["state"], new_job["listing_id"]) == (
        "chat",
        "queued",
        ids["listing_school"],
    )
    assert message(su, again["status_message_id"])["body"] == "Queued"
    # The old card offers no second Try again.
    view = anna.get(url(thread_id, out["status_message_id"])).json()["card"]
    assert view["buttons"] == [] and view["text"].startswith("Failed:")
    r = anna.post(url(thread_id, out["status_message_id"], "retry"))
    assert r.status_code == 409 and r.headers["X-Scout-Error"] == "not_failed"
    assert len(jobs(su)) == 2


# Candidate scan ---------------------------------------------------------------------------------------


def scan_card(db: dict, person: Person, search_id: int | None) -> tuple[int, dict[str, Any]]:
    thread_id = person.thread("Scan")
    return thread_id, propose(db, thread_id, kind="candidate_scan", search_id=search_id, reason="Scan now.")


def test_scan_proposal_and_start(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    thread_id, out = scan_card(ch7_db, anna, ids["search"])
    assert out["status"] == "proposed", out
    card = message(su, out["proposal_message_id"])
    # The four fixture listings are active and new. The dry run changes nothing.
    assert card["body"] == (
        "Scan up to 4 listings today for 'SLC 4 bed'? It runs in the cloud on Jason's Claude plan."
    )
    assert su.execute("SELECT count(*) FROM core.screen_item").fetchone() == (0,)
    assert jobs(su) == []

    res = start(anna, thread_id, out["proposal_message_id"])
    assert res["status"] == "queued" and res["job_created"] is True
    job = jobs(su)[0]
    assert (job["kind"], job["origin"], job["state"], job["listing_id"]) == (
        "candidate_screen",
        "chat",
        "queued",
        None,
    )
    assert job["params"] == {"search_id": ids["search"], "reason": "manual"}
    assert job["not_before"] == job["created_at"]
    assert su.execute(
        "SELECT count(*) FROM core.screen_item WHERE state = 'pool' AND saved_search_id = %s",
        (ids["search"],),
    ).fetchone() == (4,)
    # The app role wrote no build row. The next scheduled build keeps its start time.
    assert su.execute("SELECT count(*) FROM jobs.agent_pool_build").fetchone() == (0,)
    assert watches(su) == [(job["id"], thread_id, res["status_message_id"], anna.id)]

    # The worker fires. A mock session screens two listings. One becomes a candidate, one is weak.
    fire = MockFire()
    tick(ch7_db, fire, now=datetime.now(UTC) + timedelta(seconds=5))
    assert [c["json"] for c in fire.calls] == [{"text": f"job:{job['id']}"}]
    run_id = claim(su, job["id"])
    item_ids = [r[0] for r in su.execute("SELECT id FROM core.screen_item ORDER BY listing_id LIMIT 2")]
    su.execute(
        "UPDATE core.screen_item SET state = 'verified', result = 'match', run_id = %s WHERE id = %s",
        (run_id, item_ids[0]),
    )
    su.execute(
        "UPDATE core.screen_item SET state = 'screened', result = 'weak', run_id = %s WHERE id = %s",
        (run_id, item_ids[1]),
    )
    su.execute(
        "INSERT INTO core.candidate (listing_id, saved_search_id, verified, score, first_reviewed_at,"
        " last_reviewed_at) SELECT listing_id, saved_search_id, true, 7, now(), now() FROM core.screen_item"
        " WHERE id = %s",
        (item_ids[0],),
    )
    finish(su, job["id"])
    sync(ch7_db)
    row = su.execute(
        "SELECT body, refs FROM core.chat_message WHERE kind = 'job_result' AND thread_id = %s", (thread_id,)
    ).fetchone()
    assert row is not None
    assert row[0].startswith("Scan done: 1 new candidate, 1 weak match.")
    assert row[1] == [{"entity_type": "listing", "entity_id": ids["listing_school"]}]


def test_scan_for_all_searches(ch7_db: dict, su, anna: Person) -> None:
    thread_id, out = scan_card(ch7_db, anna, None)
    assert out["status"] == "proposed"
    assert "for all AI-screened searches?" in message(su, out["proposal_message_id"])["body"]
    res = start(anna, thread_id, out["proposal_message_id"])
    assert jobs(su)[0]["params"] == {"search_id": None, "reason": "manual"} and res["status"] == "queued"


def test_scan_with_an_empty_pool_is_not_possible(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    su.execute("UPDATE core.listing SET status = 'sold'")
    thread_id, out = scan_card(ch7_db, anna, ids["search"])
    assert out == {"status": "not_possible", "reason": "no_new_listings"}
    assert su.execute(
        "SELECT count(*) FROM core.chat_message WHERE thread_id = %s", (thread_id,)
    ).fetchone() == (0,)
    assert jobs(su) == []
    fire = MockFire()
    tick(ch7_db, fire)
    assert fire.calls == []


def test_scan_with_a_used_daily_quota_is_not_possible(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    # The scheduled run of today claimed the full quota. The caps setting lowers the quota to 2.
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('agents.caps', %s, 'test')",
        (Jsonb({"main_daily": 2, "backlog_daily": 0}),),
    )
    job_id = su.execute(
        "INSERT INTO jobs.agent_job (kind, origin, requested_by, state, fired_at, finished_at)"
        " VALUES ('candidate_screen', 'schedule', 'schedule', 'done', now(), now()) RETURNING id"
    ).fetchone()[0]
    run_id = su.execute(
        "INSERT INTO jobs.agent_run (job_id, task, started_at, finished_at, outcome)"
        " VALUES (%s, 'candidates', now(), now(), 'ok') RETURNING id",
        (job_id,),
    ).fetchone()[0]
    for listing in (ids["listing_school"], ids["listing_plain"]):
        su.execute(
            "INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set, had_text,"
            " reason, state, result, run_id) VALUES (%s, %s, 1, 'sha256:q', false, 'new', 'screened', 'weak', %s)",
            (listing, ids["search"], run_id),
        )
    thread_id, out = scan_card(ch7_db, anna, ids["search"])
    assert out == {"status": "not_possible", "reason": "daily_scan_limit_used"}
    assert su.execute(
        "SELECT count(*) FROM core.chat_message WHERE thread_id = %s", (thread_id,)
    ).fetchone() == (0,)
    assert len(jobs(su)) == 1
    fire = MockFire()
    tick(ch7_db, fire)
    assert fire.calls == []


def test_second_chat_scan_in_one_day_is_refused(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    thread_id, out = scan_card(ch7_db, anna, ids["search"])
    first = start(anna, thread_id, out["proposal_message_id"])
    tick(ch7_db, MockFire(), now=datetime.now(UTC) + timedelta(seconds=5))
    claim(su, first["job_id"])
    finish(su, first["job_id"])
    sync(ch7_db)
    # The tool refuses a second scan of the day and writes no card.
    thread2, out2 = scan_card(ch7_db, anna, ids["search"])
    assert out2 == {"status": "not_possible", "reason": "daily_scan_limit_used"}
    assert su.execute(
        "SELECT count(*) FROM core.chat_message WHERE thread_id = %s", (thread2,)
    ).fetchone() == (0,)
    assert len(jobs(su)) == 1


def test_stale_scan_card_does_not_start_a_second_scan(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    # Two cards from before the first scan. The second Start comes after the first scan fired and ended.
    thread1, out1 = scan_card(ch7_db, anna, ids["search"])
    thread2, out2 = scan_card(ch7_db, anna, ids["search"])
    first = start(anna, thread1, out1["proposal_message_id"])
    tick(ch7_db, MockFire(), now=datetime.now(UTC) + timedelta(seconds=5))
    claim(su, first["job_id"])
    finish(su, first["job_id"])
    res = start(anna, thread2, out2["proposal_message_id"])
    assert res["status"] == "not_possible" and res["reason"] == "daily_scan_limit_used"
    assert message(su, out2["proposal_message_id"])["proposal_state"] == "failed"
    assert len(jobs(su)) == 1 and len(watches(su)) == 1


def test_scan_start_with_an_open_candidate_job_attaches(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    open_job = su.execute(
        "INSERT INTO jobs.agent_job (kind, origin, requested_by) VALUES ('candidate_screen', 'schedule', 'schedule')"
        " RETURNING id"
    ).fetchone()[0]
    thread_id, out = scan_card(ch7_db, anna, ids["search"])
    assert out["status"] == "proposed"
    res = start(anna, thread_id, out["proposal_message_id"])
    assert res["status"] == "watching" and res["job_id"] == open_job and res["job_created"] is False
    assert len(jobs(su)) == 1 and jobs(su)[0]["params"] == {}


# Guards -----------------------------------------------------------------------------------------------


def test_guards(ch7_db: dict, ch7_settings: Settings, su, anna: Person, ids: dict) -> None:
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    # No session.
    with TestClient(create_app(ch7_settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.post(url(thread_id, card, "start")).status_code == 401
    # An agent user cannot sign in to the web app. The router also has the person guard of the threads API.
    from scout.api import cloud_jobs as api_module
    from scout.api.plan import require_person

    assert require_person in [d.dependency for d in api_module.router.dependencies]
    # No CSRF token.
    assert anna.c.post(url(thread_id, card, "start")).status_code == 403
    # A person message is not a card. A card of another thread is not found.
    text_id = anna.say(thread_id, "hello")["message"]["message_id"]
    r = anna.post(url(thread_id, text_id, "start"))
    assert r.status_code == 409 and r.headers["X-Scout-Error"] == "not_a_job_card"
    other = anna.thread("Other")
    assert anna.post(url(other, card, "start")).status_code == 404
    assert anna.get(url(thread_id, card)).status_code == 404
    # A request body cannot change the job. The card decides.
    r = anna.c.post(
        url(thread_id, card, "start"),
        json={"kind": "candidate_scan", "listing_id": ids["listing_boise"]},
        headers=_csrf(anna.c),
    )
    assert r.status_code == 200, r.text
    assert [(j["kind"], j["listing_id"]) for j in jobs(su)] == [("favorite_research", ids["listing_school"])]
    # An archived thread accepts no Start.
    thread2, card2 = research_card(ch7_db, anna, ids["listing_plain"])
    assert anna.patch(f"/api/threads/{thread2}", {"archived": True}).status_code == 200
    r = anna.post(url(thread2, card2, "start"))
    assert r.status_code == 409 and r.headers["X-Scout-Error"] == "archived"
    # A hidden listing gets no job.
    thread3, card3 = research_card(ch7_db, anna, ids["listing_near"])
    su.execute(
        "UPDATE core.listing SET hidden_at = now(), hidden_by = 'user:1' WHERE id = %s",
        (ids["listing_near"],),
    )
    try:
        r = anna.post(url(thread3, card3, "start"))
        assert r.status_code == 409 and r.headers["X-Scout-Error"] == "ref_not_found"
        assert message(su, card3)["proposal_state"] == "open"
    finally:
        su.execute(
            "UPDATE core.listing SET hidden_at = NULL, hidden_by = NULL WHERE id = %s", (ids["listing_near"],)
        )
    assert all(j["listing_id"] != ids["listing_near"] for j in jobs(su))


def test_start_on_an_old_card_gives_expired_and_no_job(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    su.execute("ALTER TABLE core.chat_message DISABLE TRIGGER chat_message_update_check")
    su.execute("UPDATE core.chat_message SET created_at = now() - interval '8 days' WHERE id = %s", (card,))
    su.execute("ALTER TABLE core.chat_message ENABLE TRIGGER chat_message_update_check")
    out = start(anna, thread_id, card)
    assert out["status"] == "not_possible" and out["reason"] == "card_expired"
    assert message(su, card)["proposal_state"] == "expired"
    assert jobs(su) == [] and watches(su) == []


def test_app_role_can_sync(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    out = start(anna, thread_id, card)
    claim(su, out["job_id"])
    report = sync(ch7_db, "app")
    assert report.updated == [out["status_message_id"]]


def test_worker_step_updates_the_cards(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    """The maintenance step of the worker (scout.jobs.runtime) calls cards_tick with its pool."""
    from scout.jobs import runtime

    assert runtime.cards_tick is cj.cards_tick
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    out = start(anna, thread_id, card)
    claim(su, out["job_id"])

    async def main() -> cj.SyncReport:
        pool = AsyncConnectionPool(ch7_db["worker"], min_size=1, max_size=1, open=False)
        await pool.open()
        try:
            return await cj.cards_tick(pool)
        finally:
            await pool.close()

    assert asyncio.run(main()).updated == [out["status_message_id"]]
    assert message(su, out["status_message_id"])["body"] == "Running"


# Lock order of the taps and the card sync ------------------------------------------------------------
# Each tap and each card sync takes the card lock (cj.lock_cards) first, before a row lock.
# The tests hold a lock in a third session, so the two sessions meet in the bad order each time.
# Postgres aborts one side of a deadlock after deadlock_timeout (1 second by default).
# The session that holds the lock opens last, so it closes first after an error. Then no test waits forever.
LOCK_TEST_SECONDS = 120


async def _wait_for_lock_waits(watch: psycopg.AsyncConnection, count: int) -> None:
    """Wait until count sessions of the test database wait for a lock."""
    for _ in range(200):
        cur = await watch.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        row = await cur.fetchone()
        if row is not None and int(row[0]) >= count:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"Fewer than {count} sessions wait for a lock after 10 seconds.")


def test_two_start_taps_on_one_card_give_one_job(
    ch7_db: dict, su, anna: Person, jason: Person, ids: dict
) -> None:
    """A double tap, or two persons on one card: one tap queues the job, the other gets card_closed."""
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])

    async def tap(conn: psycopg.AsyncConnection, user_id: int) -> Any:
        try:
            out = await cj.start_from_card(conn, user_id=user_id, thread_id=thread_id, message_id=card)
            await conn.commit()
            return out.status
        except ChatError as exc:
            await conn.rollback()
            return exc.code

    async def main() -> list[Any]:
        async with (
            await psycopg.AsyncConnection.connect(ch7_db["dsn"], autocommit=True) as watch,
            await psycopg.AsyncConnection.connect(ch7_db["app"]) as c1,
            await psycopg.AsyncConnection.connect(ch7_db["app"]) as c2,
            await psycopg.AsyncConnection.connect(ch7_db["dsn"]) as blocker,
        ):
            # The blocker holds the thread. Both taps wait, then continue at the same time.
            await blocker.execute("SELECT id FROM core.chat_thread WHERE id = %s FOR UPDATE", (thread_id,))
            t1 = asyncio.create_task(tap(c1, anna.id))
            t2 = asyncio.create_task(tap(c2, jason.id))
            await _wait_for_lock_waits(watch, 2)
            await blocker.commit()
            return list(await asyncio.gather(t1, t2))

    assert sorted(asyncio.run(asyncio.wait_for(main(), LOCK_TEST_SECONDS))) == ["card_closed", "queued"]
    assert len(jobs(su)) == 1 and len(watches(su)) == 1
    assert message(su, card)["proposal_state"] == "done"


def test_cancel_tap_and_card_sync_do_not_deadlock(ch7_db: dict, su, anna: Person, ids: dict) -> None:
    """The worker sync holds the card lock and then locks the pending cards. A Cancel tap overlaps it."""
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])
    status_id = start(anna, thread_id, card)["status_message_id"]

    async def main() -> tuple[dict[str, Any], cj.SyncReport]:
        async with (
            await psycopg.AsyncConnection.connect(ch7_db["dsn"], autocommit=True) as watch,
            await psycopg.AsyncConnection.connect(ch7_db["app"]) as app,
            await psycopg.AsyncConnection.connect(ch7_db["worker"]) as worker,
        ):
            await cj.lock_cards(worker)
            cancel = asyncio.create_task(
                cj.cancel_job(app, user_id=anna.id, thread_id=thread_id, message_id=status_id)
            )
            await _wait_for_lock_waits(watch, 1)
            # The sync locks each pending card (FOR UPDATE OF m) while it holds the card lock.
            report = await cj.sync_cards(worker)
            await worker.commit()
            view = await cancel
            await app.commit()
            return view, report

    view, report = asyncio.run(asyncio.wait_for(main(), LOCK_TEST_SECONDS))
    assert view["job_state"] == "cancelled"
    assert report.results == []
    assert jobs(su)[0]["state"] == "cancelled"
    assert (message(su, status_id)["body"], message(su, status_id)["state"]) == ("Cancelled", "stopped")


def test_start_tap_and_a_result_in_the_same_thread_do_not_deadlock(
    ch7_db: dict, su, anna: Person, ids: dict
) -> None:
    """The worker sync holds the card lock and writes a job_result in the thread of a Start tap."""
    thread_id, card = research_card(ch7_db, anna, ids["listing_school"])

    async def main() -> cj.StartResult:
        async with (
            await psycopg.AsyncConnection.connect(ch7_db["dsn"], autocommit=True) as watch,
            await psycopg.AsyncConnection.connect(ch7_db["app"]) as app,
            await psycopg.AsyncConnection.connect(ch7_db["worker"]) as worker,
        ):
            await cj.lock_cards(worker)
            tap = asyncio.create_task(
                cj.start_from_card(app, user_id=anna.id, thread_id=thread_id, message_id=card)
            )
            await _wait_for_lock_waits(watch, 1)
            # A new result message moves last_message_at of its thread (cj._insert_message).
            await worker.execute(
                "UPDATE core.chat_thread SET last_message_at = now() WHERE id = %s", (thread_id,)
            )
            await worker.commit()
            out = await tap
            await app.commit()
            return out

    assert asyncio.run(asyncio.wait_for(main(), LOCK_TEST_SECONDS)).status == "queued"
    assert len(jobs(su)) == 1 and len(watches(su)) == 1
