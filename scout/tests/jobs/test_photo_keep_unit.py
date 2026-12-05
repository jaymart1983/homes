"""Unit tests of the keep job and the keep rules (work package L10b). No database and no network."""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from scout.api import photos
from scout.jobs import photo_keep
from scout.jobs.photo_keep import (
    KeepItem,
    KeepState,
    Outcome,
    Pacer,
    TickReport,
    classify,
    keep_tick,
    send_items,
)

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = json.loads((ROOT / "contracts" / "img-proxy-signing.json").read_text(encoding="utf-8"))
KEY = bytes.fromhex(CONTRACT["test_hmac_hex"])
MIGRATION = ROOT / "db" / "migrations" / "0110_l10b_photo_keep.sql"


# Worker answers -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "headers", "expected"),
    [
        (200, {"X-Scout-Kept": "stored", "X-Scout-Cache": "miss"}, Outcome("kept")),
        (200, {"x-scout-kept": "exists", "x-scout-cache": "r2"}, Outcome("kept")),
        (200, {"X-Scout-Kept": "failed", "X-Scout-Cache": "miss"}, Outcome("failed")),
        (200, {"X-Scout-Cache": "miss"}, Outcome("failed")),
        (200, {"X-Scout-Kept": "no_bucket"}, Outcome(None, stop="no_bucket")),
        (404, {"X-Scout-Kept": "none", "X-Scout-Cache": "miss"}, Outcome("missing")),
        (410, {"X-Scout-Kept": "none", "X-Scout-Cache": "hit"}, Outcome("missing")),
        (403, {"X-Scout-Kept": "none", "X-Scout-Cache": "miss"}, Outcome("missing", slow=True)),
        (403, {}, Outcome(None, stop="refused")),
        (502, {"X-Scout-Cache": "miss", "X-Scout-Origin": "429"}, Outcome("failed", slow=True)),
        (502, {"X-Scout-Cache": "miss", "X-Scout-Origin": "500"}, Outcome("failed")),
        (429, {}, Outcome("failed", slow=True)),
        (500, {}, Outcome("failed")),
    ],
)
def test_classify(status: int, headers: dict[str, str], expected: Outcome) -> None:
    assert classify(status, headers) == expected


def test_breaker_answer_pauses_for_retry_after_up_to_1_hour() -> None:
    paused = {"X-Scout-Origin": "paused", "X-Scout-Cache": "miss"}
    expected = Outcome(None, pause_s=120.0, stop="breaker_open")
    assert classify(503, {**paused, "Retry-After": "120"}) == expected
    assert classify(503, {**paused, "Retry-After": "99999"}).pause_s == 3600.0
    assert classify(503, {**paused, "Retry-After": "soon"}).pause_s == 3600.0
    # A 503 without the breaker header is a plain failure.
    assert classify(503, {}) == Outcome("failed")


# Pace -----------------------------------------------------------------------------------------------


def test_pacer_halves_on_each_block_and_recovers_slowly() -> None:
    pacer = Pacer()
    pacer.set_max(1.0)
    assert pacer.interval() == 1.0
    pacer.slow_down()
    assert pacer.rate == 0.5
    pacer.slow_down()
    assert pacer.rate == 0.25
    for _ in range(photo_keep.RECOVER_AFTER - 1):
        pacer.success()
    assert pacer.rate == 0.25
    pacer.success()
    assert pacer.rate == 0.5
    for _ in range(20):
        pacer.slow_down()
    assert pacer.rate == photo_keep.MIN_RATE


def test_pacer_never_goes_above_the_setting_or_the_code_ceiling() -> None:
    pacer = Pacer()
    pacer.set_max(50.0)
    assert pacer.max_rate == photos.MAX_KEEP_RATE == 5.0
    for _ in range(10 * photo_keep.RECOVER_AFTER):
        pacer.success()
    assert pacer.rate <= 5.0
    pacer.set_max(1.0)
    assert pacer.rate == 1.0


# Setting photos.keep --------------------------------------------------------------------------------


def _migration_value() -> dict:
    match = re.search(r"'(\{\"filter_set\".*?\})'::jsonb", MIGRATION.read_text(encoding="utf-8"))
    assert match, "The migration has no photos.keep value."
    return json.loads(match.group(1))


def test_owner_value_of_the_migration_is_valid() -> None:
    value = photos.KeepSettings.model_validate(_migration_value())
    assert value.filter_set is True
    assert (value.min_price_usd, value.max_price_usd) == (600_000, 1_000_000)
    assert (value.min_beds, value.max_beds) == (3, 6)
    assert (value.min_sqft, value.max_sqft) == (2500, 4000)
    assert value.filter_sizes == ("l",)
    assert value.rate_per_second == 1.0


def test_default_setting_keeps_no_filter_set() -> None:
    assert photos.KeepSettings().filter_set is False


def test_default_pace_is_2_each_second_with_3_workers() -> None:
    value = photos.KeepSettings()
    assert value.rate_per_second == photos.DEFAULT_KEEP_RATE == 2.0
    assert value.concurrency == photos.DEFAULT_KEEP_CONCURRENCY == 3
    assert photos.KeepSettings.model_validate({"concurrency": 6}).concurrency == photos.MAX_KEEP_CONCURRENCY


@pytest.mark.parametrize(
    "value",
    [
        {"filter_set": True},  # No limit: that is a bulk copy of the band.
        {"filter_set": True, "min_beds": 5, "max_beds": 3},
        {"min_price_usd": 900_000, "max_price_usd": 800_000},
        {"rate_per_second": 6},
        {"rate_per_second": 0},
        {"concurrency": 0},
        {"concurrency": 7},
        {"concurrency": 2.5},
        {"filter_sizes": []},
        {"filter_sizes": ["l", "l"]},
        {"filter_sizes": ["xl"]},
        {"min_sqft": 1.5},
        {"price_band": [1, 2]},
    ],
)
def test_bad_settings_are_refused(value: dict) -> None:
    with pytest.raises(ValidationError):
        photos.KeepSettings.model_validate(value)


def test_keep_sizes() -> None:
    settings = photos.KeepSettings.model_validate(_migration_value())
    assert photos.keep_sizes("favorite", settings) == ("m", "l")
    assert photos.keep_sizes("candidate", None) == ("m", "l")
    assert photos.keep_sizes("filter_set", settings) == ("l",)
    assert photos.keep_sizes("filter_set", None) == ()
    assert photos.keep_sizes(None, settings) == ()


# Signing --------------------------------------------------------------------------------------------


def test_keep_url_matches_the_contract_vector() -> None:
    vector = next(v for v in CONTRACT["vectors"] if v["purpose"] == "keep")
    url = photos.proxy_url(
        KEY, vector["size"], CONTRACT["source_origin"] + vector["path"], vector["expiry"], purpose="keep"
    )
    assert url == (
        f"{CONTRACT['proxy_origin']}/r/{vector['size']}{vector['path']}"
        f"?e={vector['expiry']}&s={vector['signature']}"
    )
    view = photos.proxy_url(KEY, vector["size"], CONTRACT["source_origin"] + vector["path"], vector["expiry"])
    assert view is not None and view != url


def test_proxy_url_refuses_other_purposes() -> None:
    source = "https://ssl.cdn-redfin.com/photo/48/bigphoto/123/12345678_0_1.jpg"
    assert photos.proxy_url(KEY, "l", source, 1767312000, purpose="admin") is None
    assert photos.proxy_url(KEY, "l", source, 1767312000, purpose="other") is None


def test_sign_url_command_signs_keep_urls(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    import base64

    monkeypatch.setenv("SCOUT_IMG_PROXY_KEY", base64.b64encode(KEY).decode())
    monkeypatch.delenv("SCOUT_IMG_PROXY_ORIGIN", raising=False)
    source = "https://ssl.cdn-redfin.com/photo/48/bigphoto/123/12345678_0_1.jpg"
    assert photos.main(["sign-url", "--purpose", "keep", "--size", "l", "--source-url", source]) == 0
    url = capsys.readouterr().out.strip()
    e = int(re.search(r"e=(\d+)", url).group(1))  # type: ignore[union-attr]
    path = "/photo/48/bigphoto/123/12345678_0_1.jpg"
    assert url.endswith(f"&s={photos.url_signature(KEY, 'keep', 'l', path, e)}")


# Tick guards that need no database ------------------------------------------------------------------


def test_tick_without_egress_or_key_sends_nothing() -> None:
    state = KeepState()
    no_egress = asyncio.run(keep_tick(None, None, state=state))  # type: ignore[arg-type]
    assert no_egress.stopped == "no_egress" and no_egress.requests == 0
    no_key = asyncio.run(
        keep_tick(None, object(), state=state, config=photos.ProxyConfig(key=None))  # type: ignore[arg-type]
    )
    assert no_key.stopped == "no_key" and no_key.requests == 0


def test_tick_during_a_pause_reads_no_database() -> None:
    from datetime import UTC, datetime, timedelta

    state = KeepState(paused_until=datetime.now(UTC) + timedelta(minutes=30))
    report = asyncio.run(
        keep_tick(None, object(), state=state, config=photos.ProxyConfig(key=KEY))  # type: ignore[arg-type]
    )
    assert report.stopped == "paused"
    assert report.paused_until == state.paused_until


def test_each_contract_result_value_has_a_meaning() -> None:
    values = CONTRACT["keep"]["result_values"]
    assert values == ["stored", "exists", "none", "failed", "no_bucket"]
    meanings = {v: classify(200, {"X-Scout-Kept": v, "X-Scout-Cache": "miss"}) for v in values}
    assert meanings["stored"].state == meanings["exists"].state == "kept"
    assert meanings["failed"].state == meanings["none"].state == "failed"
    assert meanings["no_bucket"].stop == "no_bucket"


# Shared pace and workers (fake egress, no network, no database) -------------------------------------

SOURCE = "https://ssl.cdn-redfin.com/photo/48/bigphoto/123/1234567_{n}_1.jpg"
STORED = {"X-Scout-Kept": "stored", "X-Scout-Cache": "miss"}
BREAKER = {"X-Scout-Origin": "paused", "X-Scout-Cache": "miss", "Retry-After": "120"}


def _items(count: int) -> list[KeepItem]:
    return [KeepItem(1, n, "l", SOURCE.format(n=n), "filter_set") for n in range(count)]


class FakeEgress:
    """Plays the photo Worker. answer(index) gives (status, headers, delay_s) for the call with this index."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.starts: list[float] = []
        self.ends: dict[int, float] = {}
        self.paths: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def request(self, method: str, url: str, *, provider_key: str, run_id: int | None) -> Any:
        assert method == "HEAD" and provider_key == photo_keep.PROVIDER_KEY and run_id is None
        index = len(self.starts)
        self.starts.append(time.monotonic())
        self.paths.append(url.split("?")[0])
        status, headers, delay = self.answer(index)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(delay)
        finally:
            self.in_flight -= 1
        self.ends[index] = time.monotonic()
        return SimpleNamespace(status_code=status, headers=headers)


def _send(
    items: list[KeepItem],
    egress: FakeEgress,
    state: KeepState,
    concurrency: int,
    stop: asyncio.Event | None = None,
) -> tuple[TickReport, list[tuple[int, str]]]:
    recorded: list[tuple[int, str]] = []

    async def record(item: KeepItem, result: str, _status: int | None) -> None:
        recorded.append((item.seq, result))

    async def main() -> TickReport:
        report = TickReport()
        await send_items(
            items,
            egress,  # type: ignore[arg-type]
            photos.ProxyConfig(key=KEY),
            state,
            report,
            record_fn=record,
            concurrency=concurrency,
            rand=lambda: 0.0,
            stop=stop,
        )
        return report

    return asyncio.run(main()), recorded


def test_pacer_reserves_one_shared_start_time_for_each_request() -> None:
    pacer = Pacer(max_rate=2.0, rate=2.0)
    # Three workers ask at the same time. The pacer gives one start each 0.5 s, not three at once.
    assert [pacer.reserve(10.0, 0.0) for _ in range(3)] == [10.0, 10.5, 11.0]
    # A late request starts at once.
    assert pacer.reserve(20.0, 0.0) == 20.0
    # The random extra wait adds up to 25 percent of the interval.
    assert pacer.reserve(20.0, 1.0) == 20.5
    assert pacer.reserve(20.0, 0.0) == 20.5 + 0.5 * 1.25
    # A halving doubles the interval for each later start of each worker.
    pacer = Pacer(max_rate=2.0, rate=2.0)
    pacer.reserve(0.0, 0.0)
    pacer.slow_down(0.0)
    assert pacer.rate == 1.0
    assert [pacer.reserve(0.0, 0.0) for _ in range(2)] == [1.0, 2.0]


def test_workers_share_one_rate_and_never_exceed_the_concurrency() -> None:
    state = KeepState(pacer=Pacer(max_rate=20.0, rate=20.0))
    egress = FakeEgress(lambda _i: (200, STORED, 0.12))
    report, recorded = _send(_items(9), egress, state, concurrency=3)
    assert report.requests == report.kept == 9 and report.stopped is None
    assert sorted(recorded) == [(n, "kept") for n in range(9)]
    # Three requests overlap, never four.
    assert egress.max_in_flight == 3
    # The rate is the total of all workers: the starts are 1/20 s apart, not 3/20 s.
    gaps = [b - a for a, b in zip(egress.starts, egress.starts[1:], strict=False)]
    assert min(gaps) >= 0.045, gaps
    # The starts follow the order of the list (favorites first).
    assert [p.rsplit("_", 2)[-2] for p in egress.paths] == [str(n) for n in range(9)]


def test_a_429_halves_the_shared_rate_for_all_workers() -> None:
    state = KeepState(pacer=Pacer(max_rate=20.0, rate=20.0))
    egress = FakeEgress(lambda i: (429, {}, 0.01) if i == 0 else (200, STORED, 0.01))
    report, _ = _send(_items(5), egress, state, concurrency=2)
    assert report.failed == 1 and report.kept == 4
    assert state.pacer.rate == 10.0
    # After the 429 answer, the workers start one request each 0.1 s (the new interval). The first later
    # start had its time before the answer (0.05 s).
    later = [t for t in egress.starts if t > egress.ends[0]]
    gaps = [b - a for a, b in zip(later, later[1:], strict=False)]
    assert len(later) == 4 and min(gaps[1:]) >= 0.09, gaps


def test_the_breaker_answer_stops_each_worker_and_keeps_the_rest_for_later() -> None:
    state = KeepState(pacer=Pacer(max_rate=20.0, rate=20.0))
    egress = FakeEgress(lambda i: (503, BREAKER, 0.01) if i == 1 else (200, STORED, 0.08))
    report, recorded = _send(_items(8), egress, state, concurrency=3)
    assert report.stopped == "breaker_open"
    assert state.paused_until is not None
    assert timedelta(seconds=110) < state.paused_until - datetime.now(UTC) <= timedelta(seconds=120)
    # No request starts after the breaker answer. A request in flight ends and keeps its photo.
    assert all(start <= egress.ends[1] for start in egress.starts)
    assert report.requests == len(egress.starts) == 2
    # The breaker answer writes no row. Photos 1 to 7 get no row, so the next pass starts at photo 1.
    assert recorded == [(0, "kept")]


def test_a_pass_with_a_stop_signal_sends_nothing_more() -> None:
    state = KeepState(pacer=Pacer(max_rate=20.0, rate=20.0))
    egress = FakeEgress(lambda _i: (200, STORED, 0.01))

    async def main() -> TickReport:
        stop = asyncio.Event()
        stop.set()
        report = TickReport()

        async def record(*_args: Any) -> None:
            return None

        await send_items(
            _items(4),
            egress,  # type: ignore[arg-type]
            photos.ProxyConfig(key=KEY),
            state,
            report,
            record_fn=record,
            concurrency=3,
            stop=stop,
        )
        return report

    assert asyncio.run(main()).requests == 0 and egress.starts == []


# Long-running loop ----------------------------------------------------------------------------------


def test_next_wait_after_a_pass() -> None:
    now = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    # A full batch: the next pass starts at once. The rest of the list is still due.
    assert photo_keep.next_wait(TickReport(batch_full=True), now, 60.0) == 0.0
    # Nothing more to do, or a switch is off: wait the idle time.
    assert photo_keep.next_wait(TickReport(), now, 60.0) == 60.0
    assert photo_keep.next_wait(TickReport(stopped="GlobalPauseOn", batch_full=True), now, 60.0) == 60.0
    assert photo_keep.next_wait(None, now, 60.0) == 60.0
    # The breaker pause: wait until the pause ends.
    paused = TickReport(stopped="breaker_open", paused_until=now + timedelta(minutes=30), batch_full=True)
    assert photo_keep.next_wait(paused, now, 60.0) == 1800.0


def test_the_loop_runs_passes_until_the_stop_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    async def main() -> None:
        stop = asyncio.Event()

        async def fake_tick(_pool: Any, _egress: Any, **kwargs: Any) -> TickReport:
            assert kwargs["stop"] is stop
            calls.append(len(calls))
            if len(calls) == 1:
                return TickReport(batch_full=True)
            if len(calls) == 2:
                raise RuntimeError("The test database is gone.")
            stop.set()
            return TickReport()

        monkeypatch.setattr(photo_keep, "keep_tick", fake_tick)
        await asyncio.wait_for(photo_keep.keep_loop(None, None, stop=stop, idle_s=0.05), 5.0)  # type: ignore[arg-type]

    asyncio.run(main())
    # Pass 2 failed. The loop logged the error, waited the idle time and ran pass 3.
    assert calls == [0, 1, 2]
