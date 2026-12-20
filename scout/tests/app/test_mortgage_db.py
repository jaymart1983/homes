"""Mortgage profile, listing estimate and the privacy grants against a real database (migration 1370).

The tests run only with SCOUT_TEST_PG_URL (scout/ops/ci/app-db-tests.sh). No test sends a request.

Checks:
- Grants: only scout_app can read core.mortgage_profile and core.mortgage_offer. scout_readonly,
  scout_explorer and scout_worker cannot. The worker reads core.mortgage_terms. scout_readonly reads
  core.listing_incentive.
- The derived terms hold no income, no score and no debt.
- PUT and GET /api/mortgage/profile, GET /api/mortgage/listings/{id} with the market rate, an offer,
  a buydown, the ratios and the temporary overrides. An agent session gets 403.
- The AiR tools in the worker role: estimate_payment and get_listing give computed outputs only.
  record_listing_incentive stores an incentive and the payment shows its second line.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import errors

from scout.air import tools
from scout.api.app import create_app
from scout.api.config import Settings
from scout.auth.deps import check_change, require_any_session, require_user
from scout.auth.sessions import SessionInfo
from scout.core import mortgage_store
from scout.mcp.tools import agent_air
from tests.app.conftest import ORIGIN, ROLE_PASSWORD

TAG = secrets.token_hex(3)
PRIVATE = ("income", "score", "debt", "reserve", "borrower", "171717", "777", "731", "1234")
PROFILE = {
    "income_amount": 171717,
    "income_period": "annual",
    "borrower1_score": 777,
    "borrower2_score": 731,
    "monthly_debts": 1234,
    "down_cash": 90000,
    "down_pct": 20,
    "closing_reserve": 15000,
    "loan_type": "conventional",
    "jumbo_aware": True,
    "term_years": 30,
    "points_max": 0,
    "tax_rate_other_pct": 0.6,
    "closing_cost_pct": 3,
}
OFFER = {
    "lender": "Bonneville Home Loans",
    "rate_pct": 6.125,
    "apr_pct": 6.3,
    "points": 0.25,
    "lender_credits": 500,
    "lock_days": 45,
    "lock_expires": "2026-12-31",
    "fees": 1200,
    "notes": "private note",
}


class Who:
    def __init__(self) -> None:
        self.role = "member"

    def session(self) -> SessionInfo:
        return SessionInfo(
            id=1,
            user_id=1,
            username="anna",
            display_name="Anna",
            role=self.role,
            mfa_passed=True,
            totp_enrolled=True,
            csrf_token_hash=None,
        )


@pytest.fixture(scope="module")
def who() -> Who:
    return Who()


@pytest.fixture(scope="module")
def client(db_settings: Settings, who: Who) -> Iterator[TestClient]:
    app = create_app(db_settings)
    app.dependency_overrides[require_any_session] = who.session
    app.dependency_overrides[require_user] = who.session
    app.dependency_overrides[check_change] = lambda: None
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        yield c


@pytest.fixture
def db(database: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute("DELETE FROM core.mortgage_rate")
        conn.execute(
            "INSERT INTO core.mortgage_rate (source, query_key, as_of, loan_type, term_years, median_rate)"
            " VALUES ('pmms', 'pmms:30', current_date - 6, 'any', 30, 6.5)"
        )
        yield conn


def _priv(conn: psycopg.Connection, role: str, table: str) -> bool:
    row = conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, table)).fetchone()
    return bool(row and row[0])


def test_only_the_app_role_reads_the_profile(db: psycopg.Connection, database: dict) -> None:
    for table in ("core.mortgage_profile", "core.mortgage_offer"):
        assert _priv(db, "scout_app", table)
        for role in ("scout_readonly", "scout_explorer", "scout_worker"):
            assert not _priv(db, role, table), (role, table)
    assert _priv(db, "scout_worker", "core.mortgage_terms") and _priv(db, "scout_app", "core.mortgage_terms")
    for role in ("scout_readonly", "scout_explorer"):
        assert not _priv(db, role, "core.mortgage_terms") and not _priv(db, role, "core.mortgage_rate")
    assert _priv(db, "scout_readonly", "core.listing_incentive")
    # A real login of the read-only role of query_data and sql_query.
    dsn = f"host={database['host']} port={database['port']} dbname={database['name']} user=scout_readonly"
    with psycopg.connect(f"{dsn} password={ROLE_PASSWORD}") as ro:
        with pytest.raises(errors.InsufficientPrivilege):
            ro.execute("SELECT * FROM core.mortgage_profile")
    with psycopg.connect(f"{dsn} password={ROLE_PASSWORD}") as ro:
        with pytest.raises(errors.InsufficientPrivilege):
            ro.execute("SELECT * FROM core.mortgage_offer")
    with psycopg.connect(f"{dsn} password={ROLE_PASSWORD}") as ro:
        ro.execute("SELECT count(*) FROM core.listing_incentive")


def test_profile_save_and_listing_estimate(client: TestClient, db: psycopg.Connection, who: Who) -> None:
    r = client.put("/api/mortgage/profile", json={"profile": PROFILE, "offers": [OFFER]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["profile"]["borrower1_score"] == 777 and body["offers"][0]["lender"] == OFFER["lender"]
    assert body["ratios"] == {
        "dti": round(1234 / (171717 / 12) * 100, 1),
        "front_end": None,
        "back_end": None,
    }
    assert body["market"]["source"] == "pmms" and body["market"]["rate_pct"] == 6.75
    assert client.get("/api/mortgage/profile").json()["offers"][0]["notes"] == "private note"
    terms = db.execute("SELECT terms FROM core.mortgage_terms WHERE user_id = 1").fetchone()
    assert terms is not None
    text = json.dumps(terms[0])
    for word in (*PRIVATE, "private note"):
        assert word not in text, word
    assert terms[0]["fico_band"] == 720
    # Listing 1 of the seed: Boise (Ada County), 310,000 USD.
    est = client.get("/api/mortgage/listings/1").json()
    assert est["price"] == 310_000 and est["loan_amount"] == 248_000
    assert [s["key"] for s in est["scenarios"]][:2] == ["market", f"offer:{body['offers'][0]['id']}"]
    total = est["scenarios"][0]["monthly"]["total"]
    assert est["ratios"]["front_end"] == round(total / (171717 / 12) * 100, 1)
    assert est["cash_available"] == 90_000 and est["tax"]["source"] == "your default"
    assert est["conforming"]["limit"] == 832750 and est["conforming"]["status"] == "conforming"
    assert est["basis"]["conforming_limit"] == 832750
    tweak = client.get("/api/mortgage/listings/1", params={"down_pct": 10, "rate_pct": 5.5}).json()
    assert tweak["loan_amount"] == 279_000 and tweak["scenarios"][0]["key"] == "custom"
    assert tweak["scenarios"][0]["monthly"]["pmi"] > 0
    # The tweak changes nothing that is stored.
    assert client.get("/api/mortgage/profile").json()["profile"]["down_pct"] == 20
    assert client.get("/api/mortgage/listings/7").status_code == 404
    assert (
        client.put("/api/mortgage/profile", json={"profile": {**PROFILE, "borrower1_score": 900}}).status_code
        == 422
    )
    who.role = "agent"
    try:
        assert client.get("/api/mortgage/profile").status_code == 403
        assert client.get("/api/mortgage/listings/1").status_code == 403
    finally:
        who.role = "member"


async def _worker_calls(dsn: str) -> dict[str, Any]:
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        await conn.execute("SET ROLE scout_worker")
        ctx = tools.ToolCtx(pool=None, thread_id=1, user_id=None, snapshot={}, mode="research", run_id=None)  # type: ignore[arg-type]
        out: dict[str, Any] = {}
        out["estimate"] = await tools.estimate_payment(
            ctx, conn, {"listing_id": 1, "down_pct": 0, "rate_pct": 0, "term_years": 0}
        )
        out["recorded"] = await tools.record_listing_incentive(
            ctx,
            conn,
            {
                "listing_id": 1,
                "kind": "relative_buydown",
                "schedule": "2-1",
                "rate_pct": 0,
                "credit_usd": 0,
                "conditions": "with the preferred lender",
                "lender": "",
                "expires_on": "",
                "source": "description",
                "source_ref": "",
                "quote": f"Seller offers a 2-1 buydown {TAG}",
            },
        )
        out["again"] = await tools.record_listing_incentive(
            ctx,
            conn,
            {
                "listing_id": 1,
                "kind": "temporary_buydown",
                "schedule": "2-1",
                "source": "photo",
                "source_ref": "photo 3",
            },
        )
        with pytest.raises(tools.ToolRefused):
            await tools.record_listing_incentive(
                ctx, conn, {"listing_id": 1, "kind": "advertised_rate", "source": "photo"}
            )
        out["listing"] = await tools.get_listing(ctx, conn, {"listing_id": 1})
        out["lines"] = await mortgage_store.financing_lines(conn, [1, 2])
        with pytest.raises(errors.InsufficientPrivilege):
            await conn.execute("SELECT * FROM core.mortgage_profile")
    return out


def test_ai_tools_in_the_worker_role_give_outputs_only(
    client: TestClient, db: psycopg.Connection, database: dict
) -> None:
    assert (
        client.put("/api/mortgage/profile", json={"profile": PROFILE, "offers": [OFFER]}).status_code == 200
    )
    db.execute("DELETE FROM core.listing_incentive WHERE listing_id = 1")
    out = asyncio.run(_worker_calls(database["dsn"]))
    est = out["estimate"]
    assert est["loan_amount"] == 248_000 and est["scenarios"][0]["key"] == "market"
    assert out["recorded"]["created"] is True and out["again"]["created"] is False
    assert out["again"]["incentive_id"] == out["recorded"]["incentive_id"]
    payment = out["listing"]["payment"]
    temp = payment["incentives"][0]
    assert temp["source"] == "photo" and temp["source_ref"] == "photo 3" and len(temp["years"]) == 3
    # The base is PMMS 6.5 + 0.25 for the credit band 720.
    assert temp["years"][0]["rate"] == 4.75 and temp["monthly"] == temp["years"][-1]["monthly"]
    for result in (est, out["recorded"], payment):
        text = json.dumps(result).lower()
        for key in ("income", "score", "debt", "reserve", "borrower", "fico", "ratios", "cash_available"):
            assert f'"{key}' not in text, key
        assert "171717" not in text and "private note" not in text
    assert out["lines"] and out["lines"][0].startswith(
        "[[listing:1]] 2-1 temporary buydown (photo): [[temp:4.75% year 1|Temporary discounted rate"
    )
    row = db.execute("SELECT found_by FROM core.listing_incentive WHERE listing_id = 1").fetchone()
    assert row == ("air:research",)


def test_cloud_incentives_are_checked() -> None:
    from scout.core.agent_rules import AgentError

    ok = agent_air._check_incentives(
        [
            {
                "listing_id": 4,
                "kind": "seller_credit",
                "credit_usd": 5000,
                "source": "research",
                "source_ref": "https://example.org/listing",
            }
        ],
        {4},
    )
    assert ok[0][0] == 4 and ok[0][1]["credit_usd"] == 5000
    for bad, allowed in (
        ([{"listing_id": 5, "kind": "other", "source": "photo"}], {4}),
        ([{"listing_id": 4, "kind": "advertised_rate", "source": "photo"}], {4}),
        (
            [
                {
                    "listing_id": 4,
                    "kind": "other",
                    "source": "photo",
                    "source_ref": "https://photos.zillowstatic.com/fp/a.jpg",
                }
            ],
            {4},
        ),
        ("x", {4}),
    ):
        with pytest.raises(AgentError):
            agent_air._check_incentives(bad, allowed)


def test_relative_buydown_offer_saves_and_shows_the_long_term_payment(
    client: TestClient, db: psycopg.Connection
) -> None:
    relative = {"kind": "relative_buydown", "lender": "Ivory Homes", "steps": [2, 1], "fees": 900}
    r = client.put("/api/mortgage/profile", json={"profile": PROFILE, "offers": [OFFER, relative]})
    assert r.status_code == 200, r.text
    saved = r.json()["offers"][1]
    assert saved["kind"] == "relative_buydown" and saved["steps"] == [2.0, 1.0] and saved["rate_pct"] is None
    est = client.get("/api/mortgage/listings/1").json()
    offer = next(s for s in est["scenarios"] if s["key"] == f"offer:{saved['id']}")
    market = next(s for s in est["scenarios"] if s["key"] == "market")
    assert offer["rate_pct"] == market["rate_pct"] == 6.75
    assert offer["monthly"]["total"] == market["monthly"]["total"]
    assert [y["rate"] for y in offer["temporary"]["years"]] == [4.75, 5.75, 6.75]
    bad = {"kind": "relative_buydown", "lender": "X", "steps": []}
    assert client.put("/api/mortgage/profile", json={"profile": PROFILE, "offers": [bad]}).status_code == 422
    assert (
        client.put(
            "/api/mortgage/profile", json={"profile": PROFILE, "offers": [{"lender": "Y"}]}
        ).status_code
        == 422
    )


def test_get_rates_median_pin_and_fetch_queue(client: TestClient, db: psycopg.Connection) -> None:
    assert client.put("/api/mortgage/profile", json={"profile": PROFILE, "offers": []}).status_code == 200
    db.execute("DELETE FROM core.mortgage_quote")
    db.execute("DELETE FROM core.mortgage_quote_source")
    db.execute("DELETE FROM jobs.procrastinate_jobs WHERE task_name = 'scout:mortgage_rates.quotes'")
    for source, rate in (("macu", 6.875), ("pennymac", 7.0), ("afcu", 7.125)):
        db.execute(
            "INSERT INTO core.mortgage_quote (source, product, loan_type, term_years, rate_pct, as_of)"
            " VALUES (%s, '30 year fixed', 'conventional', 30, %s, current_date)",
            (source, rate),
        )
    r = client.post("/api/mortgage/rates/fetch")
    assert r.status_code == 200 and r.json()["queued"] is True and r.json()["fetching"] is True
    view = client.get("/api/mortgage/rates").json()
    assert [s["key"] for s in view["sources"]][:2] == ["macu", "pennymac"]
    assert view["median_pct"] == 7.0 and view["matched"] == 3
    # The listing estimate uses the median of the matched sources.
    est = client.get("/api/mortgage/listings/1").json()
    assert est["market"]["source"] == "quotes" and est["market"]["rate_pct"] == 7.0
    macu = view["sources"][0]["rows"][0]
    pinned = client.put("/api/mortgage/rates/pin", json={"quote_id": macu["id"]}).json()["pinned"]
    assert pinned["rate_pct"] == 6.875 and pinned["source"] == "macu"
    assert client.get("/api/mortgage/listings/1").json()["market"]["source"] == "pinned"
    # A profile save keeps the pin. A clear removes it.
    assert client.put("/api/mortgage/profile", json={"profile": PROFILE, "offers": []}).status_code == 200
    assert client.get("/api/mortgage/rates").json()["pinned"]["quote_id"] == macu["id"]
    assert client.put("/api/mortgage/rates/pin", json={"quote_id": None}).json()["pinned"] is None
    assert client.put("/api/mortgage/rates/pin", json={"quote_id": 999999}).status_code == 404
    # Fresh states of each source: the next fetch reuses the cache.
    for key in ("macu", "pennymac", "afcu", "fred", "pmms"):
        db.execute("INSERT INTO core.mortgage_quote_source (source, outcome) VALUES (%s, 'ok')", (key,))
    db.execute("DELETE FROM jobs.procrastinate_jobs WHERE task_name = 'scout:mortgage_rates.quotes'")
    again = client.post("/api/mortgage/rates/fetch").json()
    assert again["queued"] is False and again["cached"] is True
