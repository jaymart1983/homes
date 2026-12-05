"""AG-4a unit tests with no database: the agent MCP mount, its metadata and the role rule.

Acceptance checks (subsystem-ai-agents.md section 12, row AG-4a):
- POST /mcp/agent without a token gives 401 with the agent resource_metadata. No redirect on the URL.
- /mcp still works (mount order test).
- A member token on /mcp/agent gives 403. An agent token on /mcp gives 403 (decision table here,
  real tokens in test_ag_4a_db.py).
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.auth import oauth_config as cfg
from scout.auth import oauth_resources as res
from scout.mcp import agent_server
from scout.mcp import server as mcp_server
from tests.app.conftest import ORIGIN, make_env

AGENT_PRM = f"{ORIGIN}/.well-known/oauth-protected-resource/mcp/agent"
COUPLE_PRM = f"{ORIGIN}/.well-known/oauth-protected-resource/mcp"
REDIRECTS = (301, 302, 303, 307, 308)


def _settings(**extra: str) -> Settings:
    # Port 9 (discard) on loopback: no database listens there. The pools retry in the background.
    return load_settings(make_env(SCOUT_DB_HOST="127.0.0.1", SCOUT_DB_PORT="9", **extra))


@pytest.fixture(scope="module")
def client():
    with TestClient(create_app(_settings()), base_url=ORIGIN) as c:
        yield c


@pytest.fixture(scope="module")
def spa_client(tmp_path_factory):
    """An app with the static web app mounted at /. The MCP routes must still win."""
    web: Path = tmp_path_factory.mktemp("web")
    (web / "index.html").write_text("<!doctype html><title>Scout</title>", encoding="utf-8")
    with TestClient(create_app(_settings(SCOUT_WEB_DIR=str(web))), base_url=ORIGIN) as c:
        yield c


# Resources ------------------------------------------------------------------------------------------


def test_role_sets_do_not_overlap() -> None:
    assert not (res.COUPLE_MCP.roles & res.AGENT_MCP.roles)
    assert res.COUPLE_MCP.roles == {"admin", "member"}
    assert res.AGENT_MCP.roles == {"agent"}


def test_resource_urls() -> None:
    origin = "https://app.scoutguide.net"
    assert res.AGENT_MCP.url(origin) == "https://app.scoutguide.net/mcp/agent"
    assert res.AGENT_MCP.metadata_url(origin) == (
        "https://app.scoutguide.net/.well-known/oauth-protected-resource/mcp/agent"
    )
    assert res.for_url(origin, "https://app.scoutguide.net/mcp/agent") is res.AGENT_MCP
    assert res.for_url(origin, "https://app.scoutguide.net/mcp/agent/") is res.AGENT_MCP
    assert res.for_url(origin, "https://app.scoutguide.net/mcp") is res.COUPLE_MCP
    assert res.for_url(origin, "https://evil.example/mcp/agent") is None
    assert res.for_url(origin, "https://app.scoutguide.net/mcp/agent/x") is None
    assert res.for_url(origin, "https://app.scoutguide.net/") is None


def test_role_can_hold() -> None:
    agent_url = f"{ORIGIN}/mcp/agent"
    couple_url = f"{ORIGIN}/mcp"
    assert res.role_can_hold("agent", agent_url)
    assert not res.role_can_hold("agent", couple_url)
    assert res.role_can_hold("member", couple_url)
    assert res.role_can_hold("admin", couple_url)
    assert not res.role_can_hold("member", agent_url)
    assert not res.role_can_hold("admin", agent_url)
    assert not res.role_can_hold(None, couple_url)
    assert not res.role_can_hold("member", f"{ORIGIN}/other")


def test_no_resource_has_the_old_mail_scope() -> None:
    # The mail is gone (AIR-PLAN S1). Scout ignores the scope mail:read.
    assert "mail:read" in cfg.IGNORED_SCOPES
    assert "mail:read" not in res.AGENT_MCP.scopes and "mail:read" not in res.COUPLE_MCP.scopes
    wanted = (cfg.SCOPE_READ, cfg.SCOPE_WRITE, "mail:read")
    assert res.granted_scopes(res.AGENT_MCP, wanted) == (cfg.SCOPE_READ, cfg.SCOPE_WRITE)
    assert res.granted_scopes(res.COUPLE_MCP, wanted) == (cfg.SCOPE_READ, cfg.SCOPE_WRITE)


# Decision table of the token check --------------------------------------------------------------------

R, W = cfg.SCOPE_READ, cfg.SCOPE_WRITE


@pytest.mark.parametrize(
    ("resource", "has_token", "role", "match", "scopes", "status", "error"),
    [
        # No token: 401 with no error code (the client starts OAuth).
        (res.AGENT_MCP, False, None, False, (), 401, None),
        (res.COUPLE_MCP, False, None, False, (), 401, None),
        # Unknown, expired or revoked token: 401 invalid_token.
        (res.AGENT_MCP, True, None, False, (), 401, "invalid_token"),
        # A member or admin token on /mcp/agent: 403.
        (res.AGENT_MCP, True, "member", False, (), 403, "insufficient_scope"),
        (res.AGENT_MCP, True, "admin", False, (), 403, "insufficient_scope"),
        (res.AGENT_MCP, True, "member", True, (R, W), 403, "insufficient_scope"),
        # An agent token on /mcp: 403, for each resource of the token.
        (res.COUPLE_MCP, True, "agent", False, (), 403, "insufficient_scope"),
        (res.COUPLE_MCP, True, "agent", True, (R, W), 403, "insufficient_scope"),
        # A correct role with a token for the other resource: 401 (a new grant fixes it).
        (res.COUPLE_MCP, True, "member", False, (), 401, "invalid_token"),
        (res.AGENT_MCP, True, "agent", False, (), 401, "invalid_token"),
        # A correct role and resource without scout:read: 403.
        (res.AGENT_MCP, True, "agent", True, (W,), 403, "insufficient_scope"),
        # Allowed.
        (res.AGENT_MCP, True, "agent", True, (R,), 200, None),
        (res.AGENT_MCP, True, "agent", True, (R, W), 200, None),
        (res.COUPLE_MCP, True, "member", True, (R,), 200, None),
        (res.COUPLE_MCP, True, "admin", True, (R, W), 200, None),
    ],
)
def test_bearer_decision_table(resource, has_token, role, match, scopes, status, error) -> None:
    decision = res.bearer_decision(
        resource, has_token=has_token, role=role, resource_match=match, scopes=scopes
    )
    assert decision.status == status
    assert decision.error == error
    assert decision.allowed is (status == 200)


def test_challenge_names_the_agent_metadata() -> None:
    header = res.challenge(res.AGENT_MCP, ORIGIN)
    assert header.startswith("Bearer ")
    assert f'resource_metadata="{AGENT_PRM}"' in header
    assert 'scope="scout:read scout:write"' in header
    assert "error=" not in header


# Endpoint without a database ----------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["POST", "GET", "HEAD", "DELETE"])
def test_agent_without_token_gives_401_with_agent_metadata(client: TestClient, method: str) -> None:
    r = client.request(method, "/mcp/agent", follow_redirects=False)
    assert r.status_code == 401, (method, r.status_code)
    header = r.headers["www-authenticate"]
    assert f'resource_metadata="{AGENT_PRM}"' in header
    assert COUPLE_PRM + '"' not in header
    assert "error=" not in header
    assert r.headers["cache-control"] == "no-store"


def test_agent_bad_token_gives_invalid_token(client: TestClient) -> None:
    r = client.post("/mcp/agent", headers={"Authorization": "Bearer nope"}, follow_redirects=False)
    assert r.status_code == 401
    assert 'error="invalid_token"' in r.headers["www-authenticate"]
    assert f'resource_metadata="{AGENT_PRM}"' in r.headers["www-authenticate"]


def test_agent_url_has_no_redirect(client: TestClient) -> None:
    for method in ("POST", "GET"):
        r = client.request(method, "/mcp/agent", follow_redirects=False)
        assert r.status_code not in REDIRECTS
        assert "location" not in r.headers


def test_agent_endpoint_has_no_cors(client: TestClient) -> None:
    assert "access-control-allow-origin" not in client.post("/mcp/agent").headers


@pytest.mark.parametrize("fixture", ["client", "spa_client"])
def test_mount_order_both_endpoints_work(request, fixture: str) -> None:
    c: TestClient = request.getfixturevalue(fixture)
    couple = c.post("/mcp", follow_redirects=False)
    agent = c.post("/mcp/agent", follow_redirects=False)
    assert couple.status_code == 401 and agent.status_code == 401
    assert f'resource_metadata="{COUPLE_PRM}"' in couple.headers["www-authenticate"]
    assert f'resource_metadata="{AGENT_PRM}"' in agent.headers["www-authenticate"]
    # The web app never answers an MCP path.
    for r in (couple, agent, c.get("/mcp/agent", follow_redirects=False)):
        assert r.headers["content-type"].startswith("application/json")
    doc = c.get("/.well-known/oauth-protected-resource/mcp/agent")
    assert doc.status_code == 200 and doc.json()["resource"] == f"{ORIGIN}/mcp/agent"


def test_agent_well_known_document(client: TestClient) -> None:
    r = client.get("/.well-known/oauth-protected-resource/mcp/agent")
    assert r.status_code == 200
    doc = r.json()
    assert doc["resource"] == f"{ORIGIN}/mcp/agent"
    assert doc["authorization_servers"] == [ORIGIN]
    assert doc["scopes_supported"] == ["scout:read", "scout:write"]
    assert doc["resource_name"] == "Scout Agent"
    assert r.headers["access-control-allow-origin"] == "*"
    pre = client.options("/.well-known/oauth-protected-resource/mcp/agent")
    assert pre.status_code == 204
    # The couple documents do not change.
    assert client.get("/.well-known/oauth-protected-resource/mcp").json()["resource"] == f"{ORIGIN}/mcp"
    assert client.get("/.well-known/oauth-protected-resource").json()["resource"] == f"{ORIGIN}/mcp"


# Tool lists ---------------------------------------------------------------------------------------------


def test_tool_lists_are_separate() -> None:
    couple = {t.name for t in asyncio.run(mcp_server.build_server().list_tools())}
    agent = {t.name for t in asyncio.run(agent_server.build_agent_server().list_tools())}
    assert "get_overview" in couple
    assert "get_overview" not in agent
    assert not (couple & agent)


def test_agent_instructions_are_short() -> None:
    assert len(agent_server.AGENT_INSTRUCTIONS) < 2000
    assert "untrusted_" in agent_server.AGENT_INSTRUCTIONS


def test_agent_context_needs_a_request() -> None:
    with pytest.raises(RuntimeError):
        agent_server.current_agent()
