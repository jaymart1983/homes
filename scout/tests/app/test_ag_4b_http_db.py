"""AG-4b tests of the agent tools through the HTTP path of /mcp/agent (set SCOUT_TEST_PG_URL).

The tests use real OAuth tokens (helpers of test_ag_4a_db.py). They check that:
- /mcp/agent lists the eight agent tools with the right hints, and /mcp lists none of them.
- A tool call over HTTP gives the error object of the contract and writes one ops.mcp_call row.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from scout.api.app import create_app
from scout.api.config import Settings
from scout.mcp.tools.agent_registry import AGENT_TOOL_NAMES
from tests.app.conftest import ORIGIN
from tests.app.test_ag_4a_db import agent_tokens, call
from tests.app.test_mcp00_oauth_db import claude_tokens, enroll

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "agent"
# OPT-RESEARCH adds the read tool get_area_research_request.
READ_TOOLS = {
    "get_listing_for_review",
    "get_listing_photos",
    "get_area_research_request",
    "get_air_research_run",
    "get_air_run_listings",
}


@pytest.fixture(scope="module")
def client(db_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        yield c


def test_agent_tools_listed_on_agent_endpoint_only(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    access = agent_tokens(client, username, secret)["access_token"]
    r = call(client, "/mcp/agent", access, "tools/list")
    assert r.status_code == 200, r.text
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    assert set(tools) == set(AGENT_TOOL_NAMES)
    for name, t in tools.items():
        hints = t["annotations"]
        assert hints["openWorldHint"] is False
        if name in READ_TOOLS:
            assert hints["readOnlyHint"] is True
        else:
            assert hints["readOnlyHint"] is False and hints["destructiveHint"] is False
    m_user, m_secret = enroll(superuser, db_settings, role="member")
    m_access = claude_tokens(client, m_user, m_secret)["access_token"]
    r = call(client, "/mcp", m_access, "tools/list")
    assert r.status_code == 200
    assert not ({t["name"] for t in r.json()["result"]["tools"]} & set(AGENT_TOOL_NAMES))


def test_tool_call_over_http_gives_contract_error(client: TestClient, superuser, db_settings) -> None:
    username, secret = enroll(superuser, db_settings, role="agent")
    access = agent_tokens(client, username, secret)["access_token"]
    # The agents are paused after install (AG-1). start_agent_job refuses each job.
    r = call(
        client,
        "/mcp/agent",
        access,
        "tools/call",
        {"name": "start_agent_job", "arguments": {"job_id": 1, "task": "favorite"}},
    )
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["isError"] is True
    payload = json.loads(result["content"][0]["text"])
    schema = json.loads((CONTRACT / "error_codes.json").read_text())["error_object"]
    Draft202012Validator(schema).validate(payload)
    assert payload["error"]["code"] == "paused"
    rows = superuser.execute(
        """
        SELECT m.endpoint, m.tool, m.status, m.error_code FROM ops.mcp_call m
          JOIN auth.app_user u ON u.id = m.user_id WHERE u.username = %s
        """,
        (username,),
    ).fetchall()
    assert rows == [("mcp_agent", "start_agent_job", "refused", "paused")]
    # A member token cannot call an agent tool on /mcp.
    m_user, m_secret = enroll(superuser, db_settings, role="member")
    m_access = claude_tokens(client, m_user, m_secret)["access_token"]
    r = call(
        client,
        "/mcp",
        m_access,
        "tools/call",
        {"name": "start_agent_job", "arguments": {"job_id": 1, "task": "x"}},
    )
    assert r.status_code == 200 and r.json()["result"]["isError"] is True
