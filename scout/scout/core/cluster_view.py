"""Amenity clusters for the map, the listing card, the listing filter and the MCP read tool (AI-11b).

Design: docs/rebuild/design/subsystem-area-intel.md sections 7.6 and 7.5. PLAN.md section 13.5, row AI-11b:
the MCP server has the read tool get_clusters only. A person edits a rule in the UI only.

This module gives:
- ParamsIn and RuleIn: the checked input of a live query and of a saved rule.
- controls(): the data of the cluster controls (presets, saved rules, check boxes, block distances).
- cluster_rows(): one call of core.amenity_clusters() with the popup values of each cluster.
- place_list(): the places of one cluster with each status and its reason.
- create_rule(), update_rule() and delete_rule(): rule edits with one change set and audit rows.
- listing_lines(): "inside" or the distance from one listing to the nearest stored cluster of each rule.
- listing_distances(): the same distance for each listing, for the listing filter in the browser.

The stored clusters come from the recompute job (scout.jobs.cluster_recompute). The job runs each hour
and writes a rule again after a rule edit. No function of this module sends a request.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator

from scout.core import clusters as cl
from scout.core.place_status import status_reason, user_actor

Category = Literal["restaurant", "fast_food", "coffee", "wine_bar", "winery", "brewery", "bar"]
ALLOWED_CATEGORIES: tuple[str, ...] = (
    "restaurant",
    "fast_food",
    "coffee",
    "wine_bar",
    "winery",
    "brewery",
    "bar",
)
#: The five check boxes of design section 7.6, in the order of the design, and "Bar" (CLU-02).
CATEGORY_GROUPS: tuple[dict[str, Any], ...] = (
    {"key": "restaurant", "label": "Restaurant", "categories": ["restaurant"]},
    {"key": "coffee", "label": "Coffee shop", "categories": ["coffee"]},
    {"key": "wine", "label": "Wine bar", "categories": ["wine_bar", "winery"]},
    {"key": "brewery", "label": "Brewery", "categories": ["brewery"]},
    {"key": "fast_food", "label": "Fast food", "categories": ["fast_food"]},
    {"key": "bar", "label": "Bar", "categories": ["bar"]},
)
#: created_by of the two seeded rules "Your rule" and "Suggested" (migration 0500_ai_11a_clusters.sql).
PRESET_ACTOR = "migration:ai-11a"
EDIT_ROLES = frozenset({"admin", "member"})
MAX_RULES = 20
MAX_PLACE_IDS = 500
MAX_UNITS_ACRE = 100.0
MAX_RES_UNITS = 100_000.0
REGION_LABEL = {"utah": "Utah", "boise": "Boise"}
RULE_TABLE = "core.cluster_rule"
DEFAULT_ROUTE = "clusters.rules"
#: Columns of core.cluster_rule that a person can change. The audit log gets one row for each changed column.
RULE_COLUMNS: tuple[str, ...] = (
    "name",
    "intent",
    "color",
    "categories",
    "min_count",
    "eps_m",
    "res_mode",
    "res_dist_m",
    "min_res_units",
    "min_units_acre",
    "include_unknown",
    "exclude_chains",
    "region",
    "require_groups",
)


class ClusterRuleError(Exception):
    """A rule request breaks a rule. The message is safe to show to the person."""


class RuleNotFound(ClusterRuleError):
    """The rule does not exist."""


class RuleConflict(ClusterRuleError):
    """The request conflicts with a stored rule or with a limit."""


class RuleForbidden(ClusterRuleError):
    """The role of the caller cannot change a rule."""


class ParamsIn(BaseModel):
    """Values of one cluster query. The defaults are "Your rule" (design section 7.6)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    categories: tuple[Category, ...] = Field(
        default=cl.YOUR_RULE.categories,  # type: ignore[assignment]
        min_length=1,
        max_length=len(ALLOWED_CATEGORIES),
    )
    min_count: Annotated[StrictInt, Field(ge=cl.MIN_COUNT_RANGE[0], le=cl.MIN_COUNT_RANGE[1])] = 3
    #: None: the block distance of each rule area ("1 block for this area").
    eps_m: Annotated[float, Field(ge=cl.EPS_RANGE_M[0], le=cl.EPS_RANGE_M[1])] | None = None
    res_mode: Literal["off", "count", "density"] = "count"
    #: None: the cluster distance.
    res_dist_m: Annotated[float, Field(gt=0, le=cl.RES_DIST_MAX_M)] | None = None
    min_res_units: Annotated[float, Field(ge=0, le=MAX_RES_UNITS)] = 1
    min_units_acre: Annotated[float, Field(ge=0, le=MAX_UNITS_ACRE)] = 3
    include_unknown: StrictBool = False
    exclude_chains: StrictBool = False
    region: Literal["utah", "boise"] | None = None
    #: Required category groups (CLU-02). A cluster needs a place of each group. Empty: no requirement.
    require_groups: tuple[
        Annotated[tuple[Category, ...], Field(min_length=1, max_length=len(ALLOWED_CATEGORIES))], ...
    ] = Field(default=(), max_length=cl.MAX_REQUIRE_GROUPS)

    @field_validator("categories")
    @classmethod
    def _unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("Each category must occur one time only.")
        return value

    @model_validator(mode="after")
    def _groups(self) -> ParamsIn:
        cl.check_groups(self.require_groups, tuple(self.categories))
        return self

    def to_params(self) -> cl.ClusterParams:
        return cl.ClusterParams(**{k: getattr(self, k) for k in type(self).param_names()})

    @classmethod
    def param_names(cls) -> tuple[str, ...]:
        return tuple(ParamsIn.model_fields)


class RuleIn(ParamsIn):
    """Body of a create or an update of a saved rule."""

    name: Annotated[str, Field(min_length=1, max_length=200)]
    intent: Literal["live_near", "avoid"]
    color: Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value or len(value) > 80:
            raise ValueError("The name must have from 1 to 80 characters.")
        return value

    @field_validator("color")
    @classmethod
    def _color(cls, value: str) -> str:
        return value.upper()

    def columns(self) -> dict[str, Any]:
        """Return the column values of core.cluster_rule."""
        values = self.model_dump()
        values["categories"] = list(self.categories)
        values["require_groups"] = Jsonb([list(g) for g in self.require_groups])
        return {c: values[c] for c in RULE_COLUMNS}


def cluster_id(part_key: str, cluster_no: int) -> str:
    """Return the id text of one cluster. The id is stable only for one set of rule values."""
    return f"{part_key}:{cluster_no}"


def _num(value: float) -> float | int:
    return int(value) if float(value).is_integer() else float(value)


def params_view(params: cl.ClusterParams) -> dict[str, Any]:
    """Return the rule values as JSON types."""
    return {
        "categories": list(params.categories),
        "min_count": params.min_count,
        "eps_m": None if params.eps_m is None else _num(params.eps_m),
        "res_mode": params.res_mode,
        "res_dist_m": None if params.res_dist_m is None else _num(params.res_dist_m),
        "min_res_units": _num(params.min_res_units),
        "min_units_acre": _num(params.min_units_acre),
        "include_unknown": params.include_unknown,
        "exclude_chains": params.exclude_chains,
        "region": params.region,
        "require_groups": [list(g) for g in params.require_groups],
    }


def preset_views() -> list[dict[str, Any]]:
    """Return the two presets of design section 7.6. "Your rule" is first."""
    return [{"key": p.key, "name": p.name, "params": params_view(p.params)} for p in cl.PRESETS]


def rule_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """Shape one core.cluster_rule row with its recompute state."""
    stored = None
    if row.get("computed_at") is not None:
        stored = {
            "computed_at": row["computed_at"].isoformat(),
            "n_clusters": row["n_clusters"],
            "n_places": row["n_places"],
            # The recompute job writes the rule again in the hour after an edit.
            "stale": row["updated_at"] > row["computed_at"],
        }
    return {
        "id": row["id"],
        "name": row["name"],
        "intent": row["intent"],
        "color": row["color"].upper(),
        "preset": row["created_by"] == PRESET_ACTOR,
        "params": params_view(cl.ClusterParams.from_rule(row)),
        "created_by": row["created_by"],
        "updated_at": row["updated_at"].isoformat(),
        "stored": stored,
    }


_RULES_SQL = """
SELECT r.*, s.computed_at, s.n_clusters, s.n_places
  FROM core.cluster_rule r LEFT JOIN core.cluster_rule_state s ON s.rule_id = r.id
"""
# The presets are first, then each other rule by name.
_RULES_ORDER = """
 ORDER BY (r.created_by = 'migration:ai-11a') DESC,
          CASE WHEN r.created_by = 'migration:ai-11a' THEN r.id END, lower(r.name), r.id
"""


async def list_rules(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return each saved rule. The two presets are first."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_RULES_SQL + _RULES_ORDER)  # type: ignore[arg-type]
    return [rule_view(r) for r in await cur.fetchall()]


async def get_rule(conn: AsyncConnection, rule_id: int) -> dict[str, Any]:
    """Return one saved rule. Raise RuleNotFound when it does not exist."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_RULES_SQL + " WHERE r.id = %s", (rule_id,))  # type: ignore[arg-type]
    row = await cur.fetchone()
    if row is None:
        raise RuleNotFound("The cluster rule does not exist.")
    return rule_view(row)


async def rule_areas(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Return the rule areas with the block distance of each."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT id, slug, name, region, block_m FROM core.area WHERE is_rule_area ORDER BY region DESC, id"
    )
    return [
        {
            **r,
            # The seed names end with "(rule area)". The UI shows the short name.
            "name": r["name"].removesuffix(" (rule area)"),
            "block_m": None if r["block_m"] is None else _num(r["block_m"]),
        }
        for r in await cur.fetchall()
    ]


async def controls(conn: AsyncConnection) -> dict[str, Any]:
    """Return the data of the cluster controls."""
    return {
        "presets": preset_views(),
        "rules": await list_rules(conn),
        "groups": [dict(g) for g in CATEGORY_GROUPS],
        "areas": await rule_areas(conn),
        "limits": {
            "min_count": list(cl.MIN_COUNT_RANGE),
            "eps_m": [int(cl.EPS_RANGE_M[0]), int(cl.EPS_RANGE_M[1])],
            "res_dist_m": [1, int(cl.RES_DIST_MAX_M)],
            "min_units_acre": [0, 20],
            "max_rules": MAX_RULES,
            "listing_distance_m": int(cl.LISTING_DISTANCE_M),
        },
    }


# ----------------------------------------------------------------------------------------- live query

_POINT = "ST_SetSRID(ST_MakePoint(%(loc_lon)s, %(loc_lat)s), 4326)::geography"
# The function call text of scout.core.clusters. It has no outside value.
_FN = cl._FN  # noqa: SLF001

_ROWS_SQL = """
SELECT c.part_key, c.cluster_no, c.n_places, c.n_restaurant, c.n_fast_food, c.n_coffee, c.n_wine, c.n_brewery,
       c.n_bar, c.res_units, c.buffer_acres, c.units_per_acre, c.place_ids,
       ST_Length(ST_LongestLine(c.shape_m, c.shape_m)) AS length_m,
       ST_AsGeoJSON(c.shape, 6) AS geojson,
       ST_Y(ct.pt) AS lat, ST_X(ct.pt) AS lon,
       {distance} AS distance_m
  FROM {fn} c
 CROSS JOIN LATERAL (SELECT ST_Transform(ST_PointOnSurface(c.shape_m), 4326) AS pt) ct
 WHERE {where}
 ORDER BY {order}
"""


async def cluster_rows(
    conn: AsyncConnection,
    params: cl.ClusterParams,
    *,
    point: tuple[float, float, float] | None = None,
    area_id: int | None = None,
) -> list[dict[str, Any]]:
    """Call the cluster function one time and return each cluster with its popup values.

    point is (lat, lon, radius in meters): only the clusters within the radius, nearest first.
    area_id: only the clusters that touch the area. No location: each cluster, largest first.
    The function writes nothing.
    """
    args: dict[str, Any] = params.sql_args()
    where, distance, order = "true", "NULL::float8", "c.n_places DESC, c.part_key, c.cluster_no"
    if point is not None:
        args.update(loc_lat=point[0], loc_lon=point[1], loc_radius=point[2])
        where = f"ST_DWithin(c.shape::geography, {_POINT}, %(loc_radius)s)"
        distance = f"ST_Distance(c.shape::geography, {_POINT})"
        order = "distance_m, c.n_places DESC, c.part_key, c.cluster_no"
    elif area_id is not None:
        args["loc_area"] = area_id
        where = (
            "ST_Intersects(c.shape::geography, (SELECT a.geom FROM core.area a WHERE a.id = %(loc_area)s))"
        )
    areas = {f"a{a['id']}": a for a in await rule_areas(conn)}
    cur = conn.cursor(row_factory=dict_row)
    query = _ROWS_SQL.format(fn=_FN, where=where, distance=distance, order=order)  # noqa: S608 - constants only.
    await cur.execute(query, args)  # type: ignore[arg-type]
    out: list[dict[str, Any]] = []
    for r in await cur.fetchall():
        area = areas.get(r["part_key"])
        eps = params.eps_m if params.eps_m is not None else (area or {}).get("block_m")
        out.append(
            {
                "id": cluster_id(r["part_key"], r["cluster_no"]),
                "area": area["name"] if area else REGION_LABEL.get(r["part_key"], r["part_key"]),
                "eps_m": None if eps is None else _num(eps),
                "n_places": r["n_places"],
                "counts": cl.group_counts(
                    r["n_places"],
                    r["n_restaurant"],
                    r["n_fast_food"],
                    r["n_coffee"],
                    r["n_wine"],
                    r["n_brewery"],
                    r["n_bar"] if params.has_bar else None,
                ),
                "homes": round(float(r["res_units"]), 1),
                "acres": round(float(r["buffer_acres"]), 2),
                "units_per_acre": None
                if r["units_per_acre"] is None
                else round(float(r["units_per_acre"]), 3),
                "length_m": round(float(r["length_m"])),
                "lat": round(float(r["lat"]), 6),
                "lon": round(float(r["lon"]), 6),
                "distance_m": None if r["distance_m"] is None else round(float(r["distance_m"])),
                "place_ids": list(r["place_ids"]),
                "geometry": json.loads(r["geojson"]),
            }
        )
    return out


def feature_collection(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Return the clusters as a GeoJSON feature collection for the map."""
    features = []
    for r in rows:
        props = {k: v for k, v in r.items() if k not in ("geometry", "distance_m")}
        features.append({"type": "Feature", "id": r["id"], "geometry": r["geometry"], "properties": props})
    return {"type": "FeatureCollection", "features": features}


_PLACES_SQL = """
SELECT p.id, p.name, p.category, p.status, p.brand, p.status_user, p.status_osm, p.fsq_date_closed,
       p.status_overture, ST_Y(p.geom::geometry) AS lat, ST_X(p.geom::geometry) AS lon
  FROM core.place p
 WHERE p.id = ANY(%s::bigint[]) AND p.hidden_at IS NULL AND p.review_state = 'accepted'
 ORDER BY p.name, p.id
"""


async def place_list(conn: AsyncConnection, place_ids: Sequence[int]) -> list[dict[str, Any]]:
    """Return the visible places of the ids with each status and its reason (the cluster popup)."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_PLACES_SQL, (list(place_ids)[:MAX_PLACE_IDS],))
    out = []
    for r in await cur.fetchall():
        reason = status_reason(r)
        out.append(
            {
                "id": r["id"],
                "name": r["name"],
                "category": r["category"],
                "chain": r["brand"] is not None,
                # The database value is the truth. status_reason() gives the same value.
                "status": r["status"],
                "reason": reason.reason,
                "reason_text": reason.text,
                "lat": r["lat"],
                "lon": r["lon"],
            }
        )
    return out


# ----------------------------------------------------------------------------------------- rule edits


def _check_role(role: str) -> None:
    if role not in EDIT_ROLES:
        raise RuleForbidden("Only a member or the admin can change a cluster rule.")


async def _change_set(conn: AsyncConnection, actor: str) -> int:
    cur = await conn.execute(
        "INSERT INTO ops.change_set (actor, origin) VALUES (%s, 'ui') RETURNING id", (actor,)
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


_AUDIT_SQL = """
INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field, old_value, new_value,
                           change_set_id)
VALUES (%s, 'ui', %s, 'core.cluster_rule', %s, %s, %s, %s, %s, %s)
"""


def _json(value: Any) -> Jsonb | None:
    return None if value is None else Jsonb(value)


async def _name_taken(conn: AsyncConnection, name: str, own_id: int | None) -> bool:
    cur = await conn.execute(
        "SELECT 1 FROM core.cluster_rule WHERE lower(name) = lower(%s) AND id IS DISTINCT FROM %s",
        (name, own_id),
    )
    return await cur.fetchone() is not None


def _stored_values(row: Mapping[str, Any]) -> dict[str, Any]:
    """Return the editable column values of a rule row as JSON types."""
    view = params_view(cl.ClusterParams.from_rule(row))
    return {**view, "name": row["name"], "intent": row["intent"], "color": row["color"].upper()}


async def create_rule(
    conn: AsyncConnection, data: RuleIn, *, user_id: int, role: str, route: str = DEFAULT_ROUTE
) -> dict[str, Any]:
    """Save a new rule. Write one change set and one audit row. Return the rule."""
    _check_role(role)
    actor = user_actor(user_id)
    async with conn.transaction():
        # One rule edit at a time. The lock keeps the name check and the count check true.
        await conn.execute("LOCK TABLE core.cluster_rule IN SHARE ROW EXCLUSIVE MODE")
        cur = await conn.execute("SELECT count(*) FROM core.cluster_rule")
        count = await cur.fetchone()
        if count is not None and count[0] >= MAX_RULES:
            raise RuleConflict(f"Scout keeps {MAX_RULES} cluster rules at most. Delete a rule first.")
        if await _name_taken(conn, data.name, None):
            raise RuleConflict("A cluster rule with this name exists. Use a different name.")
        cols = {**data.columns(), "created_by": actor}
        names = ", ".join(cols)
        marks = ", ".join(f"%({c})s" for c in cols)
        cur = await conn.execute(
            f"INSERT INTO core.cluster_rule ({names}) VALUES ({marks}) RETURNING id",  # type: ignore[arg-type]  # noqa: S608 - column names are constants.
            cols,
        )
        row = await cur.fetchone()
        assert row is not None
        rule_id = int(row[0])
        rule = await get_rule(conn, rule_id)
        cs = await _change_set(conn, actor)
        new = {k: v for k, v in rule["params"].items()}
        new.update(name=rule["name"], intent=rule["intent"], color=rule["color"])
        await conn.execute(_AUDIT_SQL, (actor, route, str(rule_id), "insert", None, None, _json(new), cs))
    return rule


async def update_rule(
    conn: AsyncConnection, rule_id: int, data: RuleIn, *, user_id: int, role: str, route: str = DEFAULT_ROUTE
) -> dict[str, Any]:
    """Change a saved rule. Write one audit row for each changed column. Return the rule.

    A preset keeps its name. A request with no change writes nothing.
    """
    _check_role(role)
    actor = user_actor(user_id)
    async with conn.transaction():
        await conn.execute("LOCK TABLE core.cluster_rule IN SHARE ROW EXCLUSIVE MODE")
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute("SELECT * FROM core.cluster_rule WHERE id = %s", (rule_id,))
        old_row = await cur.fetchone()
        if old_row is None:
            raise RuleNotFound("The cluster rule does not exist.")
        if old_row["created_by"] == PRESET_ACTOR and data.name != old_row["name"]:
            raise RuleConflict("A preset rule keeps its name.")
        if await _name_taken(conn, data.name, rule_id):
            raise RuleConflict("A cluster rule with this name exists. Use a different name.")
        cols = data.columns()
        sets = ", ".join(f"{c} = %({c})s" for c in cols)
        cur2 = conn.cursor(row_factory=dict_row)
        await cur2.execute(
            f"UPDATE core.cluster_rule SET {sets} WHERE id = %(id)s RETURNING *",  # type: ignore[arg-type]  # noqa: S608 - column names are constants.
            {**cols, "id": rule_id},
        )
        new_row = await cur2.fetchone()
        assert new_row is not None
        old, new = _stored_values(old_row), _stored_values(new_row)
        changed = [c for c in RULE_COLUMNS if old[c] != new[c]]
        if changed:
            await conn.execute("UPDATE core.cluster_rule SET updated_at = now() WHERE id = %s", (rule_id,))
            cs = await _change_set(conn, actor)
            async with conn.cursor() as acur:
                await acur.executemany(
                    _AUDIT_SQL,
                    [
                        (actor, route, str(rule_id), "update", c, _json(old[c]), _json(new[c]), cs)
                        for c in changed
                    ],
                )
        return await get_rule(conn, rule_id)


async def delete_rule(
    conn: AsyncConnection, rule_id: int, *, user_id: int, role: str, route: str = DEFAULT_ROUTE
) -> None:
    """Delete a saved rule and its stored clusters. A preset cannot be deleted."""
    _check_role(role)
    actor = user_actor(user_id)
    async with conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute("SELECT * FROM core.cluster_rule WHERE id = %s FOR UPDATE", (rule_id,))
        row = await cur.fetchone()
        if row is None:
            raise RuleNotFound("The cluster rule does not exist.")
        if row["created_by"] == PRESET_ACTOR:
            raise RuleConflict("A preset rule cannot be deleted.")
        # The foreign keys delete the stored clusters and the recompute state of the rule.
        await conn.execute("DELETE FROM core.cluster_rule WHERE id = %s", (rule_id,))
        cs = await _change_set(conn, actor)
        await conn.execute(
            _AUDIT_SQL, (actor, route, str(rule_id), "delete", None, _json(_stored_values(row)), None, cs)
        )


# --------------------------------------------------------------------------- listing card and filter

_LINES_SQL = """
SELECT * FROM (
  SELECT DISTINCT ON (r.id) r.id AS rule_id, r.name AS rule_name, r.intent, r.color, r.created_by,
         lc.part_key, lc.cluster_no, lc.distance_m, c.n_places
    FROM core.listing_cluster lc
    JOIN core.cluster_rule r ON r.id = lc.rule_id
    JOIN core.amenity_cluster c
      ON c.rule_id = lc.rule_id AND c.part_key = lc.part_key AND c.cluster_no = lc.cluster_no
   WHERE lc.listing_id = %s
   ORDER BY r.id, lc.distance_m, lc.part_key, lc.cluster_no
) x
ORDER BY (x.created_by = 'migration:ai-11a') DESC,
         CASE WHEN x.created_by = 'migration:ai-11a' THEN x.rule_id END, lower(x.rule_name), x.rule_id
"""


async def listing_lines(conn: AsyncConnection, listing_id: int) -> list[dict[str, Any]] | None:
    """Return the nearest stored cluster of each saved rule within 800 m of the listing.

    Return None when the listing does not exist or is hidden.
    A rule with no cluster within 800 m gives no line.
    """
    cur = await conn.execute("SELECT 1 FROM core.listing WHERE id = %s AND hidden_at IS NULL", (listing_id,))
    if await cur.fetchone() is None:
        return None
    dcur = conn.cursor(row_factory=dict_row)
    await dcur.execute(_LINES_SQL, (listing_id,))
    return [
        {
            "rule_id": r["rule_id"],
            "rule_name": r["rule_name"],
            "intent": r["intent"],
            "color": r["color"].upper(),
            "cluster_id": cluster_id(r["part_key"], r["cluster_no"]),
            "n_places": r["n_places"],
            "inside": r["distance_m"] <= 0,
            "distance_m": round(float(r["distance_m"])),
        }
        for r in await dcur.fetchall()
    ]


_DISTANCES_SQL = """
SELECT lc.listing_id, r.intent, round(min(lc.distance_m))::int AS distance_m
  FROM core.listing_cluster lc
  JOIN core.cluster_rule r ON r.id = lc.rule_id
  JOIN core.listing l ON l.id = lc.listing_id AND l.hidden_at IS NULL
 GROUP BY lc.listing_id, r.intent
"""


async def listing_distances(conn: AsyncConnection) -> dict[str, Any]:
    """Return the distance from each listing to the nearest stored cluster of each intent, 800 m or less.

    The web app applies the listing filter "near a Live-near cluster" and "not near an Avoid cluster" with it.
    """
    out: dict[str, Any] = {"live_near": {}, "avoid": {}, "max_m": int(cl.LISTING_DISTANCE_M)}
    cur = await conn.execute(_DISTANCES_SQL)
    for listing_id, intent, distance in await cur.fetchall():
        out[intent][str(listing_id)] = distance
    return out
