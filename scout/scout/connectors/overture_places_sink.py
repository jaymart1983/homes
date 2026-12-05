"""The place sink of the Overture connector (work package PLC-01).

Sources: proposal-data-first.md section 3.6 (resolve, merge, history), subsystem-area-intel.md
sections 6.6 and 7.1.

A place candidate:
1. Resolve, in this order:
   - the place of the same GERS id from an earlier run (raw.record link),
   - a place of another source with no Overture link: the same merge group, pg_trgm similarity
     0.6 or more and 75 m or less (proposal 3.6 design values),
   - else a new row.
2. Merge: a column in locked_fields stays. A column that a source with a better trust_rank wrote
   stays. The Overture status vote (status_overture, its source and its date) is the own column of
   this source. Each changed column writes an ops.audit_log row. last_seen_at alone writes no row.
3. BrightQuery rule: a record with BrightQuery as its only external source is hidden
   (hidden_by 'rule:brightquery-only'), unless a second source confirms the place. A place is
   confirmed when another source or a person made it, or when another source links to it.
   The sink removes only its own rule hide. A hide by a person or the AI stays.

A release end candidate (one for each region, after the records of the region):
1. It records the region, the release and the pull run in jobs.overture_load.
   A reprocess run does not write this table, because the gone rule compares pull runs.
2. Gone rule: a place whose GERS id was absent in the current release and in the release before
   gets status_overture 'gone'. Only loads of the same region count.
3. Duplicate merge: two places are duplicates when all three conditions are true: the same merge
   group, pg_trgm similarity 0.8 or more, 30 m or less. The kept place is, in this order: a place
   with a person's status vote, a place that is not 'gone', a place that no rule hides, the higher
   confidence, the lower id.
   The other place gets duplicate_of and, when it is visible, hidden_at with hidden_by
   'rule:duplicate'. The merge runs again after each load. It removes its own old marks.
4. Location check: scout.core.location_check classifies the places of the region box and moves a point
   to its address point when the rules permit (place-quality, 2026-11-18).

A reprocess run does not write the status vote of an old record: a record of a release that is
not the newest loaded release of its region, or a record of a place with the vote 'gone'.

The sink runs inside the data transaction of the run. It sends no request.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.ingest.connector import Candidate
from scout.ingest.sinks import SinkResult

if TYPE_CHECKING:
    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

ACTOR = "connector:overture"
ROUTE = "overture-places"
RULE_BRIGHTQUERY = "rule:brightquery-only"
RULE_DUPLICATE = "rule:duplicate"
RULE_HIDES = (RULE_BRIGHTQUERY, RULE_DUPLICATE)
GONE_SOURCE = "Overture-release"

MATCH_DISTANCE_M = 75.0
MATCH_MIN_SIMILARITY = 0.6
DUPLICATE_DISTANCE_M = 30.0
DUPLICATE_MIN_SIMILARITY = 0.8
GEOM_TOLERANCE_DEG = 5e-6

#: Columns that follow the trust_rank rule.
DATA_COLUMNS = (
    "category",
    "name",
    "geom",
    "address_line",
    "city",
    "state",
    "postal_code",
    "phone",
    "website",
    "confidence",
    "brand",
)
#: The status vote of this source. Only this source writes these columns.
VOTE_COLUMNS = ("status_overture", "status_overture_src", "status_overture_at")

_CITY_AREA_SQL = """
(SELECT a.id FROM core.area a
  WHERE a.kind IN ('city', 'township') AND ST_Intersects(a.geom::geometry, {pt})
  ORDER BY ST_Area(a.geom), a.id LIMIT 1)
"""
_POINT = "ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)"

_LINK_SQL = """
SELECT r.entity_id FROM raw.record r JOIN core.place p ON p.id = r.entity_id
 WHERE r.source_id = %s AND r.external_id = %s AND r.entity_type = 'place' AND r.entity_id IS NOT NULL
 ORDER BY r.id DESC LIMIT 1
"""

# The f-string parts are constants of this module. Values are bound.
_MATCH_SQL = f"""
SELECT p.id
  FROM core.place p
 WHERE p.geom IS NOT NULL
   AND p.category = ANY(%(cats)s)
   AND ST_DWithin(p.geom, {_POINT}::geography, %(dist)s)
   AND public.similarity(p.name, %(name)s) >= %(min_sim)s
   AND NOT (p.id = ANY(%(claimed)s))
   AND NOT EXISTS (SELECT 1 FROM raw.record r
                    WHERE r.source_id = %(src)s AND r.entity_type = 'place' AND r.entity_id = p.id)
 ORDER BY p.duplicate_of IS NULL DESC,
          public.similarity(p.name, %(name)s) DESC,
          ST_Distance(p.geom, {_POINT}::geography),
          p.id
 LIMIT 1
"""  # noqa: S608 - constant parts only. Values are bound.

_ROW_SQL = """
SELECT id, source_id, category, name, ST_X(geom::geometry) AS lon, ST_Y(geom::geometry) AS lat,
       address_line, city, state, postal_code, phone, website, confidence, brand,
       status_overture, status_overture_src, status_overture_at, tags, field_source, locked_fields,
       hidden_at, hidden_by
  FROM core.place WHERE id = %s FOR UPDATE
"""

_OTHER_LINK_SQL = """
SELECT EXISTS (SELECT 1 FROM raw.record r
                WHERE r.entity_type = 'place' AND r.entity_id = %s AND r.is_current AND r.source_id <> %s)
"""

_AUDIT_SQL = """
INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field, old_value, new_value)
VALUES (%s, 'connector', %s, 'core.place', %s, %s, %s, %s, %s)
"""


def _json(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        return round(value, 6)
    return value


def _date(value: Any) -> date | None:
    return date.fromisoformat(value) if isinstance(value, str) else value


async def _audit(
    conn: AsyncConnection, place_id: int, action: str, field_name: str | None, old: Any, new: Any
) -> None:
    await conn.execute(
        _AUDIT_SQL,
        (
            ACTOR,
            ROUTE,
            str(place_id),
            action,
            field_name,
            None if old is None else Jsonb(_json(old)),
            None if new is None else Jsonb(_json(new)),
        ),
    )


@dataclass
class _RunCache:
    run_id: int
    trust: dict[int, int]
    claimed: set[int] = field(default_factory=set)
    #: Newest loaded release of each region (jobs.overture_load). None: the region has no load row.
    newest_release: dict[str, str | None] = field(default_factory=dict)


@dataclass(frozen=True)
class ReleaseResult:
    """Counts of one release end step."""

    gone: int
    duplicates_marked: int
    duplicates_cleared: int


class OverturePlaceSink:
    """Writes Overture candidates to core.place. Registered for the connector overture-places only."""

    def __init__(self) -> None:
        self._cache: _RunCache | None = None

    async def _run_cache(self, conn: AsyncConnection, ctx: RunContext) -> _RunCache:
        if self._cache is not None and self._cache.run_id == ctx.run_id:
            return self._cache
        cur = await conn.execute("SELECT id, trust_rank FROM core.source")
        self._cache = _RunCache(run_id=ctx.run_id, trust={int(r[0]): int(r[1]) for r in await cur.fetchall()})
        return self._cache

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        d = candidate.data
        if d.get("kind") == "release_end":
            await release_end(conn, ctx, d)
            return SinkResult(entity_id=None)
        cache = await self._run_cache(conn, ctx)
        place_id = await self._resolve(conn, ctx, cache, d)
        if place_id is None:
            new_id = await self._insert(conn, ctx, d)
            cache.claimed.add(new_id)
            return SinkResult(entity_id=new_id, created=True)
        cache.claimed.add(place_id)
        changed = await self._merge(conn, ctx, cache, place_id, d)
        return SinkResult(entity_id=place_id, updated=changed)

    async def _stale_vote(
        self,
        conn: AsyncConnection,
        ctx: RunContext,
        cache: _RunCache,
        row: Mapping[str, Any],
        d: Mapping[str, Any],
    ) -> bool:
        """Return True when a reprocess run must not write the status vote of this record.

        The raw record of a place that left the release stays current. Its vote is old.
        """
        if ctx.run_kind != "reprocess":
            return False
        if row["status_overture"] == "gone":
            return True
        region = str(d.get("region"))
        if region not in cache.newest_release:
            cur = await conn.execute(_NEWEST_SQL, (region,))
            found = await cur.fetchone()
            cache.newest_release[region] = None if found is None else str(found[0])
        newest = cache.newest_release[region]
        return newest is not None and d.get("release") != newest

    async def _resolve(
        self, conn: AsyncConnection, ctx: RunContext, cache: _RunCache, d: Mapping[str, Any]
    ) -> int | None:
        cur = await conn.execute(_LINK_SQL, (ctx.source_id, d["gers_id"]))
        row = await cur.fetchone()
        if row:
            return int(row[0])
        cur = await conn.execute(
            _MATCH_SQL,
            {
                "cats": list(d.get("group_categories") or [d["category"]]),
                "lon": d["lon"],
                "lat": d["lat"],
                "dist": MATCH_DISTANCE_M,
                "name": d["name"],
                "min_sim": MATCH_MIN_SIMILARITY,
                "claimed": sorted(cache.claimed),
                "src": ctx.source_id,
            },
        )
        row = await cur.fetchone()
        return int(row[0]) if row else None

    async def _insert(self, conn: AsyncConnection, ctx: RunContext, d: Mapping[str, Any]) -> int:
        supplied = [c for c in (*DATA_COLUMNS, *VOTE_COLUMNS) if c == "geom" or d.get(c) is not None]
        hide = bool(d.get("brightquery_only"))
        cur = await conn.execute(
            f"""
            INSERT INTO core.place (category, name, geom, address_line, city, state, postal_code,
                                    city_area_id,
                                    phone, website, confidence, brand, status_overture, status_overture_src,
                                    status_overture_at, tags, source_id, last_run_id, created_by, updated_by,
                                    field_source, hidden_at, hidden_by)
            VALUES (%(category)s, %(name)s, {_POINT}::geography, %(address_line)s, %(city)s, %(state)s,
                    %(postal_code)s, {_CITY_AREA_SQL.format(pt=_POINT)}, %(phone)s, %(website)s,
                    %(confidence)s, %(brand)s, %(status_overture)s, %(status_overture_src)s,
                    %(status_overture_at)s, %(tags)s, %(source_id)s, %(run_id)s, %(actor)s, %(actor)s,
                    %(field_source)s, CASE WHEN %(hide)s THEN now() END, CASE WHEN %(hide)s THEN %(rule)s END)
            RETURNING id
            """,  # noqa: S608 - the SQL parts are constants of this module. Values are bound.
            {
                **{c: d.get(c) for c in (*DATA_COLUMNS, *VOTE_COLUMNS) if c != "geom"},
                "status_overture_at": _date(d.get("status_overture_at")),
                "lon": d["lon"],
                "lat": d["lat"],
                "tags": Jsonb({"overture": d.get("overture_tags") or {}}),
                "source_id": ctx.source_id,
                "run_id": ctx.run_id,
                "actor": ACTOR,
                "field_source": Jsonb({c: ctx.source_id for c in supplied}),
                "hide": hide,
                "rule": RULE_BRIGHTQUERY,
            },
        )
        row = await cur.fetchone()
        assert row is not None
        place_id = int(row[0])
        await _audit(conn, place_id, "insert", None, None, {"name": d["name"], "category": d["category"]})
        if hide:
            await _audit(conn, place_id, "hide", "hidden_by", None, RULE_BRIGHTQUERY)
        return place_id

    async def _merge(
        self, conn: AsyncConnection, ctx: RunContext, cache: _RunCache, place_id: int, d: Mapping[str, Any]
    ) -> bool:
        """Write the Overture values to an existing place. Return True when a column changed."""
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(_ROW_SQL, (place_id,))
        row = await cur.fetchone()
        assert row is not None
        locked = set(row["locked_fields"] or [])
        field_source: Mapping[str, Any] = row["field_source"] or {}
        own_rank = cache.trust.get(ctx.source_id, 1000)

        def may_write(col: str, new: Any) -> bool:
            """The trust rule of proposal 3.6, step 4."""
            src = field_source.get(col)
            if not isinstance(src, int) or src == ctx.source_id:
                return True
            if new is None:
                # An empty Overture value never removes the value of another source.
                return False
            return cache.trust.get(src, 1000) >= own_rank

        current = dict(row)
        current["geom"] = (row["lon"], row["lat"]) if row["lon"] is not None else None
        current["confidence"] = None if row["confidence"] is None else round(float(row["confidence"]), 2)
        new_values = dict(d)
        new_values["geom"] = (d["lon"], d["lat"])
        new_values["status_overture_at"] = _date(d.get("status_overture_at"))

        vote_columns = () if await self._stale_vote(conn, ctx, cache, row, d) else VOTE_COLUMNS
        changes: dict[str, Any] = {}
        for col in (*DATA_COLUMNS, *vote_columns):
            if col in locked:
                continue
            new = new_values.get(col)
            if col in DATA_COLUMNS and not may_write(col, new):
                continue
            old = current.get(col)
            if col == "geom":
                if (
                    old is not None
                    and abs(old[0] - new[0]) < GEOM_TOLERANCE_DEG
                    and abs(old[1] - new[1]) < GEOM_TOLERANCE_DEG
                ):
                    continue
            elif old == new:
                continue
            changes[col] = new

        tags = row["tags"] or {}
        new_tags = d.get("overture_tags") or {}
        tags_changed = "tags" not in locked and tags.get("overture") != new_tags

        sets: list[str] = []
        params: dict[str, Any] = {"id": place_id, "actor": ACTOR, "run_id": ctx.run_id}
        for col, value in changes.items():
            if col == "geom":
                sets.append(f"geom = {_POINT}::geography")
                sets.append(f"city_area_id = {_CITY_AREA_SQL.format(pt=_POINT)}")
                params["lon"], params["lat"] = value
            else:
                sets.append(f"{col} = %({col})s")
                params[col] = value
        if tags_changed:
            sets.append("tags = tags || jsonb_build_object('overture', %(tags)s::jsonb)")
            params["tags"] = Jsonb(new_tags)
        written = [c for c in changes if c in DATA_COLUMNS or c in VOTE_COLUMNS]
        if written:
            sets.append("field_source = field_source || %(fs)s::jsonb")
            params["fs"] = Jsonb({c: ctx.source_id for c in written})
        if sets:
            sets.extend(["updated_at = now()", "updated_by = %(actor)s"])
        sets.extend(["last_seen_at = now()", "last_run_id = %(run_id)s"])
        # The column names come from the constant lists above. Values are bound.
        await conn.execute(f"UPDATE core.place SET {', '.join(sets)} WHERE id = %(id)s", params)  # noqa: S608
        for col, value in changes.items():
            old = current.get(col)
            if col == "geom":
                old = None if old is None else {"lon": old[0], "lat": old[1]}
                value = {"lon": value[0], "lat": value[1]}
            await _audit(conn, place_id, "update", col, old, value)
        if tags_changed:
            await _audit(conn, place_id, "update", "tags", tags.get("overture"), new_tags)

        hide_changed = await self._brightquery_rule(
            conn, ctx, place_id, row, locked, bool(d.get("brightquery_only"))
        )
        return bool(changes or tags_changed or hide_changed)

    async def _brightquery_rule(
        self,
        conn: AsyncConnection,
        ctx: RunContext,
        place_id: int,
        row: Mapping[str, Any],
        locked: set[str],
        brightquery_only: bool,
    ) -> bool:
        """Hide or show the place by the BrightQuery rule. Return True when the hide state changed."""
        if "hidden_at" in locked:
            return False
        cur = await conn.execute(_OTHER_LINK_SQL, (place_id, ctx.source_id))
        other = await cur.fetchone()
        # A place that another source or a person made is a second source by itself.
        confirmed = row["source_id"] != ctx.source_id or bool(other and other[0])
        if brightquery_only and not confirmed and row["hidden_at"] is None:
            await conn.execute(
                "UPDATE core.place SET hidden_at = now(), hidden_by = %s WHERE id = %s",
                (RULE_BRIGHTQUERY, place_id),
            )
            await _audit(conn, place_id, "hide", "hidden_by", None, RULE_BRIGHTQUERY)
            return True
        if (not brightquery_only or confirmed) and row["hidden_by"] == RULE_BRIGHTQUERY:
            await conn.execute(
                "UPDATE core.place SET hidden_at = NULL, hidden_by = NULL WHERE id = %s", (place_id,)
            )
            await _audit(conn, place_id, "unhide", "hidden_by", RULE_BRIGHTQUERY, None)
            return True
        return False


# ---------------------------------------------------------------- release end


_LOAD_SQL = """
INSERT INTO jobs.overture_load (region, release, release_date, release_seq, run_id, records)
VALUES (%(region)s, %(release)s, %(release_date)s, %(release_seq)s, %(run_id)s, %(records)s)
ON CONFLICT (region, release) DO UPDATE
   SET run_id = EXCLUDED.run_id, records = EXCLUDED.records, loaded_at = now()
"""

_NEWEST_SQL = """
SELECT release FROM jobs.overture_load
 WHERE region = %s
 ORDER BY release_date DESC, release_seq DESC LIMIT 1
"""

_PREVIOUS_SQL = """
SELECT run_id FROM jobs.overture_load
 WHERE region = %(region)s AND (release_date, release_seq) < (%(release_date)s, %(release_seq)s)
 ORDER BY release_date DESC, release_seq DESC LIMIT 1
"""

# A place is gone when no current Overture record of the region links to it with a run of the
# current or the previous release. Run ids grow, so "last_run_id < previous run" means: absent in both.
# jobs.overture_load.run_id and raw.record.last_run_id are pull runs. A reprocess run changes neither.
_GONE_SQL = """
WITH seen AS (
  SELECT r.entity_id AS place_id, max(r.last_run_id) AS last_run
    FROM raw.record r
   WHERE r.source_id = %(src)s AND r.is_current AND r.entity_type = 'place' AND r.entity_id IS NOT NULL
     AND r.payload ->> 'region' = %(region)s
   GROUP BY r.entity_id
), target AS (
  SELECT p.id, p.status_overture AS old
    FROM core.place p JOIN seen s ON s.place_id = p.id
   WHERE s.last_run < %(previous_run)s
     AND p.status_overture IS DISTINCT FROM 'gone'
     AND NOT ('status_overture' = ANY(p.locked_fields))
     FOR UPDATE OF p
)
UPDATE core.place p
   SET status_overture = 'gone', status_overture_src = %(gone_src)s, status_overture_at = %(release_date)s,
       field_source = p.field_source || jsonb_build_object('status_overture', %(src)s::int),
       updated_at = now(), updated_by = %(actor)s
  FROM target t
 WHERE p.id = t.id
RETURNING p.id, t.old
"""

# The scope of the duplicate merge: the places of the region box in the categories of the loader.
# A place that a person or the AI hid, or with a locked hide or duplicate mark, is not in the scope.
_SCOPE = """
    {a}.geom IS NOT NULL
    AND {a}.category = ANY(%(cats)s)
    AND {a}.geom::geometry && ST_MakeEnvelope(%(x0)s, %(y0)s, %(x1)s, %(y1)s, 4326)
    AND ({a}.hidden_at IS NULL OR {a}.hidden_by = ANY(%(rules)s))
    AND NOT ({a}.locked_fields && ARRAY['hidden_at', 'duplicate_of'])
"""

_SCOPE_ROWS_SQL = f"""
SELECT p.id, p.confidence, p.status_user IS NOT NULL AS voted, p.status_overture, p.hidden_at, p.hidden_by,
       p.duplicate_of
  FROM core.place p
 WHERE {_SCOPE.format(a="p")}
"""  # noqa: S608 - constant parts only. Values are bound.

_PAIRS_SQL = f"""
SELECT a.id, b.id
  FROM core.place a
  JOIN core.place b
    ON a.id < b.id
   AND ST_DWithin(a.geom, b.geom, %(dist)s)
   AND coalesce((%(groups)s::jsonb) ->> a.category, a.category)
       = coalesce((%(groups)s::jsonb) ->> b.category, b.category)
   AND public.similarity(a.name, b.name) >= %(min_sim)s
 WHERE {_SCOPE.format(a="a")}
   AND {_SCOPE.format(a="b")}
"""  # noqa: S608 - constant parts only. Values are bound.


def duplicate_marks(rows: Sequence[Mapping[str, Any]], pairs: Sequence[tuple[int, int]]) -> dict[int, int]:
    """Return {duplicate place id: kept place id}. A pure function (tests).

    Pairs join into groups (union-find). The kept place of a group is, in this order: a place with a
    person's status vote, a place that is not 'gone', a place that no rule hides, the higher
    confidence, the lower id.
    """
    info = {int(r["id"]): r for r in rows}
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        if a in info and b in info:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    groups: dict[int, list[int]] = {}
    for x in list(parent):
        groups.setdefault(find(x), []).append(x)

    def rank(pid: int) -> tuple[Any, ...]:
        r = info[pid]
        visible = r.get("hidden_at") is None or r.get("hidden_by") == RULE_DUPLICATE
        conf = r.get("confidence")
        gone = r.get("status_overture") == "gone"
        return (not r.get("voted"), gone, not visible, -(float(conf) if conf is not None else 0.0), pid)

    marks: dict[int, int] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        keep = min(members, key=rank)
        for pid in members:
            if pid != keep:
                marks[pid] = keep
    return marks


async def release_end(conn: AsyncConnection, ctx: RunContext, d: Mapping[str, Any]) -> ReleaseResult:
    """Record the load, mark gone places and run the duplicate merge for one region."""
    rel_date = date.fromisoformat(str(d["release_date"]))
    params = {
        "region": d["region"],
        "release": d["release"],
        "release_date": rel_date,
        "release_seq": int(d["release_seq"]),
        "run_id": ctx.run_id,
        "records": int(d.get("records") or 0),
    }
    if ctx.run_kind != "reprocess":
        # Only a pull run records the load. The gone rule compares this run id with raw.record.last_run_id.
        await conn.execute(_LOAD_SQL, params)

    gone = 0
    cur = await conn.execute(_PREVIOUS_SQL, params)
    prev = await cur.fetchone()
    if prev is not None:
        cur = await conn.execute(
            _GONE_SQL,
            {
                "src": ctx.source_id,
                "region": d["region"],
                "previous_run": int(prev[0]),
                "gone_src": GONE_SOURCE,
                "release_date": rel_date,
                "actor": ACTOR,
            },
        )
        for place_id, old in await cur.fetchall():
            gone += 1
            await _audit(conn, int(place_id), "update", "status_overture", old, "gone")

    x0, y0, x1, y1 = (float(v) for v in d["box"])
    scope = {
        "cats": list(d.get("categories") or []),
        "x0": x0,
        "y0": y0,
        "x1": x1,
        "y1": y1,
        "rules": list(RULE_HIDES),
    }
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(_SCOPE_ROWS_SQL, scope)
    rows = await cur.fetchall()
    pair_cur = await conn.execute(
        _PAIRS_SQL,
        {
            **scope,
            "dist": DUPLICATE_DISTANCE_M,
            "min_sim": DUPLICATE_MIN_SIMILARITY,
            "groups": Jsonb(dict(d.get("merge_groups") or {})),
        },
    )
    pairs = [(int(a), int(b)) for a, b in await pair_cur.fetchall()]
    marks = duplicate_marks(rows, pairs)

    marked = cleared = 0
    for r in rows:
        pid = int(r["id"])
        keep = marks.get(pid)
        old_dup = r["duplicate_of"]
        if keep is not None:
            hide = r["hidden_at"] is None
            if old_dup == keep and not hide:
                continue
            await conn.execute(
                """
                UPDATE core.place
                   SET duplicate_of = %(keep)s,
                       hidden_at = CASE WHEN %(hide)s THEN now() ELSE hidden_at END,
                       hidden_by = CASE WHEN %(hide)s THEN %(rule)s ELSE hidden_by END,
                       updated_at = now(), updated_by = %(actor)s
                 WHERE id = %(id)s
                """,
                {"keep": keep, "hide": hide, "rule": RULE_DUPLICATE, "actor": ACTOR, "id": pid},
            )
            if old_dup != keep:
                await _audit(conn, pid, "update", "duplicate_of", old_dup, keep)
            if hide:
                await _audit(conn, pid, "hide", "hidden_by", None, RULE_DUPLICATE)
            marked += 1
        elif old_dup is not None or r["hidden_by"] == RULE_DUPLICATE:
            unhide = r["hidden_by"] == RULE_DUPLICATE
            await conn.execute(
                """
                UPDATE core.place
                   SET duplicate_of = NULL,
                       hidden_at = CASE WHEN %(unhide)s THEN NULL ELSE hidden_at END,
                       hidden_by = CASE WHEN %(unhide)s THEN NULL ELSE hidden_by END,
                       updated_at = now(), updated_by = %(actor)s
                 WHERE id = %(id)s
                """,
                {"unhide": unhide, "actor": ACTOR, "id": pid},
            )
            if old_dup is not None:
                await _audit(conn, pid, "update", "duplicate_of", old_dup, None)
            if unhide:
                await _audit(conn, pid, "unhide", "hidden_by", RULE_DUPLICATE, None)
            cleared += 1
    # The location check (scout.core.location_check) runs after each release of a region. It sends no
    # request. A failure of the check logs a warning and keeps the load.
    from scout.core import location_check

    await location_check.apply_after_load(conn, (x0, y0, x1, y1), ctx.run_id)
    log.info(
        "Overture release %s, region %s: %s places gone, %s duplicate marks set, %s cleared.",
        d["release"],
        d["region"],
        gone,
        marked,
        cleared,
    )
    return ReleaseResult(gone=gone, duplicates_marked=marked, duplicates_cleared=cleared)
