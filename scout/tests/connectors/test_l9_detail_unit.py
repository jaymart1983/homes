"""Unit tests of the RealtyAPI Redfin detail job (work package L9). No database and no network.

Acceptance checks of row L9 (subsystem-listings.md section 11, PLAN.md section 13.3) in this file:
- The detail fixture fills insurance_estimate and property_tax_rate from the
  belowTheFold.publicRecordsInfo.mortgageCalculatorInfo paths.
- listing_office comes from listingAgents[].brokerName.
- History events are not duplicated (pure rule). The database test repeats this with stored events.
- The daily limit stops the queue (run size, and a budget refusal in fetch()).
The database tests are in tests/egress/test_l9_detail_db.py.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from scout.connectors import realtyapi_redfin_detail as d
from scout.connectors.models_redfin import parse_detail
from scout.connectors.realtyapi_redfin_client import ApiKey
from scout.egress.budget import BudgetExceeded, RunCreditLimitExceeded
from scout.ingest.connector import RawItem, RejectRecord, SkipRecord
from scout.ingest.errors import ProviderStopped, RunStopped

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "redfin_synthetic"
FAKE_KEY = "fake-realtyapi-key-L9-" + "5e0c2b7f"
PID = "990000001"
REF = "880000001"


def fixture() -> dict[str, Any]:
    return json.loads((FIXTURES / "detail.json").read_text(encoding="utf-8"))


def details(data: dict[str, Any] | None = None) -> Any:
    return parse_detail(data if data is not None else fixture())


def events_of(data: dict[str, Any]) -> list[dict[str, Any]]:
    return data["details"]["belowTheFold"]["propertyHistoryInfo"]["events"]


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ------------------------------------------------------------------------------------------ values


def test_the_fixture_fills_insurance_estimate_and_property_tax_rate() -> None:
    data = d.detail_data(details())
    assert data.columns["insurance_estimate"] == 1200
    assert data.columns["property_tax_rate"] == Decimal("0.5123")


def test_listing_office_comes_from_broker_name_not_from_agent_info() -> None:
    data = d.detail_data(details())
    assert data.listing_office == "Example Realty"
    assert data.listing_agent == "Test Agent"
    raw = fixture()
    agent = raw["details"]["aboveTheFold"]["mainHouseInfo"]["listingAgents"][0]
    agent["agentInfo"]["brokerName"] = "Wrong Place"
    del agent["brokerName"]
    assert d.detail_data(details(raw)).listing_office is None


def test_the_other_columns_follow_design_section_4_5() -> None:
    cols = d.detail_data(details()).columns
    assert cols["description"] == "Synthetic remark one.\n\nSynthetic remark two."
    assert cols["parcel_apn"] == "99999999990000"
    assert cols["stories"] == 2
    assert cols["year_renovated"] == 2015
    assert cols["tax_history"] == [
        {"year": 2025, "taxes_due": 2100.55, "land_value": None, "improvement_value": None},
        {"year": 2024, "taxes_due": 2050.1, "land_value": 150000, "improvement_value": 250000},
    ]
    assert cols["schools"] == [
        {"name": "Example Elementary", "grades": "K-5", "rating": 7, "distance_mi": 0.8}
    ]
    assert cols["amenities"] == [
        {
            "group": "Heating & Cooling",
            "entries": [
                {"name": "Heating", "values": ["Forced Air"]},
                {"name": "c", "values": ["Central Air"]},
            ],
        }
    ]
    assert cols["walk_score"] == {"walk": 55.0, "bike": 60.0, "transit": 30.0}
    assert cols["mls_source_name"] == "Synthetic MLS"
    assert cols["mls_disclaimer"] == "Synthetic MLS notice."
    assert d.detail_data(details()).mls_number == "SYN00001"
    # The columns are the columns of core.listing_detail (migration 0012).
    assert set(cols) == set(d._DETAIL_COLUMNS)


def test_a_value_outside_its_column_range_becomes_null_with_a_warning() -> None:
    raw = fixture()
    calc = raw["details"]["belowTheFold"]["publicRecordsInfo"]["mortgageCalculatorInfo"]
    calc["propertyTaxRate"] = 512.3
    calc["homeInsuranceData"]["homeInsuranceYearlyEstimate"] = -5
    raw["details"]["belowTheFold"]["publicRecordsInfo"]["basicInfo"]["yearRenovated"] = 0
    data = d.detail_data(details(raw))
    assert data.columns["property_tax_rate"] is None
    assert data.columns["insurance_estimate"] is None
    # 0 means "no renovation". It is not a year and gives no warning.
    assert data.columns["year_renovated"] is None
    assert sorted(data.warnings) == [
        "value_out_of_range:insurance_estimate",
        "value_out_of_range:property_tax_rate",
    ]


def test_an_empty_detail_gives_null_values() -> None:
    data = d.detail_data(details({"status": "success", "details": {}}))
    assert all(value is None for value in data.columns.values())
    assert data.history == ()
    assert data.listing_office is None


# ------------------------------------------------------------------------------------------ history


def test_history_rows_map_the_event_texts() -> None:
    rows = d.detail_data(details()).history
    assert [(r.kind, r.price, r.status) for r in rows] == [
        ("sold", None, "sold"),
        ("listed", 401000, "active"),
    ]
    sold, listed = rows
    # eventDate is in milliseconds. The hidden price (displayLevel 5) gives no price.
    assert listed.at == datetime(2025, 11, 1, tzinfo=UTC)
    assert sold.at == datetime(2020, 1, 1, tzinfo=UTC)
    assert listed.event_detail() == {"origin": "detail_history", "description": "Listed", "source": "SYN"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Listed", ("listed", "active")),
        ("Coming Soon", ("listed", "coming_soon")),
        ("Relisted", ("relisted", "active")),
        ("Price Changed", ("price_change", None)),
        ("Pending", ("status_change", "pending")),
        ("Contingent", ("status_change", "pending")),
        ("Listing Removed", ("off_market", "off_market")),
        ("Delisted", ("off_market", "off_market")),
        ("Sold (Public Records)", ("sold", "sold")),
        ("Sold (MLS)", ("sold", "sold")),
        ("Sold (Other)", ("sold", "sold")),
        ("Something New", None),
    ],
)
def test_history_kind(text: str, expected: tuple[str, str | None] | None) -> None:
    assert d.history_kind(text) == expected


def test_rental_and_unknown_events_give_no_row() -> None:
    raw = fixture()
    base = events_of(raw)[0]
    events_of(raw)[:] = [
        {**base, "eventDescription": "Listed for Rent"},
        {**base, "eventDescription": "Rental Removed"},
        {**base, "eventDescription": "Something New"},
    ]
    data = d.detail_data(details(raw))
    assert data.history == ()
    assert data.warnings == ("history_unknown_event",)


def test_a_repeat_inside_one_response_gives_one_row() -> None:
    raw = fixture()
    events_of(raw).append(copy.deepcopy(events_of(raw)[0]))
    assert [r.kind for r in d.detail_data(details(raw)).history] == ["sold", "listed"]


def test_history_events_are_not_duplicated() -> None:
    rows = d.detail_data(details()).history
    # A second detail of the same listing adds no event.
    stored = [(r.kind, r.at, r.price) for r in rows]
    assert d.new_history(rows, stored) == []
    # The "listed" event of the search sink (first sighting a day later, same price) is the same event.
    listed_at = datetime(2025, 11, 1, tzinfo=UTC)
    sink = [("listed", listed_at + timedelta(days=1, hours=3), 401000)]
    assert [r.kind for r in d.new_history(rows, sink)] == ["sold"]
    # Another price or a time outside the window is another event.
    assert len(d.new_history(rows, [("listed", listed_at, 399000)])) == 2
    assert len(d.new_history(rows, [("listed", listed_at + timedelta(days=3), 401000)])) == 2


def history_row(kind: str, day: datetime, price: int | None) -> d.HistoryRow:
    status = {"listed": "active", "relisted": "active", "off_market": "off_market", "sold": "sold"}[kind]
    return d.HistoryRow(kind, day, price, status, kind.title(), None)


def test_a_late_first_sighting_of_the_search_sink_is_the_listed_event() -> None:
    """Review finding of L9: the search sink writes "listed" at the first sighting, 30 days late."""
    rows = d.detail_data(details()).history
    listed_at = datetime(2025, 11, 1, tzinfo=UTC)
    seen_at = listed_at + timedelta(days=30)
    # The price changed before the first sighting. The sighting still is the same "listed" event.
    sink = [("listed", seen_at, 389000)]
    assert [r.kind for r in d.new_history(rows, sink, sightings=[seen_at])] == ["sold"]
    # The same stored event with no sighting (for example from the detail history) does not hide the row.
    assert [r.kind for r in d.new_history(rows, sink)] == ["sold", "listed"]


def test_a_sighting_matches_the_last_listing_period_only() -> None:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    rows = (
        history_row("listed", t0, 400000),
        history_row("off_market", t0 + timedelta(days=60), None),
        history_row("relisted", t0 + timedelta(days=150), 380000),
    )
    # A sighting after the relist is the "relisted" event.
    assert d.sighting_matches(rows, [t0 + timedelta(days=180)]) == {2}
    # A sighting in the first period is the "listed" event.
    assert d.sighting_matches(rows, [t0 + timedelta(days=45)]) == {0}
    # A sighting after the end of a period and before the relist matches no event.
    assert d.sighting_matches(rows, [t0 + timedelta(days=90)]) == set()
    # Two sightings: one for each period.
    assert d.sighting_matches(rows, [t0 + timedelta(days=45), t0 + timedelta(days=180)]) == {0, 2}
    kinds = [r.kind for r in d.new_history(rows, [], sightings=[t0 + timedelta(days=180)])]
    assert kinds == ["listed", "off_market"]


# ------------------------------------------------------------------------------------------ clean payload


def test_clean_payload_removes_each_nul_character() -> None:
    """Review finding of L9: Postgres refuses U+0000 in jsonb and in text."""
    payload = {
        "aboveTheFold": {"mainHouseInfo": {"marketingRemarks": [{"marketingRemark": "Nice\x00 home\x00"}]}},
        "key\x00": ["a\x00b", 3, None, True, {"x": "\ud800y"}],
    }
    clean = d.clean_payload(payload)
    remark = clean["aboveTheFold"]["mainHouseInfo"]["marketingRemarks"][0]["marketingRemark"]
    assert remark == "Nice home"
    assert clean["key"] == ["ab", 3, None, True, {"x": "?y"}]
    assert "\\u0000" not in json.dumps(clean)
    # The input stays the same.
    assert payload["key\x00"][0] == "a\x00b"


# ------------------------------------------------------------------------------------------ run size


def test_the_run_size_stops_at_the_daily_limit_and_keeps_the_search_reserve() -> None:
    kw: dict[str, Any] = {"monthly_cap": None, "credits_month": 0}
    assert d.run_size(max_details=200, daily_limit=300, credits_today=0, search_reserve=26, **kw) == 200
    assert d.run_size(max_details=200, daily_limit=300, credits_today=150, search_reserve=26, **kw) == 124
    assert d.run_size(max_details=200, daily_limit=300, credits_today=290, search_reserve=26, **kw) == 0
    assert d.run_size(max_details=200, daily_limit=None, credits_today=10**6, search_reserve=26, **kw) == 200


def test_the_run_size_stops_at_the_monthly_cap() -> None:
    size = d.run_size(
        max_details=200,
        daily_limit=1500,
        credits_today=0,
        monthly_cap=10_000,
        credits_month=9_950,
        search_reserve=0,
    )
    assert size == 50


def test_the_month_room_keeps_the_search_runs_of_the_other_days() -> None:
    """Review finding of L9: the detail queue must not use the credits of the later search runs."""
    # Near the end of the month: today and 2 more days in November.
    reserve = d.month_search_reserve(26, date(2026, 11, 28), date(2026, 12, 1))
    assert reserve == 52
    size = d.run_size(
        max_details=200,
        daily_limit=1500,
        credits_today=0,
        monthly_cap=10_000,
        credits_month=9_900,
        search_reserve=26,
        month_reserve=reserve,
    )
    assert size == 48
    # At the start of the month, the reserve covers 29 later days.
    assert d.month_search_reserve(26, date(2026, 11, 1), date(2026, 12, 1)) == 26 * 29
    # On the last day of the period, the daily room holds the only search run that is left.
    assert d.month_search_reserve(26, date(2026, 11, 30), date(2026, 12, 1)) == 0
    # A large first-load queue cannot use the whole cap: the reserve stays free.
    full = d.run_size(
        max_details=1000,
        daily_limit=None,
        credits_today=0,
        monthly_cap=10_000,
        credits_month=9_500,
        search_reserve=26,
        month_reserve=754,
    )
    assert full == 0


@pytest.mark.parametrize("value", [0, -1, 1001, 1501, "10", 2.5, True])
def test_a_bad_max_details_parameter_is_refused(value: Any) -> None:
    with pytest.raises(ValueError, match="max_details"):
        d.max_details_param({"max_details": value})


def test_the_default_run_limit() -> None:
    assert d.max_details_param({}) == d.DEFAULT_MAX_DETAILS
    assert d.max_details_param({"max_details": d.MAX_DETAILS_LIMIT}) == d.MAX_DETAILS_LIMIT


def test_the_largest_run_ends_inside_the_run_time_share() -> None:
    """Review finding of L9: a run of MAX_DETAILS_LIMIT details ends before the time limit of the run."""
    limit = d.RealtyApiRedfinDetailConnector.max_duration_s * d.RUN_TIME_SHARE
    assert d.MAX_DETAILS_LIMIT * d.EXPECTED_DETAIL_S <= limit


# ------------------------------------------------------------------------------------------ fetch rules


@dataclass
class FakeResponse:
    status_code: int
    headers: dict[str, str]
    content: bytes


@dataclass
class FakeHttp:
    """ctx.http of a run. Each item of answers is a status code, a body or an exception."""

    answers: list[Any]
    calls: list[dict[str, Any]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    async def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, int):
            return FakeResponse(answer, {}, b"{}")
        return FakeResponse(200, {"x-credits-remaining": "100"}, json.dumps(answer).encode())

    async def note_failure(self, reason_code: str, detail: Any = None) -> None:
        self.failures.append(reason_code)


@dataclass
class FakeCtx:
    http: FakeHttp
    run_id: int = 1
    run_kind: str = "enrich"
    params: dict[str, Any] = field(default_factory=dict)


def body_for(pid: str, ref: str) -> dict[str, Any]:
    raw = fixture()
    raw["details"]["aboveTheFold"]["homeViewFactsDTO"]["propertyId"] = int(pid)
    raw["details"]["aboveTheFold"]["mainHouseInfo"]["listingId"] = int(ref)
    raw["details"]["mainHouseInfoPanelInfo"]["mainHouseInfo"]["listingId"] = int(ref)
    return raw


def task(n: int) -> d.DetailTask:
    return d.DetailTask(n, f"99000000{n}", f"88000000{n}", True)


def fetch_all(
    answers: list[Any], tasks: list[d.DetailTask]
) -> tuple[d.RealtyApiRedfinDetailConnector, FakeHttp]:
    conn = d.RealtyApiRedfinDetailConnector(api_key=ApiKey(FAKE_KEY))
    conn._tasks = list(tasks)
    conn._by_pid = {t.property_id: t for t in tasks}
    http = FakeHttp(list(answers))
    ctx = FakeCtx(http)

    async def go() -> None:
        for t in conn.plan(None, {}):
            assert await conn.fetch(ctx, t) == []  # type: ignore[arg-type]

    run(go())
    return conn, http


def test_a_detail_request_sends_the_two_ids_of_the_queued_listing() -> None:
    conn, http = fetch_all([body_for("990000001", "880000001")], [task(1)])
    assert http.calls[0]["url"] == "https://redfin.realtyapi.io/detailsbyid"
    assert http.calls[0]["params"] == {"property_id": "990000001", "listing_id": "880000001"}
    assert conn.stats.received == 1 and conn.stats.stop_reason is None


def test_the_daily_limit_stops_the_queue_and_keeps_the_received_details() -> None:
    refusal = BudgetExceeded("realtyapi-redfin", "daily_credits", "The provider reached its daily limit.")
    conn, http = fetch_all([body_for("990000001", "880000001"), refusal], [task(1), task(2), task(3)])
    # The third listing sends no request after the stop.
    assert len(http.calls) == 2
    assert conn.stats.stop_reason == "budget_daily_credits"
    assert [t.listing_id for t, _, _ in conn._fetched] == [1]
    assert conn._errors == []


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (ProviderStopped("realtyapi-redfin", "Stopped.", "no_credits"), "refused_ProviderStopped"),
        (RunCreditLimitExceeded("Limit."), "run_credit_limit"),
        (500, "http_server"),
        (TimeoutError(), "network_TimeoutError"),
    ],
)
def test_a_stop_keeps_the_listing_queued(answer: Any, reason: str) -> None:
    conn, http = fetch_all([answer], [task(1), task(2)])
    assert len(http.calls) == 1
    assert conn.stats.stop_reason == reason
    assert conn._errors == [] and conn._fetched == []


def test_the_run_time_limit_stops_the_queue_and_keeps_the_received_details() -> None:
    """Review finding of L9: fetch() stops before the run timeout, so finish() keeps the details."""
    now = [0.0]
    conn = d.RealtyApiRedfinDetailConnector(api_key=ApiKey(FAKE_KEY), clock=lambda: now[0])
    conn._tasks = [task(1), task(2)]
    conn._started = 0.0
    http = FakeHttp([body_for("990000001", "880000001"), body_for("990000002", "880000002")])
    ctx = FakeCtx(http)
    limit = conn.max_duration_s * d.RUN_TIME_SHARE

    async def go() -> None:
        await conn.fetch(ctx, task(1))  # type: ignore[arg-type]
        now[0] = limit + 1
        await conn.fetch(ctx, task(2))  # type: ignore[arg-type]

    run(go())
    assert len(http.calls) == 1
    assert conn.stats.stop_reason == "run_time"
    assert [t.listing_id for t, _, _ in conn._fetched] == [1]


def test_a_404_marks_the_listing_and_the_queue_continues() -> None:
    conn, http = fetch_all([404, body_for("990000002", "880000002")], [task(1), task(2)])
    assert len(http.calls) == 2
    assert [(t.listing_id, r) for t, r in conn._errors] == [(1, "http_404")]
    assert [t.listing_id for t, _, _ in conn._fetched] == [2]


def test_the_bad_request_limit_of_l8_marks_the_listing_and_stops_the_queue() -> None:
    conn, http = fetch_all([RunStopped("Five bad requests.")], [task(1), task(2)])
    assert len(http.calls) == 1
    assert [(t.listing_id, r) for t, r in conn._errors] == [(1, "bad_request")]
    assert conn.stats.stop_reason == "bad_request_limit"


def test_a_detail_that_fails_the_schema_check_is_an_error_and_a_failure() -> None:
    bad = body_for("990000001", "880000001")
    bad["details"]["belowTheFold"]["publicRecordsInfo"]["basicInfo"]["numStories"] = "two"
    conn, http = fetch_all([bad], [task(1)])
    assert [r for _, r in conn._errors] == ["schema"]
    assert http.failures == ["detail_schema"]


def test_a_detail_of_another_property_writes_no_data() -> None:
    conn, _ = fetch_all([body_for("990000009", "880000001")], [task(1)])
    assert [r for _, r in conn._errors] == ["property_id_differs"]
    assert conn._fetched == []


def test_an_other_error_stops_the_run() -> None:
    with pytest.raises(KeyError):
        fetch_all([KeyError("defect")], [task(1)])


def test_no_log_line_holds_a_listing_value(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fetch_all([404, 500], [task(1), task(2)])
    text = caplog.text
    for value in ("990000001", "880000001", "Example Realty", "Test Agent", FAKE_KEY):
        assert value not in text


# ------------------------------------------------------------------------------------------ normalize


def test_normalize_reads_a_stored_detail_of_a_planned_listing() -> None:
    conn = d.RealtyApiRedfinDetailConnector()
    conn._by_pid = {PID: d.DetailTask(7, PID, REF, True)}
    payload = fixture()["details"]
    (candidate,) = conn.normalize(RawItem(external_id=d.raw_external_id(PID), payload=payload))
    assert candidate.entity_type == "listing"
    assert candidate.data["listing_id"] == 7
    assert candidate.data["detail"].columns["insurance_estimate"] == 1200


def test_normalize_skips_an_unplanned_listing_and_rejects_a_bad_payload() -> None:
    conn = d.RealtyApiRedfinDetailConnector()
    with pytest.raises(SkipRecord):
        conn.normalize(RawItem(external_id=d.raw_external_id(PID), payload={}))
    with pytest.raises(SkipRecord):
        conn.normalize(RawItem(external_id=f"redfin:{PID}", payload={}))
    conn._by_pid = {PID: d.DetailTask(7, PID, REF, True)}
    with pytest.raises(RejectRecord):
        conn.normalize(RawItem(external_id=d.raw_external_id(PID), payload={"amenities": "x"}))


def test_the_raw_id_of_a_detail() -> None:
    assert d.raw_external_id(PID) == f"redfin:{PID}:detail"
    assert d.property_id_of(f"redfin:{PID}:detail") == PID
    assert d.property_id_of(f"redfin:{PID}") is None
    assert d.property_id_of("redfin:abc:detail") is None


def test_a_reprocess_run_is_refused() -> None:
    conn = d.RealtyApiRedfinDetailConnector()
    ctx = FakeCtx(FakeHttp([]), run_kind="reprocess")
    with pytest.raises(d.DetailReprocessRefused):
        run(conn.prepare(None, ctx))  # type: ignore[arg-type]


def test_the_connector_is_registered_with_its_own_source_and_the_search_provider() -> None:
    from scout.ingest.registry import get_connector

    conn = get_connector("realtyapi-redfin-detail")
    assert isinstance(conn, d.RealtyApiRedfinDetailConnector)
    assert conn.source_slug == "realtyapi-redfin-detail"
    assert conn.provider_key == "realtyapi-redfin"
    assert conn.run_kind == "enrich"
