"""Amenity clusters: rule values, presets, the function call and the stored clusters (work package AI-11a).

Design: docs/rebuild/design/subsystem-area-intel.md sections 6.7 and 7.3 to 7.7.

The database function core.amenity_clusters() does the spatial work (migration 0500_ai_11a_clusters.sql).
This module gives:
- ClusterParams: the checked values of one rule. The limits are the limits of core.cluster_rule.
- YOUR_RULE and SUGGESTED: the two presets of design section 7.6.
- find_clusters(): one call of the function. The app uses it for the live map query (AI-11b).
- recompute_rule() and recompute_stale(): they write core.amenity_cluster, core.amenity_cluster_place
  and core.cluster_rule_state. Only the worker role can write these tables.
- measure(): the run time of the function (5 runs, median).
- density_report(): the Markdown table of the cluster densities for test T-C1.

No function of this module sends a request.

Stored count keys (core.amenity_cluster.counts): restaurant, fast_food, coffee, wine, brewery.
The key "bar" is present only when the rule has the category bar.
The key "other" is present only when the rule has a category outside these groups.

Required groups (work package CLU-02): a rule can require one place of each of some category groups.
The SQL text _FN applies this filter around the function. _FN also adds the bar count n_bar.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import math
import statistics
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection, errors
from psycopg.rows import dict_row

log = logging.getLogger(__name__)

RES_MODES = ("off", "count", "density")
REGIONS = ("utah", "boise")
MIN_COUNT_RANGE = (2, 10)
EPS_RANGE_M = (50.0, 400.0)
RES_DIST_MAX_M = 1000.0
#: Part of the input hash. Change it when the function text changes, so each rule gets new clusters.
FUNCTION_VERSION = "clu-02-1"
#: Maximum count of required category groups of one rule.
MAX_REQUIRE_GROUPS = 5
#: Listings within this distance of a stored cluster show in core.listing_cluster (design value).
LISTING_DISTANCE_M = 800.0


@dataclass(frozen=True)
class ClusterParams:
    """Values of one cluster rule. The defaults are "Your rule" (design section 7.6)."""

    categories: tuple[str, ...] = ("restaurant", "fast_food", "coffee", "wine_bar", "winery", "brewery")
    min_count: int = 3
    #: Cluster distance in meters. None: the block distance of each rule area (core.area.block_m).
    eps_m: float | None = None
    res_mode: str = "count"
    #: Distance of the residential test in meters. None: the cluster distance.
    res_dist_m: float | None = None
    min_res_units: float = 1
    #: Not calibrated (design section 7.4). Test T-C1 sets the value.
    min_units_acre: float = 3
    include_unknown: bool = False
    exclude_chains: bool = False
    region: str | None = None
    #: Required category groups. A cluster passes only when it has a place of each group.
    #: Empty: no requirement.
    require_groups: tuple[tuple[str, ...], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "categories", tuple(self.categories))
        if not self.categories or any(not isinstance(c, str) or not c for c in self.categories):
            raise ValueError("A cluster rule must have one or more category keys.")
        low, high = MIN_COUNT_RANGE
        if isinstance(self.min_count, bool) or not isinstance(self.min_count, int):
            raise ValueError("The minimum count must be a whole number.")
        if not low <= self.min_count <= high:
            raise ValueError(f"The minimum count must be from {low} to {high}.")
        if self.eps_m is not None and not EPS_RANGE_M[0] <= self.eps_m <= EPS_RANGE_M[1]:
            raise ValueError(
                f"The cluster distance must be from {EPS_RANGE_M[0]:.0f} to {EPS_RANGE_M[1]:.0f} m."
            )
        if self.res_mode not in RES_MODES:
            raise ValueError("The residential mode must be off, count or density.")
        if self.res_dist_m is not None and not 0 < self.res_dist_m <= RES_DIST_MAX_M:
            raise ValueError(
                f"The residential distance must be more than 0 and not more than {RES_DIST_MAX_M:.0f} m."
            )
        for label, value in (
            ("minimum home count", self.min_res_units),
            ("minimum homes for each acre", self.min_units_acre),
        ):
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"The {label} must be 0 or more.")
        if self.region is not None and self.region not in REGIONS:
            raise ValueError("The region must be utah, boise or empty.")
        object.__setattr__(self, "require_groups", check_groups(self.require_groups, self.categories))

    def replace(self, **changes: Any) -> ClusterParams:
        """Return a copy with other values. The copy is checked."""
        return dataclasses.replace(self, **changes)

    @classmethod
    def from_rule(cls, row: Mapping[str, Any]) -> ClusterParams:
        """Read the values from a core.cluster_rule row."""
        return cls(
            categories=tuple(row["categories"]),
            min_count=int(row["min_count"]),
            eps_m=None if row["eps_m"] is None else float(row["eps_m"]),
            res_mode=row["res_mode"],
            res_dist_m=None if row["res_dist_m"] is None else float(row["res_dist_m"]),
            min_res_units=float(row["min_res_units"]),
            min_units_acre=float(row["min_units_acre"]),
            include_unknown=bool(row["include_unknown"]),
            exclude_chains=bool(row["exclude_chains"]),
            region=row["region"],
            require_groups=_groups_value(row.get("require_groups")),
        )

    def sql_args(self) -> dict[str, Any]:
        return {
            "categories": list(self.categories),
            "min_count": self.min_count,
            "eps_m": self.eps_m,
            "res_mode": self.res_mode,
            "res_dist_m": self.res_dist_m,
            "min_res_units": self.min_res_units,
            "min_units_acre": self.min_units_acre,
            "include_unknown": self.include_unknown,
            "exclude_chains": self.exclude_chains,
            "region": self.region,
            # JSON text. The SQL text casts it to jsonb. The input hash reads the same text.
            "require_groups": json.dumps([list(g) for g in self.require_groups]),
        }

    @property
    def has_bar(self) -> bool:
        """True when the rule has the category bar. Then the counts have the key "bar"."""
        return "bar" in self.categories

    def passes(self, res_units: float, units_per_acre: float | None) -> bool:
        """Return true if a cluster with these home values passes the residential test of the rule."""
        if self.res_mode == "count":
            return res_units >= self.min_res_units
        if self.res_mode == "density":
            return units_per_acre is not None and units_per_acre >= self.min_units_acre
        return True


def _groups_value(value: Any) -> tuple[tuple[str, ...], ...]:
    """Read the stored require_groups value. psycopg gives a list. A JSON text is also accepted."""
    if value is None:
        return ()
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, (list, tuple)):
        raise ValueError("The required groups must be a list of lists.")
    return tuple(tuple(g) if isinstance(g, (list, tuple)) else g for g in value)


def check_groups(groups: Any, categories: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    """Check the required groups and return them as tuples."""
    if not isinstance(groups, (list, tuple)):
        raise ValueError("The required groups must be a list of lists.")
    if len(groups) > MAX_REQUIRE_GROUPS:
        raise ValueError(f"A cluster rule can have {MAX_REQUIRE_GROUPS} required groups at most.")
    out: list[tuple[str, ...]] = []
    for group in groups:
        if not isinstance(group, (list, tuple)) or not group:
            raise ValueError("Each required group must have one or more category keys.")
        if any(not isinstance(c, str) for c in group) or len(set(group)) != len(group):
            raise ValueError("Each category key of a required group must occur one time only.")
        if not set(group) <= set(categories):
            raise ValueError("Each category key of a required group must be a category of the rule.")
        out.append(tuple(group))
    return tuple(out)


@dataclass(frozen=True)
class Preset:
    """One preset button of the cluster controls."""

    key: str
    name: str
    params: ClusterParams


#: "Your rule": 3 or more open places within 1 block, chains included, 1 or more homes within 1 block.
YOUR_RULE = ClusterParams()
#: "Suggested": 4 or more places, no fast food, no chains, homes for each acre. Design values, not final.
SUGGESTED = ClusterParams(
    categories=("restaurant", "coffee", "wine_bar", "winery", "brewery"),
    min_count=4,
    res_mode="density",
    min_units_acre=3,
    exclude_chains=True,
)
PRESETS: tuple[Preset, ...] = (
    Preset("your_rule", "Your rule", YOUR_RULE),
    Preset("suggested", "Suggested", SUGGESTED),
)

# The function call with named arguments. The casts give NULL a type.
_CALL = """core.amenity_clusters(
    p_categories => %(categories)s::text[], p_min_count => %(min_count)s::int,
    p_eps_m => %(eps_m)s::double precision, p_res_mode => %(res_mode)s::text,
    p_res_dist_m => %(res_dist_m)s::double precision,
    p_min_res_units => %(min_res_units)s::double precision,
    p_min_units_acre => %(min_units_acre)s::double precision,
    p_include_unknown => %(include_unknown)s::boolean,
    p_exclude_chains => %(exclude_chains)s::boolean, p_region => %(region)s::text)"""

# The function rows with the required groups filter and the bar count (CLU-02). Use it as "FROM {_FN} c".
# A row passes when each required group has one or more places of the cluster.
# The function returns only places of the rule categories. Thus n_bar is 0 for a rule with no bar category.
_FN = f"""(
  SELECT c0.*,
         (SELECT count(*)::int FROM core.place pb
           WHERE pb.id = ANY (c0.place_ids) AND pb.category = 'bar') AS n_bar
    FROM {_CALL} c0
   WHERE NOT EXISTS (
           SELECT 1 FROM jsonb_array_elements(%(require_groups)s::jsonb) g(grp)
            WHERE NOT EXISTS (
                    SELECT 1 FROM core.place pg
                     WHERE pg.id = ANY (c0.place_ids)
                       AND pg.category IN (SELECT jsonb_array_elements_text(g.grp)))))"""  # noqa: S608 - the text has no outside value.


def group_counts(
    n_places: int,
    n_restaurant: int,
    n_fast_food: int,
    n_coffee: int,
    n_wine: int,
    n_brewery: int,
    n_bar: int | None = None,
) -> dict[str, int]:
    """Return the stored count object of one cluster. The SQL of recompute_rule() builds the same object.

    n_bar is None when the rule has no bar category. Then the object has no key "bar".
    """
    counts = {
        "restaurant": n_restaurant,
        "fast_food": n_fast_food,
        "coffee": n_coffee,
        "wine": n_wine,
        "brewery": n_brewery,
    }
    if n_bar is not None:
        counts["bar"] = n_bar
    other = n_places - sum(counts.values())
    if other > 0:
        counts["other"] = other
    return counts


@dataclass(frozen=True)
class Cluster:
    """One cluster from the function."""

    part_key: str
    cluster_no: int
    n_places: int
    counts: dict[str, int]
    res_units: float
    buffer_acres: float
    units_per_acre: float | None
    place_ids: tuple[int, ...]
    #: Longest straight line inside the map footprint in meters.
    length_m: float
    #: Map footprint as a GeoJSON geometry object (WGS 84).
    geojson: dict[str, Any]


async def find_clusters(conn: AsyncConnection, params: ClusterParams) -> list[Cluster]:
    """Call the cluster function one time. The largest cluster is first. The function writes nothing."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"""
        SELECT c.part_key, c.cluster_no, c.n_places, c.n_restaurant, c.n_fast_food, c.n_coffee, c.n_wine,
               c.n_brewery, c.n_bar, c.res_units, c.buffer_acres, c.units_per_acre, c.place_ids,
               ST_Length(ST_LongestLine(c.shape_m, c.shape_m)) AS length_m,
               ST_AsGeoJSON(c.shape, 6) AS geojson
          FROM {_FN} c
         ORDER BY c.n_places DESC, c.part_key, c.cluster_no
        """,  # noqa: S608 - the text has no outside value.
        params.sql_args(),
    )
    return [
        Cluster(
            part_key=r["part_key"],
            cluster_no=r["cluster_no"],
            n_places=r["n_places"],
            counts=group_counts(
                r["n_places"],
                r["n_restaurant"],
                r["n_fast_food"],
                r["n_coffee"],
                r["n_wine"],
                r["n_brewery"],
                r["n_bar"] if params.has_bar else None,
            ),
            res_units=float(r["res_units"]),
            buffer_acres=float(r["buffer_acres"]),
            units_per_acre=None if r["units_per_acre"] is None else float(r["units_per_acre"]),
            place_ids=tuple(r["place_ids"]),
            length_m=float(r["length_m"]),
            geojson=json.loads(r["geojson"]),
        )
        for r in await cur.fetchall()
    ]


# ------------------------------------------------------------------------------------------ recompute


@dataclass(frozen=True)
class RecomputeResult:
    """Result of the calculation of one saved rule."""

    rule_id: int
    n_clusters: int
    n_places: int
    duration_ms: int
    computed_at: datetime
    input_hash: str


_RULE_SQL = "SELECT * FROM core.cluster_rule WHERE id = %s"

_AREAS_HASH_SQL = """
SELECT md5(coalesce(string_agg(concat_ws(':', a.id, a.block_m, a.region), ',' ORDER BY a.id), ''))
  FROM core.area a WHERE a.is_rule_area
"""

_PARCELS_HASH_SQL = """
SELECT concat_ws(':', count(*), coalesce(sum(units), 0), max(as_of), max(last_run_id))
  FROM core.parcel_point WHERE is_res
"""

# The place columns that the function reads. The filter is the filter of the function without the status.
_PLACES_HASH_SQL = """
SELECT md5(coalesce(string_agg(
         concat_ws(':', p.id, p.category, p.status, (p.brand IS NULL), p.rule_area_id,
                   ST_AsHEXEWKB(p.geom_m)),
         ',' ORDER BY p.id), ''))
  FROM core.place p
 WHERE p.category = ANY (%s::text[]) AND p.hidden_at IS NULL AND p.review_state = 'accepted'
   AND p.rule_area_id IS NOT NULL
"""

_WRITE_SQL = f"""
WITH f AS MATERIALIZED (SELECT * FROM {_FN}),
ins AS (
  INSERT INTO core.amenity_cluster (rule_id, part_key, cluster_no, computed_at, n_places, counts,
                                    res_units, units_per_acre, geom_m, geom)
  SELECT %(rule_id)s, f.part_key, f.cluster_no, %(now)s, f.n_places,
         jsonb_build_object('restaurant', f.n_restaurant, 'fast_food', f.n_fast_food, 'coffee', f.n_coffee,
                            'wine', f.n_wine, 'brewery', f.n_brewery)
         || CASE WHEN 'bar' = ANY (%(categories)s::text[])
                 THEN jsonb_build_object('bar', f.n_bar) ELSE '{{}}'::jsonb END
         || CASE WHEN f.n_places > f.n_restaurant + f.n_fast_food + f.n_coffee + f.n_wine + f.n_brewery
                                   + f.n_bar
                 THEN jsonb_build_object('other', f.n_places - f.n_restaurant - f.n_fast_food - f.n_coffee
                                                  - f.n_wine - f.n_brewery - f.n_bar)
                 ELSE '{{}}'::jsonb END,
         f.res_units, f.units_per_acre, f.shape_m, f.shape::geography
    FROM f
  RETURNING 1
),
pl AS (
  INSERT INTO core.amenity_cluster_place (rule_id, part_key, cluster_no, place_id)
  SELECT %(rule_id)s, f.part_key, f.cluster_no, u.place_id
    FROM f CROSS JOIN LATERAL unnest(f.place_ids) AS u(place_id)
  RETURNING 1
)
SELECT (SELECT count(*) FROM ins), (SELECT count(*) FROM pl)
"""  # noqa: S608 - the text has no outside value.

_STATE_SQL = """
INSERT INTO core.cluster_rule_state AS s (rule_id, computed_at, input_hash, n_clusters, n_places,
                                          duration_ms, last_run_id)
VALUES (%(rule_id)s, %(now)s, %(hash)s, %(n_clusters)s, %(n_places)s, %(ms)s, %(run_id)s)
ON CONFLICT (rule_id) DO UPDATE
   SET computed_at = EXCLUDED.computed_at, input_hash = EXCLUDED.input_hash,
       n_clusters = EXCLUDED.n_clusters, n_places = EXCLUDED.n_places,
       duration_ms = EXCLUDED.duration_ms, last_run_id = EXCLUDED.last_run_id
"""


async def _one(conn: AsyncConnection, query: str, args: Sequence[Any] = ()) -> Any:
    cur = await conn.execute(query, args)  # type: ignore[arg-type]
    row = await cur.fetchone()
    return None if row is None else row[0]


@dataclass(frozen=True)
class _SharedInputs:
    """Input values that are the same for each rule of one job run."""

    areas: str
    parcels: str


async def _shared_inputs(conn: AsyncConnection) -> _SharedInputs:
    return _SharedInputs(
        areas=str(await _one(conn, _AREAS_HASH_SQL)), parcels=str(await _one(conn, _PARCELS_HASH_SQL))
    )


async def _input_hash(conn: AsyncConnection, params: ClusterParams, shared: _SharedInputs) -> str:
    """Return the MD5 of each input of the calculation of one rule."""
    args = params.sql_args()
    args["categories"] = sorted(set(params.categories))
    places = await _one(conn, _PLACES_HASH_SQL, (args["categories"],))
    # A rule with no residential test does not read the parcel points.
    parcels = "off" if params.res_mode == "off" else shared.parcels
    text = "|".join([FUNCTION_VERSION, json.dumps(args, sort_keys=True), str(places), shared.areas, parcels])
    return str(await _one(conn, "SELECT md5(%s)", (text,)))


async def _write_rule(
    conn: AsyncConnection, rule_id: int, params: ClusterParams, input_hash: str, run_id: int | None
) -> RecomputeResult:
    """Replace the stored clusters of one rule. Call it inside a transaction."""
    start = time.monotonic()
    now = await _one(conn, "SELECT now()")
    # The foreign key deletes the place rows of each cluster too.
    await conn.execute("DELETE FROM core.amenity_cluster WHERE rule_id = %s", (rule_id,))
    cur = await conn.execute(_WRITE_SQL, {**params.sql_args(), "rule_id": rule_id, "now": now})  # type: ignore[arg-type]
    row = await cur.fetchone()
    assert row is not None
    n_clusters, n_places = int(row[0]), int(row[1])
    ms = int((time.monotonic() - start) * 1000)
    await conn.execute(
        _STATE_SQL,
        {
            "rule_id": rule_id,
            "now": now,
            "hash": input_hash,
            "n_clusters": n_clusters,
            "n_places": n_places,
            "ms": ms,
            "run_id": run_id,
        },
    )
    return RecomputeResult(rule_id, n_clusters, n_places, ms, now, input_hash)


async def recompute_rule(
    conn: AsyncConnection, rule_id: int, *, run_id: int | None = None
) -> RecomputeResult | None:
    """Calculate and store the clusters of one saved rule. Return None when the rule does not exist.

    The old rows and the new rows change in one transaction.
    A reader never sees a rule with half its clusters.
    """
    async with conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(_RULE_SQL, (rule_id,))
        rule = await cur.fetchone()
        if rule is None:
            return None
        params = ClusterParams.from_rule(rule)
        input_hash = await _input_hash(conn, params, await _shared_inputs(conn))
        return await _write_rule(conn, rule_id, params, input_hash, run_id)


async def recompute_stale(
    conn: AsyncConnection, *, force: bool = False, run_id: int | None = None
) -> list[RecomputeResult]:
    """Write the clusters of each saved rule whose inputs changed. force writes each rule.

    Inputs of a rule: its values, the places of its categories, the rule areas and the parcel point totals.
    Thus a places load, a status vote, a parcel import and a rule edit each start a new calculation.
    A rule that a person deletes during the job is skipped.
    """
    results: list[RecomputeResult] = []
    shared = await _shared_inputs(conn)
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """
        SELECT r.*, s.input_hash AS state_hash
          FROM core.cluster_rule r LEFT JOIN core.cluster_rule_state s ON s.rule_id = r.id
         ORDER BY r.id
        """
    )
    for rule in await cur.fetchall():
        rule_id = int(rule["id"])
        try:
            params = ClusterParams.from_rule(rule)
        except ValueError as exc:
            log.error("The cluster rule %s has a value that is not valid. The job skips it: %s", rule_id, exc)
            continue
        input_hash = await _input_hash(conn, params, shared)
        if not force and rule["state_hash"] == input_hash:
            continue
        try:
            async with conn.transaction():
                result = await _write_rule(conn, rule_id, params, input_hash, run_id)
        except errors.ForeignKeyViolation:
            log.warning("The cluster rule %s was deleted during the job. The job skips it.", rule_id)
            continue
        log.info(
            "Cluster rule %s (%s): %s clusters with %s places in %s ms.",
            rule_id,
            rule["name"],
            result.n_clusters,
            result.n_places,
            result.duration_ms,
        )
        results.append(result)
    return results


# -------------------------------------------------------------------------------------------- measure


@dataclass(frozen=True)
class MeasureResult:
    """Run times of the full function for one set of rule values."""

    seconds: tuple[float, ...]
    n_clusters: int
    n_places: int
    #: Places that the function reads before the status filter.
    input_places: int
    res_points: int

    @property
    def median_s(self) -> float:
        return statistics.median(self.seconds)


async def measure(conn: AsyncConnection, params: ClusterParams, *, runs: int = 5) -> MeasureResult:
    """Run the full function several times and return each time. The function writes nothing."""
    seconds: list[float] = []
    n_clusters = n_places = 0
    for _ in range(runs):
        start = time.perf_counter()
        cur = await conn.execute(
            f"SELECT count(*), coalesce(sum(c.n_places), 0), sum(ST_NPoints(c.shape)) FROM {_FN} c",  # type: ignore[arg-type]  # noqa: S608
            params.sql_args(),
        )
        row = await cur.fetchone()
        seconds.append(time.perf_counter() - start)
        assert row is not None
        n_clusters, n_places = int(row[0]), int(row[1])
    input_places = await _one(
        conn,
        """
        SELECT count(*) FROM core.place p
         WHERE p.category = ANY (%s::text[]) AND p.hidden_at IS NULL AND p.review_state = 'accepted'
           AND p.rule_area_id IS NOT NULL
        """,
        (list(params.categories),),
    )
    res_points = await _one(conn, "SELECT count(*) FROM core.parcel_point WHERE is_res")
    return MeasureResult(tuple(seconds), n_clusters, n_places, int(input_places), int(res_points))


# -------------------------------------------------------------------------------------- density report


@dataclass(frozen=True)
class ReportArea:
    """One area of test T-C1: a name and a center point."""

    name: str
    lat: float
    lon: float


#: The six example areas of owner action 6 (design section 10). The owner can select other points.
T_C1_AREAS: tuple[ReportArea, ...] = (
    ReportArea("9th and 9th", 40.7503, -111.8653),
    ReportArea("Sugar House", 40.7246, -111.8562),
    ReportArea("Downtown Salt Lake City", 40.7623, -111.8910),
    ReportArea("Fort Union", 40.6205, -111.8722),
    ReportArea("Lehi Main Street", 40.3877, -111.8493),
    ReportArea("Hyde Park, Boise", 43.6297, -116.2030),
)
#: A cluster belongs to an area when its footprint is within this distance of the center.
REPORT_RADIUS_M = 400.0

_REPORT_SQL = f"""
SELECT c.part_key, c.cluster_no, c.n_places, c.res_units, c.buffer_acres, c.units_per_acre,
       ST_Length(ST_LongestLine(c.shape_m, c.shape_m)) AS length_m
  FROM {_FN} c
 WHERE ST_DWithin(c.shape_m,
                  ST_Transform(ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326), 5070), %(radius)s)
 ORDER BY c.n_places DESC, c.part_key, c.cluster_no
"""  # noqa: S608 - the text has no outside value.


async def density_report(
    conn: AsyncConnection,
    areas: Sequence[ReportArea] = T_C1_AREAS,
    *,
    presets: Sequence[Preset] = PRESETS,
    radius_m: float = REPORT_RADIUS_M,
) -> str:
    """Return the Markdown table of the home density of each cluster near each area, for both presets.

    The table shows each cluster of the place rule, also when it fails the residential test.
    The column "Passes" gives the result of the residential test of the preset.
    """
    lines = [
        "### Home density of the clusters (AI-11a)",
        "",
        f"- Function version: `{FUNCTION_VERSION}`.",
        f"- Each cluster within {radius_m:.0f} m of the area center shows.",
        '- "Homes" = housing units of residential parcel points within the residential distance of the hull.',
        '- "Acres" = area of that buffer. "Homes per acre" = homes / acres.',
        '- "Passes" = result of the residential test of the preset. "Your rule": 1 or more homes.',
        f'  "Suggested": {SUGGESTED.min_units_acre:g} or more homes for each acre.',
        "  This value is not calibrated.",
        '- "Length m" = longest straight line inside the map shape of the cluster.',
        "",
        "| Area | Preset | Cluster | Places | Homes | Acres | Homes per acre | Passes | Length m |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for area in areas:
        for preset in presets:
            # Mode off returns each cluster with its home values.
            args = {
                **preset.params.replace(res_mode="off").sql_args(),
                "lat": area.lat,
                "lon": area.lon,
                "radius": radius_m,
            }
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(_REPORT_SQL, args)  # type: ignore[arg-type]
            rows = await cur.fetchall()
            if not rows:
                lines.append(f"| {area.name} | {preset.name} | no cluster | - | - | - | - | - | - |")
            for r in rows:
                upa = None if r["units_per_acre"] is None else float(r["units_per_acre"])
                passes = "yes" if preset.params.passes(float(r["res_units"]), upa) else "no"
                lines.append(
                    f"| {area.name} | {preset.name} | {r['part_key']}/{r['cluster_no']} | {r['n_places']} "
                    f"| {r['res_units']:.0f} | {r['buffer_acres']:.1f} "
                    f"| {'-' if upa is None else f'{upa:.2f}'} | {passes} | {r['length_m']:.0f} |"
                )
    return "\n".join(lines) + "\n"
