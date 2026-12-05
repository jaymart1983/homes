"""Unit tests of the listing job registration (work package L9b). No test uses a database or the network.

Checks:
- The worker imports scout.jobs.listings. The module registers the schedule kinds of the listing jobs.
- listings.sold_ada has no schedule kind. Scout collects no Ada County listings (owner, 2026-11-20).
- The refresh job runs the search connector with the end step of L9b (same connector key).
- The daily refresh time stays at 04:30 America/Denver, also after a daylight saving change.
- The OpenAPI watch sends one GET with no key and keeps the file as one raw item.
- The OpenAPI watch uses its own free provider openapi-realtyapi, not the paid provider realtyapi-redfin.
  No L8 error policy applies to it.
- The worker egress client of a run applies the budget to each request, also to the OpenAPI file.
  A request outside a run skips the budget.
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
from scout.egress.budget import PAID_PREFIX, needs_billing
from scout.ingest.connector import RawItem
from scout.ingest.errors import policy_for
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


def test_sold_ada_has_no_schedule_kind() -> None:
    # Owner, 2026-11-20: Scout collects no Ada County listings. The job listings.sold_ada does not exist.
    assert not hasattr(jobs, "JOB_SOLD_ADA")
    assert get_schedule_kind("listings.sold_ada") is None
    assert "listings.sold_ada" not in {job.kind for job in jobs.LISTING_JOBS}


def test_each_listing_job_uses_the_provider_of_its_schedule_row() -> None:
    expected = {
        "listings.refresh": "realtyapi-redfin",
        "listings.details": "realtyapi-redfin",
        "listings.openapi_watch": "openapi-realtyapi",
    }
    assert {job.kind: job.provider_key for job in jobs.LISTING_JOBS} == expected
    for job in jobs.LISTING_JOBS:
        assert get_connector(job.connector).provider_key == job.provider_key, job.kind


def test_the_openapi_provider_is_free_and_has_no_error_policy() -> None:
    """An error of the OpenAPI GET must not pause or stop the paid provider (review finding of L9b)."""
    key = jobs.OPENAPI_PROVIDER_KEY
    assert key == "openapi-realtyapi"
    assert key != "realtyapi-redfin"
    # The budget sees each key with the paid prefix as a paid provider. Billing mode free then fails.
    assert not key.startswith(PAID_PREFIX)
    assert needs_billing(key) is False
    # No L8 error policy: the W-01 block rule applies, and only to this provider.
    assert policy_for(key) is None
    assert policy_for("realtyapi-redfin") is not None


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
        "openapi-realtyapi",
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


class FakeInner:
    """The egress client behind the budget layer. It keeps each call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, int | None]] = []

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> str:
        self.calls.append((method, url, provider_key, run_id))
        return "inner"


class FakeRunClient:
    """The BudgetedClient of one run. It keeps each call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, int | None]] = []

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any
    ) -> str:
        self.calls.append((method, url, provider_key, run_id))
        return "budget"


@pytest.mark.parametrize("provider", ["openapi-realtyapi", "realtyapi-redfin"])
def test_the_run_budget_has_no_free_request_exception(provider: str) -> None:
    """Each request with a run id goes through the budget of the run, also the OpenAPI file."""
    assert not hasattr(run_budget, "FREE_REQUESTS")
    assert not hasattr(run_budget, "is_free_request")
    inner = FakeInner()
    run_client = FakeRunClient()
    egress = run_budget.RunBudgetEgress(None, inner)  # type: ignore[arg-type]
    egress.run_client = lambda run_id: run_client  # type: ignore[method-assign,assignment,return-value]
    result = asyncio.run(egress.request("GET", jobs.OPENAPI_URL, provider_key=provider, run_id=11))
    assert result == "budget"
    assert run_client.calls == [("GET", jobs.OPENAPI_URL, provider, 11)]
    assert inner.calls == []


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
