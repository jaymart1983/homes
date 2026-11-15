"""MCP read tools compare_areas and get_market_trend (PLAN.md section 7.2, phase 7, row CMP-01).

Both tools call the functions of scout.core.compare. The compare view API calls the same functions.
Thus a tool returns the same numbers as the view (proposal-data-first.md section 9.6, last rule).

Rules of PLAN.md section 7.2:
- readOnlyHint true and openWorldHint false.
- The result is JSON text with scout_url links. The output filter runs on each result.
- The tools accept the common location argument. The tools ignore a point. An area name or slug in
  location.area is used as an area when the call gives no areas.
- Each call writes one ops.mcp_call row. The row holds no free text from the arguments.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any
from urllib.parse import quote

from mcp.types import ToolAnnotations

from scout.auth import oauth_config as cfg
from scout.core import compare, links
from scout.mcp.output_filter import filter_result
from scout.mcp.tools.base import write_call_audit

log = logging.getLogger("scout.mcp.compare")

COMPARE_ANNOTATIONS = ToolAnnotations(
    title="Compare areas",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
TREND_ANNOTATIONS = ToolAnnotations(
    title="Market trend",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

COMPARE_AREAS_DESCRIPTION = (
    "Use when: the user wants to compare areas, for example Southeast Boise with a Salt Lake County city, "
    "on market numbers (prices, inventory, days on market), cost, climate or air. "
    "Do not use when: the user asks about one listing or wants a time series (use get_market_trend). "
    "Arguments: areas is a list of 1 to 4 area slugs or names (no list gives Southeast Boise and one "
    "Utah area). measures optionally limits the rows to these measure keys. "
    "Returns: JSON text with groups of rows. A row is one measure from one source. Each cell has the "
    "value, the period and the source name. A cell with from_area uses the value of a parent area. "
    "Scout listing values use only the price band 225,000 to 1,200,000 USD. Do not mix two sources."
)
GET_MARKET_TREND_DESCRIPTION = (
    "Use when: the user asks how a market measure changed over time in one or more areas, or for the "
    "Scout listing history (new, active, average days on market, removed). "
    "Do not use when: the user wants a side-by-side snapshot (use compare_areas). "
    "Arguments: areas is a list of 1 to 4 area slugs or names. measure is a core.market_stat column, "
    "for example median_list_price, active_listings or median_days_on_market, or one of listing_new, "
    "listing_active, listing_avg_dom, listing_removed. source optionally selects the source. "
    "months is 1 to 240 (default 60). "
    "Returns: JSON text with one series for each area and the one source of all points."
)


def _keys(areas: list[str] | None, location: dict[str, Any] | None) -> list[str]:
    keys = compare.parse_slugs(areas or [])
    if not keys and isinstance(location, dict) and isinstance(location.get("area"), str):
        keys = compare.parse_slugs([location["area"]])
    return keys


def _links(payload: dict[str, Any], origin: str) -> dict[str, Any]:
    """Add scout_url to each area and to the payload. The links open the Scout app."""
    for area in payload.get("areas", []):
        try:
            area["scout_url"] = links.area_url(str(area["slug"]), origin)
        except links.LinkError:
            # The slug is not a valid link slug. The area gets no link.
            area["scout_url"] = None
    slugs = ",".join(a["slug"] for a in payload.get("areas", []))
    payload["scout_url"] = f"{origin}/compare?areas={quote(slugs, safe=',')}"
    payload["how_to_use"] = (
        "These are Scout facts. Name the source and the period of each value in your answer. "
        "Label them as Scout data."
    )
    return payload


async def _run(tool: str, fn: Any, *args: Any, **kwargs: Any) -> str:
    from scout.mcp import server  # Import here: server.py imports this module.

    ctx = server.current()
    started = time.monotonic()
    origin = cfg.issuer(ctx.settings.public_origin)
    status = "ok"
    async with ctx.pools.app.connection() as conn:
        try:
            payload = _links(await fn(conn, *args, **kwargs), origin)
            result = json.dumps(filter_result(payload), ensure_ascii=False, default=str)
        except compare.CompareError as exc:
            status = "error"
            result = json.dumps({"error": str(exc)}, ensure_ascii=False)
        await write_call_audit(
            conn,
            ctx,
            tool,
            status,
            started=started,
            error_code=None if status == "ok" else "compare_error",
            result_bytes=len(result.encode("utf-8")),
            result_rows=1,
        )
    return result


async def compare_areas(
    areas: list[str] | None = None,
    measures: list[str] | None = None,
    location: dict[str, Any] | None = None,
) -> str:
    """Return the area cards for 1 to 4 areas as JSON text."""
    try:
        keys = _keys(areas, location)
    except compare.CompareError as exc:
        return json.dumps({"error": str(exc)})
    wanted = [m for m in (measures or []) if isinstance(m, str) and m][:40]
    return await _run("compare_areas", compare.compare_areas, keys, wanted or None)


async def get_market_trend(
    measure: str,
    areas: list[str] | None = None,
    source: str | None = None,
    months: int = 60,
    location: dict[str, Any] | None = None,
) -> str:
    """Return one market measure, or the listing history, by period as JSON text."""
    try:
        keys = _keys(areas, location)
    except compare.CompareError as exc:
        return json.dumps({"error": str(exc)})
    listing_key = compare.listing_metric_key(measure)
    if listing_key is not None:
        days = max(7, min(compare.MAX_TREND_DAYS, months * 31))
        bucket = "day" if days <= 120 else "week" if days <= 400 else "month"
        return await _run("get_market_trend", compare.listing_trend, keys, days=days, bucket=bucket)
    return await _run("get_market_trend", compare.market_trend, keys, measure, source, months=months)


def register(server: Any) -> None:
    """Add the two tools to the MCP server."""
    server.tool(
        name="compare_areas",
        title="Compare areas",
        description=COMPARE_AREAS_DESCRIPTION,
        annotations=COMPARE_ANNOTATIONS,
        structured_output=False,
    )(compare_areas)
    server.tool(
        name="get_market_trend",
        title="Market trend",
        description=GET_MARKET_TREND_DESCRIPTION,
        annotations=TREND_ANNOTATIONS,
        structured_output=False,
    )(get_market_trend)
