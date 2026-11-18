"""The AiR turn job against a real database with a fake Claude client (AIR-PLAN S3).

Checks: the tool loop with a scoped tool; delta events and the final message with chips; usage rows with the
thread; the reservation is closed; a refusal; the cap; start_research raises the effort and queues a run.
Set SCOUT_TEST_PG_URL. scout/ops/ci/worker.sh runs this module. No request goes to the Claude API.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.air import turn
from tests.air import dbutil
from tests.jobs.conftest import WORKER_PASSWORD, apply_migrations


@pytest.fixture(scope="module")
def adb() -> Iterator[dict[str, Any]]:
    with dbutil.air_database(
        "airt", apply_migrations, WORKER_PASSWORD, ("scout_worker", "scout_readonly")
    ) as data:
        yield data


@pytest.fixture(autouse=True)
def _clean(adb: dict[str, Any]) -> None:
    dbutil.clean(adb["dsn"])


def run_turn(adb: dict[str, Any], client: dbutil.FakeClient, thread_id: int, reply_id: int) -> dict[str, Any]:
    async def main() -> dict[str, Any]:
        pool = AsyncConnectionPool(
            adb["worker"], min_size=1, max_size=4, kwargs={"autocommit": True}, open=False
        )
        await pool.open(wait=True)
        try:
            deps = turn.TurnDeps(client_factory=dbutil.factory(client), origin="https://app.example")
            return await turn.run_turn(pool, thread_id, reply_id, deps=deps)
        finally:
            await pool.close()

    return asyncio.run(main())


def _reply(adb: dict[str, Any], reply_id: int) -> dict[str, Any]:
    with psycopg.connect(adb["dsn"]) as conn:
        row = conn.execute(
            "SELECT state, body, refs, model FROM core.air_message WHERE id = %s", (reply_id,)
        ).fetchone()
    return {"state": row[0], "body": row[1], "refs": row[2], "model": row[3]}


def test_tool_loop_streams_and_keeps_chips(adb: dict[str, Any]) -> None:
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"], text="What is for sale here?")
    client = dbutil.FakeClient(
        [
            dbutil.message(
                "tool_use", [dbutil.text("Let me look."), dbutil.tool_use("list_listings", {"scope": "view"})]
            ),
            dbutil.message(
                "end_turn",
                [dbutil.text("Two homes: [[listing:1]] and [[listing:2]]. Not [[listing:999]].")],
                web=1,
            ),
        ]
    )
    out = run_turn(adb, client, thread_id, reply_id)
    assert out["state"] == "done" and out["rounds"] == 2
    reply = _reply(adb, reply_id)
    assert reply["state"] == "done"
    assert "[[listing:1]]" in reply["body"] and "999" not in reply["body"]
    assert reply["body"].startswith("Let me look.")
    assert [(r["type"], r["id"]) for r in reply["refs"]] == [("listing", 1), ("listing", 2)]
    assert reply["refs"][0]["label"] == "1 View Ln, Lehi"
    assert reply["model"] == "claude-sonnet-5-5"

    first, second = client.requests
    assert first["model"] == "claude-sonnet-5-5" and first["output_config"] == {"effort": "low"}
    assert first["tool_choice"] == {"type": "auto"} and first["fallbacks"] == "default"
    assert "<map_scope>" in json.dumps(first["messages"])
    result = second["messages"][-1]["content"][0]
    assert result["type"] == "tool_result"
    rows = json.loads(result["content"])["rows"]
    assert sorted(r["id"] for r in rows) == [1, 2, 3]

    with psycopg.connect(adb["dsn"]) as conn:
        usage = conn.execute("SELECT feature, thread_id FROM ops.ai_usage ORDER BY id").fetchall()
        open_res = conn.execute(
            "SELECT count(*) FROM ops.ai_reservation WHERE released_at IS NULL"
        ).fetchone()
        kinds = [r[0] for r in conn.execute("SELECT kind FROM ops.air_event ORDER BY id").fetchall()]
        audit = conn.execute("SELECT tool, status FROM ops.mcp_call WHERE client_kind = 'air'").fetchall()
    assert [u[0] for u in usage] == ["air_chat", "air_chat", "air_web"]
    assert all(u[1] == thread_id for u in usage)
    assert open_res[0] == 0
    assert "delta" in kinds and kinds[-2:] == ["message", "spend"]
    assert audit == [("list_listings", "ok")]


def test_refusal_fails_the_reply(adb: dict[str, Any]) -> None:
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    client = dbutil.FakeClient([dbutil.message("refusal", [dbutil.text("hidden")], category="cyber")])
    assert run_turn(adb, client, thread_id, reply_id)["state"] == "failed"
    reply = _reply(adb, reply_id)
    assert reply["state"] == "failed" and "cyber" in reply["body"] and "hidden" not in reply["body"]


def test_cap_reached_sends_no_request(adb: dict[str, Any]) -> None:
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    dbutil.add_spend(adb["dsn"], "100")
    client = dbutil.FakeClient([])
    assert run_turn(adb, client, thread_id, reply_id)["state"] == "cap_reached"
    reply = _reply(adb, reply_id)
    assert reply["state"] == "cap_reached"
    assert reply["body"].startswith("AiR reached the monthly limit of $100.")
    assert client.requests == []


def test_cap_reached_in_the_middle_of_a_turn(adb: dict[str, Any]) -> None:
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])

    def first(request: dict[str, Any]) -> Any:
        # Other spend reaches the cap while the first request runs.
        dbutil.add_spend(adb["dsn"], "100")
        return dbutil.message("tool_use", [dbutil.tool_use("list_listings", {"scope": "all"})])

    client = dbutil.FakeClient([first])
    assert run_turn(adb, client, thread_id, reply_id)["state"] == "cap_reached"
    assert len(client.requests) == 1


def test_start_research_queues_a_run_and_raises_effort(adb: dict[str, Any]) -> None:
    thread_id, reply_id = dbutil.make_thread(
        adb["dsn"],
        adb["users"]["jason"],
        text="Based on this area, find houses with mountain views in their pictures.",
    )
    args = {
        "kind": "photo_review",
        "task": "Find mountain views. Judge window or door views against generic mountains.",
        "scope": "view",
        "listing_ids": [],
        "file_title": "Mountain views: Lehi",
    }
    client = dbutil.FakeClient(
        [
            dbutil.message("tool_use", [dbutil.tool_use("start_research", args)]),
            dbutil.message("end_turn", [dbutil.text("A researcher reviews 3 homes now.")]),
        ]
    )
    assert run_turn(adb, client, thread_id, reply_id)["state"] == "done"
    assert client.requests[1]["output_config"] == {"effort": "medium"}
    assert len(client.counts) == 1 and "fallbacks" not in client.counts[0]
    result = json.loads(client.requests[1]["messages"][-1]["content"][0]["content"])
    assert result["listings"] == 3 and result["estimate_usd"] > 0
    with psycopg.connect(adb["dsn"]) as conn:
        run = conn.execute(
            "SELECT id, kind, state, file_title, listing_ids, requested_by_user_id FROM core.air_run"
        ).fetchone()
        items = conn.execute("SELECT count(*) FROM core.air_run_item WHERE run_id = %s", (run[0],)).fetchone()
        job = conn.execute(
            "SELECT lock, queueing_lock, args FROM jobs.procrastinate_jobs WHERE task_name = "
            "'scout:air.research'"
        ).fetchone()
    assert run[1:] == ("photo_review", "queued", "Mountain views: Lehi", [1, 2, 3], adb["users"]["jason"])
    assert items[0] == 3
    assert job == (f"air-run:{run[0]}", f"air-run:{run[0]}", {"run_id": run[0]})
    reply = _reply(adb, reply_id)
    assert {"type": "run", "id": run[0], "label": "Mountain views: Lehi"} in reply["refs"]


def test_start_research_refuses_over_budget(adb: dict[str, Any]) -> None:
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    dbutil.add_spend(adb["dsn"], "99.5")
    args = {"kind": "photo_review", "task": "Views.", "scope": "view", "listing_ids": [], "file_title": ""}
    client = dbutil.FakeClient(
        [
            dbutil.message(
                "tool_use", [dbutil.tool_use("start_research", args)], input_tokens=0, output_tokens=0
            ),
            dbutil.message("end_turn", [dbutil.text("Too expensive.")], input_tokens=0, output_tokens=0),
        ]
    )
    run_turn(adb, client, thread_id, reply_id)
    result = json.loads(client.requests[1]["messages"][-1]["content"][0]["content"])
    assert result["code"] == "over_budget"
    with psycopg.connect(adb["dsn"]) as conn:
        assert conn.execute("SELECT count(*) FROM core.air_run").fetchone()[0] == 0


def test_a_done_reply_does_not_run_again(adb: dict[str, Any]) -> None:
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        conn.execute("UPDATE core.air_message SET state = 'done' WHERE id = %s", (reply_id,))
    assert run_turn(adb, dbutil.FakeClient([]), thread_id, reply_id)["skipped"] == "reply_done"


def test_a_stopped_reply_ends_the_turn(adb: dict[str, Any]) -> None:
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])

    def stop_then_answer(request: dict[str, Any]) -> Any:
        # The person presses Stop while the first request runs.
        with psycopg.connect(adb["dsn"], autocommit=True) as conn:
            conn.execute("UPDATE core.air_message SET state = 'stopped' WHERE id = %s", (reply_id,))
        return dbutil.message(
            "tool_use", [dbutil.text("Let me look."), dbutil.tool_use("list_listings", {"scope": "view"})]
        )

    client = dbutil.FakeClient([stop_then_answer])
    out = run_turn(adb, client, thread_id, reply_id)
    assert out["state"] == "stopped" and len(client.requests) == 1
    reply = _reply(adb, reply_id)
    assert reply["state"] == "stopped" and reply["body"] == ""
    with psycopg.connect(adb["dsn"]) as conn:
        open_res = conn.execute(
            "SELECT count(*) FROM ops.ai_reservation WHERE released_at IS NULL"
        ).fetchone()
    assert open_res[0] == 0


def test_each_read_tool_runs_as_the_worker(adb: dict[str, Any]) -> None:
    from scout.air import tools

    thread_id, _ = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    snapshot = {"mode": "view", "bounds": [-111.9, 40.3, -111.8, 40.45], "visible_listing_ids": []}
    calls = [
        ("list_listings", {"scope": "view", "min_price": 400000}),
        ("list_listings", {"scope": "all", "status": "active", "limit": 2}),
        ("get_listing", {"listing_id": 1}),
        ("list_places", {"scope": "all", "category": "campground"}),
        ("list_events", {"scope": "view", "date_from": "2026-11-01", "date_to": "2026-12-31"}),
        ("get_clusters", {"scope": "all", "rule": ""}),
        ("get_research_status", {"run_id": 1}),
        ("sql_query", {"sql": "SELECT count(*) AS n FROM core.listing"}),
        ("describe_data", {"table": ""}),
        ("listing_stats", {"scope": "all"}),
    ]

    async def main() -> list[Any]:
        pool = AsyncConnectionPool(
            adb["worker"], min_size=1, max_size=2, kwargs={"autocommit": True}, open=False
        )
        await pool.open(wait=True)
        try:
            ctx = tools.ToolCtx(
                pool=pool,
                thread_id=thread_id,
                user_id=adb["users"]["jason"],
                snapshot=snapshot,
                readonly_conninfo=adb["readonly"],
            )
            return [await tools.run_tool(ctx, name, args) for name, args in calls]
        finally:
            await pool.close()

    outcomes = asyncio.run(main())
    by_name = dict(zip([c[0] + str(i) for i, c in enumerate(calls)], outcomes, strict=True))
    for key, outcome in by_name.items():
        if key.startswith("get_research_status"):
            assert outcome.is_error and json.loads(outcome.content)["code"] == "not_found"
        else:
            assert not outcome.is_error, (key, outcome.content)
    listings = json.loads(outcomes[0].content)
    assert [r["id"] for r in listings["rows"]] == [3, 2, 1] or {r["id"] for r in listings["rows"]} == {
        1,
        2,
        3,
    }
    assert listings["scope_used"]["mode"] == "view"
    assert json.loads(outcomes[1].content)["total"] == 3
    detail = json.loads(outcomes[2].content)
    assert detail["photo_count"] == 25 and detail["url"].endswith("1")
    assert json.loads(outcomes[7].content)["rows"] == [[3]]
    # A page of 2 of 3 listings is cut. AiR asked for 2, so the turn gets no buttons for it.
    page = json.loads(outcomes[1].content)
    assert page["truncated"] is True and "note" in page
    assert listings["truncated"] is False
    stats = json.loads(outcomes[9].content)
    assert stats["total"] == 3
    assert stats["price"]["min"] == 500000 and stats["price"]["max"] == 1300000
    assert stats["price"]["median"] == 650000
    assert stats["beds"] == {"4": 3}
    assert stats["by_city"][0]["city"] == "Lehi" and stats["by_city"][0]["count"] == 3
