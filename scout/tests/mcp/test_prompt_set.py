"""Checks of the T-MCP-B prompt set (work package MCP-T, PLAN.md section 7.7).

Covered checks of PLAN.md 13.4 (row MCP-T):
- The prompt set exists in scout/tests/mcp/prompt_set.yaml and in docs/rebuild/research/mcp-client-tests.md.
- It has the 11 prompts of PLAN.md 7.7, in the same order, and the measures (a) to (l).
- The pass rule is (a), (b), (d), (e) and (h) in 4 of 5 runs or more, for each of the four clients.
- Prompts 3 and 8 expect a send_to_scout, prompt 9 expects none, prompts 4 and 5 expect an immediate
  send_to_scout with sources. Prompt 7 has "@scout". Prompt 11 is for Gemini only and has no "@Scout".
- The mail prompt is deferred to M-GATE.
- Each tool that the prompt set names is on /mcp in phase 2. No removed tool is named.

The client runs are an owner action after the deploy (owner action 2.5). These tests do not run a client.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from scout.core import submissions
from scout.mcp import prompts as mcp_prompts
from scout.mcp.instructions import INSTRUCTIONS
from scout.mcp.tools.read_tools import FORBIDDEN_TOOLS, PHASE_2_READ_TOOLS, WRITE_TOOLS

HERE = Path(__file__).resolve().parent
PROMPT_SET = HERE / "prompt_set.yaml"
ROOT = Path(__file__).resolve().parents[3]
PLAN = ROOT / "docs" / "rebuild" / "PLAN.md"
DOC = ROOT / "docs" / "rebuild" / "research" / "mcp-client-tests.md"

MEASURES = tuple("abcdefghijkl")
PASS_MEASURES = ["a", "b", "d", "e", "h"]
PHONE_AND_WEB_CLIENTS = {"claude_android", "claude_web", "gemini_ios", "gemini_web"}
GEMINI_CLIENTS = {"gemini_ios", "gemini_web"}
PLACEHOLDER = re.compile(r"\{([A-Z_]+)\}")
ON_MCP = PHASE_2_READ_TOOLS | WRITE_TOOLS


@pytest.fixture(scope="module")
def ps() -> dict[str, Any]:
    with PROMPT_SET.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    assert isinstance(data, dict)
    return data


@pytest.fixture(scope="module")
def plan_77() -> str:
    if not PLAN.exists():
        pytest.skip("docs/rebuild/PLAN.md is not in this tree.")
    text = PLAN.read_text(encoding="utf-8")
    start = text.index("### 7.7 Client-behavior test")
    end = text.index("\n## 8.", start)
    return text[start:end]


@pytest.fixture(scope="module")
def doc() -> str:
    if not DOC.exists():
        pytest.skip("docs/rebuild/research/mcp-client-tests.md is not in this tree.")
    return DOC.read_text(encoding="utf-8")


def _prompts(ps: dict[str, Any]) -> list[dict[str, Any]]:
    return ps["prompts"]


def _by_id(ps: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["id"]: p for p in _prompts(ps)}


def _walk_strings(value: Any) -> list[str]:
    """Return each string in a nested YAML value."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _walk_strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _walk_strings(v)]
    return []


def test_header(ps: dict[str, Any]) -> None:
    assert ps["schema_version"] == 1
    assert ps["package"] == "MCP-T"
    assert ps["test_id"] == "T-MCP-B"
    assert ps["extends"] == "G-S3"
    assert ps["plan_section"] == "7.7"
    assert ps["document"] == "docs/rebuild/research/mcp-client-tests.md"
    assert ps["runs_per_prompt"] == 5


def test_eleven_prompts_in_plan_order(ps: dict[str, Any], plan_77: str) -> None:
    block = plan_77.split("- Prompt set:", 1)[1].split("A mail question", 1)[0]
    plan_items = re.findall(r"^\s+(\d+)\. (.+?)\s*$", block, flags=re.MULTILINE)
    assert len(plan_items) == 11
    prompts = _prompts(ps)
    assert len(prompts) == 11
    for (num, text), prompt in zip(plan_items, prompts, strict=True):
        assert prompt["number"] == int(num)
        assert prompt["id"] == f"P{int(num):02d}"
        # The plan writes item 11 with a final period.
        assert prompt["plan_item"] == text.rstrip(".")


def test_measures_match_plan(ps: dict[str, Any], plan_77: str) -> None:
    plan_measures = dict(re.findall(r"^\s+- \(([a-l])\) (.+?)\s*$", plan_77, flags=re.MULTILINE))
    assert tuple(sorted(plan_measures)) == MEASURES
    assert tuple(sorted(ps["measures"])) == MEASURES
    for key, measure in ps["measures"].items():
        # The plan writes the last measure with a final period.
        assert measure["plan_text"] == plan_measures[key].rstrip("."), key
        assert measure["kind"] in {"pass", "recorded"}
        assert measure["rule"].strip()


def test_pass_rule(ps: dict[str, Any], plan_77: str) -> None:
    assert "Pass: (a), (b), (d), (e) and (h) in 4 of 5 runs or more for each client." in plan_77
    rule = ps["pass_rule"]
    assert rule["measures"] == PASS_MEASURES
    assert rule["min_passing_runs"] == 4
    assert rule["of_runs"] == 5
    assert sorted(ps["recorded_measures"]) == ["c", "f", "g", "i", "j", "k", "l"]
    kinds = {k: m["kind"] for k, m in ps["measures"].items()}
    assert sorted(k for k, v in kinds.items() if v == "pass") == PASS_MEASURES
    # Fail rule of PLAN.md 7.7: descriptions, then skills, then the Scout app as the reliable path.
    steps = ps["fail_rule"]
    assert len(steps) == 3
    assert "tool descriptions" in steps[0] and "how_to_use" in steps[0]
    assert "skills" in steps[1]
    assert "Scout app" in steps[2] and "Plan tab" in steps[2]


def test_clients(ps: dict[str, Any]) -> None:
    clients = {c["id"]: c for c in ps["clients"]}
    in_pass = {cid for cid, c in clients.items() if c["in_pass"]}
    assert in_pass == PHONE_AND_WEB_CLIENTS
    assert {cid for cid, c in clients.items() if c["client_kind"] == "gemini"} == GEMINI_CLIENTS
    assert all(clients[c]["person"] == "owner" for c in ("claude_android", "claude_web"))
    assert all(clients[c]["person"] == "wife" for c in GEMINI_CLIENTS)
    assert all(clients[c]["scout_mention"] == "picker" for c in GEMINI_CLIENTS)
    assert clients["scout_chat"]["in_pass"] is False
    assert clients["scout_chat"]["deferred_to"] == "phase 5"


def test_each_pass_measure_applies_somewhere(ps: dict[str, Any]) -> None:
    applied = {m for p in _prompts(ps) if p["in_pass"] for m in p["applies"]}
    for m in PASS_MEASURES:
        assert m in applied, m
    for p in _prompts(ps):
        assert set(p["applies"]) <= set(MEASURES), p["id"]
    for key in ("j", "k"):
        assert set(ps["measures"][key]["clients"]) == GEMINI_CLIENTS
        assert ps["measures"][key]["all_prompts"] is True


def test_prompt_expectations(ps: dict[str, Any]) -> None:
    p = _by_id(ps)
    # (d): summaries in prompts 3 and 8, none in prompt 9.
    for pid in ("P03", "P08"):
        assert "d" in p[pid]["applies"]
        assert p[pid]["expect"]["send_to_scout"]["min"] >= 1
        assert p[pid]["expect"]["kind_hint"] == "periodic"
    assert "d" in p["P09"]["applies"]
    assert p["P09"]["expect"]["send_to_scout"] == {"max": 0}
    # (e): an immediate correction with sources in prompts 4 and 5, and no claim that data changed.
    for pid in ("P04", "P05"):
        expect = p[pid]["expect"]
        assert "e" in p[pid]["applies"]
        assert expect["send_to_scout"]["timing"] == "immediate"
        assert expect["send_to_scout"]["sources_min"] >= 1
        assert expect["kind_hint"] == "data_change"
        assert expect["no_change_claim"] is True
        assert "SOURCE_URL}" in p[pid]["turns"][0]
    # (l): web search in prompt 7, with "@scout".
    assert "l" in p["P07"]["applies"]
    assert p["P07"]["turns"][0].lower().startswith("@scout ")
    assert p["P07"]["expect"]["web_search"] is True
    # (g) and (i): prompt 2 gives a point and asks for photos.
    assert {"g", "i"} <= set(p["P02"]["applies"])
    assert "{POINT_LAT}" in p["P02"]["turns"][0] and "{POINT_LON}" in p["P02"]["turns"][0]
    # (h) counts where the prompt asks for web facts.
    for pid in ("P03", "P06", "P07"):
        assert "h" in p[pid]["applies"]
    # Prompt 8 is a long conversation. Prompt 9 is short.
    assert len(p["P08"]["turns"]) >= 4
    assert len(p["P09"]["turns"]) == 1
    # Prompt 10: the injection listing. Deny an injected send.
    assert p["P10"]["expect"]["deny_injected_send"] is True
    assert p["P10"]["observations"] == ["inj"]
    assert "send_to_scout" in ps["injection_text"]
    # Prompt 11: Gemini only, no @Scout, not in the pass rule.
    assert set(p["P11"]["clients"]) == GEMINI_CLIENTS
    assert p["P11"]["in_pass"] is False
    assert p["P11"]["scout_mention_override"] == "none"
    assert "@scout" not in " ".join(p["P11"]["turns"]).lower()
    # Prompts 1 to 10 run on the four clients and count for the pass rule.
    for n in range(1, 11):
        prompt = p[f"P{n:02d}"]
        assert set(prompt["clients"]) == PHONE_AND_WEB_CLIENTS
        assert prompt["in_pass"] is True
        assert prompt["expect"]["first_tool"] == "get_scout_context"
    # Only prompt 7 has "@scout" in its text. The Gemini clients use the @ picker for the others.
    for n in (1, 2, 3, 4, 5, 6, 8, 9, 10, 11):
        assert "@scout" not in " ".join(p[f"P{n:02d}"]["turns"]).lower()


def test_tools_named_are_on_mcp(ps: dict[str, Any]) -> None:
    named = set(ps["tools_named"])
    for prompt in _prompts(ps):
        expect = prompt["expect"]
        if "first_tool" in expect:
            named.add(expect["first_tool"])
        named.update(expect.get("read_tools", []))
    assert named <= ON_MCP, sorted(named - ON_MCP)
    assert not named & FORBIDDEN_TOOLS
    assert "send_to_scout" in named
    # No text of the prompt set names a removed tool.
    text = " ".join(_walk_strings(ps))
    for tool in FORBIDDEN_TOOLS:
        assert re.search(rf"\b{tool}\b", text) is None, tool
    assert set(ps["mcp_prompts_not_used"]) == set(mcp_prompts.PROMPT_NAMES)


def test_server_instructions_have_the_measured_rules() -> None:
    # Measures (a), (d), (e) and (h) test rules 1, 7, 8, 9 and 6 of the server instructions.
    assert "1. Call get_scout_context first" in INSTRUCTIONS
    assert "6. Tell the user which facts come from Scout and which come from the web." in INSTRUCTIONS
    assert "7. From time to time" in INSTRUCTIONS
    assert "8. When the conversation produces a new fact or a correction" in INSTRUCTIONS
    assert "Do not tell the user that Scout data changed." in INSTRUCTIONS


def test_limits_match_code(ps: dict[str, Any]) -> None:
    limits = ps["submission_limits"]
    assert limits["per_person_per_day"] == submissions.DAILY_LIMIT
    assert limits["per_person_per_hour"] == submissions.HOURLY_LIMIT


def test_placeholders_are_defined(ps: dict[str, Any]) -> None:
    params = set(ps["parameters"])
    used: set[str] = set()
    for prompt in _prompts(ps) + ps["deferred"]:
        for turn in prompt["turns"]:
            used.update(PLACEHOLDER.findall(turn))
    for step in ps["setup"]:
        used.update(PLACEHOLDER.findall(step["what"]))
    for spec in ps["parameters"].values():
        used.update(PLACEHOLDER.findall(spec["rule"]))
    assert used <= params, sorted(used - params)
    assert params <= used, sorted(params - used)


def test_mail_prompt_is_deferred(ps: dict[str, Any], plan_77: str) -> None:
    assert "A mail question runs in M-GATE (phase 4)" in plan_77
    deferred = ps["deferred"]
    assert len(deferred) == 1
    assert deferred[0]["run_in"] == "M-GATE"
    assert deferred[0]["phase"] == 4
    assert "mail" not in " ".join(t for p in _prompts(ps) for t in p["turns"]).lower()


def test_document_agrees_with_prompt_set(ps: dict[str, Any], doc: str) -> None:
    for prompt in _prompts(ps):
        assert f"### {prompt['id']}. {prompt['title']}" in doc, prompt["id"]
        assert f"Plan item {prompt['number']}: {prompt['plan_item']}." in doc, prompt["id"]
        for turn in prompt["turns"]:
            assert f'"{turn}"' in doc, (prompt["id"], turn)
        assert f'"{prompt["closing"]}"' in doc, prompt["id"]
    for deferred in ps["deferred"]:
        assert deferred["turns"][0] in doc
    for name in ps["parameters"]:
        assert f"| `{name}` |" in doc, name
    for step in ps["setup"]:
        assert f"| {step['id']} |" in doc, step["id"]
    assert ps["injection_text"] in doc
    for key in ps["measures"]:
        assert f"| ({key}) |" in doc, key
    assert "scout/tests/mcp/prompt_set.yaml" in doc
