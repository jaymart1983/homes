"""AG-4b unit tests of the agent tool registration (no database)."""

from __future__ import annotations

import asyncio

import pytest

from scout.mcp import agent_server
from scout.mcp import server as mcp_server
from scout.mcp.tools import agent_common, agent_registry

# OPT-RESEARCH adds the read tool get_area_research_request.
READ_TOOLS = {
    "get_listing_for_review",
    "get_listing_photos",
    "get_area_research_request",
    "get_air_research_run",
    "get_air_run_listings",
}


def test_agent_server_has_the_eight_tools() -> None:
    tools = {t.name: t for t in asyncio.run(agent_server.build_agent_server().list_tools())}
    assert set(tools) == set(agent_registry.AGENT_TOOL_NAMES)
    assert set(agent_common.WRITE_TOOLS) | set(agent_common.READ_TOOLS) == set(tools)
    for name, t in tools.items():
        hints = t.annotations
        assert hints is not None and hints.open_world_hint is False
        assert hints.read_only_hint is (name in READ_TOOLS)
        if name not in READ_TOOLS:
            assert hints.destructive_hint is False
        assert len(t.description or "") < 1000
        props = t.input_schema["properties"]
        if name != "start_agent_job":
            assert "claim_token" in props


def test_couple_server_has_no_agent_tool() -> None:
    couple = {t.name for t in asyncio.run(mcp_server.build_server().list_tools())}
    assert not (couple & set(agent_registry.AGENT_TOOL_NAMES))


@pytest.mark.parametrize(
    "text",
    [
        "see https://ssl.cdn-redfin.com/photo/1/a.jpg now",
        "host SSL.CDN-REDFIN.COM in text",
        "photos.zillowstatic.com and ap.rdcpix.com",
    ],
)
def test_clean_output_removes_portal_image_hosts(text: str) -> None:
    out = agent_common.clean_output({"untrusted_listing_text": text, "list": [text]})
    dumped = agent_common.dumps(out).lower()
    for host in ("cdn-redfin.com", "zillowstatic.com", "rdcpix.com"):
        assert host not in dumped


def test_proxy_url_passes_the_filter() -> None:
    url = "https://img.scoutguide.net/r/m/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg?e=1&s=x"
    assert agent_common.clean_output({"url": url}) == {"url": url}
