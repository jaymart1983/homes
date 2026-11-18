"""The read tools of MCP-02 on /mcp (PLAN.md section 7.2, phase 2).

Other packages add their own read tools: AG-12 (scout.mcp.tools.candidates) and OPT-SNAP
(scout.mcp.tools.map_snapshot). /mcp has no write tool (AIR-PLAN decision D1).
"""

from __future__ import annotations

from typing import Any

from scout.mcp.tools import (
    area_report,
    clusters,
    data,
    marks,
    overview,
    property_context,
    records,
    search,
)
from scout.mcp.tools.base import add_read_tool

TOOLS: tuple[tuple[str, str, str, Any], ...] = (
    *overview.TOOLS,
    *search.TOOLS,
    *records.TOOLS,
    *marks.TOOLS,
    *data.TOOLS,
    # AI-11b: get_clusters (phase 3).
    *clusters.TOOLS,
    # AI-8a: get_listing_report (phase 3). The stored report only. No tool requests a report.
    *area_report.TOOLS,
    # PC-9: get_property_context (phase 3). Stored values only. No tool starts a calculation.
    *property_context.TOOLS,
)

READ_TOOL_NAMES = frozenset(name for name, _, _, _ in TOOLS)

# Each read tool of phase 2 (PLAN.md section 7.2), from MCP-02.
PHASE_2_READ_TOOLS = READ_TOOL_NAMES
# Each read tool that phase 5 adds (PLAN.md section 7.2): AG-12.
PHASE_5_READ_TOOLS = frozenset(
    {
        "list_candidates",
        "get_research_report",
        "get_screen_criteria",
        "get_job_status",
    }
)
# Read tools of optional parts (PLAN.md section 13.9). A gate hides each one until its switch is on.
OPTIONAL_READ_TOOLS = frozenset({"get_map_snapshot"})
# /mcp has no write tool (AIR-PLAN decision D1).
WRITE_TOOLS: frozenset[str] = frozenset()
# Names that must never be on /mcp (PLAN.md section 7.2, removed tools). A test checks the list.
FORBIDDEN_TOOLS = frozenset(
    {
        "write_note",
        "submit_to_scout",
        "save_note",
        "save_scouting_note",
        "add_place",
        "add_event",
        "update_record",
        "hide_record",
        "merge_records",
        "request_refresh",
        "save_search",
        "set_place_status",
        "save_cluster_rule",
        "save_screen_criterion",
        "set_candidate_state",
        "request_research",
        "report_wrong_finding",
        "mail_create_draft",
        "mail_link_to_listing",
        "request_listing_report",
        "request_area_report",
        "start_cloud_job",
        "send_to_scout",
    }
)


def register(server: Any) -> None:
    """Add the MCP-02 read tools to the MCP server."""
    for name, title, description, fn in TOOLS:
        add_read_tool(server, fn, name=name, title=title, description=description)
