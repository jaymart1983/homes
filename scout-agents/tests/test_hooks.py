"""Hook tests with fixture inputs (AG-7 acceptance check). The hooks run as subprocesses, as in Claude Code."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import deny_agent_model
import deny_portal_fetch
import pytest
from conftest import FIXTURES, REPO

HOOKS = FIXTURES / "hooks"
AGENT_HOOK = REPO / "tools" / "hooks" / "deny_agent_model.py"
FETCH_HOOK = REPO / "tools" / "hooks" / "deny_portal_fetch.py"
# The test builds the name of the forbidden model family. No repository file names it as a word.
FORBIDDEN_MODEL = "fa" + "ble"


def run_hook(script: Path, stdin: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script)], input=stdin, capture_output=True, text=True, timeout=30, check=False
    )


@pytest.mark.parametrize(
    "name",
    [
        "agent_model_opus.json",
        "agent_model_null.json",
        "agent_model_empty.json",
        "task_model_sonnet.json",
        "agent_unknown_type.json",
        "agent_missing_type.json",
    ],
)
def test_agent_hook_refuses(name: str) -> None:
    result = run_hook(AGENT_HOOK, (HOOKS / name).read_text(encoding="utf-8"))
    assert result.returncode == 2
    assert result.stderr.strip()
    assert result.stdout == ""


@pytest.mark.parametrize(
    "name",
    [
        "agent_screener_ok.json",
        "agent_verifier_ok.json",
        "agent_researcher_ok.json",
        "agent_area_researcher_ok.json",
    ],
)
def test_agent_hook_passes_a_call_without_model(name: str) -> None:
    result = run_hook(AGENT_HOOK, (HOOKS / name).read_text(encoding="utf-8"))
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""


def test_agent_hook_refuses_the_forbidden_model_family() -> None:
    event = json.loads((HOOKS / "agent_screener_ok.json").read_text(encoding="utf-8"))
    for value in (FORBIDDEN_MODEL, "claude-" + FORBIDDEN_MODEL + "-5", "opus", "haiku"):
        event["tool_input"]["model"] = value
        result = run_hook(AGENT_HOOK, json.dumps(event))
        assert result.returncode == 2
        assert "Never pass a model parameter to the Agent tool" in result.stderr


def test_model_message_tells_the_agent_what_to_do() -> None:
    result = run_hook(AGENT_HOOK, (HOOKS / "agent_model_opus.json").read_text(encoding="utf-8"))
    assert "without the model parameter" in result.stderr


def test_agent_hook_refuses_unreadable_input() -> None:
    for stdin in ("", "not json", "[]", '"text"', '{"tool_name": "Agent"}', '{"tool_name": "Agent", "tool_input": []}'):
        assert run_hook(AGENT_HOOK, stdin).returncode == 2


def test_agent_hook_ignores_other_tools() -> None:
    allowed, _ = deny_agent_model.decide({"tool_name": "Bash", "tool_input": {"command": "ls", "model": "x"}})
    assert allowed


def test_agent_hook_refuses_built_in_subagent_types() -> None:
    for subagent in ("general-purpose", "Explore", "Plan", "statusline-setup", "PHOTO-SCREENER", " photo-screener"):
        allowed, _ = deny_agent_model.decide(
            {"tool_name": "Agent", "tool_input": {"subagent_type": subagent, "prompt": "x"}}
        )
        assert not allowed, subagent


@pytest.mark.parametrize("name", ["webfetch_redfin.json", "webfetch_photo_host.json"])
def test_fetch_hook_refuses_portal_hosts(name: str) -> None:
    result = run_hook(FETCH_HOOK, (HOOKS / name).read_text(encoding="utf-8"))
    assert result.returncode == 2
    assert result.stderr.strip()


def test_fetch_hook_passes_a_news_site() -> None:
    result = run_hook(FETCH_HOOK, (HOOKS / "webfetch_news_ok.json").read_text(encoding="utf-8"))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "url",
    [
        "https://redfin.com/",
        "https://WWW.REDFIN.COM./x",
        "https://zillow.com/homedetails/1",
        "https://photos.zillowstatic.com/fp/x.jpg",
        "https://www.realtor.com/realestateandhomes-detail/x",
        "https://ap.rdcpix.com/x.jpg",
        "https://www.homes.com/property/x",
        "https://images.homes.com/x.jpg",
        "https://www.trulia.com/p/x",
        "http://redfin.com/",
        "https://ksl.com@redfin.com/",
        "https://deep.sub.cdn-redfin.com/photo/x.jpg",
        "",
        "https://",
    ],
)
def test_fetch_hook_decide_refuses(url: str) -> None:
    allowed, _ = deny_portal_fetch.decide({"tool_name": "WebFetch", "tool_input": {"url": url}})
    assert not allowed, url


@pytest.mark.parametrize(
    "url",
    ["https://www.slc.gov/x", "https://commerce.utah.gov/x", "https://notredfin.com/", "https://www.sltrib.com/x"],
)
def test_fetch_hook_decide_passes(url: str) -> None:
    allowed, _ = deny_portal_fetch.decide({"tool_name": "WebFetch", "tool_input": {"url": url}})
    assert allowed, url


def test_settings_hook_commands_run_from_the_project_dir(tmp_path: Path) -> None:
    """Run the hook commands of .claude/settings.json the same way as Claude Code: a shell with CLAUDE_PROJECT_DIR."""
    settings = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(REPO)}
    commands = {}
    for entry in settings["hooks"]["PreToolUse"]:
        for hook in entry["hooks"]:
            commands[entry["matcher"]] = hook["command"].replace("python3", sys.executable, 1)
    refused = (HOOKS / "agent_model_opus.json").read_text(encoding="utf-8")
    passed = (HOOKS / "agent_screener_ok.json").read_text(encoding="utf-8")
    cmd = commands["Agent|Task"]
    shell = dict(shell=True, capture_output=True, text=True, env=env, cwd=tmp_path, timeout=30, check=False)
    assert subprocess.run(cmd, input=refused, **shell).returncode == 2  # noqa: S604
    assert subprocess.run(cmd, input=passed, **shell).returncode == 0  # noqa: S604
    fetch = commands["WebFetch"]
    portal = (HOOKS / "webfetch_redfin.json").read_text(encoding="utf-8")
    assert subprocess.run(fetch, input=portal, **shell).returncode == 2  # noqa: S604
