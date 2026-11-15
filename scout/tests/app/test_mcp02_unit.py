"""MCP-02 unit tests: tool list, annotations, location argument, deep links, cursor, size and filter."""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import ValidationError

from scout.core import links
from scout.mcp import output_filter as mcp_filter
from scout.mcp import server as mcp_server
from scout.mcp.tools import base, read_tools

PORTAL_PAGE = "https://www.redfin.com/UT/Salt-Lake-City/1-Test-St-84101/home/1234567"
PORTAL_PHOTO = "https://ssl.cdn-redfin.com/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg"


@pytest.fixture(scope="module")
def tools() -> dict:
    server = mcp_server.build_server()
    return {t.name: t for t in asyncio.run(server.list_tools())}


# Tool list ------------------------------------------------------------------------------------------


def test_each_phase_2_read_tool_of_mcp02_exists(tools: dict) -> None:
    expected = {
        "get_overview",
        "list_areas",
        "search_listings",
        "search_places",
        "search_events",
        "nearby",
        "get_record",
        "list_marks",
        "get_submission_status",
        "describe_data",
        "query_data",
        # AI-11b (phase 3).
        "get_clusters",
        # AI-8a (phase 3).
        "get_listing_report",
        # PC-9 (phase 3).
        "get_property_context",
    }
    assert expected == set(read_tools.READ_TOOL_NAMES)
    assert expected <= set(tools)


def test_tool_list_has_read_tools_and_send_to_scout_only(tools: dict) -> None:
    allowed = (
        read_tools.PHASE_2_READ_TOOLS
        | read_tools.PHASE_5_READ_TOOLS
        | read_tools.PHASE_7_READ_TOOLS
        | read_tools.OPTIONAL_READ_TOOLS
        | read_tools.WRITE_TOOLS
    )
    assert set(tools) <= allowed, sorted(set(tools) - allowed)
    assert not set(tools) & read_tools.FORBIDDEN_TOOLS
    assert "write_note" not in tools and "submit_to_scout" not in tools


def test_no_tool_name_starts_a_job(tools: dict) -> None:
    # No tool on /mcp queues a job, starts a cloud job or requests a report or a refresh.
    for name in tools:
        for word in ("start", "request", "queue", "refresh", "run_", "fire", "job_start", "report_"):
            assert not name.startswith(word), name


def test_read_tool_annotations_title_and_description(tools: dict) -> None:
    for name in read_tools.READ_TOOL_NAMES:
        tool = tools[name]
        wire = tool.annotations.model_dump(by_alias=True, exclude_none=True)
        assert wire["readOnlyHint"] is True, name
        assert wire["openWorldHint"] is False, name
        assert wire["destructiveHint"] is False, name
        assert tool.title and wire.get("title"), name
        text = tool.description or ""
        assert text.startswith("Use when:"), name
        assert "Do not use when:" in text and "Returns:" in text, name
        assert "location" in text, name


def test_each_read_tool_has_location_and_no_question(tools: dict) -> None:
    for name, tool in tools.items():
        if name == "send_to_scout":
            continue
        props = tool.input_schema.get("properties", {})
        assert "question" not in props, name
        if name in read_tools.READ_TOOL_NAMES:
            loc = props["location"]
            assert "location" not in tool.input_schema.get("required", []), name
            obj = next(s for s in loc["anyOf"] if s.get("type") == "object")
            assert set(obj["properties"]) == {"lat", "lon", "radius_m", "area"}, name
            # The schema is inline. Some AI clients do not follow $ref.
            assert "$ref" not in json.dumps(tool.input_schema), name


def test_location_model_rules() -> None:
    assert base.Location(lat=40.7, lon=-111.9).radius_m is None
    assert base.Location(area="Millcreek").area == "Millcreek"
    assert base.Location(lat=40.7, lon=-111.9, radius_m=50_000).radius_m == 50_000
    for bad in (
        {"lat": 40.7},
        {},
        {"area": "x", "radius_m": 10},
        {"lat": 40.7, "lon": -111.9, "radius_m": 50_001},
        {"lat": 91, "lon": 0},
        {"lat": 40.7, "lon": -111.9, "question": "where"},
    ):
        with pytest.raises(ValidationError):
            base.Location(**bad)


# Deep links ---------------------------------------------------------------------------------------


def test_links_url_forms() -> None:
    o = "https://app.scoutguide.net"
    assert links.listing_url(12) == f"{o}/l/12"
    assert links.place_url(3) == f"{o}/p/3"
    assert links.event_url(4) == f"{o}/e/4"
    assert links.area_url("ut-millcreek") == f"{o}/a/ut-millcreek"
    assert links.note_url(311) == f"{o}/n/311"
    assert links.submission_url(9) == f"{o}/s/9"
    assert links.listing_gallery_url(12) == f"{o}/l/12?view=photos"
    assert links.home_url() == f"{o}/"
    assert (
        links.map_url(center=(40.7, -111.85), zoom=14, layers=["listings", "places"], sel=("listing", 12))
        == f"{o}/map?c=40.70000,-111.85000,14&layers=listings,places&sel=listing:12"
    )
    assert links.map_url() == f"{o}/map"
    assert links.record_url("listing", 5, "https://testserver/") == "https://testserver/l/5"


def test_links_refuse_bad_input() -> None:
    for call in (
        lambda: links.listing_url(0),
        lambda: links.listing_url("1; drop"),  # type: ignore[arg-type]
        lambda: links.area_url("../x"),
        lambda: links.record_url("secret", 1),
        lambda: links.map_url(center=(91, 0)),
        lambda: links.map_url(layers=["a&b"]),
        lambda: links.record_url("listing", 1, "javascript:alert(1)"),
        lambda: links.record_url("listing", 1, "https://x.example/path"),
    ):
        with pytest.raises(links.LinkError):
            call()


# Cursor and size -------------------------------------------------------------------------------------


def test_cursor_round_trip_and_mismatch() -> None:
    fp = base.fingerprint("search_listings", {"price_max": 500000, "cursor": "x", "limit": 5})
    assert fp == base.fingerprint("search_listings", {"price_max": 500000})
    cur = base.encode_cursor("search_listings", fp, 40)
    assert base.decode_cursor("search_listings", fp, cur) == 40
    assert base.decode_cursor("search_listings", fp, None) == 0
    with pytest.raises(base.ToolInputError) as err:
        base.decode_cursor("search_places", fp, cur)
    assert err.value.code == "bad_cursor"
    other = base.fingerprint("search_listings", {"price_max": 400000})
    with pytest.raises(base.ToolInputError):
        base.decode_cursor("search_listings", other, cur)
    with pytest.raises(base.ToolInputError):
        base.decode_cursor("search_listings", fp, "not-base64-json")


def test_fit_page_cuts_rows_to_50_and_50_kb_with_cursor() -> None:
    rows = [{"id": i, "text": "x" * 2000} for i in range(60)]
    page = base.Page({"rows": rows}, "rows", 0, False, "fp")
    out, kept = base.fit_page("t", page)
    assert kept <= base.MAX_ROWS
    assert len(json.dumps(out, ensure_ascii=False).encode()) <= base.MAX_RESULT_BYTES
    assert out["count"] == kept == len(out["rows"])
    assert out["next_cursor"]
    assert base.decode_cursor("t", "fp", out["next_cursor"]) == kept

    small = base.Page({"rows": rows[:3]}, "rows", 10, False, "fp")
    out, kept = base.fit_page("t", small)
    assert kept == 3 and out["next_cursor"] is None

    more = base.Page({"rows": rows[:3]}, "rows", 10, True, "fp")
    out, _ = base.fit_page("t", more)
    assert base.decode_cursor("t", "fp", out["next_cursor"]) == 13


def test_fit_page_cuts_one_huge_row() -> None:
    page = base.Page({"rows": [{"id": 1, "text": "y" * 200_000}]}, "rows", 0, False, "fp")
    out, kept = base.fit_page("t", page)
    assert kept == 1
    assert len(json.dumps(out).encode()) <= base.MAX_RESULT_BYTES


def test_fit_page_cursorless_query_rows() -> None:
    rows = [[i, "z" * 100] for i in range(200)]
    page = base.Page({"rows": rows}, "rows", 0, False, "", max_rows=200, cursorless=True)
    out, kept = base.fit_page("query_data", page)
    assert kept == 200 and out["truncated"] is False and "next_cursor" not in out


# Output filter -------------------------------------------------------------------------------------


def test_filter_removes_portal_page_and_image_urls() -> None:
    result = {
        "rows": [[PORTAL_PAGE, {"img": PORTAL_PHOTO}, "see zillow.com today", "https://example.org/ok"]],
        "scout_url": "https://app.scoutguide.net/l/1",
    }
    out = mcp_filter.filter_result(result)
    text = json.dumps(out)
    for host in ("redfin.com", "zillow.com", "cdn-redfin"):
        assert host not in text
    assert out["rows"][0][3] == "https://example.org/ok"
    assert out["scout_url"] == "https://app.scoutguide.net/l/1"
    mcp_filter.check_clean(out)


def test_tool_input_error_code_is_a_constant() -> None:
    err = base.ToolInputError("Bad Code; drop", "x")
    assert err.code == "invalid_argument"


# Error text (E-8): an error message must not carry a portal URL -------------------------------------


def test_clean_error_text_removes_portal_urls() -> None:
    text = f'The query failed: invalid input syntax for type integer: "see {PORTAL_PAGE} {PORTAL_PHOTO}"'
    out = mcp_filter.clean_error_text(text)
    for host in ("redfin.com", "cdn-redfin"):
        assert host not in out
    assert out.startswith("The query failed: invalid input syntax for type integer:")
    mcp_filter.check_clean(out)
    assert mcp_filter.clean_error_text("No area matches. Try Testville.") == "No area matches. Try Testville."


def test_query_error_text_removes_data_values() -> None:
    from scout.mcp.tools import data

    msg = f'invalid input syntax for type integer: "see {PORTAL_PAGE} and {PORTAL_PHOTO}"'
    out = data.query_error_text(msg)
    assert "redfin" not in out and "http" not in out
    assert out == f"invalid input syntax for type integer: {data.VALUE_REMOVED}"
    # A value with a quote in it is removed completely.
    out = data.query_error_text(f'invalid input syntax for type integer: "a "b" {PORTAL_PAGE} c"')
    assert "redfin" not in out and "http" not in out
    # An odd number of quotes: the text after the last quote goes.
    out = data.query_error_text(f'invalid input value: "{PORTAL_PAGE}')
    assert "redfin" not in out and "http" not in out
    # Identifiers stay, so the AI can correct its SQL.
    for kept in ('column "list_prize" does not exist', 'relation "core.nope" does not exist'):
        assert data.query_error_text(kept) == kept
    assert data.query_error_text("division by zero") == "division by zero"
    assert data.query_error_text(None) == "The query failed."
    assert len(data.query_error_text("x" * 1_000)) <= 300
