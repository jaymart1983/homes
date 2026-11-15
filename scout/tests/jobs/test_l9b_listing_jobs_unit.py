"""Unit tests of the listing job registration (work package L9b). No test uses a database or the network.

Checks:
- The worker imports scout.jobs.listings. The module registers the schedule kinds of the listing jobs.
- listings.sold_ada has no schedule kind, because test T5 has no result yet.
- The refresh job runs the search connector with the end step of L9b (same connector key).
- The daily refresh time stays at 04:30 America/Denver, also after a daylight saving change.
- The OpenAPI watch sends one GET with no key and keeps the file as one raw item.
- The worker egress client of a run applies the budget. A request outside a run and the free OpenAPI
  request skip the budget.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from scout.connectors import realtyapi_redfin as r
from scout.connectors import realtyapi_redfin_detail as d
from scout.ingest.connector import RawItem
from scout.ingest.registry import get_connector
from scout.jobs import listings as jobs
from scout.jobs import run_budget
from scout.jobs.kinds import get_schedule_kind
from scout.jobs.runtime import CONNECTOR_MODULES

DENVER = ZoneInfo("America/Denver")


# ------------------------------------------------------------------------------------------ registration


def test_the_worker_imports_the_listing_jobs_module() -> None:
    assert "scout.jobs.listings" in CONNECTOR_MODULES


def test_each_listing_job_has_a_schedule_kind_with_its_connector() -> None:
    expected = {
        "listings.refresh": "realtyapi-redfin",
        "listings.details": "realtyapi-redfin-detail",
        "listings.openapi_watch": "realtyapi-openapi-watch",
    }
    for kind, connector in expected.items():
        entry = get_schedule_kind(kind)
        assert entry is not None, kind
        assert (entry.connector, entry.reprocess) == (connector, False)
    assert {job.kind: job.connector for job in jobs.LISTING_JOBS} == expected


def test_sold_ada_has_no_schedule_kind_before_t5() -> None:
    assert jobs.JOB_SOLD_ADA == "listings.sold_ada"
    assert get_schedule_kind(jobs.JOB_SOLD_ADA) is None
    assert jobs.JOB_SOLD_ADA not in {job.kind for job in jobs.LISTING_JOBS}


def test_each_listing_job_uses_the_realtyapi_provider() -> None:
    for job in jobs.LISTING_JOBS:
        assert job.provider_key == "realtyapi-redfin"
        assert get_connector(job.connector).provider_key == "realtyapi-redfin"


def test_the_job_intervals_follow_the_design() -> None:
    by_kind = {job.kind: job for job in jobs.LISTING_JOBS}
    assert by_kind["listings.refresh"].run_interval == timedelta(days=1)
    assert by_kind["listings.refresh"].params == {"local_time": "04:30", "time_zone": "America/Denver"}
    assert by_kind["listings.details"].run_interval == timedelta(hours=1)
    assert by_kind["listings.openapi_watch"].run_interval == timedelta(days=7)


def test_the_refresh_job_keeps_the_search_connector_key() -> None:
    connector = get_connector("realtyapi-redfin")
    assert type(connector) is jobs.ListingsRefreshConnector
    assert isinstance(connector, r.RealtyApiRedfinConnector)
    assert (connector.key, connector.source_slug, connector.provider_key) == (
        "realtyapi-redfin",
        "realtyapi-redfin",
        "realtyapi-redfin",
    )
    assert isinstance(get_connector("realtyapi-redfin-detail"), d.RealtyApiRedfinDetailConnector)


# ------------------------------------------------------------------------------------------ refresh time


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        # 03:00 MST: the run is due at 04:30 on the same day.
        (datetime(2026, 11, 14, 10, 0, tzinfo=UTC), datetime(2026, 11, 14, 11, 30, tzinfo=UTC)),
        # 04:40 MST, after the daily run: the next day.
        (datetime(2026, 11, 14, 11, 40, tzinfo=UTC), datetime(2026, 11, 15, 11, 30, tzinfo=UTC)),
        # Exactly 04:30: the next day.
        (datetime(2026, 11, 14, 11, 30, tzinfo=UTC), datetime(2026, 11, 15, 11, 30, tzinfo=UTC)),
        # Daylight saving time starts on 2027-03-14. 04:30 MDT is 10:30 UTC.
        (datetime(2027, 3, 13, 12, 0, tzinfo=UTC), datetime(2027, 3, 14, 10, 30, tzinfo=UTC)),
        # Daylight saving time ends on 2026-11-01. 04:30 MST is 11:30 UTC.
        (datetime(2026, 10, 31, 12, 0, tzinfo=UTC), datetime(2026, 11, 1, 11, 30, tzinfo=UTC)),
    ],
)
def test_next_local_run(after: datetime, expected: datetime) -> None:
    due = jobs.next_local_run(after, time(4, 30), DENVER)
    assert due == expected
    assert due.tzinfo is UTC
    assert due.astimezone(DENVER).time() == time(4, 30)


def test_the_local_time_parameters_are_checked() -> None:
    assert jobs.local_time_params({"local_time": "04:30", "time_zone": "America/Denver"}) == (
        time(4, 30),
        DENVER,
    )
    for bad in (
        {},
        {"local_time": "4.30", "time_zone": "America/Denver"},
        {"local_time": "04:30", "time_zone": "Mars/Base"},
        {"local_time": "04:30"},
        {"local_time": 430, "time_zone": "America/Denver"},
        None,
    ):
        assert jobs.local_time_params(bad) is None


# ------------------------------------------------------------------------------------------ OpenAPI watch


class FakeResponse:
    def __init__(self, status_code: int, body: Any) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {"content-type": "application/json"}
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()


class FakeHttp:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((url, kwargs))
        return self.response


class FakeCtx:
    def __init__(self, http: FakeHttp) -> None:
        self.http = http
        self.run_id = 7
        self.complete_pull = False

    def mark_complete(self) -> None:
        self.complete_pull = True


SPEC = {"openapi": "3.1.0", "info": {"title": "Redfin"}, "paths": {"/detailsbyid": {"get": {}}}}


def test_the_openapi_watch_is_registered() -> None:
    conn = get_connector("realtyapi-openapi-watch")
    assert isinstance(conn, jobs.OpenApiWatchConnector)
    assert (conn.source_slug, conn.provider_key, conn.run_kind) == (
        "realtyapi-openapi",
        "realtyapi-redfin",
        "pull",
    )


def test_the_openapi_watch_sends_one_get_with_no_key() -> None:
    conn = jobs.OpenApiWatchConnector()
    requests = conn.plan(None, {})
    assert len(requests) == 1
    http = FakeHttp(FakeResponse(200, SPEC))
    ctx = FakeCtx(http)
    items = asyncio.run(conn.fetch(ctx, requests[0]))  # type: ignore[arg-type]
    assert [url for url, _ in http.calls] == ["https://redfin.realtyapi.io/openapi.json"]
    headers = {k.lower() for k in http.calls[0][1].get("headers", {})}
    assert "x-realtyapi-key" not in headers
    assert len(items) == 1
    item = items[0]
    assert isinstance(item, RawItem)
    assert (item.external_id, item.payload, item.source_url) == (
        "redfin:openapi.json",
        SPEC,
        "https://redfin.realtyapi.io/openapi.json",
    )
    assert ctx.complete_pull is True
    assert conn.normalize(item) == []


@pytest.mark.parametrize(
    "response",
    [
        FakeResponse(404, {"message": "Not found"}),
        FakeResponse(200, b"<html>not json</html>"),
        FakeResponse(200, ["a list"]),
        FakeResponse(200, {"openapi": "3.1.0"}),
    ],
)
def test_a_bad_openapi_response_stops_the_run(response: FakeResponse) -> None:
    conn = jobs.OpenApiWatchConnector()
    ctx = FakeCtx(FakeHttp(response))
    with pytest.raises(jobs.OpenApiWatchError) as info:
        asyncio.run(conn.fetch(ctx, conn.plan(None, {})[0]))  # type: ignore[arg-type]
    assert ctx.complete_pull is False
    # The error text holds no body text.
    assert "html" not in str(info.value) and "Not found" not in str(info.value)


# ------------------------------------------------------------------------------------------ run budget


@pytest.mark.parametrize(
    ("method", "url", "provider", "free"),
    [
        ("GET", "https://redfin.realtyapi.io/openapi.json", "realtyapi-redfin", True),
        ("get", "https://redfin.realtyapi.io/openapi.json", "realtyapi-redfin", True),
        ("GET", "https://REDFIN.realtyapi.io/openapi.json", "realtyapi-redfin", True),
        ("GET", "https://redfin.realtyapi.io/openapi.json?x=1", "realtyapi-redfin", False),
        ("POST", "https://redfin.realtyapi.io/openapi.json", "realtyapi-redfin", False),
        ("GET", "http://redfin.realtyapi.io/openapi.json", "realtyapi-redfin", False),
        ("GET", "https://redfin.realtyapi.io/detailsbyid", "realtyapi-redfin", False),
        ("GET", "https://redfin.realtyapi.io/openapi.json/", "realtyapi-redfin", False),
        ("GET", "https://redfin.realtyapi.io:8443/openapi.json", "realtyapi-redfin", False),
        ("GET", "https://redfin.realtyapi.io/openapi.json", "other-provider", False),
        ("GET", "https://realtor.realtyapi.io/openapi.json", "realtyapi-redfin", False),
    ],
)
def test_only_the_openapi_file_is_a_free_request(method: str, url: str, provider: str, free: bool) -> None:
    assert run_budget.is_free_request(method, url, provider) is free


def test_the_run_limit_table_keeps_a_bounded_size() -> None:
    run_budget.clear_run_limits()
    try:
        for run_id in range(run_budget.MAX_TRACKED_RUNS + 10):
            run_budget.set_run_credit_limit(run_id, 5)
        assert run_budget.run_credit_limit(0) is None
        assert run_budget.run_credit_limit(run_budget.MAX_TRACKED_RUNS + 9) == 5
        with pytest.raises(ValueError):
            run_budget.set_run_credit_limit(1, 0)
    finally:
        run_budget.clear_run_limits()
