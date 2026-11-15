"""Unit tests of the error stop rules (work package L8, subsystem-listings.md section 8.2).

These tests need no database. They check the pure rules of scout.ingest.errors.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from scout.ingest import errors as e
from scout.jobs.alerts import forecast_credits

P = e.LISTING_API_POLICY


def run(
    state: e.RunErrorState, category: str, attempt: int = 0, retry_after: float | None = None
) -> e.Decision:
    return e.decide(P, state, category, attempt=attempt, retry_after_s=retry_after)


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (200, e.OK),
        (204, e.OK),
        (301, e.OK),
        (400, e.BAD_REQUEST),
        (401, e.AUTH),
        (402, e.NO_CREDITS),
        (403, e.AUTH),
        (404, e.BAD_REQUEST),
        (418, e.OTHER),
        (429, e.RATE_LIMIT),
        (500, e.SERVER),
        (502, e.SERVER),
        (503, e.SERVER),
        (504, e.SERVER),
        (501, e.OTHER),
    ],
)
def test_status_categories(status: int, category: str) -> None:
    assert e.status_category(status) == category


def test_401_402_403_stop_the_provider_with_no_retry() -> None:
    for category, code in ((e.AUTH, "auth"), (e.NO_CREDITS, "no_credits")):
        decision = run(e.RunErrorState(), category)
        assert (decision.action, decision.reason_code) == (e.STOP, code)


def test_429_waits_for_retry_after_two_times_then_pauses_for_one_hour() -> None:
    state = e.RunErrorState()
    first = run(state, e.RATE_LIMIT, 0, retry_after=7)
    second = run(state, e.RATE_LIMIT, 1, retry_after=8)
    third = run(state, e.RATE_LIMIT, 2, retry_after=9)
    assert (first.action, first.delay_s) == (e.RETRY, 7)
    assert (second.action, second.delay_s) == (e.RETRY, 8)
    assert (third.action, third.pause, third.reason_code) == (e.PAUSE, timedelta(hours=1), "rate_limit")


def test_429_without_retry_after_waits_the_default() -> None:
    decision = run(e.RunErrorState(), e.RATE_LIMIT, 0)
    assert (decision.action, decision.delay_s) == (e.RETRY, P.rate_limit_default_wait_s)


def test_429_with_a_long_retry_after_pauses_at_once_for_that_time() -> None:
    decision = run(e.RunErrorState(), e.RATE_LIMIT, 0, retry_after=7200)
    assert (decision.action, decision.pause) == (e.PAUSE, timedelta(hours=2))
    decision = run(e.RunErrorState(), e.RATE_LIMIT, 0, retry_after=10 * 86400)
    assert decision.pause == e.MAX_PAUSE


def test_server_errors_retry_three_times_after_10_60_and_300_seconds() -> None:
    state = e.RunErrorState()
    delays = [run(state, e.SERVER, attempt) for attempt in range(4)]
    assert [(d.action, d.delay_s) for d in delays[:3]] == [(e.RETRY, 10), (e.RETRY, 60), (e.RETRY, 300)]
    assert delays[3].action == e.RETURN
    assert state.in_sequence == 4


def test_network_errors_use_the_server_retries() -> None:
    state = e.RunErrorState()
    assert run(state, e.NETWORK, 0).delay_s == 10
    assert run(state, e.NETWORK, 3).action == e.RETURN


def test_five_failures_in_sequence_pause_the_provider_until_the_next_day() -> None:
    state = e.RunErrorState()
    for attempt in range(4):
        assert run(state, e.SERVER, attempt).action != e.PAUSE
    decision = run(state, e.SERVER, 0)
    assert (decision.action, decision.pause, decision.reason_code) == (e.PAUSE, None, "failures_sequence")


def test_a_success_ends_the_sequence() -> None:
    state = e.RunErrorState()
    for _ in range(4):
        run(state, e.SERVER, 3)
    run(state, e.OK)
    assert state.in_sequence == 0
    assert run(state, e.SERVER, 0).action == e.RETRY


def test_more_than_20_percent_failed_requests_in_a_run_pause_the_provider() -> None:
    state = e.RunErrorState()
    # 8 successes and 2 failed requests: 20 percent. That is not more than 20 percent.
    for _ in range(8):
        run(state, e.OK)
    run(state, e.SERVER, 3)
    run(state, e.OK)
    assert run(state, e.SERVER, 3).action == e.RETURN
    assert state.requests == 11 and state.failures == 2
    # The third failed request in 12 requests is 25 percent.
    decision = run(state, e.SERVER, 3)
    assert (decision.action, decision.reason_code) == (e.PAUSE, "failures_share")


def test_retries_that_recover_do_not_count_for_the_share_rule() -> None:
    """Review finding: the share rule counts requests, not attempts."""
    state = e.RunErrorState()
    # Request 1: 500, 500, then 200. The request succeeds.
    assert run(state, e.SERVER, 0).action == e.RETRY
    assert run(state, e.SERVER, 1).action == e.RETRY
    assert run(state, e.OK, 2).action == e.RETURN
    # Requests 2 to 9 succeed at once.
    for _ in range(8):
        run(state, e.OK)
    # Request 10: one 500 (3 failed attempts in 12 attempts), then 200.
    decision = run(state, e.SERVER, 0)
    assert (decision.action, decision.delay_s) == (e.RETRY, 10)
    assert run(state, e.OK, 1).action == e.RETURN
    assert (state.attempts, state.failed_attempts) == (13, 3)
    assert (state.requests, state.failures) == (10, 0)
    assert state.failure_rule_hit(P) is None


def test_the_share_rule_needs_ten_requests() -> None:
    state = e.RunErrorState()
    run(state, e.OK)
    assert run(state, e.SERVER, 3).action == e.RETURN  # 50 percent of 2 requests: no pause.
    # Many failed attempts of one request do not count as requests.
    state = e.RunErrorState()
    for _ in range(9):
        run(state, e.OK)
    for attempt in range(3):
        assert run(state, e.RATE_LIMIT if attempt == 0 else e.SERVER, attempt).action == e.RETRY
    assert state.requests == 9


def test_the_stored_sequence_count_continues_in_the_next_run() -> None:
    """Review finding: the sequence count of Postgres continues from run to run."""
    # Run 1: one request fails after 4 attempts. The stored count is 4 after it.
    first = e.RunErrorState()
    for attempt in range(4):
        decision = e.decide(P, first, e.SERVER, attempt=attempt, in_sequence=attempt + 1)
    assert decision.action == e.RETURN and decision.reason_code == e.SERVER
    # Run 2 has a new state. The fifth failure in sequence comes from the stored count 5.
    second = e.RunErrorState()
    decision = e.decide(P, second, e.SERVER, attempt=0, in_sequence=5)
    assert (decision.action, decision.pause, decision.reason_code) == (e.PAUSE, None, "failures_sequence")
    assert second.in_sequence == 5


def test_a_success_sets_the_stored_count_to_zero_in_the_state() -> None:
    state = e.RunErrorState(in_sequence=4)
    e.decide(P, state, e.OK, attempt=0, in_sequence=0)
    assert state.in_sequence == 0


def test_400_and_404_do_not_retry_and_stop_the_run_at_five() -> None:
    state = e.RunErrorState()
    actions = [run(state, e.BAD_REQUEST).action for _ in range(5)]
    assert actions == [e.RETURN] * 4 + [e.STOP_RUN]
    # A bad request is not a failure of the provider.
    assert (state.failures, state.in_sequence, state.bad_requests) == (0, 0, 5)


def test_a_reported_failure_counts_in_the_sequence() -> None:
    state = e.RunErrorState()
    for _ in range(4):
        run(state, e.SERVER, 3)
    state.record_reported_failure()
    assert state.failure_rule_hit(P) == "sequence"


def test_retry_after_parser() -> None:
    assert e.retry_after_seconds({"Retry-After": "12"}) == 12
    assert e.retry_after_seconds({"retry-after": " 1.5 "}) == 1.5
    assert e.retry_after_seconds({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}) is None
    assert e.retry_after_seconds({"Retry-After": "-3"}) is None
    assert e.retry_after_seconds({}) is None


def test_safe_params_drop_secrets_and_portal_hosts() -> None:
    params = {
        "polygon": "-111.9 40.5,-111.8 40.5",
        "page": 2,
        "api_key": "do-not-store",
        "x-realtyapi-key": "do-not-store",
        "token": "do-not-store",
        "url": "https://www.redfin.com/UT/Lehi/home/1",
        "long": "x" * 2000,
    }
    out = e.safe_params(params)
    assert out["polygon"] == "-111.9 40.5,-111.8 40.5" and out["page"] == "2"
    assert "api_key" not in out and "x-realtyapi-key" not in out and "token" not in out
    assert out["url"] == "[portal host removed]"
    assert len(out["long"]) == e.MAX_PARAM_TEXT
    assert "do-not-store" not in repr(out)
    assert e.safe_params([("a", 1), ("b", 2)]) == {"a": "1", "b": "2"}
    assert e.safe_params(None) == {}


def test_url_path_has_no_host_and_no_query() -> None:
    assert e.url_path("https://redfin.realtyapi.io/search/bypolygon?polygon=1&k=2") == "/search/bypolygon"


def test_policy_registry() -> None:
    assert e.policy_for("realtyapi-redfin") is e.LISTING_API_POLICY
    assert e.policy_for("realtyapi-realtor") is e.LISTING_API_POLICY
    assert e.policy_for("web-push") is None
    assert e.policy_for(None) is None
    e.register_error_policy("l8-unit", e.ErrorPolicy(bad_request_run_limit=2))
    try:
        assert e.policy_for("l8-unit") == e.ErrorPolicy(bad_request_run_limit=2)
    finally:
        e.unregister_error_policy("l8-unit")
    assert e.policy_for("l8-unit") is None


def test_forecast() -> None:
    assert forecast_credits(300, 10, 30) == 900
    assert forecast_credits(0, 1, 31) == 0
    assert forecast_credits(5, 0, 30) == 5
