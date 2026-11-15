"""Tests for the agent contract AG-0 (scout/contracts/agent/).

Acceptance checks (design/subsystem-ai-agents.md section 12, row AG-0, and PLAN.md section 13.7):
1. Each schema validates its example fixture and refuses a broken fixture.
2. error_codes.json lists the nine error codes.
3. A check compares the hash of the copy in scout-agents with the Scout copy.
4. The manifest schema adds household_preferences (optional).
"""

from __future__ import annotations

import copy
import importlib.util
import json
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

SCOUT_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_DIR = SCOUT_ROOT / "contracts/agent"
EXAMPLES = CONTRACT_DIR / "examples"

_CHECKER = SCOUT_ROOT / "ops/ci/check_agent_contract.py"
_spec = importlib.util.spec_from_file_location("check_agent_contract", _CHECKER)
assert _spec and _spec.loader
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)

SCHEMA_FILES = {
    "manifest": "manifest.schema.json",
    "screen_results": "screen_results.schema.json",
    "verified_findings": "verified_findings.schema.json",
    "report": "report.schema.json",
}

ERROR_CODES = {
    "paused",
    "lease_active",
    "lease_expired",
    "not_claimable",
    "not_in_claim",
    "wrong_kind",
    "validation_failed",
    "rate_limited",
    "limit_reached",
}

PORTAL_HOSTS = (
    "redfin.com",
    "zillow.com",
    "realtor.com",
    "homes.com",
    "trulia.com",
    "cdn-redfin.com",
    "rdcpix.com",
    "zillowstatic.com",
)


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _schema(name: str) -> dict[str, Any]:
    return _load(CONTRACT_DIR / SCHEMA_FILES[name])


def _validator(name: str, pointer: str | None = None) -> Draft202012Validator:
    """Return a validator for a schema, or for one $defs entry of the schema."""
    schema = _schema(name)
    if pointer is None:
        return Draft202012Validator(schema, format_checker=FormatChecker())
    resource = Resource.from_contents(schema)
    registry = Registry().with_resource(schema["$id"], resource)
    wrapper = {"$schema": schema["$schema"], "$ref": f"{schema['$id']}#/$defs/{pointer}"}
    return Draft202012Validator(wrapper, registry=registry, format_checker=FormatChecker())


def _errors(name: str, doc: Any, pointer: str | None = None) -> list[str]:
    return [e.message for e in _validator(name, pointer).iter_errors(doc)]


def _example(file_name: str) -> Any:
    return _load(EXAMPLES / file_name)


# ---------------------------------------------------------------------------
# Schema files and valid examples
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(SCHEMA_FILES))
def test_schema_is_valid_draft_2020_12(name: str) -> None:
    schema = _schema(name)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"].endswith(f"/contracts/agent/v1/{SCHEMA_FILES[name]}")
    Draft202012Validator.check_schema(schema)


@pytest.mark.parametrize(
    ("name", "pointer", "example"),
    [
        ("manifest", None, "manifest.candidates.example.json"),
        ("manifest", None, "manifest.favorite.example.json"),
        ("screen_results", None, "screen_results.example.json"),
        ("screen_results", "response", "screen_results.response.example.json"),
        ("verified_findings", None, "verified_findings.example.json"),
        ("verified_findings", "response", "verified_findings.response.example.json"),
        ("report", None, "report.example.json"),
        ("report", "response", "report.response.example.json"),
        ("report", "stored_report", "report.stored.example.json"),
    ],
)
def test_example_is_valid(name: str, pointer: str | None, example: str) -> None:
    assert _errors(name, _example(example), pointer) == []


def test_each_example_file_has_a_test() -> None:
    tested = {
        "manifest.candidates.example.json",
        "manifest.favorite.example.json",
        "screen_results.example.json",
        "screen_results.response.example.json",
        "verified_findings.example.json",
        "verified_findings.response.example.json",
        "report.example.json",
        "report.response.example.json",
        "report.stored.example.json",
        "error.example.json",
    }
    assert {p.name for p in EXAMPLES.glob("*.json")} == tested


def test_finding_definition_is_the_same_in_both_finding_schemas() -> None:
    screen = _schema("screen_results")["$defs"]
    verify = _schema("verified_findings")["$defs"]
    for key in ("finding", "evidence", "box", "model", "photo_key", "reason25", "id"):
        assert screen[key] == verify[key], key


def test_no_portal_host_in_examples() -> None:
    for path in EXAMPLES.glob("*.json"):
        text = path.read_text(encoding="utf-8").lower()
        for host in PORTAL_HOSTS:
            assert host not in text, f"{path.name} names {host}"


def test_no_fable_model_in_contract() -> None:
    for path in CONTRACT_DIR.rglob("*.json"):
        assert "fable" not in path.read_text(encoding="utf-8").lower(), path.name


# ---------------------------------------------------------------------------
# Broken fixtures: each mutation must give one error or more.
# ---------------------------------------------------------------------------

Mutation = Callable[[Any], None]


def _refused(name: str, example: str, mutate: Mutation, pointer: str | None = None) -> list[str]:
    doc = copy.deepcopy(_example(example))
    mutate(doc)
    return _errors(name, doc, pointer)


def _first_listing(doc: dict[str, Any]) -> dict[str, Any]:
    return doc["listings"][0]


MANIFEST_BROKEN: dict[str, Mutation] = {
    "wrong contract version": lambda d: d.update(contract_version=2),
    "unknown kind": lambda d: d.update(kind="candidates"),
    "unknown top-level field": lambda d: d.update(extra=1),
    "no listings": lambda d: d.update(listings=[]),
    "41 listings": lambda d: d.update(listings=[d["listings"][0]] * 41),
    "candidate run without run_id": lambda d: d.update(run_id=None),
    "candidate run without searches": lambda d: d.update(searches=[]),
    "candidate listing without screen items": lambda d: _first_listing(d).update(screen_items=[]),
    "bad lease_until": lambda d: d.update(lease_until="tomorrow"),
    # The pattern must refuse an out-of-range time. jsonschema checks "date-time" only with an extra package.
    "lease_until out of range": lambda d: d.update(lease_until="2026-13-45T25:61:61Z"),
    "lease_until hour 24": lambda d: d.update(lease_until="2026-11-15T24:00:00Z"),
    "lease_until offset hour 24": lambda d: d.update(lease_until="2026-11-15T10:00:00+24:00"),
    "lease_until February 30": lambda d: d.update(lease_until="2026-02-30T10:00:00Z"),
    "lease_until April 31": lambda d: d.update(lease_until="2026-04-31T10:00:00Z"),
    "lease_until second 60": lambda d: d.update(lease_until="2026-11-15T10:00:60Z"),
    "generated_at out of range": lambda d: d.update(generated_at="2026-13-45T25:61:61Z"),
    "unknown photo path": lambda d: d.update(photo_path="P-X"),
    "listing text over 6000 characters": lambda d: _first_listing(d).update(
        untrusted_listing_text="a" * 6001
    ),
    "photo url on a portal host": lambda d: _first_listing(d)["photos"][0].update(
        medium_url="https://ssl.cdn-redfin.com/photo/48/islphoto/123/x.jpg"
    ),
    "photo url on a look-alike host": lambda d: _first_listing(d)["photos"][0].update(
        large_url="https://img.scoutguide.net.example.com/r/l/x.jpg"
    ),
    "photo url with http": lambda d: _first_listing(d)["photos"][0].update(
        medium_url="http://img.scoutguide.net/r/m/x.jpg"
    ),
    "bad photo key": lambda d: _first_listing(d)["photos"][0].update(photo_key="../etc/passwd"),
    "history over 30 events": lambda d: _first_listing(d).update(
        history=[{"date": "2026-11-01", "event": "listed", "price": 600000}] * 31
    ),
    "nested context value": lambda d: _first_listing(d)["context"].update({"flood.zone": {"a": 1}}),
    "bad context key": lambda d: _first_listing(d)["context"].update({"Flood Zone": "X"}),
    "unknown screen reason": lambda d: _first_listing(d)["screen_items"][0].update(reason="daily"),
    "nine criteria": lambda d: d["searches"][0].update(criteria=[d["searches"][0]["criteria"][0]] * 9),
    "criterion label over 60 characters": lambda d: d["searches"][0]["criteria"][0].update(label="x" * 61),
    "criterion weight 6": lambda d: d["searches"][0]["criteria"][0].update(weight=6),
    "unknown importance": lambda d: d["searches"][0]["criteria"][0].update(importance="hard"),
    "preference strength 4": lambda d: d["household_preferences"][0].update(strength=4),
    "preference statement over 200 characters": lambda d: d["household_preferences"][0].update(
        statement="x" * 201
    ),
    "preference unknown polarity": lambda d: d["household_preferences"][0].update(polarity="loves"),
    "preference unknown field": lambda d: d["household_preferences"][0].update(filter=True),
    "21 preferences": lambda d: d.update(household_preferences=[d["household_preferences"][0]] * 21),
    "unknown state": lambda d: _first_listing(d)["facts"].update(state="CA"),
}


@pytest.mark.parametrize("case", sorted(MANIFEST_BROKEN))
def test_manifest_refuses_broken_fixture(case: str) -> None:
    errors = _refused("manifest", "manifest.candidates.example.json", MANIFEST_BROKEN[case])
    assert errors, case


FAVORITE_BROKEN: dict[str, Mutation] = {
    "two listings": lambda d: d.update(listings=[d["listings"][0], d["listings"][0]]),
    "a search on a favorite job": lambda d: d.update(
        searches=_example("manifest.candidates.example.json")["searches"]
    ),
    "photos in mode P-C": lambda d: d.update(photo_path="P-C"),
}


@pytest.mark.parametrize("case", sorted(FAVORITE_BROKEN))
def test_favorite_manifest_refuses_broken_fixture(case: str) -> None:
    assert _refused("manifest", "manifest.favorite.example.json", FAVORITE_BROKEN[case]), case


@pytest.mark.parametrize(
    "value",
    [
        "2026-01-31T00:00:00Z",
        "2028-02-29T23:59:59.123456Z",
        "2026-12-31T23:59:59-07:00",
        "2026-04-30T12:00:00+05:30",
    ],
)
def test_manifest_accepts_a_valid_date_time(value: str) -> None:
    doc = copy.deepcopy(_example("manifest.candidates.example.json"))
    doc.update(lease_until=value, generated_at=value)
    assert _errors("manifest", doc) == []
    # fetch_manifest.py parses the lease time. Each value that the schema accepts must parse.
    datetime.fromisoformat(value)


def test_household_preferences_is_optional() -> None:
    doc = _example("manifest.candidates.example.json")
    assert doc["household_preferences"], "The example must show the field."
    del doc["household_preferences"]
    assert _errors("manifest", doc) == []


def test_household_preferences_is_described_as_context_only() -> None:
    prop = _schema("manifest")["properties"]["household_preferences"]
    text = prop["description"].lower()
    assert "context" in text
    assert "never a hard filter" in text


def test_mode_p_c_accepts_listings_without_photos() -> None:
    doc = _example("manifest.favorite.example.json")
    doc["photo_path"] = "P-C"
    doc["listings"][0]["photos"] = []
    assert _errors("manifest", doc) == []


def _screen_finding(d: dict[str, Any]) -> dict[str, Any]:
    return d["results"][0]["findings"][0]


SCREEN_BROKEN: dict[str, Mutation] = {
    "no claim token": lambda d: d.pop("claim_token"),
    "short claim token": lambda d: d.update(claim_token="abc"),
    "no results": lambda d: d.update(results=[]),
    "41 results": lambda d: d.update(results=[d["results"][0]] * 41),
    "verify stage in screen call": lambda d: _screen_finding(d).update(stage="verify"),
    "unknown verdict": lambda d: _screen_finding(d).update(verdict="maybe"),
    "numeric confidence": lambda d: _screen_finding(d).update(confidence=0.9),
    "reason over 25 words": lambda d: _screen_finding(d).update(reason=" ".join(["word"] * 26)),
    "empty reason": lambda d: _screen_finding(d).update(reason=""),
    "four evidence items": lambda d: _screen_finding(d).update(
        evidence=[_screen_finding(d)["evidence"][0]] * 4
    ),
    "yes without photo and not text": lambda d: _screen_finding(d).update(
        verdict="yes", evidence=[], source="photo"
    ),
    "text source without quoted words": lambda d: _screen_finding(d).update(
        verdict="yes", evidence=[], source="text", reason="The description says big windows."
    ),
    "fable model": lambda d: _screen_finding(d).update(model="claude-fable-5"),
    "alias fable": lambda d: _screen_finding(d).update(model="fable"),
    "unknown source": lambda d: _screen_finding(d).update(source="guess"),
    "evidence box outside the photo": lambda d: _screen_finding(d)["evidence"][0].update(
        region={"x": 0.5, "y": 0.5, "w": 1.5, "h": 0.2}
    ),
    "evidence with a bad photo key": lambda d: _screen_finding(d)["evidence"][0].update(photo_key="x"),
    "unknown finding field": lambda d: _screen_finding(d).update(score=5),
    "nine findings": lambda d: d["results"][0].update(findings=[_screen_finding(d)] * 9),
    "negative photos_seen": lambda d: d["results"][0].update(photos_seen=-1),
    "listing id zero": lambda d: d["results"][0].update(listing_id=0),
}


@pytest.mark.parametrize("case", sorted(SCREEN_BROKEN))
def test_screen_results_refuses_broken_fixture(case: str) -> None:
    assert _refused("screen_results", "screen_results.example.json", SCREEN_BROKEN[case]), case


def test_text_source_with_quoted_words_needs_no_photo() -> None:
    doc = _example("screen_results.example.json")
    _screen_finding(doc).update(
        verdict="yes", evidence=[], source="text", reason='The description says "wall of windows".'
    )
    assert _errors("screen_results", doc) == []


def test_not_shown_needs_no_photo() -> None:
    doc = _example("screen_results.example.json")
    _screen_finding(doc).update(verdict="not_shown", evidence=[], source="photo", reason="No yard photo.")
    assert _errors("screen_results", doc) == []


def test_reason_of_exactly_25_words_passes() -> None:
    doc = _example("screen_results.example.json")
    _screen_finding(doc).update(reason=" ".join(["word"] * 25))
    assert _errors("screen_results", doc) == []


SCREEN_RESPONSE_BROKEN: dict[str, Mutation] = {
    "11 verify listings": lambda d: d.update(verify=[d["verify"][0]] * 11),
    "11 photo keys": lambda d: d["verify"][0].update(photo_keys=[f"2196291_{n}_4" for n in range(11)]),
    "missing count": lambda d: d["counts"].pop("weak"),
    "unknown count": lambda d: d["counts"].update(rejected=1),
}


@pytest.mark.parametrize("case", sorted(SCREEN_RESPONSE_BROKEN))
def test_screen_response_refuses_broken_fixture(case: str) -> None:
    errors = _refused(
        "screen_results", "screen_results.response.example.json", SCREEN_RESPONSE_BROKEN[case], "response"
    )
    assert errors, case


def _verify_finding(d: dict[str, Any]) -> dict[str, Any]:
    return d["results"][0]["findings"][0]


VERIFY_BROKEN: dict[str, Mutation] = {
    "screen stage in verify call": lambda d: _verify_finding(d).update(stage="screen"),
    "11 listings": lambda d: d.update(results=[d["results"][0]] * 11),
    "staging signs over 25 words": lambda d: d["results"][0].update(
        staging_or_edit_signs=" ".join(["sky"] * 26)
    ),
    "no findings": lambda d: d["results"][0].update(findings=[]),
    "item id in verify call": lambda d: d["results"][0].update(item_id=5),
    "fable model": lambda d: _verify_finding(d).update(model="fable"),
}


@pytest.mark.parametrize("case", sorted(VERIFY_BROKEN))
def test_verified_findings_refuses_broken_fixture(case: str) -> None:
    assert _refused("verified_findings", "verified_findings.example.json", VERIFY_BROKEN[case]), case


def test_verified_response_refuses_negative_count() -> None:
    errors = _refused(
        "verified_findings",
        "verified_findings.response.example.json",
        lambda d: d.update(new_candidates=-1),
        "response",
    )
    assert errors


def _item(d: dict[str, Any], item_type: str) -> dict[str, Any]:
    return next(i for i in d["report"]["items"] if i["type"] == item_type)


def _web_item(d: dict[str, Any]) -> dict[str, Any]:
    return _item(d, "web")


REPORT_BROKEN: dict[str, Mutation] = {
    "no claim token": lambda d: d.pop("claim_token"),
    "no items": lambda d: d["report"].update(items=[]),
    "unknown section": lambda d: _item(d, "text").update(section="gossip"),
    "unknown type": lambda d: _item(d, "text").update(type="opinion"),
    "text over 40 words": lambda d: _item(d, "text").update(text=" ".join(["word"] * 41)),
    "photo item without photo keys": lambda d: _item(d, "photo").pop("photo_keys"),
    "photo item with four photo keys": lambda d: _item(d, "photo").update(
        photo_keys=[f"2196291_{n}_4" for n in range(4)]
    ),
    "web item without url": lambda d: _web_item(d).pop("url"),
    "web item without access date": lambda d: _web_item(d).pop("accessed"),
    "web item with http url": lambda d: _web_item(d).update(url="http://www.ksl.com/news/1"),
    "web item on zillow": lambda d: _web_item(d).update(url="https://www.zillow.com/homedetails/1"),
    "web item on redfin upper case": lambda d: _web_item(d).update(url="https://WWW.REDFIN.COM/UT/x"),
    "web item on realtor": lambda d: _web_item(d).update(url="https://realtor.com/x"),
    "web item on homes": lambda d: _web_item(d).update(url="https://www.homes.com/x"),
    "web item on trulia": lambda d: _web_item(d).update(url="https://trulia.com"),
    "web item on redfin image host": lambda d: _web_item(d).update(url="https://ssl.cdn-redfin.com/p/1.jpg"),
    "web item on rdcpix": lambda d: _web_item(d).update(url="https://ap.rdcpix.com/x.jpg"),
    "web item on zillowstatic": lambda d: _web_item(d).update(url="https://photos.zillowstatic.com/x"),
    "web item on portal with port": lambda d: _web_item(d).update(url="https://zillow.com:443/x"),
    "web item on portal with trailing dot": lambda d: _web_item(d).update(url="https://zillow.com./x"),
    "web item with user info": lambda d: _web_item(d).update(url="https://ksl.com@zillow.com/x"),
    "web item with space": lambda d: _web_item(d).update(url="https://www.ksl.com/a b"),
    "url on a text item": lambda d: _item(d, "text").update(url="https://www.ksl.com/news/1"),
    "interpretation without refs": lambda d: _item(d, "interpretation").pop("refs"),
    "interpretation with empty refs": lambda d: _item(d, "interpretation").update(refs=[]),
    "bad ref key": lambda d: _item(d, "interpretation").update(refs=["Flood Zone"]),
    "agent sets unverified_source": lambda d: _web_item(d).update(unverified_source=False),
    "no summary item": lambda d: d["report"].update(
        items=[i for i in d["report"]["items"] if i["section"] != "summary"]
    ),
    "six summary items": lambda d: d["report"]["items"].extend(
        [dict(_item(d, "text"), section="summary", key=f"summary.extra{n}") for n in range(5)]
    ),
    "61 web items": lambda d: d["report"]["items"].extend(
        [dict(_web_item(d), key=f"src.{n}") for n in range(60)]
    ),
    "non-web item in sources section": lambda d: _item(d, "text").update(section="sources"),
    "non-gap item in gaps section": lambda d: _item(d, "question").update(section="gaps"),
    "fable model": lambda d: d["report"].update(model="claude-fable-5"),
    "bad item key": lambda d: _item(d, "text").update(key="Bad Key!"),
}


@pytest.mark.parametrize("case", sorted(REPORT_BROKEN))
def test_report_refuses_broken_fixture(case: str) -> None:
    errors = _refused("report", "report.example.json", REPORT_BROKEN[case])
    assert errors, case
    # The server sends these messages to the agent. They must name the real cause.
    assert not any("Unevaluated" in e for e in errors), errors


@pytest.mark.parametrize(
    "url",
    [
        "https://www.ksl.com/news/1",
        "https://myhomes.com/x",
        "https://redfinnews.example.org/a?b=c#d",
        "https://www.slc.gov:443/planning",
        "https://commerce.utah.gov",
    ],
)
def test_report_accepts_a_public_non_portal_url(url: str) -> None:
    doc = _example("report.example.json")
    _web_item(doc)["url"] = url
    assert _errors("report", doc) == []


def test_report_allows_60_web_items() -> None:
    doc = _example("report.example.json")
    web = _web_item(doc)
    count = sum(1 for i in doc["report"]["items"] if i["type"] == "web")
    doc["report"]["items"].extend([dict(web, key=f"src.{n}") for n in range(60 - count)])
    assert _errors("report", doc) == []


STORED_BROKEN: dict[str, Mutation] = {
    "wrong label": lambda d: d.update(label="AI research."),
    "web item without unverified_source": lambda d: next(i for i in d["items"] if i["type"] == "web").pop(
        "unverified_source"
    ),
    "unknown item field": lambda d: d["items"][0].update(extra=1),
    "created_at out of range": lambda d: d.update(created_at="2026-13-45T25:61:61Z"),
}


@pytest.mark.parametrize("case", sorted(STORED_BROKEN))
def test_stored_report_refuses_broken_fixture(case: str) -> None:
    errors = _refused("report", "report.stored.example.json", STORED_BROKEN[case], "stored_report")
    assert errors, case


def test_report_response_refuses_unknown_field() -> None:
    errors = _refused("report", "report.response.example.json", lambda d: d.update(extra=1), "response")
    assert errors


# ---------------------------------------------------------------------------
# Error codes
# ---------------------------------------------------------------------------


def _error_codes() -> dict[str, Any]:
    return _load(CONTRACT_DIR / "error_codes.json")


def test_error_codes_list_the_nine_codes() -> None:
    codes = [c["code"] for c in _error_codes()["codes"]]
    assert len(codes) == len(set(codes))
    assert set(codes) == ERROR_CODES


def test_error_codes_have_an_agent_action() -> None:
    data = _error_codes()
    actions = {c["code"]: c["agent_action"] for c in data["codes"]}
    # design section 6.7: the agent stops on these codes.
    for code in ("paused", "lease_expired", "not_claimable", "not_in_claim", "wrong_kind"):
        assert actions[code] == "stop", code
    # design section 3.2: a second session stops on a live lease.
    assert actions["lease_active"] == "stop"
    assert set(actions.values()) <= set(data["agent_actions"])
    assert data["max_retries"] == 2
    for entry in data["codes"]:
        assert entry["meaning"].strip()


def test_error_object_schema() -> None:
    data = _error_codes()
    Draft202012Validator.check_schema(data["error_object"])
    validator = Draft202012Validator(data["error_object"])
    assert list(validator.iter_errors(_example("error.example.json"))) == []
    assert list(validator.iter_errors({"error": {"code": "unknown_code", "message": "x"}}))
    assert list(validator.iter_errors({"error": {"code": "paused"}}))
    assert list(validator.iter_errors({"error": {"code": "paused", "message": "x", "extra": 1}}))


def test_error_object_enum_matches_code_list() -> None:
    data = _error_codes()
    enum = data["error_object"]["properties"]["error"]["properties"]["code"]["enum"]
    assert set(enum) == {c["code"] for c in data["codes"]}


# ---------------------------------------------------------------------------
# Hash list and the copy in the scout-agents repository
# ---------------------------------------------------------------------------


def test_sha256sums_matches_the_contract_files() -> None:
    assert checker.verify_sums(CONTRACT_DIR) == []


def test_sha256sums_lists_each_contract_file() -> None:
    listed = set(checker.read_sums(CONTRACT_DIR / "SHA256SUMS"))
    for name in [*SCHEMA_FILES.values(), "error_codes.json"]:
        assert name in listed
    for path in EXAMPLES.glob("*.json"):
        assert f"examples/{path.name}" in listed


def _copy(tmp_path: Path) -> Path:
    target = tmp_path / "scout-agents/contracts"
    shutil.copytree(CONTRACT_DIR, target)
    return target


def test_compare_passes_for_an_exact_copy(tmp_path: Path) -> None:
    assert checker.compare(CONTRACT_DIR, _copy(tmp_path)) == []


def test_compare_finds_a_changed_file(tmp_path: Path) -> None:
    target = _copy(tmp_path)
    path = target / "manifest.schema.json"
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    problems = checker.compare(CONTRACT_DIR, target)
    assert any("manifest.schema.json" in p for p in problems)


def test_compare_finds_a_missing_file(tmp_path: Path) -> None:
    target = _copy(tmp_path)
    (target / "error_codes.json").unlink()
    problems = checker.compare(CONTRACT_DIR, target)
    assert any("error_codes.json" in p for p in problems)


def test_compare_finds_an_extra_file(tmp_path: Path) -> None:
    target = _copy(tmp_path)
    (target / "local.schema.json").write_text("{}", encoding="utf-8")
    problems = checker.compare(CONTRACT_DIR, target)
    assert any("local.schema.json" in p for p in problems)


def test_compare_finds_a_changed_hash_list(tmp_path: Path) -> None:
    target = _copy(tmp_path)
    (target / "SHA256SUMS").write_text("", encoding="utf-8")
    assert checker.compare(CONTRACT_DIR, target)


def test_verify_sums_finds_an_unlisted_file(tmp_path: Path) -> None:
    target = _copy(tmp_path)
    (target / "examples/new.example.json").write_text("{}", encoding="utf-8")
    problems = checker.verify_sums(target)
    assert any("new.example.json" in p for p in problems)


def test_main_exit_codes(tmp_path: Path) -> None:
    target = _copy(tmp_path)
    assert checker.main(["sums", str(CONTRACT_DIR)]) == 0
    assert checker.main(["compare", str(CONTRACT_DIR), str(target)]) == 0
    (target / "report.schema.json").write_text("{}", encoding="utf-8")
    assert checker.main(["compare", str(CONTRACT_DIR), str(target)]) == 1


def test_write_sums_round_trip(tmp_path: Path) -> None:
    target = _copy(tmp_path)
    (target / "SHA256SUMS").unlink()
    checker.write_sums(target)
    assert (target / "SHA256SUMS").read_bytes() == (CONTRACT_DIR / "SHA256SUMS").read_bytes()
