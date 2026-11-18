"""The AiR researcher job against a real database with a fake Claude client (AIR-PLAN S3).

Checks: the photo review fan-out (20 photos or fewer for each request, agent photo URLs, structured output);
a listing outside the detail filter is skipped with no request; resume from the run items; the stop at the
cap with a partial File; the File, the event message, the SSE file event and the notification.
scout.core.files and scout.notify (stream S4) are fakes here.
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

from scout.air import research, tools
from scout.api import photos
from tests.air import dbutil
from tests.jobs.conftest import WORKER_PASSWORD, apply_migrations

PROXY = photos.ProxyConfig(key=bytes(range(32)), origin=photos.DEFAULT_PROXY_ORIGIN)
TASK = "Find mountain views. Judge window or door views against generic mountains."


@pytest.fixture(scope="module")
def adb() -> Iterator[dict[str, Any]]:
    with dbutil.air_database(
        "airr", apply_migrations, WORKER_PASSWORD, ("scout_worker", "scout_readonly")
    ) as data:
        yield data


@pytest.fixture
def fakes(adb: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    dbutil.clean(adb["dsn"])
    dbutil.seed_fake_files(adb["dsn"])
    files, notify = dbutil.FakeFiles(), dbutil.FakeNotify()
    real = tools._module

    def module(name: str) -> Any:
        if name == tools.FILES_MODULE:
            return files
        if name == "scout.notify":
            return notify
        return real(name)

    monkeypatch.setattr(tools, "_module", module)
    return {"files": files, "notify": notify}


def make_run(adb: dict[str, Any], ids: list[int], *, kind: str = "photo_review") -> tuple[int, int]:
    thread_id, _ = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        run_id = conn.execute(
            "INSERT INTO core.air_run (thread_id, requested_by_user_id, kind, task, file_title, "
            "progress_total,"
            " listing_ids) VALUES (%s, %s, %s, %s, 'Mountain views: Lehi', %s, %s) RETURNING id",
            (thread_id, adb["users"]["jason"], kind, TASK, len(ids), ids),
        ).fetchone()[0]
        for seq, listing_id in enumerate(ids):
            conn.execute(
                "INSERT INTO core.air_run_item (run_id, listing_id, seq) VALUES (%s, %s, %s)",
                (run_id, listing_id, seq),
            )
    return thread_id, int(run_id)


def run(adb: dict[str, Any], client: dbutil.FakeClient, run_id: int) -> dict[str, Any]:
    async def main() -> dict[str, Any]:
        pool = AsyncConnectionPool(
            adb["worker"], min_size=1, max_size=4, kwargs={"autocommit": True}, open=False
        )
        await pool.open(wait=True)
        try:
            deps = research.ResearchDeps(
                client_factory=dbutil.factory(client), proxy=PROXY, origin="https://app.x"
            )
            return await research.run_research(pool, run_id, deps=deps)
        finally:
            await pool.close()

    return asyncio.run(main())


def verdict(found: bool, kind: str, indexes: list[int]) -> Any:
    body = {"has_feature": found, "kind": kind, "confidence": 0.8, "photo_indexes": indexes, "note": "Peaks."}
    return dbutil.message("end_turn", [dbutil.text(json.dumps(body))], model="claude-opus-5-5")


def synthesis(text: str = "Summary.\n\n| Listing |") -> Any:
    return dbutil.message("end_turn", [dbutil.text(text)], model="claude-opus-5-5")


def items(adb: dict[str, Any], run_id: int) -> dict[int, tuple[str, dict[str, Any]]]:
    with psycopg.connect(adb["dsn"]) as conn:
        rows = conn.execute(
            "SELECT listing_id, state, result FROM core.air_run_item WHERE run_id = %s", (run_id,)
        ).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def test_photo_review_fan_out(adb: dict[str, Any], fakes: dict[str, Any]) -> None:
    thread_id, run_id = make_run(adb, [1, 2, 3])
    client = dbutil.FakeClient(
        [
            verdict(False, "none", []),  # Listing 1, photos 0 to 19.
            verdict(True, "through_window", [22]),  # Listing 1, photos 20 to 24.
            verdict(True, "generic_or_stock", [0]),  # Listing 2.
            synthesis("Two homes show mountains. [[listing:1]] has a window view."),
        ]
    )
    out = run(adb, client, run_id)
    assert out["state"] == "done" and out["file_id"] == 100

    photo_requests = client.requests[:3]
    images = [[b for b in r["messages"][0]["content"] if b["type"] == "image"] for r in photo_requests]
    assert [len(i) for i in images] == [20, 5, 3]
    assert all(b["source"]["type"] == "url" and "&a=1" in b["source"]["url"] for i in images for b in i)
    assert all("cdn-redfin" not in json.dumps(r) for r in client.requests)
    for r in photo_requests:
        assert r["model"] == "claude-opus-5-5"
        assert r["output_config"]["effort"] == "high"
        assert r["output_config"]["format"]["type"] == "json_schema"
        assert "thinking" not in r and "tools" not in r

    got = items(adb, run_id)
    assert (
        got[1][0] == "done" and got[1][1]["kind"] == "through_window" and got[1][1]["photo_indexes"] == [22]
    )
    assert got[2][0] == "done" and got[2][1]["kind"] == "generic_or_stock"
    assert got[3] == (
        "skipped",
        {"note": "No photos available.", "reason": "price_band", "photo_count": 0},
    ) or (got[3][0] == "skipped" and got[3][1]["note"] == "No photos available.")

    file = fakes["files"].files[100]
    assert file["title"] == "Mountain views: Lehi" and file["kind"] == "research" and file["actor"] == "air"
    assert file["source_run_id"] == run_id and "window view" in file["body_md"]
    assert fakes["notify"].sent == [
        {
            "user_id": adb["users"]["jason"],
            "kind": "air.run_done",
            "title": "AiR research is ready",
            "body": "Mountain views: Lehi",
            "link": "/?file=100",
            "dedupe_key": f"air.run_done:{run_id}",
        }
    ]
    with psycopg.connect(adb["dsn"]) as conn:
        state, done, file_id, spent = conn.execute(
            "SELECT state, progress_done, file_id, spent_usd FROM core.air_run WHERE id = %s", (run_id,)
        ).fetchone()
        event = conn.execute(
            "SELECT body, refs FROM core.air_message WHERE thread_id = %s AND role = 'event' ORDER BY id "
            "DESC LIMIT 1",
            (thread_id,),
        ).fetchone()
        kinds = [
            r[0] for r in conn.execute("SELECT kind FROM ops.air_event WHERE thread_id = %s", (thread_id,))
        ]
        usage = conn.execute("SELECT count(*), bool_and(run_id = %s) FROM ops.ai_usage", (run_id,)).fetchone()
    assert (state, done, file_id) == ("done", 3, 100) and spent > 0
    assert event[0] == "Research done: Mountain views: Lehi"
    assert {"type": "file", "id": 100, "label": "Mountain views: Lehi"} in event[1]
    assert "file" in kinds and "run" in kinds
    assert usage == (4, True)


def test_resume_takes_only_pending_items(adb: dict[str, Any], fakes: dict[str, Any]) -> None:
    _, run_id = make_run(adb, [1, 2])
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE core.air_run_item SET state = 'done', result = %s WHERE run_id = %s AND listing_id = 1",
            (
                json.dumps(
                    {"has_feature": True, "kind": "through_door", "photo_indexes": [3], "photo_count": 25}
                ),
                run_id,
            ),
        )
        conn.execute("UPDATE core.air_run SET state = 'running' WHERE id = %s", (run_id,))
    client = dbutil.FakeClient([verdict(False, "none", []), synthesis()])
    assert run(adb, client, run_id)["state"] == "done"
    assert len(client.requests) == 2
    assert len([b for b in client.requests[0]["messages"][0]["content"] if b["type"] == "image"]) == 3


def test_stop_at_the_cap_keeps_partial_results(adb: dict[str, Any], fakes: dict[str, Any]) -> None:
    thread_id, run_id = make_run(adb, [2, 1])

    def first(request: dict[str, Any]) -> Any:
        dbutil.add_spend(adb["dsn"], "100")
        return verdict(True, "through_window", [1])

    client = dbutil.FakeClient([first])
    out = run(adb, client, run_id)
    assert out["state"] == "cap_reached" and out["file_id"] == 100
    assert len(client.requests) == 1
    got = items(adb, run_id)
    assert got[2][0] == "done" and got[1][0] == "pending"
    body = fakes["files"].files[100]["body_md"]
    assert "results so far" in body and "[[listing:2]]" in body
    with psycopg.connect(adb["dsn"]) as conn:
        text = conn.execute(
            "SELECT body FROM core.air_message WHERE thread_id = %s AND role = 'event' ORDER BY id DESC "
            "LIMIT 1",
            (thread_id,),
        ).fetchone()[0]
    assert text.startswith("AiR reached the monthly limit of $100.")


def test_cancelled_run_does_not_start(adb: dict[str, Any], fakes: dict[str, Any]) -> None:
    _, run_id = make_run(adb, [1])
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        conn.execute("UPDATE core.air_run SET state = 'cancelled' WHERE id = %s", (run_id,))
    assert run(adb, dbutil.FakeClient([]), run_id)["skipped"] == "not_open"


def test_area_research_tool_loop_ends_with_a_file(adb: dict[str, Any], fakes: dict[str, Any]) -> None:
    _, run_id = make_run(adb, [], kind="area_research")
    create = {
        "title": "Lehi schools",
        "kind": "research",
        "body_md": "Good schools.",
        "listing_id": 0,
        "saved_area_id": 0,
    }
    client = dbutil.FakeClient(
        [
            dbutil.message(
                "tool_use", [dbutil.tool_use("list_places", {"scope": "all", "category": "school"})]
            ),
            dbutil.message("tool_use", [dbutil.tool_use("create_file", create, "t2")]),
        ]
    )
    out = run(adb, client, run_id)
    assert out == {"run_id": run_id, "state": "done", "file_id": 100}
    first = client.requests[0]
    assert first["output_config"] == {"effort": "high"}
    names = [t["name"] for t in first["tools"]]
    assert "get_listing_photos" in names and "start_research" not in names
    web = next(t for t in first["tools"] if t["name"] == "web_search")
    assert web["max_uses"] == tools.RESEARCH_WEB_USES and "zillow.com" in web["blocked_domains"]


def test_tick_fails_stale_runs(adb: dict[str, Any], fakes: dict[str, Any]) -> None:
    from scout.air import jobs

    _, run_id = make_run(adb, [1])
    with psycopg.connect(adb["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE core.air_run SET updated_at = now() - interval '31 minutes' WHERE id = %s", (run_id,)
        )
        conn.execute(
            "INSERT INTO ops.air_event (thread_id, kind, payload, created_at)"
            " SELECT thread_id, 'spend', '{}'::jsonb, now() - interval '25 hours' FROM core.air_run WHERE "
            "id = %s",
            (run_id,),
        )

    async def main() -> dict[str, int]:
        pool = AsyncConnectionPool(
            adb["worker"], min_size=1, max_size=2, kwargs={"autocommit": True}, open=False
        )
        await pool.open(wait=True)
        try:
            return await jobs.tick(pool)
        finally:
            await pool.close()

    out = asyncio.run(main())
    assert out["stale_runs"] == 1 and out["pruned"] == 1
    with psycopg.connect(adb["dsn"]) as conn:
        assert (
            conn.execute("SELECT state FROM core.air_run WHERE id = %s", (run_id,)).fetchone()[0] == "failed"
        )


def test_start_file_review_streams_into_the_file(
    adb: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "Start a File": the File opens at once with the stats summary. The run fills it in."""
    dbutil.clean(adb["dsn"])
    if not adb["has_file"]:
        pytest.skip("core.file is missing.")
    notify = dbutil.FakeNotify()
    real = tools._module
    monkeypatch.setattr(tools, "_module", lambda name: notify if name == "scout.notify" else real(name))
    thread_id, _ = dbutil.make_thread(adb["dsn"], adb["users"]["jason"])

    async def start() -> tuple[Any, tools.ToolCtx]:
        pool = AsyncConnectionPool(
            adb["worker"], min_size=1, max_size=2, kwargs={"autocommit": True}, open=False
        )
        await pool.open(wait=True)
        try:
            ctx = tools.ToolCtx(pool=pool, thread_id=thread_id, user_id=adb["users"]["jason"], snapshot={})
            args = {"scope": "all", "title": "Lehi view - summary"}
            return await tools.run_tool(ctx, "start_file_review", args), ctx
        finally:
            await pool.close()

    outcome, ctx = asyncio.run(start())
    assert not outcome.is_error, outcome.content
    data = json.loads(outcome.content)
    file_id, run_id = data["file_id"], data["run_id"]
    assert (data["total"], data["reviewing"]) == (3, 3)
    assert ctx.files_opened == {file_id} and ctx.full_view
    with psycopg.connect(adb["dsn"]) as conn:
        body, version = conn.execute(
            "SELECT body_md, version FROM core.file WHERE id = %s", (file_id,)
        ).fetchone()
        opened = conn.execute(
            "SELECT payload FROM ops.air_event WHERE thread_id = %s AND kind = 'file'", (thread_id,)
        ).fetchall()
        kind, run_file = conn.execute(
            "SELECT kind, file_id FROM core.air_run WHERE id = %s", (run_id,)
        ).fetchone()
    assert "**3 listings**" in body and "## Details" in body and "Bottom line" not in body
    assert opened == [({"file_id": file_id, "title": "Lehi view - summary", "open": True},)]
    assert (kind, run_file) == ("data_review", file_id)

    picks = {"picks": [{"listing_id": 2, "label": "good_value", "note": "Low price per sq ft."}]}
    client = dbutil.FakeClient(
        [
            dbutil.message("end_turn", [dbutil.text(json.dumps(picks))], model="claude-opus-5-5"),
            synthesis("Look at [[listing:2]] first."),
        ]
    )
    out = run(adb, client, run_id)
    assert out == {"run_id": run_id, "state": "done", "file_id": file_id}
    batch = client.requests[0]
    assert batch["output_config"]["format"]["type"] == "json_schema"
    assert "image" not in json.dumps(batch["messages"])
    with psycopg.connect(adb["dsn"]) as conn:
        body, new_version = conn.execute(
            "SELECT body_md, version FROM core.file WHERE id = %s", (file_id,)
        ).fetchone()
        done = conn.execute("SELECT progress_done FROM core.air_run WHERE id = %s", (run_id,)).fetchone()[0]
    assert new_version > version and done == 3
    assert "Good value: [[listing:2]]" in body
    assert body.index("## Bottom line") < body.index("## Details")
    assert notify.sent and notify.sent[0]["link"] == f"/?file={file_id}"
