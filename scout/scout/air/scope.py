"""Scope of an AiR question (AIR-PLAN 3.2): the visible map, a Saved Area, a polygon or all areas.

The web app sends the map scope (MapScope of lib/scope/scope.svelte.ts) with each message. The server
stores it on the message. A tool gets a simple scope argument ("area", "view" or "all") and optionally an
area_id or a polygon. This module resolves that argument from the stored snapshot.

Rules (owner, 2026-11-18): AiR and AiF always have all the data. The focus of the user is the selected
Saved Area, else the visible map. The tools use that focus by default.
- "area": the listings inside a Saved Area (scout.core.saved_areas), and its shape for places, events and
  clusters. The area is area_id, else the selected area. A polygon of the tool input wins over both.
  With no area, the scope falls back to "view" and the result says so.
- "view": the filtered listings in view (visible_listing_ids, 500 or fewer). With no ids, the map bounds.
  Places and events always use the bounds.
- "all": no area limit.
The old value "saved_area" means "area".
The snapshot comes from the browser. Each value is checked here. A bad value is ignored.
"""

from __future__ import annotations

import importlib
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from psycopg import AsyncConnection

log = logging.getLogger("scout.air.scope")

MODES = ("area", "view", "all")
#: Old names of a mode. A stored message or an old reply can use them.
ALIASES = {"saved_area": "area"}
MAX_IDS = 500
#: The listings of an area scope, at most.
MAX_AREA_IDS = 5000
SAVED_AREAS_MODULE = "scout.core.saved_areas"

Bounds = tuple[float, float, float, float]


@dataclass
class Resolved:
    """A resolved scope. listing_ids None: no id limit. bounds None: no area limit."""

    mode: str
    listing_ids: list[int] | None = None
    bounds: Bounds | None = None
    area_name: str | None = None
    notes: list[str] = field(default_factory=list)
    #: The GeoJSON Polygon or MultiPolygon of an area scope. Places, events and clusters use it.
    geometry: dict[str, Any] | None = None
    area_id: int | None = None

    def describe(self) -> dict[str, Any]:
        out: dict[str, Any] = {"mode": self.mode}
        if self.area_id:
            out["area_id"] = self.area_id
        if self.area_name:
            out["saved_area"] = self.area_name
        if self.bounds is not None:
            out["bounds"] = [round(v, 5) for v in self.bounds]
        if self.listing_ids is not None:
            out["listing_ids_in_scope"] = len(self.listing_ids)
        if self.notes:
            out["notes"] = list(self.notes)
        return out


def clean_bounds(value: Any) -> Bounds | None:
    """Return (west, south, east, north) when the value is a valid box. Else None."""
    if not isinstance(value, list | tuple) or len(value) != 4:
        return None
    try:
        west, south, east, north = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (west, south, east, north)):
        return None
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        return None
    return west, south, east, north


def clean_ids(value: Any, limit: int = MAX_IDS) -> list[int]:
    """Return the positive integer ids of a list, in order, with no repeat, limit or fewer."""
    out: list[int] = []
    seen: set[int] = set()
    if not isinstance(value, list):
        return out
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or not 0 < item < 2**62:
            continue
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def norm_mode(value: Any) -> str | None:
    """Return the mode of a scope argument ("saved_area" becomes "area"), or None for an unknown value."""
    if not isinstance(value, str):
        return None
    value = ALIASES.get(value, value)
    return value if value in MODES else None


def clean_snapshot(raw: Any) -> dict[str, Any]:
    """Return a checked copy of a MapScope snapshot with only the known keys."""
    snap = raw if isinstance(raw, Mapping) else {}
    mode = norm_mode(snap.get("mode")) or "view"
    area_id = snap.get("saved_area_id")
    if isinstance(area_id, bool) or not isinstance(area_id, int) or area_id <= 0:
        area_id = None
    name = snap.get("saved_area_name")
    name = " ".join(name.split())[:60] if isinstance(name, str) and area_id else None
    zoom = snap.get("zoom")
    zoom = (
        float(zoom)
        if isinstance(zoom, int | float) and not isinstance(zoom, bool) and 0 <= zoom <= 24
        else None
    )
    total = snap.get("visible_listing_total")
    total = total if isinstance(total, int) and not isinstance(total, bool) and total >= 0 else 0
    layers = [str(v)[:40] for v in snap.get("layers") or [] if isinstance(v, str)][:30]
    selected = snap.get("selected")
    sel: dict[str, Any] | None = None
    if isinstance(selected, Mapping) and selected.get("type") in ("listing", "place", "event", "cluster"):
        sid = selected.get("id")
        if isinstance(sid, int | str) and not isinstance(sid, bool) and len(str(sid)) <= 40:
            sel = {"type": selected["type"], "id": sid}
    bounds = clean_bounds(snap.get("bounds"))
    area_bounds = clean_bounds(snap.get("saved_area_bounds")) if area_id else None
    return {
        "mode": mode,
        "bounds": list(bounds) if bounds else None,
        "zoom": zoom,
        "saved_area_id": area_id,
        "saved_area_name": name,
        "saved_area_bounds": list(area_bounds) if area_bounds else None,
        "visible_listing_ids": clean_ids(snap.get("visible_listing_ids")),
        "visible_listing_total": total,
        "layers": layers,
        "selected": sel,
    }


def default_mode(snapshot: Mapping[str, Any]) -> str:
    """Return the mode of the snapshot. An area mode without an area becomes view."""
    mode = norm_mode(snapshot.get("mode")) or "view"
    if mode == "area" and not snapshot.get("saved_area_id"):
        return "view"
    return mode


def _saved_areas() -> Any:
    try:
        return importlib.import_module(SAVED_AREAS_MODULE)
    except ImportError:
        return None


def _box_of(geometry: Mapping[str, Any]) -> Bounds | None:
    """Return the box (west, south, east, north) of a GeoJSON Polygon or MultiPolygon."""
    coords = geometry.get("coordinates") or []
    parts = [coords] if geometry.get("type") == "Polygon" else coords
    xs = [float(p[0]) for part in parts for ring in part for p in ring]
    ys = [float(p[1]) for part in parts for ring in part for p in ring]
    return clean_bounds([min(xs), min(ys), max(xs), max(ys)]) if xs else None


async def resolve(
    conn: AsyncConnection,
    snapshot: Mapping[str, Any] | None,
    mode: str,
    *,
    area_id: int = 0,
    polygon: Mapping[str, Any] | None = None,
) -> Resolved:
    """Resolve a scope argument against the stored snapshot of the user message.

    area_id: a Saved Area for the mode "area" (0: the selected area). polygon: a GeoJSON Polygon or
    MultiPolygon of the tool input. It makes the mode "area". Raise ValueError for a bad polygon.
    """
    snap = clean_snapshot(snapshot or {})
    picked = norm_mode(mode) or default_mode(snap)
    module = _saved_areas()
    if polygon and module is not None:
        try:
            geometry = await module.clean_geometry(conn, dict(polygon), allow_multi=True)
        except module.SavedAreaError as exc:
            raise ValueError(str(exc)) from None
        return Resolved(
            "area",
            listing_ids=await module.ids_in_geometry(conn, geometry, MAX_AREA_IDS),
            bounds=_box_of(geometry),
            area_name="polygon of the request",
            geometry=geometry,
        )
    if picked == "all":
        return Resolved("all")
    if picked == "area":
        wanted = area_id if isinstance(area_id, int) and area_id > 0 else snap["saved_area_id"]
        if wanted and module is not None:
            area = await module.get_area(conn, wanted)
            if area is not None:
                ids = clean_ids(list(await module.listing_ids(conn, wanted)), limit=MAX_AREA_IDS)
                return Resolved(
                    "area",
                    listing_ids=ids,
                    bounds=clean_bounds(area.get("bounds")),
                    area_name=str(area.get("name") or snap["saved_area_name"] or ""),
                    geometry=area.get("geometry"),
                    area_id=int(wanted),
                )
        note = (
            f"Saved Area {wanted} does not exist. AiR used the visible map."
            if area_id and area_id > 0
            else "No Saved Area is selected. AiR used the visible map."
        )
        resolved = _view(snap)
        resolved.notes.append(note)
        return resolved
    return _view(snap)


def _view(snap: Mapping[str, Any]) -> Resolved:
    bounds = clean_bounds(snap.get("bounds"))
    ids = list(snap.get("visible_listing_ids") or [])
    resolved = Resolved("view", listing_ids=ids or None, bounds=bounds)
    total = int(snap.get("visible_listing_total") or 0)
    if ids and total > len(ids):
        resolved.notes.append(f"The map shows {total} listings. AiR got the first {len(ids)}.")
    if not ids and bounds is None:
        resolved.notes.append("The map sent no view. AiR used all areas.")
        resolved.mode = "all"
    return resolved


def context_line(snapshot: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return the short scope context for the model: no id list, rounded bounds.

    default_scope is the focus of the user: "area" when a Saved Area is selected, else "view".
    The context has both the selected area and the visible map bounds.
    """
    snap = clean_snapshot(snapshot or {})
    out: dict[str, Any] = {"default_scope": default_mode(snap)}
    if snap["saved_area_id"]:
        area: dict[str, Any] = {"id": snap["saved_area_id"], "name": snap["saved_area_name"]}
        if snap["saved_area_bounds"]:
            area["bbox"] = [round(v, 4) for v in snap["saved_area_bounds"]]
        out["saved_area"] = area
    if snap["bounds"]:
        out["view_bounds"] = [round(v, 4) for v in snap["bounds"]]
    if snap["zoom"] is not None:
        out["zoom"] = round(snap["zoom"], 1)
    out["listings_in_view"] = snap["visible_listing_total"] or len(snap["visible_listing_ids"])
    if snap["layers"]:
        out["layers"] = snap["layers"]
    if snap["selected"]:
        out["selected"] = snap["selected"]
    return out
