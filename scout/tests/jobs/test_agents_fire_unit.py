"""Unit tests of the agent fire client (work package AG-6) that need no database.

No test sends a network request. The fake egress client records each request and answers from a script.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

import pytest

from scout.jobs import agents_fire as af

TOKEN = "sk-ant-oat01-" + "T" * 40


class RecordingEgress:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def request(
        self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: object
    ):
        self.calls.append({"method": method, "url": url, "provider_key": provider_key, **kwargs})
        return object()


def test_send_fire_has_the_headers_and_only_the_job_id() -> None:
    egress = RecordingEgress()
    asyncio.run(af._send_fire(egress, "trig_01ABC", TOKEN, 42))  # type: ignore[arg-type]
    (call,) = egress.calls
    assert call["method"] == "POST"
    assert call["url"] == "https://api.anthropic.com/v1/claude_code/routines/trig_01ABC/fire"
    assert call["provider_key"] == "anthropic-agents"
    headers = call["headers"]
    assert isinstance(headers, dict)
    assert headers["anthropic-version"] == af.ANTHROPIC_VERSION
    assert headers["anthropic-beta"] == "experimental-cc-routine-2026-04-01"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert call["json"] == {"text": "job:42"}


def test_fire_url_host_and_prefix_match_the_provider_row() -> None:
    url = af.FIRE_URL.format(trigger_id="trig_x")
    assert url.startswith("https://" + af.FIRE_HOST + af.FIRE_PATH_PREFIX)
    sql = (Path(__file__).resolve().parents[2] / "db/migrations/0820_ag_6_agents_fire.sql").read_text()
    assert "ARRAY['api.anthropic.com']" in sql
    assert "ARRAY['/v1/claude_code/routines/']" in sql


def test_caps_by_plan() -> None:
    ultra = af.caps_for("ultra")
    assert (ultra.main_daily, ultra.backlog_daily, ultra.verify_max, ultra.favorite_weekly) == (30, 10, 8, 10)
    assert ultra.daily_listing_max == 40
    assert ultra.orchestrator == "opus"
    assert ultra.candidate_earliest is None
    mx = af.caps_for("max")
    assert (mx.main_daily, mx.backlog_daily, mx.verify_max) == (15, 0, 6)
    assert mx.orchestrator == "sonnet"
    assert mx.candidate_earliest == time(5, 30)


@pytest.mark.parametrize("plan", [None, "", "pro", 3, {"plan": "ultra"}])
def test_unknown_plan_uses_the_lower_caps(plan: object) -> None:
    assert af.caps_for(plan) == af.PLAN_CAPS["max"]


def test_overrides_can_lower_but_never_raise_a_cap() -> None:
    caps = af.caps_for(
        "ultra", {"main_daily": 20, "verify_max": 50, "favorite_weekly": -1, "backlog_daily": True}
    )
    assert caps.main_daily == 20
    assert caps.verify_max == 8
    assert caps.favorite_weekly == 10
    assert caps.backlog_daily == 10


@pytest.mark.parametrize(
    ("headers", "seconds"),
    [
        ({"Retry-After": "120"}, 120),
        ({"retry-after": " 30 "}, 30),
        ({}, 300),
        ({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, 300),
        ({"Retry-After": "0"}, 300),
        ({"Retry-After": "nan"}, 300),
        ({"Retry-After": "999999"}, 24 * 3600),
    ],
)
def test_retry_after(headers: dict[str, str], seconds: int) -> None:
    assert af.retry_after_delay(headers) == timedelta(seconds=seconds)


def test_week_start_and_next_monday_in_local_time() -> None:
    # Sunday 2026-11-01 08:30 UTC is Sunday 01:30 MST, the day that daylight saving time ends.
    now = datetime(2026, 11, 1, 8, 30, tzinfo=UTC)
    start = af.week_start(now)
    assert start.isoformat() == "2026-10-26T00:00:00-06:00"
    assert af.next_monday(now).isoformat() == "2026-11-02T00:00:00-07:00"
    # Monday 00:30 local time is in the new week.
    monday = datetime(2026, 11, 2, 7, 30, tzinfo=UTC)
    assert af.week_start(monday).isoformat() == "2026-11-02T00:00:00-07:00"


def test_file_tokens(tmp_path: Path) -> None:
    (tmp_path / "agent_trigger_favorite").write_text(TOKEN + "\n")
    tokens = af.FileTriggerTokens(tmp_path)
    assert tokens.token_for("favorite") == TOKEN
    assert tokens.token_for("candidates") is None
    assert tokens.token_for("../agent_trigger_favorite") is None
    assert TOKEN not in repr(tokens)


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="root can read a 0000 file")
def test_an_unreadable_token_file_gives_one_warning_with_the_path_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "agent_trigger_favorite"
    path.write_text(TOKEN + "\n")
    path.chmod(0)
    af.reset_warnings()
    caplog.set_level(logging.DEBUG)
    try:
        tokens = af.FileTriggerTokens(tmp_path)
        assert tokens.token_for("favorite") is None
        assert tokens.token_for("favorite") is None
    finally:
        path.chmod(0o600)
        af.reset_warnings()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert str(path) in warnings[0]
    assert "PermissionError" in warnings[0]
    assert all(TOKEN not in r.getMessage() for r in caplog.records)


def test_a_missing_token_file_gives_one_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    af.reset_warnings()
    caplog.set_level(logging.DEBUG)
    tokens = af.FileTriggerTokens(tmp_path)
    assert tokens.token_for("candidates") is None
    assert tokens.token_for("candidates") is None
    af.reset_warnings()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "agent_trigger_candidates" in warnings[0]


@pytest.mark.parametrize("bad", [None, "", "short", TOKEN + "\r\nX-Evil: 1", TOKEN + " x", "é" * 30])
def test_bad_tokens_are_refused(bad: str | None) -> None:
    assert af._valid_token(bad) is None


def test_session_url_must_be_https() -> None:
    assert (
        af._session_url({"claude_code_session_url": "https://claude.ai/code/s_1"})
        == "https://claude.ai/code/s_1"
    )
    assert af._session_url({"claude_code_session_url": "http://claude.ai/code/s_1"}) is None
    assert af._session_url({"claude_code_session_url": "https://x/ y"}) is None
    assert af._session_url({"claude_code_session_url": "https://x/" + "a" * 600}) is None
    assert af._session_url({}) is None


@pytest.mark.parametrize(
    ("kind", "origin", "listing_id"),
    [
        ("other", "chat", None),
        ("favorite_research", "robot", 1),
        ("favorite_research", "favorite", None),
        ("candidate_screen", "schedule", 5),
    ],
)
def test_queue_refuses_bad_arguments(kind: str, origin: str, listing_id: int | None) -> None:
    with pytest.raises(ValueError):
        asyncio.run(
            af.queue_agent_job(None, kind, requested_by="t", origin=origin, listing_id=listing_id)  # type: ignore[arg-type]
        )
