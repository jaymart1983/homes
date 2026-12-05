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


# -------------------------------------------------- round 4: false "cap reached" (written first)


def _fetch_result(n_bytes: int) -> dict:
    """A web_fetch result with a base64 PDF of about n_bytes, as the API sends it back in the loop."""
    data = "A" * (n_bytes * 4 // 3)
    return {
        "type": "web_fetch_tool_result",
        "tool_use_id": "srvtoolu_1",
        "content": {
            "type": "web_fetch_result",
            "url": "https://example.org/plat.pdf",
            "content": {
                "type": "document",
                "source": {"type": "base64", "media_type": "application/pdf", "data": data},
            },
        },
    }


def _search_result(n: int) -> dict:
    return {
        "type": "web_search_tool_result",
        "tool_use_id": "srvtoolu_2",
        "content": [
            {
                "type": "web_search_result",
                "url": f"https://example.org/{i}",
                "title": "Daybreak",
                "encrypted_content": "E" * 8000,
            }
            for i in range(n)
        ],
    }


def _loop_request(*blocks: dict) -> dict:
    return {
        "model": budget.OPUS_5_5,
        "max_tokens": 16000,
        "messages": [
            {"role": "user", "content": "research Daybreak"},
            {"role": "assistant", "content": list(blocks)},
        ],
    }


def test_base64_documents_are_not_counted_by_their_bytes() -> None:
    # A 2 MB PDF is about 2.7 million base64 bytes. Bytes / 3 gave 900,000 tokens (about 3.60 USD at Opus).
    request = _loop_request(_fetch_result(2_000_000))
    tokens = spend.estimate_prompt_tokens(request)
    assert spend.DOCUMENT_MIN_TOKENS <= tokens < 150_000
    assert spend.estimate_usd(request) < Decimal("1")


def test_search_results_count_their_encrypted_text_lightly() -> None:
    request = _loop_request(_search_result(10))
    tokens = spend.estimate_prompt_tokens(request)
    # 80,000 bytes of encrypted text: bytes / 3 gave 26,667 tokens.
    assert 5_000 < tokens < 26_000


def test_prompt_estimate_is_capped_at_the_context_window() -> None:
    request = _loop_request(*[{"type": "text", "text": "x" * 1_000_000} for _ in range(6)])
    assert spend.estimate_prompt_tokens(request) == spend.CONTEXT_TOKENS
    # The cost of a full window at Opus 5.5 (4 USD for each million) plus the output.
    assert spend.estimate_usd(request) <= Decimal("4") + Decimal("0.33")


def test_a_counted_prompt_replaces_the_estimate() -> None:
    request = _loop_request(_fetch_result(2_000_000))
    counted = spend.estimate_usd(request, prompt_tokens=30_000)
    output_only = spend.estimate_usd(request, prompt_tokens=0)
    assert counted - output_only == Decimal("0.12")
    assert spend.estimate_usd(request, prompt_tokens=5_000_000) <= Decimal("4") + Decimal("0.33")


def test_big_requests_need_a_count() -> None:
    assert not spend.needs_count(_loop_request(_search_result(1)))
    assert spend.needs_count(_loop_request(*[{"type": "text", "text": "x" * 200_000}]))


def test_count_used_for_a_big_request_and_fallback_on_error() -> None:
    import asyncio

    big = _loop_request(*[{"type": "text", "text": "x" * 300_000}])

    async def counter(request: dict) -> int:
        return 40_000

    async def broken(request: dict) -> int:
        raise RuntimeError("count_tokens failed")

    counted = asyncio.run(spend.request_estimate(big, counter))
    assert counted == spend.estimate_usd(big, prompt_tokens=40_000)
    assert asyncio.run(spend.request_estimate(big, broken)) == spend.estimate_usd(big)
    small = _loop_request(_search_result(1))
    assert asyncio.run(spend.request_estimate(small, broken)) == spend.estimate_usd(small)


def test_a_step_above_the_money_left_does_not_claim_the_monthly_limit() -> None:
    state = _spend("1.32", cap="25")
    exc = spend.CapReached(state, Decimal("30.10"))
    assert not state.paused
    assert exc.text == "This step needs about $30.10, and $23.68 is left this month."
    assert "monthly limit" not in exc.text and "monthly limit" not in str(exc)
    assert spend.run_stop_text(exc) == (
        "This research step stopped: its cost estimate (about $30.10) was above the money left ($23.68)."
        " Ask again to retry."
    )


def test_the_real_cap_keeps_the_monthly_limit_text() -> None:
    exc = spend.CapReached(_spend("25", cap="25"), Decimal("0.10"))
    assert exc.text == "AiR reached the monthly limit of $25. It works again on December 1, 2026."
    assert spend.run_stop_text(exc) == exc.text


def test_live_spend_line_for_the_model() -> None:
    assert spend.live_line(_spend("1.33", reserved="0.20", cap="25")) == (
        "Spend this month: $1.33 of $25. Left: $23.47. Resets on December 1, 2026."
    )
    assert spend.live_line(_spend("25", cap="25")).endswith("The monthly limit is reached.")
