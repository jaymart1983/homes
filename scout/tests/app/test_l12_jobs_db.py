"""L12 Jobs page API tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

Acceptance (subsystem-listings.md section 11, row L12): the panel shows credits today, credits this month,
the forecast, the cost in USD, the balance and the key presence (last 4 characters). The enable switch works.
PLAN.md section 5 (L12 delta): the forecast includes the floodInfo credits.

Checks:
- GET /api/jobs/usage gives the counters of the budget module, the forecast with the floodInfo part,
  the cost in USD, the vendor balance with the runway and the key presence (last 4 characters only).
- An old key state shows as "not reported". The response holds no event detail.
- The enable switch: a member gets 403. A RealtyAPI provider in billing mode free gets 409 and stays off.
  A RealtyAPI provider with no daily credit limit gets 409.
- A RealtyAPI provider in billing mode free that was enabled with SQL: check_provider_start() and reserve()
  refuse it, and no credit is counted.
- The purchase advice is cut to the monthly credit cap. Billing mode pro shows no purchase advice.
  Valid settings: the provider goes on, the pause and the block count go away, and one audit row is written.
  Off: the provider goes off with a reason, and one audit row is written.
- No route writes a ledger row (the page sends no request).
"""

from __future__ import annotations

import asyncio
import os
import secrets
from collections.abc import Iterator
from datetime import date, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import AsyncConnection, sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api.app import create_app
from scout.api.config import load_settings
from scout.auth.deps import check_change, require_any_session, require_user
from scout.auth.sessions import SessionInfo
from scout.egress import budget
from scout.egress.budget import ProviderSettingsInvalid
from scout.jobs import usage
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env

PROVIDER = "realtyapi-redfin"
LAST4 = "WXyz"
FLOOD_RUN_REQUESTS = 20
TODAY_CREDITS = 300
SAMPLE_CREDITS = 10
BALANCE = 5_000

SEED = """
INSERT INTO auth.app_user (username, display_name, role)
VALUES ('anna', 'Anna', 'admin'), ('ben', 'Ben', 'member');
INSERT INTO core.source (slug, name, kind, provider_key)
VALUES ('realtyapi-floodinfo', 'RealtyAPI floodInfo (test)', 'api', 'realtyapi-redfin')
ON CONFLICT (slug) DO NOTHING;  -- The migration 0540_pc_7_insurance.sql adds this source.
"""


class Who:
    def __init__(self) -> None:
        self.role = "admin"

    def session(self) -> SessionInfo:
        return SessionInfo(
            id=1,
            user_id=1 if self.role == "admin" else 2,
            username="anna" if self.role == "admin" else "ben",
            display_name="Anna" if self.role == "admin" else "Ben",
            role=self.role,
            mfa_passed=True,
            totp_enrolled=True,
            csrf_token_hash=None,
        )


@pytest.fixture(scope="module")
def l12_db() -> Iterator[str]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "l12_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            conn.execute(SEED)  # type: ignore[arg-type]
        yield dsn
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def who() -> Who:
    return Who()


@pytest.fixture(scope="module")
def client(l12_db: str, who: Who) -> Iterator[TestClient]:
    params = conninfo_to_dict(l12_db)
    settings = load_settings(
        make_env(
            SCOUT_DB_HOST=str(params.get("host", "127.0.0.1")),
            SCOUT_DB_PORT=str(params.get("port", "5432")),
            SCOUT_DB_NAME=str(params["dbname"]),
        )
    )
    app = create_app(settings)
    app.dependency_overrides[require_any_session] = who.session
    app.dependency_overrides[require_user] = who.session
    app.dependency_overrides[check_change] = lambda: None
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        yield c


@pytest.fixture
def db(l12_db: str, who: Who) -> Iterator[psycopg.Connection]:
    """Reset the provider rows, the counter, the runs, the ledger, the events and the audit rows."""
    who.role = "admin"
    with psycopg.connect(l12_db, autocommit=True) as conn:
        conn.execute("DELETE FROM jobs.provider_usage")
        conn.execute("DELETE FROM jobs.provider_event")
        conn.execute("DELETE FROM jobs.run")
        conn.execute("DELETE FROM jobs.request_log")
        conn.execute("DELETE FROM jobs.provider_reservation")
        conn.execute("DELETE FROM ops.notification WHERE kind LIKE 'provider.budget%'")
        conn.execute("DELETE FROM ops.audit_log WHERE table_name = 'jobs.provider'")
        conn.execute(
            """
            UPDATE jobs.provider
               SET enabled = false, paused_until = NULL, pause_reason = NULL, block_count = 0,
                   billing_mode = 'free', credit_price_usd = NULL, plan_fee_usd = NULL, plan_included = NULL,
                   overage_price_usd = NULL, monthly_cap_usd = NULL,
                   daily_credit_limit = NULL, first_load_daily_credit_limit = NULL, budget_phase = 'steady',
                   alert_target_credits = NULL,
                   key_state = NULL, key_last4 = NULL, key_checked_at = NULL
            """
        )
        yield conn


def denver_today(conn: psycopg.Connection) -> date:
    row = conn.execute("SELECT (now() AT TIME ZONE 'America/Denver')::date").fetchone()
    assert row is not None
    return row[0]


def set_credits_mode(conn: psycopg.Connection, price: str = "0.005", *, daily: int | None = 300) -> None:
    """Set credits mode with the limits of runbook jobs-page.md section 4.1."""
    conn.execute(
        """
        UPDATE jobs.provider
           SET billing_mode = 'credits', credit_price_usd = %s, daily_credit_limit = %s,
               first_load_daily_credit_limit = 1500, budget_phase = 'first_load', alert_target_credits = 4000
         WHERE key = %s
        """,
        (price, daily, PROVIDER),
    )


def seed_usage(conn: psycopg.Connection) -> tuple[date, int]:
    """Write the counter rows of the test. Return today and the credits of this month."""
    today = denver_today(conn)
    month_credits = TODAY_CREDITS
    for n in range(1, usage.RUNWAY_SAMPLE_DAYS + 1):
        day = today - timedelta(days=n)
        conn.execute(
            "INSERT INTO jobs.provider_usage (provider_key, day, requests, credits) VALUES (%s, %s, %s, %s)",
            (PROVIDER, day, SAMPLE_CREDITS, SAMPLE_CREDITS),
        )
        if day.month == today.month and day.year == today.year:
            month_credits += SAMPLE_CREDITS
    conn.execute(
        """
        INSERT INTO jobs.provider_usage (provider_key, day, requests, credits, refused, vendor_balance,
                                         vendor_balance_at)
        VALUES (%s, %s, %s, %s, 2, %s, now())
        """,
        (PROVIDER, today, TODAY_CREDITS, TODAY_CREDITS, BALANCE),
    )
    conn.execute(
        """
        INSERT INTO jobs.run (source_id, kind, requested_by, requests_made, finished_at, outcome)
        SELECT id, 'enrich', 'schedule', %s, now(), 'ok' FROM core.source WHERE slug = 'realtyapi-floodinfo'
        """,
        (FLOOD_RUN_REQUESTS,),
    )
    return today, month_credits


def provider(body: dict, key: str = PROVIDER) -> dict:
    return next(p for p in body["providers"] if p["key"] == key)


def ledger_rows(conn: psycopg.Connection) -> int:
    row = conn.execute("SELECT count(*) FROM jobs.request_log").fetchone()
    assert row is not None
    return int(row[0])


# ------------------------------------------------------------------------------------------ usage panel


def test_usage_panel_values(client: TestClient, db: psycopg.Connection, who: Who) -> None:
    set_credits_mode(db)
    db.execute(
        "UPDATE jobs.provider SET key_state = 'present', key_last4 = %s, key_checked_at = now() "
        "WHERE key = %s",
        (LAST4, PROVIDER),
    )
    today, month_credits = seed_usage(db)
    who.role = "member"
    r = client.get("/api/jobs/usage")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["day"] == today.isoformat()
    assert body["global_pause"] is True
    # Paid providers come first.
    assert body["providers"][0]["key"].startswith("realtyapi-")
    p = provider(body)
    assert p["paid"] is True and p["enabled"] is False

    u = p["usage"]
    assert u["credits_today"] == TODAY_CREDITS
    assert u["requests_today"] == TODAY_CREDITS
    assert u["refused_today"] == 2
    assert u["credits_month"] == month_credits
    assert u["spend_month_usd"] == pytest.approx(month_credits * 0.005, abs=0.0051)
    assert u["monthly_credit_cap"] == 10_000

    days = usage.days_in_month(today)
    listing = round((month_credits - FLOOD_RUN_REQUESTS) * days / today.day)
    f = p["forecast"]
    assert f["flood_info_included"] is True
    assert f["flood_info_used"] == FLOOD_RUN_REQUESTS
    assert f["flood_info_credits"] == usage.FLOOD_INFO_MONTHLY_CAP
    assert f["listing_credits"] == listing
    assert f["credits"] == listing + usage.FLOOD_INFO_MONTHLY_CAP
    assert f["spend_usd"] == pytest.approx(f["credits"] * 0.005, abs=0.0051)
    assert (f["plan_low"], f["plan_high"]) == (2_190, 3_080)
    assert f["over_cap"] is (f["credits"] > 10_000)

    b = p["balance"]
    assert b["credits"] == BALANCE
    assert b["runway_days"] == pytest.approx(BALANCE / SAMPLE_CREDITS, abs=0.1)
    assert b["purchase_need"] == max(0, min(f["credits"], 10_000) - u["credits_month"] - BALANCE)

    assert p["key_file"] == {
        "state": "present",
        "present": True,
        "last4": LAST4,
        "checked_at": p["key_file"]["checked_at"],
    }
    assert p["enable_refusal"] is None
    # A provider with no key file has no key entry. Its forecast has no floodInfo part.
    other = provider(body, "realtyapi-realtor")
    assert other["key_file"] is not None and other["key_file"]["state"] == "not_reported"
    assert other["forecast"]["flood_info_included"] is False
    assert other["forecast"]["flood_info_credits"] == 0
    push = provider(body, "web-push")
    assert push["key_file"] is None and push["paid"] is False
    assert ledger_rows(db) == 0


def test_free_mode_shows_the_enable_refusal(client: TestClient, db: psycopg.Connection) -> None:
    p = provider(client.get("/api/jobs/usage").json())
    assert p["billing"]["mode"] == "free"
    assert "billing mode is free" in p["enable_refusal"]


def test_pro_mode_shows_no_purchase_advice(client: TestClient, db: psycopg.Connection) -> None:
    db.execute(
        """
        UPDATE jobs.provider
           SET billing_mode = 'pro', plan_fee_usd = 49, plan_included = 20000, overage_price_usd = 0.004,
               daily_credit_limit = 300
         WHERE key = %s
        """,
        (PROVIDER,),
    )
    seed_usage(db)
    p = provider(client.get("/api/jobs/usage").json())
    assert p["billing"]["mode"] == "pro"
    assert p["balance"]["credits"] == BALANCE
    assert p["balance"]["purchase_need"] is None


def test_purchase_need_is_cut_to_the_cap(client: TestClient, db: psycopg.Connection) -> None:
    set_credits_mode(db)
    today = denver_today(db)
    # A first-load day: 9,000 credits today. The forecast passes the cap of 10,000 credits on most days.
    db.execute(
        """
        INSERT INTO jobs.provider_usage (provider_key, day, requests, credits, vendor_balance,
                                         vendor_balance_at)
        VALUES (%s, %s, 9000, 9000, 200, now())
        """,
        (PROVIDER, today),
    )
    p = provider(client.get("/api/jobs/usage").json())
    f, u = p["forecast"], p["usage"]
    assert u["monthly_credit_cap"] == 10_000
    assert p["balance"]["purchase_need"] == max(0, min(f["credits"], 10_000) - u["credits_month"] - 200)
    assert p["balance"]["purchase_need"] <= 10_000 - u["credits_month"]


def test_old_key_state_shows_not_reported(client: TestClient, db: psycopg.Connection) -> None:
    db.execute(
        """
        UPDATE jobs.provider
           SET key_state = 'present', key_last4 = %s, key_checked_at = now() - interval '4 hours'
         WHERE key = %s
        """,
        (LAST4, PROVIDER),
    )
    k = provider(client.get("/api/jobs/usage").json())["key_file"]
    assert k["state"] == "not_reported" and k["present"] is False and k["last4"] is None


def test_missing_key_state(client: TestClient, db: psycopg.Connection) -> None:
    db.execute(
        "UPDATE jobs.provider SET key_state = 'missing', key_checked_at = now() WHERE key = %s", (PROVIDER,)
    )
    k = provider(client.get("/api/jobs/usage").json())["key_file"]
    assert (k["state"], k["present"], k["last4"]) == ("missing", False, None)


def test_events_show_with_no_detail(client: TestClient, db: psycopg.Connection) -> None:
    db.execute(
        """
        INSERT INTO jobs.provider_event (provider_key, kind, reason_code, status_code, detail)
        VALUES (%s, 'bad_request', 'bad_request', 400,
                '{"path": "/detailsbyid", "query": {"propertyId": "77"}}')
        """,
        (PROVIDER,),
    )
    r = client.get("/api/jobs/usage")
    events = provider(r.json())["events"]
    assert [(e["kind"], e["status_code"]) for e in events] == [("bad_request", 400)]
    assert "detailsbyid" not in r.text and "propertyId" not in r.text


# ------------------------------------------------------------------------------------------ enable switch


def audit_rows(conn: psycopg.Connection) -> list[tuple]:
    return [
        tuple(r)
        for r in conn.execute(
            """
            SELECT actor, channel, row_id, field, old_value, new_value FROM ops.audit_log
             WHERE table_name = 'jobs.provider' ORDER BY id
            """
        ).fetchall()
    ]


def enabled(conn: psycopg.Connection, key: str = PROVIDER) -> tuple:
    row = conn.execute(
        "SELECT enabled, paused_until IS NULL, pause_reason, block_count FROM jobs.provider WHERE key = %s",
        (key,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def test_member_cannot_switch(client: TestClient, db: psycopg.Connection, who: Who) -> None:
    set_credits_mode(db)
    who.role = "member"
    r = client.post(f"/api/jobs/providers/{PROVIDER}/enabled", json={"enabled": True})
    assert r.status_code == 403
    assert enabled(db)[0] is False and audit_rows(db) == []


def test_free_mode_realtyapi_is_refused(client: TestClient, db: psycopg.Connection) -> None:
    r = client.post(f"/api/jobs/providers/{PROVIDER}/enabled", json={"enabled": True})
    assert r.status_code == 409
    assert "billing mode" in r.json()["detail"]
    assert enabled(db)[0] is False and audit_rows(db) == []


def test_paid_provider_with_no_daily_limit_is_refused(client: TestClient, db: psycopg.Connection) -> None:
    set_credits_mode(db, daily=None)
    r = client.post(f"/api/jobs/providers/{PROVIDER}/enabled", json={"enabled": True})
    assert r.status_code == 409
    assert "daily credit limit" in r.json()["detail"]
    assert enabled(db)[0] is False and audit_rows(db) == []


def test_sql_enable_in_free_mode_is_refused_by_the_worker_budget(
    client: TestClient, db: psycopg.Connection, l12_db: str
) -> None:
    """An enable with SQL passes the switch. The budget engine must still refuse each request."""
    db.execute("UPDATE jobs.provider SET enabled = true WHERE key = %s", (PROVIDER,))

    async def attempt() -> tuple[str, str]:
        async with await AsyncConnection.connect(l12_db, autocommit=True) as conn:
            with pytest.raises(ProviderSettingsInvalid) as start:
                await budget.check_provider_start(conn, PROVIDER)
            with pytest.raises(ProviderSettingsInvalid) as info:
                await budget.reserve(conn, PROVIDER, host="redfin.realtyapi.io")
        return start.value.reason, info.value.reason

    start_reason, reserve_reason = asyncio.run(attempt())
    assert "billing mode is free" in start_reason
    assert "billing mode is free" in reserve_reason
    row = db.execute(
        "SELECT requests, credits, refused FROM jobs.provider_usage WHERE provider_key = %s", (PROVIDER,)
    ).fetchone()
    assert row == (0, 0, 1)
    sent = db.execute(
        "SELECT count(*) FROM jobs.request_log WHERE provider_key = %s AND outcome <> 'budget'", (PROVIDER,)
    ).fetchone()
    assert sent is not None and sent[0] == 0


def test_price_below_the_floor_is_refused(client: TestClient, db: psycopg.Connection) -> None:
    set_credits_mode(db, "0.001")
    r = client.post(f"/api/jobs/providers/{PROVIDER}/enabled", json={"enabled": True})
    assert r.status_code == 409
    assert "floor" in r.json()["detail"]
    assert enabled(db)[0] is False


def test_switch_on_and_off(client: TestClient, db: psycopg.Connection) -> None:
    set_credits_mode(db)
    db.execute(
        """
        UPDATE jobs.provider
           SET paused_until = now() + interval '1 day', pause_reason = 'HTTP 401. Stop.', block_count = 3
         WHERE key = %s
        """,
        (PROVIDER,),
    )
    r = client.post(f"/api/jobs/providers/{PROVIDER}/enabled", json={"enabled": True})
    assert r.status_code == 200, r.text
    entry = r.json()["provider"]
    assert entry["enabled"] is True and entry["paused"] is False and entry["block_count"] == 0
    assert enabled(db) == (True, True, None, 0)
    assert audit_rows(db) == [("user:1", "ui", PROVIDER, "enabled", False, True)]

    # A second "on" changes nothing and writes no audit row.
    assert client.post(f"/api/jobs/providers/{PROVIDER}/enabled", json={"enabled": True}).status_code == 200
    assert len(audit_rows(db)) == 1

    r = client.post(f"/api/jobs/providers/{PROVIDER}/enabled", json={"enabled": False})
    assert r.status_code == 200, r.text
    assert r.json()["provider"]["enabled"] is False
    state = enabled(db)
    assert state[0] is False and "Jobs page" in state[2]
    assert audit_rows(db)[-1] == ("user:1", "ui", PROVIDER, "enabled", True, False)
    assert ledger_rows(db) == 0


def test_free_provider_switches_on(client: TestClient, db: psycopg.Connection) -> None:
    r = client.post("/api/jobs/providers/web-push/enabled", json={"enabled": True})
    assert r.status_code == 200, r.text
    assert enabled(db, "web-push")[0] is True


def test_unknown_provider_and_bad_body(client: TestClient, db: psycopg.Connection) -> None:
    assert client.post("/api/jobs/providers/nothing-here/enabled", json={"enabled": True}).status_code == 404
    url = f"/api/jobs/providers/{PROVIDER}/enabled"
    assert client.post(url, json={"enabled": "yes"}).status_code == 422
    assert client.post(url, json={}).status_code == 422
    assert client.post(url, json={"enabled": True, "x": 1}).status_code == 422
    bad = client.post("/api/jobs/providers/Bad Key/enabled", json={"enabled": True})
    assert bad.status_code in (404, 422)
