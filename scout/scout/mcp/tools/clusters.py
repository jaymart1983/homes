"""Read tool get_clusters on /mcp (work package AI-11b, PLAN.md sections 7.2 and 13.5).

The tool returns the amenity clusters for a saved rule, a preset or the given values. It is a read tool:
it writes no rule and queues no job. A person edits a rule in the Scout UI only (owner decision).
The MCP server has no save_cluster_rule tool.

This module needs the tool base of work package MCP-02 (scout.mcp.tools.base, phase 2).
read_tools.py adds TOOLS of this module to the tool list of /mcp.
"""

from __future__ import annotations

import dataclasses
from typing import Annotated, Any, Literal

from pydantic import Field

from scout.core import cluster_view as cv
from scout.core import clusters as cl
from scout.core import links
from scout.mcp.tools.base import (
    Call,
    CursorArg,
    LimitArg,
    LocationArg,
    Page,
    ToolInputError,
    add_read_tool,
    resolve_location,
    run_tool,
)

HOW_TO_USE = (
    "These are amenity clusters from Scout data: groups of open restaurants, coffee shops, wine bars and "
    "breweries within 1 block, with homes nearby. Label them as Scout data. Give the map_url of each cluster "
    "that you name. A distance is a straight line. The user changes a rule in the Homes app, not through you."
)

GET_CLUSTERS_DESCRIPTION = (
    "Use when: the user asks where restaurants, coffee shops, wine bars or breweries group together, which "
    "walkable food and drink areas are near a point or in an area, or what a saved cluster rule shows. "
    "Do not use when: the user asks for single places (use search_places) or for homes for sale (use "
    "search_listings). This tool cannot save or change a rule. "
    "Returns: JSON text with the rule that was used, the saved rules, and the clusters: place count, count "
    "for each category, homes nearby, homes for each acre, length in meters, center point, map_url and, with "
    "include_places, the places with their open status. 50 or fewer for each page, with next_cursor. "
    "Give rule_id for a saved rule, or preset, or no rule for the preset 'your_rule'. A preset has the "
    "values that the user stored for it in the Homes app. Each other value "
    "replaces that value of the rule for this call only. "
    "Optional location argument: lat and lon with radius_m (default 2000, 50000 or less) gives only the "
    "clusters inside the circle, nearest first. area gives only the clusters that touch that area."
)

#: Places in one cluster of the result with include_places.
MAX_PLACES_PER_CLUSTER = 10
QUERY_TIMEOUT_MS = 15_000

Category = Literal["restaurant", "fast_food", "coffee", "wine_bar", "winery", "brewery", "bar"]


def _cluster_item(row: dict[str, Any], origin: str) -> dict[str, Any]:
    item: dict[str, Any] = {
        "cluster_id": row["id"],
        "rule_area": row["area"],
        "place_count": row["n_places"],
        "counts": row["counts"],
        "homes_nearby": row["homes"],
        "homes_per_acre": row["units_per_acre"],
        "length_m": row["length_m"],
        "block_distance_m": row["eps_m"],
        "center": {"lat": row["lat"], "lon": row["lon"]},
        "map_url": links.map_url(center=(row["lat"], row["lon"]), zoom=16, origin=origin),
    }
    if row["distance_m"] is not None:
        item["distance_m"] = row["distance_m"]
    return item


async def get_clusters(
    location: LocationArg = None,
    rule_id: Annotated[
        int | None, Field(ge=1, le=2**31 - 1, description="Id of a saved rule (see saved_rules in a result).")
    ] = None,
    preset: Annotated[
        Literal["your_rule", "suggested"] | None,
        Field(description="A preset when no rule_id is given. Default: your_rule."),
    ] = None,
    categories: Annotated[
        list[Category] | None, Field(min_length=1, max_length=7, description="Place categories that count.")
    ] = None,
    min_count: Annotated[
        int | None, Field(ge=2, le=10, description="Minimum places within the distance, the place included.")
    ] = None,
    distance_m: Annotated[
        int | None,
        Field(ge=50, le=400, description="Cluster distance in meters. Default: 1 block of each area."),
    ] = None,
    include_unknown: Annotated[
        bool | None, Field(description="Set true to count places with an unknown open status.")
    ] = None,
    exclude_chains: Annotated[bool | None, Field(description="Set true to leave chains out.")] = None,
    homes_mode: Annotated[
        Literal["off", "count", "density"] | None,
        Field(
            description="Homes test: off, count (1 or more homes nearby) or density (homes for each acre)."
        ),
    ] = None,
    region: Annotated[Literal["utah", "boise"] | None, Field(description="Only this region.")] = None,
    include_places: Annotated[
        bool, Field(description="Set true to get 10 or fewer places of each cluster with their status.")
    ] = False,
    limit: LimitArg = 20,
    cursor: CursorArg = None,
) -> str:
    """Return the amenity clusters as JSON text."""
    args = dict(locals())

    async def body(call: Call) -> Page:
        offset = call.offset()
        place = await resolve_location(call.conn, location)
        rules = await cv.list_rules(call.conn)
        used: dict[str, Any]
        if rule_id is not None:
            found = next((r for r in rules if r["id"] == rule_id), None)
            if found is None:
                names = ", ".join(f"{r['id']} ({r['name']})" for r in rules)
                raise ToolInputError(
                    "unknown_rule", f"Scout has no cluster rule with that id. The saved rules are: {names}."
                )
            params = cl.ClusterParams(**found["params"])
            used = {"rule_id": found["id"], "name": found["name"], "intent": found["intent"]}
        else:
            chosen = next(p for p in cl.PRESETS if p.key == (preset or "your_rule"))
            # A preset uses the values of its seeded rule, as the UI does. A person can change that
            # rule in the UI (test T-C1). The values of the code apply only when no seeded rule exists.
            seeded = next((r for r in rules if r["preset"] and r["name"] == chosen.name), None)
            if seeded is not None:
                params = cl.ClusterParams(**seeded["params"])
                used = {
                    "preset": chosen.key,
                    "rule_id": seeded["id"],
                    "name": chosen.name,
                    "intent": seeded["intent"],
                }
            else:
                params = chosen.params
                used = {"preset": chosen.key, "name": chosen.name, "intent": "live_near"}
        changes: dict[str, Any] = {
            "categories": None if categories is None else tuple(dict.fromkeys(categories)),
            "min_count": min_count,
            "eps_m": None if distance_m is None else float(distance_m),
            "include_unknown": include_unknown,
            "exclude_chains": exclude_chains,
            "res_mode": homes_mode,
            "region": region,
        }
        changes = {k: v for k, v in changes.items() if v is not None}
        if "categories" in changes and params.require_groups:
            # A required group keeps only the categories of this call. A group with no category is removed.
            kept = (tuple(c for c in g if c in changes["categories"]) for g in params.require_groups)
            params = dataclasses.replace(params, require_groups=tuple(g for g in kept if g))
        try:
            params = params.replace(**changes)
        except ValueError as exc:
            raise ToolInputError("invalid_argument", str(exc)) from None
        used["changed_for_this_call"] = sorted(changes)
        used["values"] = cv.params_view(params)

        await call.conn.execute(f"SET LOCAL statement_timeout = {QUERY_TIMEOUT_MS}")  # type: ignore[arg-type]
        point = None
        area_id = None
        if place is not None and place.is_point:
            point = (float(place.lat), float(place.lon), float(place.radius_m or 0))  # type: ignore[arg-type]
        elif place is not None:
            area_id = place.area_id
        rows = await cv.cluster_rows(call.conn, params, point=point, area_id=area_id)
        page = rows[offset : offset + limit]
        items = [_cluster_item(r, call.origin) for r in page]
        if include_places:
            wanted = {r["id"]: r["place_ids"][:MAX_PLACES_PER_CLUSTER] for r in page}
            ids = sorted({i for part in wanted.values() for i in part})
            by_id = {p["id"]: p for p in await cv.place_list(call.conn, ids)} if ids else {}
            for item, row in zip(items, page, strict=True):
                item["places"] = [
                    {
                        "place_id": p["id"],
                        "name": p["name"],
                        "category": p["category"],
                        "status": p["status"],
                        "status_reason": p["reason"],
                        "scout_url": links.place_url(p["id"], call.origin),
                    }
                    for p in (by_id.get(i) for i in wanted[row["id"]])
                    if p is not None
                ]
                item["places_more"] = max(0, row["n_places"] - len(item["places"]))
        payload = {
            "how_to_use": HOW_TO_USE,
            "rule": used,
            "saved_rules": [{"rule_id": r["id"], "name": r["name"], "intent": r["intent"]} for r in rules],
            "location": place.as_dict(call.origin) if place is not None else None,
            "total": len(rows),
            "clusters": items,
        }
        return Page(
            payload,
            items_key="clusters",
            offset=offset,
            has_more=offset + limit < len(rows),
            fingerprint=call.fingerprint(),
        )

    return await run_tool("get_clusters", args, body)


TOOLS = (("get_clusters", "Homes amenity clusters", GET_CLUSTERS_DESCRIPTION, get_clusters),)


def register(server: Any) -> None:
    """Add get_clusters to the MCP server."""
    for name, title, description, fn in TOOLS:
        add_read_tool(server, fn, name=name, title=title, description=description)
