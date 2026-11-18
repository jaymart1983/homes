"""Money guard of AiR: the pure parts of scout.air.spend (AIR-PLAN S3, written first).

The database parts (the cap at 100 USD, reservations, the lock, settle, the cycle) are in
tests/app/test_air_spend_db.py.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from scout.ai import budget
from scout.air import spend


def _spend(spent: str, reserved: str = "0", cap: str = "100") -> spend.Spend:
    return spend.Spend(Decimal(cap), Decimal(spent), Decimal(reserved), date(2026, 11, 1), date(2026, 12, 1))


def test_cap_blocks_at_the_cap() -> None:
    assert _spend("99.98").allows(Decimal("0.02"))
    assert not _spend("99.98").allows(Decimal("0.03"))
    assert _spend("100").paused
    assert not _spend("99.99").paused


def test_reservations_count() -> None:
    state = _spend("90", reserved="9.99")
    assert not state.paused
    assert state.allows(Decimal("0.01"))
    assert not state.allows(Decimal("0.02"))
    assert state.left_usd == Decimal("0.01")
    assert _spend("90", reserved="10").paused


def test_cap_text_names_the_limit_and_the_reset_day() -> None:
    assert (
        spend.cap_text(_spend("100"))
        == "AiR reached the monthly limit of $100. It works again on December 1, 2026."
    )
    assert spend.money(Decimal("12.5")) == "$12.50"


def test_as_json_shape() -> None:
    out = _spend("12.345", reserved="0.5").as_json()
    assert set(out) == {"cap_usd", "spent_usd", "reserved_usd", "period_start", "resets_on", "paused"}
    assert out["spent_usd"] == 12.35
    assert out["resets_on"] == "2026-12-01"
    assert out["paused"] is False


def test_estimate_counts_the_full_output() -> None:
    request = {
        "model": budget.SONNET_5_5,
        "max_tokens": 4000,
        "messages": [{"role": "user", "content": "hi"}],
    }
    est = spend.estimate_usd(request)
    # 4000 output tokens at 10 USD for each million is 0.04 USD. The prompt adds a little.
    assert Decimal("0.04") < est < Decimal("0.05")


def test_estimate_counts_images_and_web_searches() -> None:
    image = {"type": "image", "source": {"type": "url", "url": "https://img.example/r/m/photo/1.jpg"}}
    base = {
        "model": budget.OPUS_5_5,
        "max_tokens": 0,
        "messages": [{"role": "user", "content": [image] * 10}],
    }
    with_images = spend.estimate_usd(base)
    assert with_images >= Decimal(10 * spend.IMAGE_TOKENS * 4) / Decimal(1_000_000)
    web = dict(base, tools=[{"type": "web_search_20260209", "name": "web_search", "max_uses": 5}])
    assert spend.estimate_usd(web) - with_images >= Decimal("0.05")


def test_unknown_model_is_priced_at_opus() -> None:
    known = spend.estimate_usd({"model": budget.OPUS_5_5, "max_tokens": 1000, "messages": []})
    unknown = spend.estimate_usd({"model": "claude-new-9", "max_tokens": 1000, "messages": []})
    assert unknown == known


def test_web_searches_from_usage() -> None:
    assert spend.web_searches({"server_tool_use": {"web_search_requests": 3}}) == 3
    assert spend.web_searches(SimpleNamespace(server_tool_use=SimpleNamespace(web_search_requests=2))) == 2
    assert spend.web_searches({"input_tokens": 5}) == 0
    assert spend.web_searches({"server_tool_use": {"web_search_requests": "x"}}) == 0


def test_cycle_rollover() -> None:
    assert budget.cycle_start(date(2026, 11, 30), 1) == date(2026, 11, 1)
    assert budget.next_cycle_start(date(2026, 11, 1)) == date(2026, 12, 1)
    assert budget.next_cycle_start(date(2026, 12, 1)) == date(2027, 1, 1)


def test_air_features_are_known_to_the_budget() -> None:
    assert set(spend.FEATURES) <= budget.FEATURES
