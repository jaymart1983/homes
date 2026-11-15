"""CH-5 tests against a real database: the caps, the chat gate and Settings > AI cost.

Set SCOUT_TEST_PG_URL (see tests/app/conftest.py). scout/ops/ci/app-db-tests.sh runs this module.
The module makes its own database with three users: Jason (admin), Anna (member) and the agent user.
No test sends a request to the Claude API.

Acceptance checks (PLAN.md section 13.7 row CH-5, subsystem-shared-chat.md row CH-5):
- The chat cap is 50 USD, and 20 USD while route B is active.
- The parser cap cannot stop the journal. The chat cap cannot stop the journal or the parser.
- At 80 percent of the cap the next turn uses Haiku 5.5. At 100 percent no request is sent.
- With purchased credit, a Sonnet request is refused and route B is paused.
- Turn 151 of a day is refused.
- The cap counts by the billing cycle date in the settings.
"""

from __future__ import annotations

import asyncio
import base64
import os
import secrets
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from scout.ai import budget, chat_budget, journal_budget
from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import totp
from scout.auth.passwords import hash_password
from scout.auth.sessions import CSRF_COOKIE, CSRF_HEADER
from tests.app.conftest import ORIGIN, PASSWORD, ROLE_PASSWORD, apply_migrations, make_env

DENVER = ZoneInfo("America/Denver")
NOW = datetime(2026, 11, 15, 12, 0, tzinfo=DENVER)

CLEAN_SQL = """
DELETE FROM ops.ai_usage;
DELETE FROM core.chat_read;
DELETE FROM core.chat_message WHERE thread_id IN (SELECT id FROM core.chat_thread WHERE kind = 'chat');
DELETE FROM ops.audit_log WHERE table_name = 'ops.setting';
UPDATE ops.setting SET value = '1'::jsonb WHERE key = 'ai.billing_cycle_day';
UPDATE ops.setting SET value = 'false'::jsonb
 WHERE key IN ('ai.route_b_active', 'ai.purchased_credit_active', 'agents.route_b_paused');
"""


@pytest.fixture(scope="module")
def cdb() -> Iterator[dict[str, Any]]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "ch5_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_explorer", "scout_readonly", "scout_worker"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            conn.execute(
                "INSERT INTO auth.app_user (username, display_name, role, pw_hash) VALUES"
                " ('jason', 'Jason', 'admin', %(pw)s), ('anna', 'Anna', 'member', %(pw)s),"
                " ('agent', 'Agent', 'agent', %(pw)s)",
                {"pw": hash_password(PASSWORD)},
            )
            jason = conn.execute("SELECT id FROM auth.app_user WHERE username = 'jason'").fetchone()[0]
            thread = conn.execute(
                "INSERT INTO core.chat_thread (title, created_by) VALUES ('Houses', %s) RETURNING id",
                (jason,),
            ).fetchone()[0]
        yield {
            "dsn": dsn,
            "app": make_conninfo(**dict(params, user="scout_app", password=ROLE_PASSWORD)),
            "worker": make_conninfo(**dict(params, user="scout_worker", password=ROLE_PASSWORD)),
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
            "thread": thread,
            "jason": jason,
        }
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def csettings(cdb: dict) -> Settings:
    return load_settings(
        make_env(SCOUT_DB_HOST=cdb["host"], SCOUT_DB_PORT=str(cdb["port"]), SCOUT_DB_NAME=cdb["name"])
    )


@pytest.fixture
def su(cdb: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(cdb["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        yield conn
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]


def _csrf(c: TestClient) -> dict[str, str]:
    return {CSRF_HEADER: c.cookies.get(CSRF_COOKIE) or ""}


def _login(c: TestClient, username: str) -> None:
    r = c.post("/api/auth/login", json={"username": username, "password": PASSWORD, "device_label": "test"})
    assert r.status_code == 200, r.text
    r = c.post("/api/auth/totp/enroll/start", json={"password": PASSWORD}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    start = r.json()
    secret = base64.b32decode(start["secret"] + "=" * (-len(start["secret"]) % 8))
    code = totp.code_at(secret, int(time.time() // totp.STEP_SECONDS))
    r = c.post(
        "/api/auth/totp/enroll/confirm",
        json={"enroll_token": start["enroll_token"], "code": code},
        headers=_csrf(c),
    )
    assert r.status_code == 200, r.text


def _client(settings: Settings, username: str | None) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        if username:
            _login(c, username)
        yield c


@pytest.fixture(scope="module")
def jason(csettings: Settings, cdb: dict) -> Iterator[TestClient]:
    yield from _client(csettings, "jason")


@pytest.fixture(scope="module")
def anna(csettings: Settings, cdb: dict) -> Iterator[TestClient]:
    yield from _client(csettings, "anna")


def as_role(dsn: str, fn: Callable[[psycopg.AsyncConnection], Awaitable[Any]]) -> Any:
    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            return await fn(conn)

    return asyncio.run(main())


def spend(su: psycopg.Connection, feature: str, usd: str, at: datetime = NOW) -> None:
    su.execute(
        "INSERT INTO ops.ai_usage (feature, model, input_tokens, cache_write_tokens, cache_read_tokens,"
        " output_tokens, cost_usd, created_at) VALUES (%s, 'claude-sonnet-5-5', 0, 0, 0, 0, %s, %s)",
        (feature, Decimal(usd), at),
    )


def setting(su: psycopg.Connection, key: str, value: Any) -> None:
    su.execute("UPDATE ops.setting SET value = %s WHERE key = %s", (Jsonb(value), key))


def read_setting(su: psycopg.Connection, key: str) -> Any:
    row = su.execute("SELECT value FROM ops.setting WHERE key = %s", (key,)).fetchone()
    return row[0] if row else None


def ai_replies(su: psycopg.Connection, cdb: dict, count: int, at: datetime = NOW, kind: str = "text") -> None:
    extra = ", proposal, proposal_state" if kind == "proposal" else ""
    values = ", '{\"tool\": \"write_note\"}'::jsonb, 'open'" if kind == "proposal" else ""
    su.execute(
        f"INSERT INTO core.chat_message (thread_id, author_kind, kind, body, created_at{extra})"  # noqa: S608
        f" SELECT %s, 'ai', %s, 'Reply', %s{values} FROM generate_series(1, %s)",
        (cdb["thread"], kind, at, count),
    )


def gate(cdb: dict, now: datetime = NOW, **kw: Any) -> chat_budget.ChatGate:
    return as_role(cdb["worker"], lambda c: chat_budget.chat_gate(c, now, **kw))


def room(cdb: dict, group: str, now: datetime = NOW) -> budget.CapState:
    return as_role(cdb["worker"], lambda c: budget.require_room(c, group, now))


# ---------------------------------------------------------------- migration


def test_migration_adds_the_two_settings(cdb: dict, su: psycopg.Connection) -> None:
    assert read_setting(su, "ai.purchased_credit_active") is False
    assert read_setting(su, "agents.route_b_paused") is False


def test_worker_cannot_write_the_settings(cdb: dict, su: psycopg.Connection) -> None:
    async def write(conn: psycopg.AsyncConnection) -> None:
        await conn.execute("UPDATE ops.setting SET value = 'false' WHERE key = 'ai.purchased_credit_active'")

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(cdb["worker"], write)


# ---------------------------------------------------------------- caps do not share money


def test_parser_cap_cannot_stop_the_journal(cdb: dict, su: psycopg.Connection) -> None:
    spend(su, "parser", "9.5")
    spend(su, "parser_summary", "0.6")
    with pytest.raises(budget.CapReached) as err:
        room(cdb, "parser")
    assert err.value.state.spent_usd == Decimal("10.1")

    # The journal has its full reserved cap in both budget modules.
    state = room(cdb, "journal")
    assert (state.spent_usd, state.cap_usd, state.allowed) == (Decimal(0), Decimal("5"), True)
    status = as_role(
        cdb["worker"], lambda c: journal_budget.require_room(c, "journal", Decimal("0.25"), now=NOW)
    )
    assert (status.spent, status.limit) == (Decimal(0), Decimal("5"))
    # The chat is not stopped too.
    assert gate(cdb).mode == "normal"


def test_chat_cap_cannot_stop_the_journal_or_the_parser(cdb: dict, su: psycopg.Connection) -> None:
    spend(su, "chat", "49")
    spend(su, "chat_summary", "1.5")
    g = gate(cdb)
    assert (g.allowed, g.reason, g.cap.spent_usd) == (False, "cap", Decimal("50.5"))
    with pytest.raises(chat_budget.ChatPaused):
        as_role(cdb["worker"], lambda c: chat_budget.require_turn(c, NOW))
    assert room(cdb, "journal").spent_usd == Decimal(0)
    assert room(cdb, "parser").spent_usd == Decimal(0)
    as_role(cdb["worker"], lambda c: journal_budget.require_room(c, "journal", Decimal("0.25"), now=NOW))


def test_journal_cap_cannot_stop_the_parser_or_the_chat(cdb: dict, su: psycopg.Connection) -> None:
    spend(su, "journal", "5")
    with pytest.raises(budget.CapReached):
        room(cdb, "journal")
    assert room(cdb, "parser").allowed and gate(cdb).mode == "normal"


def test_all_caps_with_route_b(cdb: dict, su: psycopg.Connection) -> None:
    setting(su, "ai.route_b_active", True)
    caps = {
        g: as_role(cdb["worker"], lambda c, g=g: budget.cap_state(c, g, NOW)).cap_usd for g in budget.CAPS
    }
    assert caps == {"chat": Decimal("20"), "journal": Decimal("4"), "parser": Decimal("6")}


def test_bad_route_b_value_uses_the_lower_caps(cdb: dict, su: psycopg.Connection) -> None:
    for bad in ("false", 0, {"active": False}):
        setting(su, "ai.route_b_active", bad)
        state = as_role(cdb["worker"], lambda c: budget.cap_state(c, "chat", NOW))
        assert (state.cap_usd, state.route_b_active) == (Decimal("20"), True)
    su.execute("DELETE FROM ops.setting WHERE key = 'ai.route_b_active'")
    try:
        assert as_role(cdb["worker"], lambda c: budget.cap_state(c, "chat", NOW)).cap_usd == Decimal("50")
    finally:
        su.execute(
            "INSERT INTO ops.setting (key, value, updated_by) VALUES ('ai.route_b_active', 'false', 'test')"
        )


# ---------------------------------------------------------------- chat gate


def test_gate_modes_follow_the_spend(cdb: dict, su: psycopg.Connection) -> None:
    g = gate(cdb)
    assert (g.mode, g.model, g.cap.cap_usd) == ("normal", "claude-sonnet-5-5", Decimal("50"))
    spend(su, "chat", "39.99")
    assert gate(cdb).mode == "normal"
    spend(su, "chat_summary", "0.01")
    g = gate(cdb)
    assert (g.mode, g.model) == ("budget", "claude-haiku-5-5")
    spend(su, "chat", "9.99")
    assert gate(cdb).mode == "budget"
    spend(su, "chat", "0.01")
    g = gate(cdb)
    assert (g.allowed, g.model, g.reason, g.notice) == (False, None, "cap", "AI paused until 2026-12-01.")


def test_gate_with_route_b(cdb: dict, su: psycopg.Connection) -> None:
    setting(su, "ai.route_b_active", True)
    spend(su, "chat", "15.99")
    assert gate(cdb).mode == "normal"
    spend(su, "chat", "0.01")
    assert gate(cdb).mode == "budget"
    spend(su, "chat", "4")
    assert gate(cdb).reason == "cap"


def test_cap_counts_by_the_billing_cycle_day(cdb: dict, su: psycopg.Connection) -> None:
    # 60 USD on 2026-11-05. With cycle day 1 the row is in the cycle. With cycle day 10 it is not.
    spend(su, "chat", "60", datetime(2026, 11, 5, 9, 0, tzinfo=DENVER))
    g = gate(cdb)
    assert (g.reason, g.cap.cycle_start.isoformat(), g.resume_on.isoformat()) == (
        "cap",
        "2026-11-01",
        "2026-12-01",
    )
    setting(su, "ai.billing_cycle_day", 10)
    g = gate(cdb)
    assert (g.mode, g.cap.spent_usd, g.cap.cycle_start.isoformat()) == ("normal", Decimal(0), "2026-11-10")
    # On the last day before the cycle day, the cycle of the row is active again.
    setting(su, "ai.billing_cycle_day", 20)
    g = gate(cdb)
    assert (g.reason, g.cap.cycle_start.isoformat(), g.resume_on.isoformat()) == (
        "cap",
        "2026-10-20",
        "2026-11-20",
    )


def test_cycle_starts_at_local_midnight(cdb: dict, su: psycopg.Connection) -> None:
    spend(su, "chat", "60", datetime(2026, 10, 31, 23, 59, tzinfo=DENVER))
    assert gate(cdb).mode == "normal"
    spend(su, "chat", "60", datetime(2026, 11, 1, 0, 0, tzinfo=DENVER))
    assert gate(cdb).reason == "cap"


def test_turn_151_of_a_day_is_refused(cdb: dict, su: psycopg.Connection) -> None:
    ai_replies(su, cdb, 149)
    # Replies of yesterday, person messages and proposal cards do not count.
    ai_replies(su, cdb, 30, datetime(2026, 11, 14, 23, 59, tzinfo=DENVER))
    ai_replies(su, cdb, 5, kind="proposal")
    su.execute(
        "INSERT INTO core.chat_message (thread_id, author_kind, author_user_id, body, created_at)"
        " SELECT %s, 'person', %s, 'Hello', %s FROM generate_series(1, 20)",
        (cdb["thread"], cdb["jason"], NOW),
    )
    g = gate(cdb)
    assert (g.allowed, g.replies_today) == (True, 149)
    ai_replies(su, cdb, 1)
    g = gate(cdb, lock=True)
    assert (g.allowed, g.reason, g.replies_today, g.resume_on.isoformat()) == (
        False,
        "daily_limit",
        150,
        "2026-11-16",
    )
    with pytest.raises(chat_budget.ChatPaused):
        as_role(cdb["worker"], lambda c: chat_budget.require_turn(c, NOW))
    # The next local day starts a new count.
    assert gate(cdb, datetime(2026, 11, 16, 0, 0, tzinfo=DENVER)).allowed
    assert not gate(cdb, datetime(2026, 11, 15, 23, 59, tzinfo=DENVER)).allowed


def test_purchased_credit_refuses_sonnet_and_pauses_route_b(cdb: dict, su: psycopg.Connection) -> None:
    assert as_role(cdb["worker"], chat_budget.route_b_paused) is False
    setting(su, "ai.purchased_credit_active", True)
    g = gate(cdb)
    assert (g.mode, g.model, g.purchased_credit) == ("budget", "claude-haiku-5-5", True)
    sonnet = {"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "Hi"}]}
    with pytest.raises(chat_budget.ModelRefused):
        chat_budget.prepare_request(g, sonnet)
    assert (
        chat_budget.prepare_request(g, dict(sonnet, model="claude-haiku-5-5"))["model"] == "claude-haiku-5-5"
    )
    # The worker reads the pause also when only the purchased credit setting is on.
    assert as_role(cdb["worker"], chat_budget.route_b_paused) is True


def test_bad_purchased_credit_value_counts_as_active(cdb: dict, su: psycopg.Connection) -> None:
    for bad in ("no", 0, {}):
        setting(su, "ai.purchased_credit_active", bad)
        assert gate(cdb).model == "claude-haiku-5-5"
        assert as_role(cdb["worker"], chat_budget.route_b_paused) is True


def test_usage_rows_of_the_chat_count_in_the_chat_cap(cdb: dict, su: psycopg.Connection) -> None:
    attempts = [
        budget.Attempt("claude-sonnet-5-5", input_tokens=1_000_000, output_tokens=100_000),
        budget.Attempt("claude-new-x", input_tokens=1_000_000, output_tokens=0, attempt=2),
    ]
    ids = as_role(cdb["worker"], lambda c: budget.record_usage(c, "chat", attempts, effort="low"))
    rows = su.execute(
        "SELECT model, attempt, cost_usd, price_known FROM ops.ai_usage WHERE id = ANY(%s) ORDER BY id",
        (ids,),
    ).fetchall()
    assert rows == [
        ("claude-sonnet-5-5", 1, Decimal("3.00000"), True),
        ("claude-new-x", 2, Decimal("4"), False),
    ]
    notice = su.execute("SELECT count(*) FROM ops.notification WHERE kind = 'ai.unknown_model'").fetchone()
    assert notice is not None and notice[0] >= 1
    state = as_role(cdb["worker"], lambda c: budget.cap_state(c, "chat"))
    assert state.spent_usd == Decimal("7")


# ---------------------------------------------------------------- Settings > AI cost


def test_api_needs_a_session(csettings: Settings, cdb: dict) -> None:
    with TestClient(create_app(csettings), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.get("/api/settings/ai").status_code == 401
        assert c.patch("/api/settings/ai", json={"route_b_active": True}).status_code in (401, 403)


def test_api_shows_the_caps(jason: TestClient, anna: TestClient, su: psycopg.Connection) -> None:
    now = datetime.now(DENVER)
    spend(su, "chat", "41", now)
    spend(su, "parser", "10", now)
    spend(su, "journal", "1.25", now)
    r = anna.get("/api/settings/ai")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["can_edit"] is False
    caps = {c["group"]: c for c in body["caps"]}
    assert [c["group"] for c in body["caps"]] == ["chat", "parser", "journal"]
    assert (caps["chat"]["cap_usd"], caps["chat"]["spent_usd"], caps["chat"]["state"]) == (50, 41, "budget")
    assert caps["chat"]["percent"] == 82.0
    assert (caps["parser"]["state"], caps["parser"]["left_usd"]) == ("paused", 0)
    assert (caps["journal"]["state"], caps["journal"]["cap_usd"], caps["journal"]["spent_usd"]) == (
        "normal",
        5,
        1.25,
    )
    assert body["chat"]["mode"] == "budget" and body["chat"]["model"] == "claude-haiku-5-5"
    assert body["chat"]["daily_limit"] == 150 and body["chat"]["replies_today"] == 0
    assert body["cycle"]["day"] == 1
    assert (body["route_b_active"], body["purchased_credit_active"], body["route_b_paused"]) == (
        False,
        False,
        False,
    )
    assert jason.get("/api/settings/ai").json()["can_edit"] is True


def test_member_cannot_change_the_settings(anna: TestClient, su: psycopg.Connection) -> None:
    r = anna.patch("/api/settings/ai", json={"purchased_credit_active": True}, headers=_csrf(anna))
    assert r.status_code == 403
    assert read_setting(su, "ai.purchased_credit_active") is False


def test_change_needs_the_csrf_token(jason: TestClient, su: psycopg.Connection) -> None:
    assert jason.patch("/api/settings/ai", json={"route_b_active": True}).status_code == 403
    assert read_setting(su, "ai.route_b_active") is False


def test_admin_changes_the_cycle_day_and_route_b(jason: TestClient, su: psycopg.Connection) -> None:
    r = jason.patch(
        "/api/settings/ai", json={"billing_cycle_day": 12, "route_b_active": True}, headers=_csrf(jason)
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert sorted(body["changed"]) == ["ai.billing_cycle_day", "ai.route_b_active"]
    assert body["cycle"]["day"] == 12 and body["route_b_active"] is True
    assert {c["group"]: c["cap_usd"] for c in body["caps"]} == {"chat": 20, "parser": 6, "journal": 4}
    assert read_setting(su, "ai.billing_cycle_day") == 12
    rows = su.execute(
        "SELECT row_id, action, actor, old_value, new_value FROM ops.audit_log"
        " WHERE table_name = 'ops.setting' ORDER BY row_id"
    ).fetchall()
    assert [(r[0], r[1]) for r in rows] == [
        ("ai.billing_cycle_day", "update"),
        ("ai.route_b_active", "update"),
    ]
    assert all(r[2].startswith("user:") and r[3] is None and r[4] is None for r in rows)
    # The same values again change nothing and write no audit row.
    r = jason.patch(
        "/api/settings/ai", json={"billing_cycle_day": 12, "route_b_active": True}, headers=_csrf(jason)
    )
    assert r.status_code == 200 and r.json()["changed"] == []
    count = su.execute("SELECT count(*) FROM ops.audit_log WHERE table_name = 'ops.setting'").fetchone()
    assert count is not None and count[0] == 2


def test_bad_bodies_are_refused(jason: TestClient, su: psycopg.Connection) -> None:
    for body in (
        {"billing_cycle_day": 0},
        {"billing_cycle_day": 29},
        {"billing_cycle_day": "5"},
        {"billing_cycle_day": True},
        {"route_b_active": "yes"},
        {"purchased_credit_active": 1},
        {"chat_cap_usd": 500},
    ):
        r = jason.patch("/api/settings/ai", json=body, headers=_csrf(jason))
        assert r.status_code == 422, (body, r.text)
    assert read_setting(su, "ai.billing_cycle_day") == 1


def test_purchased_credit_pauses_route_b_until_the_owner_turns_it_off(
    jason: TestClient, su: psycopg.Connection
) -> None:
    r = jason.patch("/api/settings/ai", json={"purchased_credit_active": True}, headers=_csrf(jason))
    assert r.status_code == 200, r.text
    body = r.json()
    assert sorted(body["changed"]) == ["agents.route_b_paused", "ai.purchased_credit_active"]
    assert (body["purchased_credit_active"], body["route_b_paused"]) == (True, True)
    assert (body["chat"]["mode"], body["chat"]["model"]) == ("budget", "claude-haiku-5-5")
    assert read_setting(su, "agents.route_b_paused") is True

    # The pause cannot go off while purchased credit is on. Also not in the same request.
    for change in ({"route_b_paused": False}, {"purchased_credit_active": True, "route_b_paused": False}):
        r = jason.patch("/api/settings/ai", json=change, headers=_csrf(jason))
        assert r.status_code == 409, r.text
    assert read_setting(su, "agents.route_b_paused") is True

    # Purchased credit off keeps the pause. The owner turns the pause off in a separate change.
    r = jason.patch("/api/settings/ai", json={"purchased_credit_active": False}, headers=_csrf(jason))
    assert r.status_code == 200 and r.json()["changed"] == ["ai.purchased_credit_active"]
    assert (r.json()["purchased_credit_active"], r.json()["route_b_paused"]) == (False, True)
    assert r.json()["chat"]["model"] == "claude-sonnet-5-5"
    r = jason.patch("/api/settings/ai", json={"route_b_paused": False}, headers=_csrf(jason))
    assert r.status_code == 200 and r.json()["route_b_paused"] is False
    assert read_setting(su, "agents.route_b_paused") is False


def test_api_repairs_a_bad_setting_value(jason: TestClient, su: psycopg.Connection) -> None:
    setting(su, "ai.purchased_credit_active", "no")
    assert jason.get("/api/settings/ai").json()["purchased_credit_active"] is True
    r = jason.patch("/api/settings/ai", json={"purchased_credit_active": False}, headers=_csrf(jason))
    assert r.status_code == 200 and r.json()["purchased_credit_active"] is False
    assert read_setting(su, "ai.purchased_credit_active") is False
