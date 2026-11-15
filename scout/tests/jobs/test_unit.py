"""Unit tests of the worker base that need no database (work package W-01)."""

from __future__ import annotations

import os
import time
from datetime import timedelta
from pathlib import Path

import pytest

from scout.ingest import provider_state as ps
from scout.ingest.connector import Candidate, RawItem
from scout.ingest.gate import _retry_after_seconds
from scout.ingest.raw_store import content_hash
from scout.ingest.registry import UnknownConnectorError, get_connector, register_connector
from scout.jobs import health
from scout.jobs.config import WorkerConfigError, load_worker_settings
from scout.jobs.heartbeat import HEARTBEAT_INTERVAL_S
from tests.jobs import fakes


def test_heartbeat_interval_is_one_minute() -> None:
    assert HEARTBEAT_INTERVAL_S == 60.0
    assert health.MAX_AGE_S == 180.0


def test_hash_ignores_key_order_and_uses_hash_basis() -> None:
    a = RawItem("1", payload={"a": 1, "b": [1, 2]})
    b = RawItem("1", payload={"b": [1, 2], "a": 1})
    assert content_hash(a) == content_hash(b)
    assert content_hash(a) != content_hash(RawItem("1", payload={"a": 2, "b": [1, 2]}))
    # A day count that changes each day does not change the hash when hash_basis leaves it out.
    day1 = RawItem("1", payload={"price": 5, "days": 3}, hash_basis={"price": 5})
    day2 = RawItem("1", payload={"price": 5, "days": 4}, hash_basis={"price": 5})
    assert content_hash(day1) == content_hash(day2)
    assert content_hash(RawItem("1", payload_text="x")) != content_hash(RawItem("1", payload="x"))


def test_raw_item_and_candidate_validation() -> None:
    with pytest.raises(ValueError):
        RawItem("", payload={})
    with pytest.raises(ValueError):
        RawItem("1")
    with pytest.raises(ValueError):
        Candidate("unknown_type")


def test_pause_value_fails_closed() -> None:
    assert ps._pause_value_is_off(False)
    assert ps._pause_value_is_off({"paused": False})
    for value in (True, None, "false", 0, {"paused": "no"}, {}, []):
        assert not ps._pause_value_is_off(value), value


def test_pause_length() -> None:
    assert ps._pause_length(None) == timedelta(hours=1)
    assert ps._pause_length(30) == timedelta(hours=1)
    assert ps._pause_length(7200) == timedelta(hours=2)
    assert ps._pause_length(10**9) == ps.MAX_BLOCK_PAUSE
    assert _retry_after_seconds({"Retry-After": "120"}) == 120.0
    assert _retry_after_seconds({"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}) is None
    assert _retry_after_seconds({}) is None


@pytest.mark.parametrize("value", ["inf", "Infinity", "-inf", "nan", "NaN"])
def test_retry_after_ignores_a_value_that_is_not_finite(value: str) -> None:
    """A bad header must not stop the block rule. The gate ignores it and uses the design pause."""
    assert _retry_after_seconds({"Retry-After": value}) is None
    assert ps._pause_length(_retry_after_seconds({"Retry-After": value})) == ps.BLOCK_PAUSE


@pytest.mark.parametrize(
    ("value", "pause"),
    [
        ("-5", ps.BLOCK_PAUSE),
        ("0", ps.BLOCK_PAUSE),
        ("1e14", ps.MAX_BLOCK_PAUSE),
        ("1e308", ps.MAX_BLOCK_PAUSE),
        (" 7200 ", timedelta(hours=2)),
    ],
)
def test_retry_after_gives_a_pause_in_the_limits(value: str, pause: timedelta) -> None:
    """A very large Retry-After value gives the upper limit. timedelta() must not raise OverflowError."""
    assert ps._pause_length(_retry_after_seconds({"Retry-After": value})) == pause


@pytest.mark.parametrize("seconds", [float("inf"), float("nan"), -5.0, 1e14, 1e308])
def test_pause_length_accepts_each_float(seconds: float) -> None:
    """record_block() calls _pause_length() before it writes. A bad value must not raise."""
    assert ps.BLOCK_PAUSE <= ps._pause_length(seconds) <= ps.MAX_BLOCK_PAUSE


def test_worker_settings(tmp_path: Path) -> None:
    with pytest.raises(WorkerConfigError) as exc:
        load_worker_settings({})
    assert "SCOUT_DB_WORKER_PASSWORD" in str(exc.value)
    secret = tmp_path / "pw"
    secret.write_text("file-secret-value\n")
    settings = load_worker_settings({"SCOUT_DB_WORKER_PASSWORD_FILE": str(secret)})
    assert settings.db_password == "file-secret-value"
    assert settings.db_user == "scout_worker" and settings.db_host == "db" and settings.db_port == 5432
    assert "file-secret-value" not in repr(settings)
    with pytest.raises(WorkerConfigError) as exc:
        load_worker_settings({"SCOUT_DB_WORKER_PASSWORD": "x", "SCOUT_DB_PORT": "abc"})
    assert "abc" not in str(exc.value)


def test_health_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    alive = tmp_path / "alive"
    monkeypatch.setenv("SCOUT_WORKER_ALIVE_FILE", str(alive))
    assert health.check()[0] is False
    alive.touch()
    assert health.check()[0] is True
    old = time.time() - 181
    os.utime(alive, (old, old))
    healthy, message = health.check()
    assert healthy is False and "181" in message
    assert health.main() == 1


def test_connector_registry() -> None:
    assert isinstance(get_connector("w01-pages"), fakes.PageConnector)
    with pytest.raises(UnknownConnectorError):
        get_connector("no-such-connector")

    class Bad(fakes.PageConnector):
        key = "w01-bad-queue"
        queue = "fast"

    with pytest.raises(ValueError, match="unknown queue"):
        register_connector(Bad)
