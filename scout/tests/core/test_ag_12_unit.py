"""AG-12 unit tests (no database). PLAN.md section 13.7 row AG-12.

Covered checks:
- /mcp has the four agent result read tools, each read-only with a "Use when" description and a title.
- /mcp has no agent write tool (owner MCP decision of 2026-11-14). Decisions arrive through send_to_scout.
- A caller with the agent role gets an error and a "forbidden" audit row.
- The favorite hook does nothing for a non-listing, an unfavorite, a favorite that existed or a migration.
- The needs_research review handler offers "Start house research" first.
- Argument checks: location, cursor, limit, since, the size limit of a result.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from scout.auth.oauth_store import Caller
from scout.core import favorites, review
from scout.mcp import server as mcp_server
from scout.mcp.tools import candidates as tools

FOUR = {"list_candidates", "get_research_report", "get_screen_criteria", "get_job_status"}
REMOVED_WRITE_TOOLS = {
    "set_candidate_state",
    "request_research",
    "report_wrong_finding",
    "start_cloud_job",
    "save_note",
}


def _tools() -> list[Any]:
    return asyncio.run(mcp_server.build_server().list_tools())


def test_four_read_tools_are_on_mcp() -> None:
    by_name = {t.name: t for t in _tools()}
    assert FOUR <= set(by_name)
    for name in FOUR:
        t = by_name[name]
        wire = t.annotations.model_dump(by_alias=True, exclude_none=True)
        assert wire["readOnlyHint"] is True, name
        assert wire["openWorldHint"] is False, name
        assert wire["destructiveHint"] is False, name
        assert t.title, name
        assert t.description.startswith("Use when:"), name
        assert "Do not use when:" in t.description and "Returns:" in t.description, name


def test_no_agent_write_tool_on_mcp() -> None:
    names = {t.name for t in _tools()}
    assert not (names & REMOVED_WRITE_TOOLS)
    for t in _tools():
        wire = t.annotations.model_dump(by_alias=True, exclude_none=True) if t.annotations else {}
        if t.name != "send_to_scout":
            assert wire.get("readOnlyHint") is True, f"{t.name} must be read-only on /mcp."


def test_tool_arguments_have_no_question_field() -> None:
    by_name = {t.name: t for t in _tools()}
    for name in FOUR:
        props = by_name[name].model_dump(by_alias=True)["inputSchema"].get("properties", {})
        assert "question" not in props
    loc = by_name["list_candidates"].model_dump(by_alias=True)["inputSchema"]["properties"]["location"]
    assert loc is not None


# Role check --------------------------------------------------------------------------------------


class _FakeConn:
    def __init__(self, log: list[tuple]) -> None:
        self.log = log

    async def execute(self, query: str, params: Any = None) -> None:
        self.log.append((query, params))


class _FakePool:
    def __init__(self) -> None:
        self.log: list[tuple] = []

    @contextlib.asynccontextmanager
    async def connection(self):  # type: ignore[no-untyped-def]
        yield _FakeConn(self.log)


class _FakePools:
    def __init__(self) -> None:
        self.app = _FakePool()


def _caller(role: str) -> Caller:
    return Caller(
        token_id=1,
        user_id=9,
        username="x",
        display_name="X",
        role=role,
        client_row_id=1,
        client_kind="agent" if role == "agent" else "claude",
        scopes=("scout:read",),
    )


@pytest.mark.parametrize("name", sorted(FOUR))
def test_agent_role_is_refused(name: str, settings: Any) -> None:
    pools = _FakePools()

    async def main() -> None:
        token = mcp_server._request.set(
            mcp_server.RequestContext(caller=_caller("agent"), pools=pools, settings=settings)  # type: ignore[arg-type]
        )
        try:
            fn = getattr(tools, name)
            if name == "get_research_report":
                await fn(listing_id=1)
            else:
                await fn()
        finally:
            mcp_server._request.reset(token)

    with pytest.raises(ToolError) as info:
        asyncio.run(main())
    assert "agent" in str(info.value)
    assert len(pools.app.log) == 1
    query, params = pools.app.log[0]
    assert "INSERT INTO ops.mcp_call" in query
    assert params[3] == name and params[4] == "forbidden" and params[5] == "wrong_role"


@pytest.fixture
def settings() -> Any:
    from scout.api.config import load_settings
    from tests.app.conftest import make_env

    return load_settings(make_env())


# Favorite hook paths with no database -------------------------------------------------------------


def _hook(**over: Any) -> favorites.HookResult:
    args: dict[str, Any] = {
        "user_id": 1,
        "entity_type": "listing",
        "entity_id": 5,
        "via": "ui",
        "was_favorite": False,
        "is_favorite": True,
    }
    args.update(over)
    return asyncio.run(favorites.after_mark_change(None, **args))  # type: ignore[arg-type]


def test_hook_does_nothing_without_a_new_listing_favorite() -> None:
    assert _hook(entity_type="place").action == "none"
    assert _hook(is_favorite=False).action == "none"
    assert _hook(was_favorite=True).action == "none"
    assert _hook(via="migration").action == "none"


def test_hook_refuses_an_unknown_channel_and_a_bad_id() -> None:
    with pytest.raises(favorites.FavoriteError):
        _hook(via="telegram")
    with pytest.raises(favorites.FavoriteError):
        _hook(entity_id=0)
    with pytest.raises(favorites.FavoriteError):
        _hook(user_id=True)


def test_research_handler_is_registered() -> None:
    assert "needs_research" in review.handler_keys()
    item = review.ReviewItem(1, "needs_research", {"listing_id": 4}, "x", "open", datetime.now(UTC))
    handler = review.get_handler(item)
    assert handler is not None
    assert handler.choices[0].id == "start_house_research"
    assert handler.choices[0].label == "Start house research"


def test_research_handler_takes_an_extra_choice() -> None:
    calls: list[str] = []

    async def extra(cs: Any, item: Any, choice: str) -> None:
        calls.append(choice)

    try:
        handler = favorites.register_research_handler(
            (review.Choice("request_area_report", "Request area report"),), extra
        )
        assert handler.choice_ids() == ["start_house_research", "request_area_report"]
        item = review.ReviewItem(1, "needs_research", {"listing_id": 4}, "x", "open", datetime.now(UTC))
        asyncio.run(handler.apply(None, item, "request_area_report"))  # type: ignore[arg-type]
        assert calls == ["request_area_report"]
    finally:
        favorites.register_research_handler()
    assert review.get_handler(item).choice_ids() == ["start_house_research"]  # type: ignore[union-attr]


def test_listing_of_item() -> None:
    assert favorites.listing_of_item({"listing_id": 3}) == 3
    assert favorites.listing_of_item({"target_type": "listing", "target_id": 8}) == 8
    for refs in ({}, {"target_type": "place", "target_id": 8}, {"listing_id": "3"}, {"listing_id": True}):
        with pytest.raises(review.ReviewInputError):
            favorites.listing_of_item(refs)


def test_feedback_from_item_without_link_writes_nothing() -> None:
    out = asyncio.run(
        favorites.feedback_from_submission_item(None, user_id=1, fields={"kind": "feedback", "text": "x"})  # type: ignore[arg-type]
    )
    assert out is None
    out = asyncio.run(
        favorites.feedback_from_submission_item(None, user_id=1, fields={"kind": "opinion", "finding_id": 3})  # type: ignore[arg-type]
    )
    assert out is None


def test_feedback_input_checks() -> None:
    async def call(**kw: Any) -> Any:
        args = {"user_id": 1, "verdict": "wrong", "via": "ui"}
        args.update(kw)
        return await favorites.record_feedback(None, **args)  # type: ignore[arg-type]

    for kw in (
        {"verdict": "maybe", "finding_id": 1},
        {"via": "sms", "finding_id": 1},
        {"finding_id": 1, "report_id": 2, "item_key": "a"},
        {"report_id": 2},
        {},
        {"report_id": 2, "item_key": "bad key with spaces"},
    ):
        with pytest.raises(favorites.FavoriteError):
            asyncio.run(call(**kw))


# Argument checks ----------------------------------------------------------------------------------


def test_location_checks() -> None:
    async def run(loc: tools.Location) -> dict[str, Any]:
        return await tools.resolve_location(None, loc)  # type: ignore[arg-type]

    out = asyncio.run(run(tools.Location(lat=40.39, lon=-111.85)))
    assert out == {"lat": 40.39, "lon": -111.85, "radius": 2000.0, "area_id": None}
    with pytest.raises(tools.ToolInputError) as info:
        asyncio.run(run(tools.Location(lat=40.0, lon=-111.0, area="lehi")))
    assert info.value.code == "bad_location"
    with pytest.raises(tools.ToolInputError):
        asyncio.run(run(tools.Location(lat=40.0)))
    with pytest.raises(ValueError):
        tools.Location(lat=40.0, lon=-111.0, radius_m=60_000)


def test_cursor_limit_and_since_checks() -> None:
    c = tools._encode_cursor({"k": "c", "s": 5, "i": 9})
    assert tools._decode_cursor(c, "c") == {"k": "c", "s": 5, "i": 9}
    for bad in ("%%%", tools._encode_cursor({"k": "w"}), "bm90IGpzb24"):
        with pytest.raises(tools.ToolInputError) as info:
            tools._decode_cursor(bad, "c")
        assert info.value.code == "bad_cursor"
    assert tools._check_limit(None) == 20
    for bad in (0, 51, True):
        with pytest.raises(tools.ToolInputError):
            tools._check_limit(bad)  # type: ignore[arg-type]
    assert tools._since("2026-11-01").tzinfo is not None
    with pytest.raises(tools.ToolInputError):
        tools._since("yesterday")


def test_fit_keeps_the_result_under_the_size_limit() -> None:
    rows = [{"text": "x" * 2000, "n": i} for i in range(50)]

    def build(kept: list[dict[str, Any]], cut: bool) -> dict[str, Any]:
        return {"items": kept, "cut": cut}

    out = tools.fit(rows, build)
    assert len(json.dumps(out)) <= tools.MAX_BYTES
    assert out["cut"] is True and 1 <= len(out["items"]) < 50
    assert out["items"][0]["n"] == 0
    small = tools.fit(rows[:3], build)
    assert small["cut"] is False and len(small["items"]) == 3


def test_job_view_hides_claim_data() -> None:
    now = datetime(2026, 11, 14, 18, 0, tzinfo=UTC)
    row = {
        "id": 3,
        "kind": "favorite_research",
        "listing_id": 7,
        "origin": "button",
        "state": "queued",
        "not_before": datetime(2026, 11, 16, 7, 0, tzinfo=UTC),
        "attempts": 0,
        "fired_at": None,
        "claimed_at": None,
        "finished_at": None,
        "created_at": now,
        "error": "secret-like text",
        "requested_by": "user:1",
        "requested_by_name": "Owner",
        "report_id": None,
        "address_line": "1 Test St",
        "area_slug": None,
    }
    out = tools.job_view(row, "https://app.example", now)
    assert out["kind"] == "house_research"
    assert out["error"] is None
    assert "2026-11-16 00:00" in out["status_text"]
    assert out["scout_url"] == "https://app.example/l/7"
    text = json.dumps(out, default=str)
    for word in ("claim_token", "session_url", "lease"):
        assert word not in text
