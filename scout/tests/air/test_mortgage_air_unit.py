"""AiR parts of the mortgage feature: the tools, the photo incentive, the File summary and the prompts."""

from __future__ import annotations

import json
from pathlib import Path

from scout.air import file_summary, research, tools

PROMPTS = Path(research.__file__).resolve().parent / "prompts"
CLOUD = Path(__file__).resolve().parents[3] / "scout-agents" / "prompts" / "air.md"


def test_tools_stay_in_the_limits() -> None:
    names = {m: {t.name for t in tools.tools_for(m)} for m in tools.MODES}
    assert "estimate_payment" in names["main"] and "estimate_payment" in names["research"]
    assert "estimate_payment" not in names["chat"]
    assert "record_listing_incentive" in names["research"]
    assert "record_listing_incentive" not in names["main"] | names["chat"]
    assert not {"estimate_payment", "record_listing_incentive"} & tools.STRICT_TOOLS
    assert all(len(tools.tool_params(m)) <= 20 for m in tools.MODES)


def test_photo_verdict_keeps_an_incentive() -> None:
    assert "incentive" in research.PHOTO_SCHEMA["required"]
    raw = {
        "has_feature": False,
        "kind": "none",
        "confidence": 0.2,
        "photo_indexes": [],
        "note": "",
        "incentive": {
            "found": True,
            "kind": "advertised_rate",
            "schedule": "",
            "rate_pct": 3.49,
            "credit_usd": 0,
            "text": "Rates as low as 3.49%, call for details",
            "photo_index": 22,
        },
    }
    verdict = research.parse_verdict(json.dumps(raw), 20, 5)
    assert verdict is not None and verdict["incentive"]["rate_pct"] == 3.49
    assert verdict["incentive"]["photo_index"] == 22
    none = {**raw, "incentive": {**raw["incentive"], "found": False, "kind": "none"}}
    assert "incentive" not in (research.parse_verdict(json.dumps(none), 0, 5) or {})
    merged = research.merge_verdicts([research.parse_verdict(json.dumps(none), 0, 20), verdict])  # type: ignore[list-item]
    assert merged["incentive"]["kind"] == "advertised_rate"


def test_file_summary_gets_the_financing_lines() -> None:
    text = file_summary.request_text(
        {"title": "T", "body_md": "x"},
        [],
        ["[[listing:5]] 2-1 temporary buydown (photo): year 1 $2,027 a month"],
    )
    assert "<financing>" in text and "year 1 $2,027" in text
    assert "<financing>" not in file_summary.request_text({"title": "T", "body_md": "x"}, [])
    assert "Financing incentives" in file_summary.SYSTEM


def test_prompts_have_the_financing_rule() -> None:
    for name in ("air_system.md", "aif_system.md", "researcher_system.md"):
        text = (PROMPTS / name).read_text(encoding="utf-8")
        assert "Financing incentives" in text and "private" in text, name
    assert "record_listing_incentive" in (PROMPTS / "researcher_system.md").read_text(encoding="utf-8")
    assert "incentive" in (PROMPTS / "photo_review.md").read_text(encoding="utf-8")
    cloud = CLOUD.read_text(encoding="utf-8")
    assert "`incentives`" in cloud and "Financing incentives" in cloud
