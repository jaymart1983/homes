"""AI-8a: the area report API, the limits, the favorite hook, the review action and get_listing_report.

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py). This module makes its own database with the area
seeds and the layer catalog seed. The app connects as scout_app.

Acceptance checks (subsystem-area-intel.md row AI-8a with the deltas of PLAN.md section 13.5):
- The button creates one core.listing_report row and the app sends 0 outbound requests (ledger test).
- A new favorite in the Scout app creates one house_permit job. A second favorite tap within the cache time
  creates none.
- Button request 21 of a day gets refused with daily_limit.
- Favorite number 21 of a day gets queued_next_day and runs on the next day.
- get_listing_report returns the stored report. No MCP tool requests a report.
- The "Request area report" accept in the review list queues one report job with the button limits.
- A favorite from a send_to_scout mark item queues no job (tests/submissions, SUB-01 tests).
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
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
from scout.core import area_reports as ar
from scout.core import marks, review
from scout.core import submission_handlers as H
from scout.jobs.area_report import AREA_REPORT_TASK, run_report
from scout.mcp.tools import read_tools
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env, make_user
from tests.app.test_ai_10_place_status_db import _csrf, _login
from tests.app.test_mcp00_oauth_db import CLAUDE_ID, CLAUDE_REDIRECT, auth_params, mcp_call, new_verifier
from tests.app.test_mcp02_tools_db import call, call_raw, last_audit, token_for

SEEDS = Path(__file__).resolve().parents[2] / "db" / "seeds"
# A Salt Lake City point (the AI-4 fixture listing).
SLC = (-111.8931668, 40.7319291)

CLEAN_SQL = """
DELETE FROM jobs.procrastinate_events;
DELETE FROM jobs.procrastinate_jobs;
DELETE FROM core.listing_item_link;
DELETE FROM core.listing_report_layer;
DELETE FROM core.listing_report;
DELETE FROM core.permit;
DELETE FROM core.activity_item;
DELETE FROM core.plan_item;
DELETE FROM ops.review_item;
DELETE FROM core.note;
UPDATE ops.setting SET value = 'false'::jsonb WHERE key = 'egress.global_pause';
"""


@pytest.fixture(scope="module")
def world(database: dict) -> Iterator[dict[str, Any]]:
    """Make a new database with the migrations, the area and layer seeds and three listings."""
    params = conninfo_to_dict(database["dsn"])
    admin = make_conninfo(**{**params, "dbname": "postgres"})
    name = "ai8a_" + secrets.token_hex(4)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    dsn = make_conninfo(**{**params, "dbname": name})
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            conn.execute((SEEDS / "areas.sql").read_text(encoding="utf-8"))  # type: ignore[arg-type]
            conn.execute((SEEDS / "gis_layers.sql").read_text(encoding="utf-8"))  # type: ignore[arg-type]
            listings = {
                name: add_listing(conn, name, SLC[0] + dx, SLC[1])
                for name, dx in (("main", 0.0), ("other", 0.002), ("filler", 0.004), ("review", 0.006))
            }
            place = conn.execute(
                """
                INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by)
                SELECT 'coffee', 'AI-8a Coffee', ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, id,
                       'test:ai-8a', 'test:ai-8a'
                  FROM core.source WHERE slug = 'overture'
                RETURNING id
                """,
                SLC,
            ).fetchone()
            assert place is not None
        settings = load_settings(
            make_env(SCOUT_DB_HOST=database["host"], SCOUT_DB_PORT=str(database["port"]), SCOUT_DB_NAME=name)
        )
        yield {"dsn": dsn, "settings": settings, "listings": listings, "place": int(place[0])}
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def add_listing(conn: psycopg.Connection, name: str, lon: float, lat: float) -> int:
    row = conn.execute(
        """
        INSERT INTO core.listing (address_line, city, state, address_key, geom, status, source_id, created_by,
                                  updated_by)
        SELECT %s, 'Salt Lake City', 'UT', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 'active',
               (SELECT id FROM core.source WHERE slug = 'realtyapi-redfin'), 'test:ai-8a', 'test:ai-8a'
        RETURNING id
        """,
        (f"{name} 8a St", f"{name} 8a st", lon, lat),
    ).fetchone()
    assert row is not None
    return int(row[0])


@pytest.fixture
def su(world: dict[str, Any]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(world["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        yield conn


def _client(world: dict[str, Any], role: str) -> tuple[TestClient, int, str]:
    with psycopg.connect(world["dsn"], autocommit=True) as conn:
        username = make_user(conn, role)
        row = conn.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()
    assert row is not None
    c = TestClient(create_app(world["settings"]), base_url=ORIGIN, headers={"Origin": ORIGIN})
    c.__enter__()
    _login(c, username)
    return c, int(row[0]), username


@pytest.fixture(scope="module")
def member(world: dict[str, Any]) -> Iterator[tuple[TestClient, int, str]]:
    trio = _client(world, "member")
    yield trio
    trio[0].__exit__(None, None, None)


@pytest.fixture(scope="module")
def admin(world: dict[str, Any]) -> Iterator[tuple[TestClient, int, str]]:
    trio = _client(world, "admin")
    yield trio
    trio[0].__exit__(None, None, None)


def one(conn: psycopg.Connection, query: str, *params: Any) -> Any:
    row = conn.execute(query, params).fetchone()  # type: ignore[arg-type]
    return None if row is None else row[0]


def fill_day(su: psycopg.Connection, listing_id: int, n: int = ar.DAILY_LIMIT, **cols: Any) -> None:
    """Add n finished reports of today on the filler listing. They use the daily limit."""
    su.execute(
        """
        INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by, state, started_at,
                                         finished_at)
        SELECT %s, ARRAY['activity','plan'], 'button', 'user:1', 'done', now(), now()
          FROM generate_series(1, %s)
        """,
        (listing_id, n),
    )


def jobs(su: psycopg.Connection) -> list[tuple]:
    return su.execute(
        "SELECT queue_name, task_name, (args ->> 'report_id')::bigint, status FROM jobs.procrastinate_jobs"
        " WHERE task_name = %s ORDER BY id",
        (AREA_REPORT_TASK,),
    ).fetchall()


def post(c: TestClient, listing_id: int, **body: Any) -> Any:
    return c.post(f"/api/listings/{listing_id}/area-report", json=body, headers=_csrf(c))


def favorite(c: TestClient, listing_id: int, value: bool = True, entity: str = "listing") -> None:
    r = c.put(f"/api/marks/{entity}/{listing_id}", json={"is_favorite": value}, headers=_csrf(c))
    assert r.status_code == 200, r.text


# Button --------------------------------------------------------------------------------------------------


def test_button_creates_one_report_row_and_one_job_and_sends_no_request(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, uid, _ = member
    lid = world["listings"]["main"]
    ledger = one(su, "SELECT count(*) FROM jobs.request_log")
    r = post(c, lid, parts=["house_permit", "activity", "parcel"], radius_mi=0.5)
    assert r.status_code == 202, r.text
    data = r.json()
    assert data["created"] is True
    report = data["report"]
    assert report["state"] == "queued" and report["radius_m"] == 805 and report["radius_mi"] == 0.5
    assert report["parts"] == ["house_permit", "activity", "plan", "parcel"]
    row = su.execute(
        "SELECT listing_id, trigger, requested_by, state FROM core.listing_report WHERE id = %s",
        (report["report_id"],),
    ).fetchone()
    assert row == (lid, "button", f"user:{uid}", "queued")
    assert jobs(su) == [("interactive", AREA_REPORT_TASK, report["report_id"], "todo")]
    # Ledger test: the app sent 0 outbound requests.
    assert one(su, "SELECT count(*) FROM jobs.request_log") == ledger
    assert data["limits"]["used_today"] == 1 and data["limits"]["remaining_today"] == ar.DAILY_LIMIT - 1

    # A second tap while the report is open gives the same report and no new row or job.
    r = post(c, lid, parts=["activity"], radius_mi=0.25)
    assert r.status_code == 200 and r.json()["created"] is False
    assert r.json()["report"]["report_id"] == report["report_id"]
    assert one(su, "SELECT count(*) FROM core.listing_report") == 1 and len(jobs(su)) == 1


def test_old_open_report_with_no_job_does_not_stop_a_new_request(
    world: dict[str, Any],
    su: psycopg.Connection,
    member: tuple[TestClient, int, str],
    admin: tuple[TestClient, int, str],
) -> None:
    """An open report that is older than its age limit is no cover (review finding of AI-8a).

    The queue job of such a report failed before the claim. The task never retries.
    """
    c, _, _ = member
    lid = world["listings"]["main"]
    first = post(c, lid, parts=["house_permit", "activity"]).json()["report"]["report_id"]
    su.execute("DELETE FROM jobs.procrastinate_jobs")

    # Inside the age limit, the open report is the cover.
    su.execute("UPDATE core.listing_report SET requested_at = now() - interval '59 minutes'")
    r = post(c, lid, parts=["activity"])
    assert r.status_code == 200 and r.json()["created"] is False
    assert r.json()["report"]["report_id"] == first
    favorite(c, lid)
    assert one(su, "SELECT count(*) FROM core.listing_report") == 1

    # After the age limit, each trigger gets a new report: button, favorite and refresh.
    su.execute("UPDATE core.listing_report SET requested_at = now() - interval '61 minutes'")
    r = post(c, lid, parts=["activity"])
    assert r.status_code == 202 and r.json()["created"] is True, r.text
    second = r.json()["report"]["report_id"]
    assert second != first
    assert jobs(su) == [("interactive", AREA_REPORT_TASK, second, "todo")]

    su.execute("DELETE FROM jobs.procrastinate_jobs")
    su.execute("UPDATE core.listing_report SET requested_at = now() - interval '61 minutes'")
    favorite(admin[0], lid)
    assert one(su, "SELECT count(*) FROM core.listing_report WHERE trigger = 'favorite'") == 1
    su.execute("UPDATE core.listing_report SET requested_at = now() - interval '61 minutes'")
    r = post(c, lid, parts=["activity"], refresh=True)
    assert r.status_code == 202 and r.json()["created"] is True, r.text

    # A running report has the same age limit. Its age starts at the request time.
    su.execute("DELETE FROM jobs.procrastinate_jobs")
    su.execute(
        "UPDATE core.listing_report SET state = 'running', started_at = now() - interval '61 minutes',"
        " requested_at = now() - interval '61 minutes'"
    )
    r = post(c, lid, parts=["activity"])
    assert r.status_code == 202 and r.json()["created"] is True, r.text


def test_queued_next_day_report_is_the_cover_for_36_hours(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["main"]
    fill_day(su, world["listings"]["filler"])
    favorite(c, lid)
    assert one(su, "SELECT state FROM core.listing_report WHERE listing_id = %s", lid) == "queued_next_day"
    # The job of the next day can wait for more than 1 hour. The report stays the cover.
    su.execute(
        "UPDATE core.listing_report SET requested_at = now() - interval '35 hours' WHERE listing_id = %s",
        (lid,),
    )
    favorite(c, lid, False)
    favorite(c, lid, True)
    assert one(su, "SELECT count(*) FROM core.listing_report WHERE listing_id = %s", lid) == 1
    su.execute(
        "UPDATE core.listing_report SET requested_at = now() - interval '37 hours' WHERE listing_id = %s",
        (lid,),
    )
    su.execute("DELETE FROM core.listing_report WHERE listing_id <> %s", (lid,))
    favorite(c, lid, False)
    favorite(c, lid, True)
    assert one(su, "SELECT count(*) FROM core.listing_report WHERE listing_id = %s", lid) == 2


def test_button_default_is_the_full_report_with_one_mile(
    world: dict[str, Any], su: psycopg.Connection, admin: tuple[TestClient, int, str]
) -> None:
    c, _, _ = admin
    r = c.post(f"/api/listings/{world['listings']['main']}/area-report", headers=_csrf(c))
    assert r.status_code == 202, r.text
    report = r.json()["report"]
    assert report["parts"] == ["house_permit", "activity", "plan", "parcel"] and report["radius_m"] == 1609


def test_button_refuses_bad_values_and_an_unknown_listing(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["main"]
    assert post(c, lid, radius_mi=2).status_code == 422
    assert post(c, lid, parts=[]).status_code == 422
    assert post(c, lid, parts=["owner"]).status_code == 422
    assert post(c, 987654321, parts=["parcel"]).status_code == 404
    # The CSRF token is necessary.
    assert c.post(f"/api/listings/{lid}/area-report", json={}).status_code == 403
    assert one(su, "SELECT count(*) FROM core.listing_report") == 0


def test_button_request_21_of_a_day_is_refused_with_daily_limit(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    fill_day(su, world["listings"]["filler"], ar.DAILY_LIMIT - 1)
    lid = world["listings"]["main"]
    r = post(c, lid, parts=["parcel"])
    assert r.status_code == 202, r.text
    # Request 21 of the day.
    r = post(c, world["listings"]["other"], parts=["parcel"])
    assert r.status_code == 429, r.text
    data = r.json()
    assert data["report"]["state"] == "refused" and data["report"]["refused_reason"] == "daily_limit"
    assert "daily limit" in data["detail"]
    assert one(
        su,
        "SELECT state || ':' || refused_reason FROM core.listing_report WHERE id = %s",
        data["report"]["report_id"],
    ) == ("refused:daily_limit")
    # Only the first request has a job.
    assert [j[2] for j in jobs(su)] != [data["report"]["report_id"]] and len(jobs(su)) == 1


def test_refresh_is_possible_one_time_in_24_hours_for_each_listing(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["main"]
    r = post(c, lid, parts=["parcel"])
    assert r.status_code == 202
    first = r.json()["report"]["report_id"]
    su.execute("UPDATE core.listing_report SET state = 'done', started_at = now(), finished_at = now()")
    # A stored report younger than the cache time opens at once: no new row.
    r = post(c, lid, parts=["parcel"])
    assert r.status_code == 200 and r.json()["report"]["report_id"] == first
    # Refresh: one time.
    r = post(c, lid, parts=["parcel"], refresh=True)
    assert r.status_code == 202, r.text
    assert one(
        su, "SELECT trigger FROM core.listing_report WHERE id = %s", r.json()["report"]["report_id"]
    ) == ("refresh")
    su.execute("UPDATE core.listing_report SET state = 'done', started_at = now(), finished_at = now()")
    r = post(c, lid, parts=["parcel"], refresh=True)
    assert r.status_code == 429
    assert r.json()["report"]["refused_reason"] == "refresh_limit"
    assert r.json()["limits"]["refresh_available_at"] is not None
    # Another listing can still get a refresh.
    assert post(c, world["listings"]["other"], parts=["parcel"], refresh=True).status_code == 202


def test_global_pause_refuses_the_button_but_not_a_favorite(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    su.execute("UPDATE ops.setting SET value = 'true'::jsonb WHERE key = 'egress.global_pause'")
    r = post(c, world["listings"]["main"], parts=["parcel"])
    assert r.status_code == 503 and r.json()["report"]["refused_reason"] == "global_pause"
    favorite(c, world["listings"]["other"])
    assert su.execute("SELECT trigger, state FROM core.listing_report ORDER BY id").fetchall() == [
        ("button", "refused"),
        ("favorite", "queued"),
    ]


# Favorite hook -------------------------------------------------------------------------------------------


def test_new_favorite_creates_one_house_permit_job_and_a_second_tap_creates_none(
    world: dict[str, Any],
    su: psycopg.Connection,
    member: tuple[TestClient, int, str],
    admin: tuple[TestClient, int, str],
) -> None:
    c, uid, _ = member
    lid = world["listings"]["main"]
    ledger = one(su, "SELECT count(*) FROM jobs.request_log")
    favorite(c, lid)
    rows = su.execute("SELECT id, parts, trigger, requested_by, state FROM core.listing_report").fetchall()
    assert [r[1:] for r in rows] == [(["house_permit"], "favorite", f"user:{uid}", "queued")]
    assert jobs(su) == [("interactive", AREA_REPORT_TASK, rows[0][0], "todo")]
    assert one(su, "SELECT count(*) FROM jobs.request_log") == ledger
    # A second tap (off, then on) within the cache time creates no job.
    favorite(c, lid, False)
    favorite(c, lid, True)
    # The report ran. A favorite of the other person within the cache time also creates none.
    su.execute("UPDATE core.listing_report SET state = 'done', started_at = now(), finished_at = now()")
    favorite(admin[0], lid)
    assert one(su, "SELECT count(*) FROM core.listing_report") == 1 and len(jobs(su)) == 1
    # After the cache time (30 days), a new favorite creates a new small job.
    su.execute(
        "UPDATE core.listing_report SET requested_at = requested_at - interval '31 days',"
        " started_at = started_at - interval '31 days', finished_at = finished_at - interval '31 days'"
    )
    favorite(admin[0], lid, False)
    favorite(admin[0], lid, True)
    assert one(su, "SELECT count(*) FROM core.listing_report") == 2


def test_favorite_of_a_place_or_another_mark_creates_no_report(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    favorite(c, world["place"], entity="place")
    r = c.put(f"/api/marks/listing/{world['listings']['main']}", json={"visited": True}, headers=_csrf(c))
    assert r.status_code == 200
    assert one(su, "SELECT count(*) FROM core.listing_report") == 0 and jobs(su) == []


def test_favorite_21_of_a_day_waits_for_the_next_day_and_runs_then(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    fill_day(su, world["listings"]["filler"])
    lid = world["listings"]["main"]
    favorite(c, lid)
    rid, state, reason = su.execute(
        "SELECT id, state, refused_reason FROM core.listing_report WHERE trigger = 'favorite'"
    ).fetchone()
    assert (state, reason) == ("queued_next_day", None)
    # The job starts at the next midnight in America/Denver.
    assert (
        one(
            su,
            "SELECT scheduled_at = ((now() AT TIME ZONE 'America/Denver')::date + 1)::timestamp"
            " AT TIME ZONE 'America/Denver' FROM jobs.procrastinate_jobs"
            " WHERE (args ->> 'report_id')::bigint = %s",
            rid,
        )
        is True
    )

    async def counts() -> tuple[int, int]:
        async with await psycopg.AsyncConnection.connect(world["dsn"], autocommit=True) as conn:
            return await ar.day_count(conn), await ar.day_count(conn, offset=1)

    # It counts for the limit of the next day, not of today.
    assert asyncio.run(counts()) == (ar.DAILY_LIMIT, 1)

    # The worker takes the job on the next day. The report job accepts the state queued_next_day.
    async def run() -> Any:
        async with AsyncConnectionPool(
            world["dsn"], min_size=1, max_size=2, open=False, kwargs={"autocommit": True}
        ) as pool:
            return await run_report(pool, None, rid)

    result = asyncio.run(run())
    assert result is not None and result.report_id == rid
    assert one(su, "SELECT state FROM core.listing_report WHERE id = %s", rid) in ("done", "partial", "error")
    assert one(su, "SELECT run_id IS NOT NULL FROM core.listing_report WHERE id = %s", rid) is True


def test_two_requests_at_the_same_time_cannot_pass_the_daily_limit(
    world: dict[str, Any], su: psycopg.Connection
) -> None:
    # Money-guard style check: one lock serializes the limit checks. With 19 reports of today, two
    # requests at the same time give one queued report and one refused report.
    fill_day(su, world["listings"]["filler"], ar.DAILY_LIMIT - 1)

    async def ask(name: str) -> ar.RequestResult:
        async with await psycopg.AsyncConnection.connect(world["dsn"], autocommit=True) as conn:
            return await ar.request_report(
                conn,
                listing_id=world["listings"][name],
                parts=["parcel"],
                trigger="button",
                requested_by="user:1",
            )

    async def both() -> list[ar.RequestResult]:
        return list(await asyncio.gather(ask("main"), ask("other")))

    results = asyncio.run(both())
    assert sorted(r.state for r in results) == ["queued", "refused"]
    assert [r.refused_reason for r in results if r.refused] == ["daily_limit"]
    assert len(jobs(su)) == 1


def test_two_favorites_at_the_same_time_create_one_job(world: dict[str, Any], su: psycopg.Connection) -> None:
    lid = world["listings"]["main"]

    async def ask(user: int) -> ar.RequestResult:
        async with await psycopg.AsyncConnection.connect(world["dsn"], autocommit=True) as conn:
            return await ar.request_report(
                conn, listing_id=lid, parts=ar.FAVORITE_PARTS, trigger="favorite", requested_by=f"user:{user}"
            )

    async def both() -> list[ar.RequestResult]:
        return list(await asyncio.gather(ask(1), ask(2)))

    results = asyncio.run(both())
    assert sorted(r.created for r in results) == [False, True]
    assert len({r.report_id for r in results}) == 1 and len(jobs(su)) == 1


def test_failed_favorite_hook_does_not_stop_the_mark(
    world: dict[str, Any],
    su: psycopg.Connection,
    member: tuple[TestClient, int, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, uid, _ = member
    lid = world["listings"]["main"]

    async def broken(conn: Any, event: Any) -> None:
        # The hook writes a row and then fails. The savepoint removes the row.
        await conn.execute(
            "INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by)"
            " VALUES (%s, ARRAY['house_permit'], 'favorite', 'user:1')",
            (event.entity_id,),
        )
        raise RuntimeError("test hook failure")

    monkeypatch.setattr(marks, "FAVORITE_HOOKS", [broken])
    favorite(c, lid)
    assert (
        one(
            su,
            "SELECT is_favorite FROM core.note WHERE entity_type = 'listing' AND entity_id = %s"
            " AND author_user_id = %s",
            lid,
            uid,
        )
        is True
    )
    assert one(su, "SELECT count(*) FROM core.listing_report") == 0 and jobs(su) == []


def test_hidden_listing_gets_no_report_and_shows_none(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["other"]
    rid = stored_report(su, lid)
    su.execute("UPDATE core.listing SET hidden_at = now() WHERE id = %s", (lid,))
    try:
        assert post(c, lid, parts=["parcel"]).status_code == 404
        assert c.get(f"/api/listings/{lid}/area-report").status_code == 404
        assert c.get(f"/api/listings/{lid}/area-report/{rid}/features").status_code == 404

        async def fav() -> None:
            async with await psycopg.AsyncConnection.connect(world["dsn"], autocommit=True) as conn:
                await ar.on_ui_favorite(conn, user_id=1, entity_type="listing", entity_id=lid)

        asyncio.run(fav())
        assert one(su, "SELECT count(*) FROM core.listing_report WHERE id <> %s", rid) == 0 and jobs(su) == []
    finally:
        su.execute("UPDATE core.listing SET hidden_at = NULL WHERE id = %s", (lid,))


# Review list ---------------------------------------------------------------------------------------------


def _research_item(su: psycopg.Connection, listing_id: int) -> int:
    return int(
        one(
            su,
            "INSERT INTO ops.review_item (kind, refs, summary)"
            " VALUES ('needs_research', %s, %s) RETURNING id",
            Jsonb(
                {
                    "handler": H.HANDLER_RESEARCH,
                    "action": "mark",
                    "code": "favorite",
                    "target": {"type": "listing", "id": listing_id},
                }
            ),
            "Anna (Gemini) marked listing review 8a St as a favorite.",
        )
    )


def test_request_area_report_accept_queues_one_full_report(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, uid, _ = member
    lid = world["listings"]["review"]
    item = _research_item(su, lid)
    items = c.get("/api/review").json()
    listed = next(i for i in items["items"] if i["id"] == item)
    assert [ch["label"] for ch in listed["choices"]] == ["Start house research", "Request area report"]
    r = c.post(f"/api/review/{item}/accept", json={"choice": "request_area_report"}, headers=_csrf(c))
    assert r.status_code == 200, r.text
    rows = su.execute(
        "SELECT id, parts, radius_m, trigger, requested_by, state FROM core.listing_report"
    ).fetchall()
    assert [r[1:] for r in rows] == [
        (["house_permit", "activity", "plan", "parcel"], 1609, "ai", f"user:{uid}", "queued")
    ]
    assert jobs(su) == [("interactive", AREA_REPORT_TASK, rows[0][0], "todo")]
    assert one(su, "SELECT state FROM ops.review_item WHERE id = %s", item) == "accepted"


def test_request_area_report_accept_over_the_daily_limit_keeps_the_item_open(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    fill_day(su, world["listings"]["filler"])
    item = _research_item(su, world["listings"]["review"])
    r = c.post(f"/api/review/{item}/accept", json={"choice": "request_area_report"}, headers=_csrf(c))
    assert r.status_code == 400 and "daily limit" in r.json()["detail"]
    assert one(su, "SELECT state FROM ops.review_item WHERE id = %s", item) == "open"
    assert (
        one(su, "SELECT count(*) FROM core.listing_report WHERE listing_id = %s", world["listings"]["review"])
        == 0
    )
    assert jobs(su) == []


def test_submission_favorite_hook_adds_one_review_item_and_no_job(
    world: dict[str, Any], su: psycopg.Connection
) -> None:
    lid = world["listings"]["review"]
    uid = int(one(su, "SELECT min(id) FROM auth.app_user"))
    sub = H.Submission(
        id=1,
        author_user_id=uid,
        client="gemini",
        text="x",
        sources=[],
        about=[],
        location=None,
        kind_hint=None,
        created_at=datetime.now(UTC),
        state="parsing",
        person="Anna",
    )

    async def go() -> None:
        async with await psycopg.AsyncConnection.connect(world["dsn"], autocommit=True) as conn:
            async with conn.transaction():
                from scout.core import changesets

                cs = changesets.create(conn, f"ai:{uid}:scout_parser", "parser")
                for _ in range(2):
                    await H.favorite_review(cs, sub, "listing", lid)
                await H.favorite_review(cs, sub, "place", world["place"])

    asyncio.run(go())
    rows = su.execute("SELECT kind, refs -> 'target', summary FROM ops.review_item").fetchall()
    assert len(rows) == 1
    assert rows[0][0] == "needs_research" and rows[0][1] == {"type": "listing", "id": lid}
    assert "favorite" in rows[0][2]
    assert one(su, "SELECT count(*) FROM core.listing_report") == 0 and jobs(su) == []
    item = asyncio.run(_get_item(world["dsn"], int(one(su, "SELECT id FROM ops.review_item"))))
    assert [c["id"] for c in review.describe(item)["choices"]] == [
        "start_house_research",
        "request_area_report",
    ]


async def _get_item(dsn: str, item_id: int) -> review.ReviewItem:
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        item = await review.get(conn, item_id)
    assert item is not None
    return item


# Stored report --------------------------------------------------------------------------------------------


def stored_report(su: psycopg.Connection, listing_id: int) -> int:
    """Write one finished report with one permit on the parcel, one closure and one plan item."""
    rid = int(
        one(
            su,
            """
            INSERT INTO core.listing_report (listing_id, parts, radius_m, trigger, requested_by, state,
                                             started_at, finished_at, requests_made, summary)
            VALUES (%s, ARRAY['house_permit','activity','plan','parcel'], 1609, 'button', 'user:1', 'partial',
                    now() - interval '1 minute', now(), 4, %s)
            RETURNING id
            """,
            listing_id,
            Jsonb(
                {
                    "house_permit": {
                        "status": "found",
                        "count": 1,
                        "text": "No record in this source. This does not prove that no permit exists. "
                        "Check the city permit search.",
                        "stale": True,
                        "links": [{"kind": "permit_portal", "url": "https://citizenportal.slcgov.com/"}],
                    },
                    "counts": {"activity": {"closure": {"0.25": 1}}},
                    "failed_layers": ["udot_projects"],
                }
            ),
        )
    )
    su.execute(
        """
        INSERT INTO core.listing_report_layer (report_id, layer_key, outcome, http_status, item_count,
                                               fetched_at)
        VALUES (%s, 'slc_bldg_permits', 'ok', 200, 1, now()), (%s, 'slc_closures', 'ok', 200, 1, now()),
               (%s, 'wfrc_tip_lines', 'ok', 200, 1, now()), (%s, 'udot_projects', 'error', 500, 0, now())
        """,
        (rid, rid, rid, rid),
    )
    point = "ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography"
    source = "(SELECT id FROM core.source WHERE slug = 'wfrc')"
    params = {"lon": SLC[0] + 0.001, "lat": SLC[1], "rid": rid, "lid": listing_id}
    su.execute(
        f"""
        WITH p AS (
          INSERT INTO core.permit (layer_key, external_id, kind, permit_type, work_desc, status, geom,
                                   source_stale, source_id, created_by, updated_by)
          VALUES ('slc_bldg_permits', 'BLD2024-01234', 'building', 'Residential', 'Kitchen remodel', 'Issued',
                  {point}, true, {source}, 'test:ai-8a', 'test:ai-8a')
          RETURNING id),
        a AS (
          INSERT INTO core.activity_item (layer_key, external_id, kind, title, starts_on, ends_on, geom,
                                          source_id, created_by, updated_by)
          VALUES ('slc_closures', 'C-1', 'closure', 'Lane closure on 900 E', current_date, current_date + 5,
                  {point}, {source}, 'test:ai-8a', 'test:ai-8a')
          RETURNING id),
        q AS (
          INSERT INTO core.plan_item (layer_key, external_id, kind, plan_name, title, start_year, geom,
                                      source_id, created_by, updated_by)
          VALUES ('wfrc_tip_lines', 'T-1', 'tip_project', 'WFRC TIP 2027-2032', 'Widen 900 E', 2028,
                  ST_SetSRID(ST_MakeLine(ST_MakePoint(%(lon)s, %(lat)s),
                                         ST_MakePoint(%(lon)s + 0.01, %(lat)s)), 4326)::geography,
                  {source}, 'test:ai-8a', 'test:ai-8a')
          RETURNING id)
        INSERT INTO core.listing_item_link (listing_id, report_id, permit_id, activity_item_id, plan_item_id,
                                            relation, distance_m, band_mi)
        SELECT %(lid)s::bigint, %(rid)s::bigint, (SELECT id FROM p), NULL::bigint, NULL::bigint,
               'on_parcel', 0, 0.25
        UNION ALL SELECT %(lid)s, %(rid)s, NULL, (SELECT id FROM a), NULL, 'nearby', 85, 0.25
        UNION ALL SELECT %(lid)s, %(rid)s, NULL, NULL, (SELECT id FROM q), 'nearby', 900, 1.00
        """,  # noqa: S608 - the point text is a constant.
        params,
    )
    return rid


def test_get_area_report_returns_the_stored_report_with_sources_and_items(
    world: dict[str, Any], su: psycopg.Connection, member: tuple[TestClient, int, str]
) -> None:
    c, _, _ = member
    lid = world["listings"]["main"]
    empty = c.get(f"/api/listings/{lid}/area-report")
    assert empty.status_code == 200 and empty.json()["current"] is None and empty.json()["stored"] is None
    rid = stored_report(su, lid)
    r = c.get(f"/api/listings/{lid}/area-report")
    assert r.status_code == 200, r.text
    data = r.json()
    stored = data["stored"]
    assert stored["report_id"] == rid and stored["state"] == "partial" and data["current"]["report_id"] == rid
    sources = {s["layer_key"]: s for s in stored["sources"]}
    assert sources["udot_projects"]["outcome"] == "error" and sources["udot_projects"]["http_status"] == 500
    # The stale label comes from core.gis_layer.state (design section 3.2).
    assert sources["slc_bldg_permits"]["stale"] is (sources["slc_bldg_permits"]["layer_state"] == "stale")
    items = stored["items"]
    assert [i["part"] for i in items] == ["house_permit", "activity", "plan"]
    assert items[0]["permit_number"] == "BLD2024-01234" and items[0]["relation"] == "on_parcel"
    assert [i["band_mi"] for i in items] == [0.25, 0.25, 1.0]
    assert stored["summary"]["house_permit"]["links"][0]["kind"] == "permit_portal"
    # A new open request shows as current. The stored report stays.
    su.execute(
        "INSERT INTO core.listing_report (listing_id, parts, trigger, requested_by, state)"
        " VALUES (%s, ARRAY['parcel'], 'button', 'user:1', 'queued_next_day')",
        (lid,),
    )
    data = c.get(f"/api/listings/{lid}/area-report").json()
    assert data["current"]["state"] == "queued_next_day" and data["stored"]["report_id"] == rid
    # The map features: the listing point and three items.
    r = c.get(f"/api/listings/{lid}/area-report/{rid}/features")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/geo+json")
    kinds = sorted(f["properties"]["item_type"] for f in r.json()["features"])
    assert kinds == ["activity", "listing", "permit", "plan"]
    assert c.get(f"/api/listings/{world['listings']['other']}/area-report/{rid}/features").status_code == 404
    assert c.get("/api/listings/987654321/area-report").status_code == 404


# MCP ------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def mcp(world: dict[str, Any]) -> Iterator[tuple[TestClient, Settings, psycopg.Connection]]:
    settings: Settings = world["settings"]
    with psycopg.connect(world["dsn"], autocommit=True) as db:
        db.execute(
            "INSERT INTO auth.app_user (username, display_name, role, pw_hash)"
            " VALUES ('mia8a', 'Mia', 'member', 'x')"
        )
        with TestClient(create_app(settings), base_url=ORIGIN) as c:
            assert c.get(
                "/authorize", params=auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())
            ).status_code
            yield c, settings, db


def test_get_listing_report_returns_the_stored_report(
    world: dict[str, Any], su: psycopg.Connection, mcp: tuple[TestClient, Settings, psycopg.Connection]
) -> None:
    c, settings, db = mcp
    token = token_for(db, settings, "mia8a")
    lid = world["listings"]["main"]
    out = call(c, token, "get_listing_report", {"listing_id": lid})
    assert out["report"] is None and out["items"] == [] and "no stored area report" in out["message"]
    rid = stored_report(su, lid)
    reports_before = one(su, "SELECT count(*) FROM core.listing_report")
    out = call(c, token, "get_listing_report", {"listing_id": lid, "limit": 2})
    report = out["report"]
    assert report["report_id"] == rid and report["state"] == "partial" and report["radius_mi"] == 1.0
    assert report["failed_sources"] == ["udot_projects"] and report["item_total"] == 3
    assert report["summary"]["house_permit"]["status"] == "found"
    assert {s["layer_key"] for s in report["sources"]} >= {"udot_projects", "slc_closures"}
    assert out["listing"]["scout_url"].endswith(f"/listing/{lid}") or str(lid) in out["listing"]["scout_url"]
    assert [i["part"] for i in out["items"]] == ["house_permit", "activity"]
    assert out["items"][0]["untrusted_title"] == "Residential" and out["next_cursor"]
    nxt = call(c, token, "get_listing_report", {"listing_id": lid, "limit": 2, "cursor": out["next_cursor"]})
    assert [i["part"] for i in nxt["items"]] == ["plan"] and nxt["next_cursor"] is None
    assert last_audit(db)[:2] == ("get_listing_report", "ok")
    # A read writes no report row and queues no job.
    assert one(su, "SELECT count(*) FROM core.listing_report") == reports_before and jobs(su) == []
    bad = call_raw(c, token, "get_listing_report", {"listing_id": 987654321})
    assert bad.get("isError") is True and last_audit(db)[:3] == ("get_listing_report", "refused", "not_found")


def test_mcp_has_no_tool_that_requests_a_report(mcp: tuple[TestClient, Settings, psycopg.Connection]) -> None:
    c, settings, db = mcp
    token = token_for(db, settings, "mia8a")
    r = mcp_call(c, token, "tools/list", {}, rid=3)
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    assert "get_listing_report" in tools
    assert not {"request_listing_report", "request_area_report"} & set(tools)
    assert {"request_listing_report", "request_area_report"} <= read_tools.FORBIDDEN_TOOLS
    hints = tools["get_listing_report"]["annotations"]
    assert hints["readOnlyHint"] is True and hints["openWorldHint"] is False
