"""Unit tests of the keep job and the keep rules (work package L10b). No database and no network."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from scout.api import photos
from scout.jobs import photo_keep
from scout.jobs.photo_keep import KeepState, Outcome, Pacer, classify, keep_tick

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


@pytest.mark.parametrize(
    "value",
    [
        {"filter_set": True},  # No limit: that is a bulk copy of the band.
        {"filter_set": True, "min_beds": 5, "max_beds": 3},
        {"min_price_usd": 900_000, "max_price_usd": 800_000},
        {"rate_per_second": 6},
        {"rate_per_second": 0},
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
