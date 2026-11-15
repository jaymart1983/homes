"""Unit tests for the review fixes of scout.ai: the model id of a price row, the parser schema limits
and the output limit of the parser."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from scout.ai import budget
from scout.ai import parser as P

# The Claude API limit for one request: parameters with a union type (anyOf or a type list) in all
# strict schemas (structured outputs documentation, "Schema complexity limits").
UNION_LIMIT = 16


def test_dated_model_id_uses_the_price_row_of_the_model() -> None:
    assert budget.normalize_model("claude-sonnet-5-5-20260915") == "claude-sonnet-5-5"
    assert budget.normalize_model("claude-sonnet-5-20260101") == "claude-sonnet-5"
    assert budget.normalize_model("claude-sonnet-5-5") == "claude-sonnet-5-5"
    # Only a full 8-digit date at the end is a date suffix.
    assert budget.normalize_model("claude-sonnet-5-5-2026") == "claude-sonnet-5-5-2026"
    row, known = budget.price_for("claude-sonnet-5-5-20260915")
    assert known and row == budget.PRICES["claude-sonnet-5-5"]
    cost, known = budget.cost_usd(
        budget.Attempt("claude-sonnet-5-5-20260915", input_tokens=1_000_000, output_tokens=100_000)
    )
    assert known and cost == Decimal("3")
    long_row, known = budget.price_for("claude-haiku-5-5-20260915", 200_000)
    assert known and long_row == budget.HAIKU_LONG


def test_unknown_model_keeps_the_opus_row() -> None:
    for model in ("claude-new-x", "claude-new-x-20260915", ""):
        row, known = budget.price_for(model)
        assert not known and row == budget.PRICES[budget.OPUS_5_5]


def _unions(schema: Any) -> int:
    count = 0
    if isinstance(schema, dict):
        if "anyOf" in schema or isinstance(schema.get("type"), list):
            count += 1
        for value in schema.values():
            count += _unions(value)
    elif isinstance(schema, list):
        for value in schema:
            count += _unions(value)
    return count


def test_tool_schema_is_below_the_union_limit() -> None:
    assert 0 < _unions(P.tool_definition()["input_schema"]) <= UNION_LIMIT


def test_schema_and_output_model_have_the_same_item_fields() -> None:
    assert set(P._ITEM["properties"]) == set(P.ParsedItem.model_fields)


def test_empty_text_field_means_not_set() -> None:
    item = P.ParsedItem.model_validate(
        {
            "action": "note",
            "title": "A title",
            "body": "",
            "field_value": "  ",
            "starts_at": "",
            "ends_at": "",
            "category": "",
            "venue": "",
            "address": "",
            "url": "",
        }
    )
    assert item.title == "A title"
    for name in ("body", "field_value", "starts_at", "ends_at", "category", "venue", "address", "url"):
        assert getattr(item, name) is None, name
    # A null value from an older response still means "not set".
    assert P.ParsedItem.model_validate({"action": "note", "title": None}).title is None
    assert "empty string" in P.system_prompt()


def test_output_limit_has_room_for_the_largest_item_count() -> None:
    assert P.MAX_TOKENS >= 16000
    assert P.build_request("x")["max_tokens"] == P.MAX_TOKENS
    # The estimate of a request with no usage stays far below the parser cap.
    cost, known = budget.cost_usd(budget.estimate_attempt(P.MODEL, 30_000, P.MAX_TOKENS))
    assert known and cost < Decimal("0.25")
