"""Unit tests of the File executive summary request (owner, 2026-11-18)."""

from scout.ai import budget
from scout.air import file_summary


def test_request_is_small_sonnet_with_no_tool() -> None:
    req = file_summary.build_request("text")
    assert req["model"] == budget.SONNET_5_5
    assert req["max_tokens"] == file_summary.MAX_TOKENS <= 1000
    assert req["output_config"] == {"effort": "low"}
    assert "tools" not in req


def test_request_text_keeps_the_start_and_the_end_of_a_long_file() -> None:
    body = "A" * 20_000 + "Z" * 20_000
    refs = [{"type": "listing", "id": 7, "label": "1 Main St"}, {"type": "place", "id": 3, "label": "Park"}]
    text = file_summary.request_text({"title": "Big <File>", "body_md": body}, refs)
    assert "&lt;File&gt;" in text and "[[listing:7]] 1 Main St" in text and "Park" not in text
    assert text.count("A") + text.count("Z") <= file_summary.MAX_BODY_CHARS + 10
    assert "[...]" in text and text.rstrip().endswith("</file>")
