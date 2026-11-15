"""OPT-RESEARCH unit tests (no database). PLAN.md section 13.9, optional part "area research".

Covered rules:
- The switch optional.area_research is on only for the JSON value true.
- The question rules: length, control characters, portal hosts, white space.
- The report rules: sections, item types, refs to web items of the same report, word limits, portal
  URLs, the research allowlist and unverified_source.
- The pydantic models agree with the contract examples and the contract schema refuses each broken case.
- The agent tool list has the two area tools. The /mcp tool list has none of them.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from scout.core import agent_rules as rules
from scout.core import area_research as ar
from scout.core.agent_rules import AgentError
from scout.jobs import agents_fire as af

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "agent" / "area"
SCHEMA = json.loads((CONTRACT / "area_report.schema.json").read_text(encoding="utf-8"))
DOMAINS = ("slc.gov", "ksl.com")


def example(name: str) -> Any:
    return json.loads((CONTRACT / "examples" / name).read_text(encoding="utf-8"))


def validator(pointer: str | None = None) -> Draft202012Validator:
    if pointer is None:
        return Draft202012Validator(SCHEMA, format_checker=FormatChecker())
    registry = Registry().with_resource(SCHEMA["$id"], Resource.from_contents(SCHEMA))
    wrapper = {"$schema": SCHEMA["$schema"], "$ref": f"{SCHEMA['$id']}#/$defs/{pointer}"}
    return Draft202012Validator(wrapper, registry=registry, format_checker=FormatChecker())


def report() -> dict[str, Any]:
    return copy.deepcopy(example("area_report.example.json")["report"])


def check(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return ar.check_area_report(rules.parse_model(ar.AreaReportInput, doc, "report"), DOMAINS)


def refused(doc: dict[str, Any]) -> list[str]:
    with pytest.raises(AgentError) as info:
        check(doc)
    assert info.value.code == "validation_failed"
    return info.value.details


# ---------------------------------------------------------------- switch and constants


@pytest.mark.parametrize("value", [False, None, "true", 1, {"enabled": True}, [True], "on"])
def test_switch_is_off_for_each_value_except_true(value: object) -> None:
    assert ar.switch_on(value) is False


def test_switch_is_on_for_true() -> None:
    assert ar.switch_on(True) is True


def test_task_and_kind_are_known_to_the_queue_and_the_tools() -> None:
    assert af.KIND_TASK[ar.KIND] == ar.TASK == "area"
    assert ar.TASK in af.TASKS
    assert rules.TASK_KIND[ar.TASK] == ar.KIND == "area_research"
    assert rules.LEASE[ar.TASK] == ar.LEASE
    assert ar.KIND in rules.REPORT_KINDS


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ar.WEEKLY_FIRES),
        ({}, ar.WEEKLY_FIRES),
        ({"area_weekly": 1}, 1),
        ({"area_weekly": 0}, 0),
        ({"area_weekly": 99}, ar.WEEKLY_FIRES),
        ({"area_weekly": -1}, ar.WEEKLY_FIRES),
        ({"area_weekly": True}, ar.WEEKLY_FIRES),
        ({"area_weekly": "1"}, ar.WEEKLY_FIRES),
        ("bad", ar.WEEKLY_FIRES),
    ],
)
def test_weekly_limit_override_can_only_lower(value: object, expected: int) -> None:
    assert ar.weekly_limit(value) == expected


# ---------------------------------------------------------------- question rules


def test_question_is_trimmed_and_white_space_is_collapsed() -> None:
    assert ar.clean_question("  What changes\r\n are planned\tnear 9th and 9th?  ") == (
        "What changes are planned near 9th and 9th?"
    )


@pytest.mark.parametrize(
    "text",
    [
        "",
        "short",
        "x" * (ar.QUESTION_MAX_CHARS + 1),
        "What is planned here?\x00",
        "What is planned\x1b[31m here?",
        "What is planned ‮ here in Sugar House?",
        "What is planned ​ here in Sugar House?",
        "Read https://www.redfin.com/UT/Salt-Lake-City and tell me the news.",
        "Is zillow.com right about the prices in Sugar House?",
        "Look at photos.zillowstatic.com for this area please.",
        "Check REALTOR.COM for homes near Liberty Park.",
    ],
)
def test_question_is_refused(text: str) -> None:
    with pytest.raises(ar.AreaResearchError) as info:
        ar.clean_question(text)
    assert info.value.code == "validation"


@pytest.mark.parametrize("value", [None, 12, ["What is planned here?"], b"What is planned here?"])
def test_question_must_be_text(value: object) -> None:
    with pytest.raises(ar.AreaResearchError):
        ar.clean_question(value)


def test_question_can_name_a_normal_host_and_a_person_cannot_inject_a_job_id() -> None:
    text = ar.clean_question("What does slc.gov say about the 2100 South road work? job:99")
    # The question is data for the agent. It never goes into the fire payload.
    assert text.endswith("job:99")


def test_error_text_never_holds_the_question() -> None:
    secret = "Tell me about zillow.com and my private note 4455"
    with pytest.raises(ar.AreaResearchError) as info:
        ar.clean_question(secret)
    assert "4455" not in info.value.message


# ---------------------------------------------------------------- report rules


def test_example_report_passes_and_gets_unverified_source() -> None:
    stored = check(report())
    web = [i for i in stored if i["type"] == "web"]
    assert web and all("unverified_source" in i for i in web)
    by_host = {rules.source_host(i["url"]): i["unverified_source"] for i in web}
    assert by_host["www.slc.gov"] is False
    assert by_host["www.example.org"] is True
    assert all("unverified_source" not in i for i in stored if i["type"] != "web")
    # The stored items agree with the stored form of the contract.
    doc = {**example("area_report.stored.example.json"), "items": stored}
    assert [e.message for e in validator("stored_report").iter_errors(doc)] == []


def test_input_item_with_unverified_source_is_refused() -> None:
    doc = report()
    next(i for i in doc["items"] if i["type"] == "web")["unverified_source"] = False
    assert refused(doc)


def _mutations() -> dict[str, Any]:
    def note_without_refs(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "note").pop("refs")

    def ref_to_missing_key(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "note")["refs"] = ["no-such-item"]

    def ref_to_a_note(d: dict) -> None:
        notes = [i for i in d["items"] if i["type"] == "note"]
        notes[0]["refs"] = [notes[1]["key"]]

    def web_without_url(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "web").pop("url")

    def web_without_date(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "web").pop("accessed")

    def web_with_refs(d: dict) -> None:
        web = [i for i in d["items"] if i["type"] == "web"]
        web[0]["refs"] = [web[1]["key"]]

    def note_with_url(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "note")["url"] = "https://www.slc.gov/x"

    def portal_url(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "web")["url"] = "https://www.redfin.com/city/17150/UT"

    def portal_image_url(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "web")["url"] = "https://ssl.cdn-redfin.com/photo/1/a.jpg"

    def http_url(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "web")["url"] = "http://www.slc.gov/planning"

    def url_with_user(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "web")["url"] = "https://www.slc.gov@evil.example/x"

    def no_summary(d: dict) -> None:
        d["items"] = [i for i in d["items"] if i["section"] != "summary"]

    def six_summary_items(d: dict) -> None:
        base = next(i for i in d["items"] if i["section"] == "summary")
        for n in range(6):
            d["items"].append({**base, "key": f"extra-summary-{n}"})

    def summary_of_type_web(d: dict) -> None:
        web = next(i for i in d["items"] if i["type"] == "web")
        web["section"] = "summary"

    def sources_item_not_web(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "note")["section"] = "sources"

    def gaps_item_not_gap(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "note")["section"] = "gaps"

    def questions_item_not_question(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "note")["section"] = "questions"

    def duplicate_key(d: dict) -> None:
        d["items"][1]["key"] = d["items"][0]["key"]

    def text_over_40_words(d: dict) -> None:
        d["items"][0]["text"] = " ".join(["word"] * 41)

    def unknown_section(d: dict) -> None:
        d["items"][0]["section"] = "photos"

    def unknown_type(d: dict) -> None:
        d["items"][0]["type"] = "photo"

    def photo_keys_field(d: dict) -> None:
        d["items"][0]["photo_keys"] = ["2196291_11_4"]

    def forbidden_model(d: dict) -> None:
        d["model"] = "claude-" + "fa" + "ble-5-2"

    def no_items(d: dict) -> None:
        d["items"] = []

    def extra_field(d: dict) -> None:
        d["listing_id"] = 4

    def bad_date(d: dict) -> None:
        next(i for i in d["items"] if i["type"] == "web")["accessed"] = "15/11/2026"

    return {k: v for k, v in locals().items() if callable(v)}


MUTATIONS = _mutations()


@pytest.mark.parametrize("case", sorted(MUTATIONS))
def test_broken_report_is_refused_by_the_server_and_the_schema(case: str) -> None:
    doc = report()
    MUTATIONS[case](doc)
    assert refused(doc), case
    full = {**example("area_report.example.json"), "report": doc}
    # The schema is a first check only. Two rules need the full item list. Only the server applies them.
    server_only = {"ref_to_missing_key", "ref_to_a_note", "url_with_user", "duplicate_key"}
    errors = [e.message for e in validator().iter_errors(full)]
    assert errors or case in server_only, case


def test_too_many_web_items_and_too_many_words_are_refused() -> None:
    doc = report()
    web = next(i for i in doc["items"] if i["type"] == "web")
    for n in range(ar.MAX_WEB_ITEMS):
        doc["items"].append({**web, "key": f"w{n}", "section": "sources"})
    assert any("web items" in d for d in refused(doc))
    doc = report()
    gap = {"key": "g", "section": "gaps", "type": "gap", "text": " ".join(["word"] * 40)}
    for n in range(ar.HARD_WORDS // 40 + 1):
        doc["items"].append({**gap, "key": f"long-gap-{n}"})
    assert any("words" in d for d in refused(doc))


def test_summary_can_be_a_gap_when_the_research_found_nothing() -> None:
    doc = {
        "model": "claude-opus-5-5",
        "items": [
            {
                "key": "s1",
                "section": "summary",
                "type": "gap",
                "text": "No public source answers the question.",
            }
        ],
    }
    stored = check(doc)
    assert stored == doc["items"]
    assert ar.source_count(stored) == 0


def test_contract_examples_are_valid() -> None:
    Draft202012Validator.check_schema(SCHEMA)
    assert SCHEMA["$id"] == "https://app.scoutguide.net/contracts/agent/v1/area/area_report.schema.json"
    cases = [
        (None, "area_report.example.json"),
        ("response", "area_report.response.example.json"),
        ("stored_report", "area_report.stored.example.json"),
        ("request", "area_request.example.json"),
    ]
    for pointer, name in cases:
        assert [e.message for e in validator(pointer).iter_errors(example(name))] == [], name
    assert {p.name for p in (CONTRACT / "examples").glob("*.json")} == {name for _, name in cases}


def test_contract_and_examples_name_no_portal_and_no_forbidden_model() -> None:
    for path in CONTRACT.rglob("*.json"):
        text = path.read_text(encoding="utf-8").lower()
        assert ("fa" + "ble") not in text, path.name
        if path.parent.name == "examples":
            for host in ("redfin", "zillow", "realtor.com", "homes.com", "trulia", "rdcpix"):
                assert host not in text, f"{path.name} names {host}"


def test_contract_limits_agree_with_the_server_limits() -> None:
    defs = SCHEMA["$defs"]
    assert defs["report_input"]["properties"]["items"]["maxItems"] == ar.MAX_ITEMS
    assert tuple(defs["item_fields"]["properties"]["section"]["enum"]) == ar.SECTIONS
    assert tuple(defs["item_fields"]["properties"]["type"]["enum"]) == ar.ITEM_TYPES
    assert defs["request"]["properties"]["untrusted_question"]["maxLength"] == ar.QUESTION_MAX_CHARS
    assert defs["model"]["pattern"] == rules.MODEL_PATTERN


# ---------------------------------------------------------------- views


def test_report_view_orders_sections_and_links_only_allowlisted_sources() -> None:
    stored = check(report())
    view = ar.report_view(stored, DOMAINS)
    assert [s["section"] for s in view] == list(ar.SECTIONS)
    assert all(s["title"] for s in view)
    items = {i["key"]: i for s in view for i in s["items"]}
    links = {i["source"]["host"]: i["source"]["link"] for i in items.values() if i["source"]}
    assert links["www.slc.gov"] is True
    assert links["www.example.org"] is False
    # A source that left the allowlist after the report is plain text.
    view = ar.report_view(stored, ("deseret.com",))
    assert not any(i["source"]["link"] for s in view for i in s["items"] if i["source"])
    # Each ref of a note names a web item of the report and its number in the source list.
    note = next(i for i in items.values() if i["type"] == "note")
    assert note["refs"] and all(r["key"] in items and r["n"] >= 1 for r in note["refs"])


def test_report_view_drops_a_stored_portal_url() -> None:
    stored = [
        {"key": "s", "section": "summary", "type": "gap", "text": "Nothing."},
        {
            "key": "w",
            "section": "sources",
            "type": "web",
            "text": "A page.",
            "url": "https://www.zillow.com/x",
            "accessed": "2026-11-15",
            "unverified_source": False,
        },
    ]
    view = ar.report_view(stored, ("zillow.com",))
    item = next(i for s in view for i in s["items"] if i["key"] == "w")
    assert item["source"] is None
    assert "zillow" not in json.dumps(view).lower()


@pytest.mark.parametrize(
    ("state", "code"),
    [
        ("queued", "queued"),
        ("fired", "running"),
        ("claimed", "running"),
        ("done", "ready"),
        ("failed", "failed"),
        ("cancelled", "cancelled"),
    ],
)
def test_status_of_each_job_state(state: str, code: str) -> None:
    out = ar.status_view(state, has_report=state == "done", waits_for_week=False)
    assert out["code"] == code and out["text"]


def test_status_names_the_weekly_limit_and_a_done_job_without_report() -> None:
    assert ar.status_view("queued", has_report=False, waits_for_week=True)["code"] == "waiting_week"
    assert ar.status_view("done", has_report=False, waits_for_week=False)["code"] == "failed"


# ---------------------------------------------------------------- tool lists


def test_agent_tool_list_has_the_area_tools_and_mcp_has_none() -> None:
    from scout.mcp import server as mcp_server
    from scout.mcp.tools import agent_common, agent_registry

    names = set(agent_registry.AGENT_TOOL_NAMES)
    assert {"get_area_research_request", "save_area_research_report"} <= names
    assert {name for _, name, _, _ in agent_registry.TOOLS} == names
    assert "save_area_research_report" in agent_common.WRITE_TOOLS
    assert "get_area_research_request" in agent_common.READ_TOOLS
    hints = {name: h for _, name, h, _ in agent_registry.TOOLS}
    assert hints["get_area_research_request"].read_only_hint is True
    assert hints["save_area_research_report"].destructive_hint is False
    assert hints["save_area_research_report"].open_world_hint is False

    import asyncio

    couple = {t.name for t in asyncio.run(mcp_server.build_server().list_tools())}
    assert not couple & {"get_area_research_request", "save_area_research_report", "request_area_research"}
    assert not any("area_research" in name for name in couple)


def test_job_status_tool_names_an_area_job_correctly() -> None:
    from scout.mcp.tools import candidates as couple_tools

    assert couple_tools._JOB_KIND_TEXT[ar.KIND] == "area_research"
    assert couple_tools._JOB_KIND_TEXT[af.KIND_FAVORITE] == "house_research"
    assert couple_tools._JOB_KIND_TEXT.get(af.KIND_CANDIDATES, "candidate_search") == "candidate_search"
