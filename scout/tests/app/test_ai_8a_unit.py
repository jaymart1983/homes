"""AI-8a unit tests: request values, constants shared with the report job, hooks and the MCP tool."""

from __future__ import annotations

import asyncio

import pytest

from scout.core import area_reports as ar
from scout.core import marks
from scout.core import submission_handlers as H
from scout.jobs import area_report as job
from scout.mcp.tools import area_report as tool
from scout.mcp.tools import read_tools


def test_constants_equal_the_report_job() -> None:
    assert ar.TASK_NAME == job.AREA_REPORT_TASK
    assert ar.QUEUE == job.QUEUE_INTERACTIVE == "interactive"
    assert dict(ar.CACHE_DAYS) == dict(job.CACHE_DAYS)
    assert set(ar.PARTS) == set(job.PARTS)
    # Design values of section 8.2.
    assert ar.DAILY_LIMIT == 20 and ar.REFRESH_HOURS == 24 and ar.FAVORITE_CACHE_DAYS == 30


def test_parts_follow_the_check_boxes() -> None:
    assert ar.normalize_parts(["activity"]) == ("activity", "plan")
    assert ar.normalize_parts(["parcel", "house_permit"]) == ("house_permit", "parcel")
    assert ar.normalize_parts(["plan", "plan"]) == ("plan",)
    with pytest.raises(ar.InvalidRequest):
        ar.normalize_parts([])
    with pytest.raises(ar.InvalidRequest):
        ar.normalize_parts(["owner"])


def test_radius_choices() -> None:
    assert [ar.radius_m_of(mi) for mi in (0.25, 0.5, 1, 1.0)] == [402, 805, 1609, 1609]
    assert [ar.radius_mi(m) for m in (402, 805, 1609)] == [0.25, 0.5, 1.0]
    for bad in (0, 2, 0.3, "x"):
        with pytest.raises(ar.InvalidRequest):
            ar.radius_m_of(bad)  # type: ignore[arg-type]


def test_refused_texts() -> None:
    r = ar.RequestResult(1, "refused", True, "daily_limit")
    assert r.refused and "daily limit of 20" in (r.message or "")
    assert ar.RequestResult(2, "queued", True).message is None


def test_favorite_hooks_are_installed() -> None:
    # UI favorite: the AI-8a hook in core/marks.py replaces the no-op.
    assert marks._area_report_hook in marks.FAVORITE_HOOKS
    # send_to_scout favorite: one review item and no job.
    assert H.FAVORITE_HOOKS == [H.favorite_review]
    assert H.RESEARCH_ACTIONS["request_area_report"] is H.request_area_report


def test_mcp_tool_is_a_read_tool_and_no_tool_requests_a_report() -> None:
    assert "get_listing_report" in read_tools.READ_TOOL_NAMES
    assert not {"request_listing_report", "request_area_report"} & read_tools.READ_TOOL_NAMES
    text = tool.GET_LISTING_REPORT_DESCRIPTION
    assert text.startswith("Use when:") and "Do not use when:" in text and "Returns:" in text
    assert "location" in text and "cannot request" in text


def test_request_from_review_refuses_a_target_that_is_not_a_listing() -> None:
    targets = (
        None,
        {"type": "place", "id": 3},
        {"type": "listing", "id": "3"},
        {"type": "listing", "id": True},
    )
    for target in targets:
        with pytest.raises(ar.InvalidRequest):
            asyncio.run(ar.request_from_review(None, actor="user:1", target=target))  # type: ignore[arg-type]
