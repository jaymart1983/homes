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
from psycopg.types.json import Jsonb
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
    # AiF starts the big work in its File thread (owner, 2026-11-17).
    thread_id, reply_id, file_id = dbutil.make_file_thread(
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
    with psycopg.connect(adb["dsn"]) as conn:
        # The run writes its result into the File of the AiF thread.
        assert (
            conn.execute("SELECT file_id FROM core.air_run WHERE id = %s", (run[0],)).fetchone()[0] == file_id
        )
    assert "start_file" not in {t["name"] for t in client.requests[0]["tools"]}
    assert "You are AiF" in json.dumps(client.requests[0]["system"])
    assert job == (f"air-run:{run[0]}", f"air-run:{run[0]}", {"run_id": run[0]})
    reply = _reply(adb, reply_id)
    assert {"type": "run", "id": run[0], "label": "Mountain views: Lehi"} in reply["refs"]


def test_start_research_refuses_over_budget(adb: dict[str, Any]) -> None:
    thread_id, reply_id, _ = dbutil.make_file_thread(adb["dsn"], adb["users"]["jason"])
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


# ---------------------------------------------------------------- AiR hands a File to AiF (owner, 2026-11-17)


def test_start_a_file_hands_off_to_aif(adb: dict[str, Any]) -> None:
    request = "Start a file on the Daybreak community"
    snap = {
        "mode": "view",
        "bounds": [-112.05, 40.5, -111.95, 40.56],
        "visible_listing_ids": [1, 2, 3],
        "visible_listing_total": 415,
    }
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"], text=request, scope=snap)
    args = {"title": "Daybreak", "kind": "neighborhood", "context": "The user has Daybreak in view."}
    client = dbutil.FakeClient(
        [dbutil.message("tool_use", [dbutil.text("Sure."), dbutil.tool_use("start_file", args)])]
    )
    out = run_turn(adb, client, thread_id, reply_id)
    # One request only: the app writes the one-line reply. AiR asks nothing and names no limit.
    assert out["state"] == "done" and len(client.requests) == 1
    names = {t["name"] for t in client.requests[0]["tools"]}
    assert "start_file" in names and not {"start_research", "start_file_review", "create_file"} & names
    reply = _reply(adb, reply_id)
    assert reply["body"] == "Started File 'Daybreak'. AiF is on it."
    file_ref = next(r for r in reply["refs"] if r["type"] == "file")
    with psycopg.connect(adb["dsn"]) as conn:
        title, kind = conn.execute(
            "SELECT title, kind FROM core.file WHERE id = %s", (file_ref["id"],)
        ).fetchone()
        aif = conn.execute(
            "SELECT id FROM core.air_thread WHERE kind = 'file' AND file_id = %s", (file_ref["id"],)
        ).fetchone()[0]
        seeded = conn.execute(
            "SELECT id, role, body, state, scope, author_user_id FROM core.air_message"
            " WHERE thread_id = %s ORDER BY id",
            (aif,),
        ).fetchall()
        job = conn.execute(
            "SELECT lock, args FROM jobs.procrastinate_jobs WHERE task_name = 'scout:air.turn'"
            " AND args->>'thread_id' = %s",
            (str(aif),),
        ).fetchone()
        opened = conn.execute(
            "SELECT payload FROM ops.air_event WHERE thread_id = %s AND kind = 'file'", (thread_id,)
        ).fetchall()
    assert (title, kind) == ("Daybreak", "neighborhood")
    assert [r[1] for r in seeded] == ["event", "user", "air"]
    event, user, air = seeded
    assert "Handoff from AiR" in event[2] and "The user has Daybreak in view." in event[2]
    assert "415 listings in view" in event[2]
    assert user[2] == request and user[5] == adb["users"]["jason"]
    assert user[4]["visible_listing_ids"] == [1, 2, 3] and user[4]["bounds"] == snap["bounds"]
    assert air[3] == "streaming"
    # The first AiF turn is queued with no user message.
    assert job == (f"air-thread:{aif}", {"thread_id": aif, "reply_id": air[0]})
    assert [p[0] for p in opened] == [
        {"file_id": file_ref["id"], "title": "Daybreak", "open": True, "aif": True}
    ]


def _seed_place(dsn: str) -> None:
    """Listing 1 is in the area Test Hollow. Listing 2 is in the subdivision Kennecott Daybreak."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)"
            " SELECT 'test-hollow', 'Test Hollow', 'neighborhood', 'utah',"
            " ST_Multi(ST_Buffer(ST_SetSRID(ST_MakePoint(-111.849, 40.39), 4326), 0.0003))::geography,"
            " s.id, 'test', 'test' FROM core.source s WHERE s.slug = 'air-test'"
            " ON CONFLICT (slug) DO NOTHING"
        )
        if conn.execute("SELECT 1 FROM core.listing_detail WHERE listing_id = 2").fetchone():
            return
        raw = conn.execute(
            "INSERT INTO raw.record (source_id, external_id, content_hash, payload, entity_type, entity_id)"
            " SELECT s.id, 'place-2', decode('00', 'hex'), %s, 'listing', 2"
            " FROM core.source s WHERE s.slug = 'air-test' RETURNING id",
            (Jsonb({"propertyInfo": {"subdivisionName": "Kennecott Daybreak Village 4"}}),),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO core.listing_detail (listing_id, fetched_at, raw_record_id, source_id, created_by,"
            " updated_by) SELECT 2, now(), %s, s.id, 'test', 'test' FROM core.source s"
            " WHERE s.slug = 'air-test'",
            (raw,),
        )


def test_place_and_bbox_narrow_the_listings(adb: dict[str, Any]) -> None:
    from scout.air import tools

    _seed_place(adb["dsn"])
    thread_id, _ = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    snapshot = {"mode": "view", "visible_listing_ids": [1, 2, 3]}
    calls = [
        ("list_listings", {"scope": "view", "place": "Test Hollow"}),
        ("list_listings", {"scope": "view", "place": "daybreak"}),
        ("listing_stats", {"scope": "view", "place": "Nowhere Ranch"}),
        ("list_listings", {"scope": "all", "bbox": [-111.8495, 40.38, -111.8485, 40.40]}),
        ("list_listings", {"scope": "all", "bbox": [1, 2]}),
    ]

    async def main() -> list[Any]:
        pool = AsyncConnectionPool(
            adb["worker"], min_size=1, max_size=2, kwargs={"autocommit": True}, open=False
        )
        await pool.open(wait=True)
        try:
            ctx = tools.ToolCtx(
                pool=pool, thread_id=thread_id, user_id=adb["users"]["jason"], snapshot=snapshot
            )
            return [await tools.run_tool(ctx, name, args) for name, args in calls]
        finally:
            await pool.close()

    area, field, none, box, bad = asyncio.run(main())
    for outcome in (area, field, none, box):
        assert not outcome.is_error, outcome.content
    area, field, none, box = (json.loads(o.content) for o in (area, field, none, box))
    assert [r["id"] for r in area["rows"]] == [1]
    assert (
        area["place_filter"]["matched_by"] == "area" and area["place_filter"]["area"]["name"] == "Test Hollow"
    )
    assert [r["id"] for r in field["rows"]] == [2]
    assert field["place_filter"]["matched_by"] == "listing_fields"
    assert none["total"] == 0 and "bbox" in none["place_note"]
    assert [r["id"] for r in box["rows"]] == [1] and box["place_filter"]["bbox"][0] == -111.8495
    assert bad.is_error and json.loads(bad.content)["code"] == "bad_bbox"


# -------------------------------------------------- round 4: false "cap reached" (written first)


def test_the_turn_carries_the_live_spend(adb: dict[str, Any]) -> None:
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    dbutil.add_spend(adb["dsn"], "1.33")
    client = dbutil.FakeClient([dbutil.message("end_turn", [dbutil.text("Hi.")])])
    assert run_turn(adb, client, thread_id, reply_id)["state"] == "done"
    last = json.dumps(client.requests[0]["messages"][-1])
    assert "<spend>Spend this month: $1.33 of $100." in last


def test_a_step_above_the_money_left_is_not_the_monthly_limit(adb: dict[str, Any]) -> None:
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    dbutil.add_spend(adb["dsn"], "99.99")
    client = dbutil.FakeClient([])
    assert run_turn(adb, client, thread_id, reply_id)["state"] == "cap_reached"
    reply = _reply(adb, reply_id)
    assert reply["body"].startswith("This step needs about $") and "$0.01 is left this month" in reply["body"]
    assert "monthly limit" not in reply["body"]
    assert client.requests == []


def test_a_big_loop_request_is_counted_not_guessed(adb: dict[str, Any]) -> None:
    """A big web result in the loop: count_tokens gives the real size, so the step is allowed."""
    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    # 1 USD left of 100. Bytes / 3 of 3 MB of text is 1,000,000 tokens, 2 USD or more at each AiR model.
    dbutil.add_spend(adb["dsn"], "99.00")
    big = dbutil.text("x" * 3_000_000)
    client = dbutil.FakeClient(
        [
            dbutil.message("tool_use", [big, dbutil.tool_use("list_listings", {"scope": "all"})]),
            dbutil.message("end_turn", [dbutil.text("Done.")]),
        ]
    )
    out = run_turn(adb, client, thread_id, reply_id)
    assert out["state"] == "done", _reply(adb, reply_id)["body"]
    assert len(client.counts) >= 1


def test_show_on_map_keeps_the_full_id_set_on_the_reply(adb: dict[str, Any], monkeypatch: Any) -> None:
    """list_listings with show_on_map: all matching ids (not only the page) go into the reply actions.

    The last show_on_map call of the turn wins. A call with no show_on_map does not clear it.
    """
    from scout.air import tools

    thread_id, reply_id = dbutil.make_thread(adb["dsn"], adb["users"]["jason"], text="Show them on the map")
    under = {"scope": "view", "max_price": 600000, "limit": 1, "show_on_map": True}
    under["map_label"] = " Under  $600k"
    calls = [
        dbutil.tool_use("list_listings", {"scope": "view", "min_price": 600000, "show_on_map": True}, "t1"),
        dbutil.tool_use("list_listings", under, "t2"),
    ]
    client = dbutil.FakeClient(
        [
            dbutil.message("tool_use", calls),
            dbutil.message("tool_use", [dbutil.tool_use("list_listings", {"scope": "view"}, "t3")]),
            dbutil.message("end_turn", [dbutil.text("One home is on the map.")]),
        ]
    )
    assert run_turn(adb, client, thread_id, reply_id)["state"] == "done"
    blocks = client.requests[1]["messages"][-1]["content"]
    first, second = (json.loads(b["content"]) for b in blocks if b.get("type") == "tool_result")
    assert first["map"] == "shown" and first["count"] == 2 and len(first["rows"]) == 2
    assert second["map"] == "shown" and second["count"] == 1
    plain = json.loads(client.requests[2]["messages"][-1]["content"][0]["content"])
    assert "map" not in plain
    with psycopg.connect(adb["dsn"]) as conn:
        row = conn.execute("SELECT actions FROM core.air_message WHERE id = %s", (reply_id,)).fetchone()
    assert row[0] == [{"kind": "map", "label": "Under $600k", "ids": [1], "total": 1}]

    # The chip text from the filters, when the model gives none.
    label = tools.map_label(
        {"min_beds": 4, "max_price": 600000, "open_house_from": "2026-11-21", "open_house_to": "2026-11-22"}
    )
    assert label == "4+ bd, under $600k, open house Sat 11/21-Sun 11/22"

    # Above the id cap, the map does not change and the model gets a note.
    monkeypatch.setattr(tools, "MAP_MAX_IDS", 1)

    async def over_cap() -> tuple[Any, Any]:
        async with await psycopg.AsyncConnection.connect(adb["worker"], autocommit=True) as conn:
            ctx = tools.ToolCtx(pool=None, thread_id=thread_id, user_id=None, snapshot={}, mode="chat")  # type: ignore[arg-type]
            out = await tools.list_listings(ctx, conn, {"scope": "all", "show_on_map": True})
            return out, ctx.map_filter

    out, kept = asyncio.run(over_cap())
    assert out["map"] == "not_shown" and "Narrow" in out["map_note"] and kept is None
