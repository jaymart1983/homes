"""Area seed builder (PLAN.md sections 12.5 and 13.2, work package P0-04).

The GeoJSON files in scout/data/areas/ hold the area polygons. This module reads them and writes
the SQL seed scout/db/seeds/areas.sql. The seed needs no network. Load it with psql:

    psql -X -v ON_ERROR_STOP=1 -d scoutguide -f scout/db/seeds/areas.sql

The seed is idempotent. It inserts each area or updates it by slug. It does not delete a row.
It does not replace a column that is in core.area.locked_fields.
It also writes the four rule areas of subsystem-area-intel.md section 7.3. PostgreSQL makes
their polygons from the seeded areas, so the rule areas do not overlap.

Usage:
    python -m scout.core.areas_seed            Write scout/db/seeds/areas.sql.
    python -m scout.core.areas_seed --check    Exit with 1 if areas.sql is not up to date.

This module opens no network connection.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_DIR / "data" / "areas"
SEED_FILE = PROJECT_DIR / "db" / "seeds" / "areas.sql"

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
SOURCE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
AREA_KINDS = frozenset(
    {"region", "county", "city", "township", "zip", "neighborhood", "district", "group", "custom"}
)
REGIONS = frozenset({"utah", "boise"})
SOURCE_KINDS = frozenset({"file"})
ACTOR = "seed:areas"

# A rule area polygon is the base area minus the "minus" area plus this buffer, in degrees.
# The buffer (about 0.5 m) makes sure that the two rule areas do not overlap.
RULE_GAP_DEG = 0.000005


@dataclass(frozen=True)
class RuleArea:
    """One rule area of subsystem-area-intel.md section 7.3."""

    slug: str
    name: str
    region: str
    block_m: int
    base: str
    minus: str | None = None


RULE_AREAS: tuple[RuleArea, ...] = (
    RuleArea("ut-rule-salt-lake-city", "Salt Lake City (rule area)", "utah", 240, "ut-salt-lake-city"),
    RuleArea(
        "ut-rule-salt-lake-county-other",
        "Other Salt Lake County cities (rule area)",
        "utah",
        150,
        "ut-salt-lake-county",
        minus="ut-salt-lake-city",
    ),
    RuleArea("ut-rule-lehi", "Lehi (rule area)", "utah", 150, "ut-lehi"),
    RuleArea("id-rule-ada-county", "Boise area, Ada County (rule area)", "boise", 120, "id-ada-county"),
)


class AreaSeedError(ValueError):
    """A seed file has a bad value."""


@dataclass(frozen=True)
class Source:
    slug: str
    name: str
    kind: str
    licence: str | None
    attribution: str | None


@dataclass(frozen=True)
class Area:
    slug: str
    name: str
    kind: str
    region: str
    parent: str | None
    collect: bool
    external_id: str | None
    source: str
    geometry: dict
    file: str


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise AreaSeedError(msg)


def _source(raw: object, file: str) -> Source:
    _require(isinstance(raw, dict), f"{file}: the key 'source' must be an object.")
    assert isinstance(raw, dict)
    slug = raw.get("slug")
    _require(
        isinstance(slug, str) and bool(SOURCE_SLUG_RE.match(slug)), f"{file}: the source slug is not valid."
    )
    _require(isinstance(raw.get("name"), str) and bool(raw["name"]), f"{file}: the source has no name.")
    _require(
        raw.get("kind") in SOURCE_KINDS, f"{file}: the source kind must be one of {sorted(SOURCE_KINDS)}."
    )
    for key in ("licence", "attribution"):
        _require(raw.get(key) is None or isinstance(raw[key], str), f"{file}: the source {key} must be text.")
    return Source(slug, raw["name"], raw["kind"], raw.get("licence"), raw.get("attribution"))


def _area(feature: object, file: str, source: Source) -> Area:
    _require(
        isinstance(feature, dict) and feature.get("type") == "Feature", f"{file}: an item is not a Feature."
    )
    assert isinstance(feature, dict)
    p = feature.get("properties") or {}
    slug = p.get("slug")
    _require(isinstance(slug, str) and bool(SLUG_RE.match(slug)), f"{file}: the slug {slug!r} is not valid.")
    _require(isinstance(p.get("name"), str) and bool(p["name"]), f"{file}: the area {slug} has no name.")
    _require(p.get("kind") in AREA_KINDS, f"{file}: the area {slug} has a bad kind.")
    _require(p.get("kind") != "group", f"{file}: the area {slug} has kind group. Only rule areas use group.")
    _require(p.get("region") in REGIONS, f"{file}: the area {slug} has a bad region.")
    _require(
        p.get("parent") is None or isinstance(p["parent"], str), f"{file}: the area {slug} has a bad parent."
    )
    _require(isinstance(p.get("collect"), bool), f"{file}: the area {slug} needs collect true or false.")
    ext = p.get("external_id")
    _require(
        ext is None or (isinstance(ext, str) and bool(ext)), f"{file}: the area {slug} has a bad external_id."
    )
    geom = feature.get("geometry")
    _require(
        isinstance(geom, dict) and geom.get("type") in ("Polygon", "MultiPolygon"),
        f"{file}: the area {slug} needs a Polygon or MultiPolygon geometry.",
    )
    assert isinstance(geom, dict)
    return Area(
        slug, p["name"], p["kind"], p["region"], p.get("parent"), p["collect"], ext, source.slug, geom, file
    )


def load(data_dir: Path = DATA_DIR) -> tuple[list[Source], list[Area]]:
    """Read and check each GeoJSON file. Return the sources and the areas, in a stable order."""
    files = sorted(data_dir.glob("*.geojson"))
    _require(bool(files), f"No GeoJSON file in {data_dir}.")
    sources: dict[str, Source] = {}
    areas: dict[str, Area] = {}
    for path in files:
        doc = json.loads(path.read_text(encoding="utf-8"))
        _require(doc.get("type") == "FeatureCollection", f"{path.name}: the file is not a FeatureCollection.")
        src = _source(doc.get("source"), path.name)
        _require(
            sources.get(src.slug, src) == src,
            f"{path.name}: the source {src.slug} is different in another file.",
        )
        sources[src.slug] = src
        for feature in doc.get("features") or []:
            area = _area(feature, path.name, src)
            _require(area.slug not in areas, f"{path.name}: the slug {area.slug} occurs two times.")
            areas[area.slug] = area
    for area in areas.values():
        _require(
            area.parent is None or area.parent in areas,
            f"{area.file}: the parent {area.parent} of {area.slug} does not exist.",
        )
        if area.parent is not None:
            _require(
                areas[area.parent].region == area.region,
                f"{area.file}: the area {area.slug} and its parent are in different regions.",
            )
    for rule in RULE_AREAS:
        _require(rule.slug not in areas, f"The rule area slug {rule.slug} is also in a GeoJSON file.")
        for ref in (rule.base, rule.minus):
            _require(ref is None or ref in areas, f"The rule area {rule.slug} needs the area {ref}.")
    ordered = sorted(areas.values(), key=lambda a: a.slug)
    return sorted(sources.values(), key=lambda s: s.slug), ordered


def _lit(value: object) -> str:
    """Return a SQL literal."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    text = str(value)
    _require("\x00" not in text, "A value has a NUL character.")
    return "'" + text.replace("'", "''") + "'"


def _geom_sql(geometry: dict) -> str:
    text = json.dumps(geometry, separators=(",", ":"), ensure_ascii=True)
    return f"ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON({_lit(text)}), 4326))::geography"


# Columns that the seed does not replace when they are in core.area.locked_fields.
_LOCKABLE = ("name", "geom", "collect", "block_m")
_ALWAYS = ("kind", "region", "is_rule_area", "source_id")


def _upsert_tail() -> str:
    sets = [
        f"{c} = CASE WHEN '{c}' = ANY (a.locked_fields) THEN a.{c} ELSE EXCLUDED.{c} END" for c in _LOCKABLE
    ]
    sets += [f"{c} = EXCLUDED.{c}" for c in _ALWAYS]
    sets += ["updated_at = now()", "updated_by = EXCLUDED.updated_by"]

    # Update a row only if a column that the seed may set has a different value.
    def differs(c: str) -> str:
        if c == "geom":
            return "ST_AsBinary(a.geom) IS DISTINCT FROM ST_AsBinary(EXCLUDED.geom)"
        return f"a.{c} IS DISTINCT FROM EXCLUDED.{c}"

    changed = " OR ".join(
        [f"(NOT '{c}' = ANY (a.locked_fields) AND {differs(c)})" for c in _LOCKABLE]
        + [differs(c) for c in _ALWAYS]
    )
    return "ON CONFLICT (slug) DO UPDATE SET\n  " + ",\n  ".join(sets) + "\nWHERE " + changed + ";\n"


def build_sql(sources: list[Source], areas: list[Area]) -> str:
    """Return the full seed SQL. The output depends only on the input, so a check can compare it."""
    out: list[str] = []
    out.append(
        "-- Area seed (PLAN.md section 12.5, work package P0-04).\n"
        "-- Generated by scout/scout/core/areas_seed.py from scout/data/areas/*.geojson. Do not edit.\n"
        "-- Regenerate: cd scout && uv run python -m scout.core.areas_seed\n"
        "-- Load: psql -X -v ON_ERROR_STOP=1 -d <database> -f scout/db/seeds/areas.sql\n"
        "-- The seed needs no network. It is idempotent. It does not delete a row.\n"
        "-- It does not replace a column that is in core.area.locked_fields.\n"
        "BEGIN;\n"
        "SET LOCAL ROLE scout_owner;\n"
    )

    out.append("\n-- Sources of the polygons.\n")
    out.append("INSERT INTO core.source (slug, name, kind, licence, attribution) VALUES\n")
    out.append(
        ",\n".join(
            f"  ({_lit(s.slug)}, {_lit(s.name)}, {_lit(s.kind)}, {_lit(s.licence)}, {_lit(s.attribution)})"
            for s in sources
        )
    )
    out.append(
        "\nON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name, kind = EXCLUDED.kind,\n"
        "  licence = EXCLUDED.licence, attribution = EXCLUDED.attribution\n"
        "WHERE (core.source.name, core.source.kind, core.source.licence, core.source.attribution)\n"
        "  IS DISTINCT FROM (EXCLUDED.name, EXCLUDED.kind, EXCLUDED.licence, EXCLUDED.attribution);\n"
    )

    out.append("\n-- Areas from the GeoJSON files. The parent links follow below.\n")
    for a in areas:
        out.append(
            "INSERT INTO core.area AS a (slug, name, kind, region, geom, collect, block_m, is_rule_area,"
            " source_id, created_by, updated_by)\n"
            f"SELECT {_lit(a.slug)}, {_lit(a.name)}, {_lit(a.kind)}, {_lit(a.region)},\n"
            f"  {_geom_sql(a.geometry)},\n"
            f"  {_lit(a.collect)}, NULL, false, s.id, {_lit(ACTOR)}, {_lit(ACTOR)}\n"
            f"FROM core.source s WHERE s.slug = {_lit(a.source)}\n" + _upsert_tail()
        )

    out.append("\n-- Parent links.\n")
    # The actor text is the constant ACTOR. It is written here as a literal.
    out.append("UPDATE core.area c SET parent_id = p.id, updated_at = now(), updated_by = 'seed:areas'\n")
    out.append("FROM (VALUES\n")
    pairs = [(a.slug, a.parent) for a in areas if a.parent is not None]
    out.append(",\n".join(f"  ({_lit(c)}, {_lit(p)})" for c, p in pairs))
    out.append(
        "\n) AS v(child, parent)\nJOIN core.area p ON p.slug = v.parent\n"
        "WHERE c.slug = v.child AND c.parent_id IS DISTINCT FROM p.id;\n"
    )

    out.append("\n-- External ids of the areas.\n")
    ext = [(a.slug, a.source, a.external_id) for a in areas if a.external_id is not None]
    out.append("INSERT INTO core.area_external_id (area_id, source_id, external_id)\n")
    out.append("SELECT a.id, s.id, v.external_id FROM (VALUES\n")
    out.append(",\n".join(f"  ({_lit(slug)}, {_lit(src)}, {_lit(eid)})" for slug, src, eid in ext))
    out.append(
        "\n) AS v(slug, source, external_id)\n"
        "JOIN core.area a ON a.slug = v.slug\n"
        "JOIN core.source s ON s.slug = v.source\n"
        "ON CONFLICT (source_id, external_id) DO UPDATE SET area_id = EXCLUDED.area_id\n"
        "WHERE core.area_external_id.area_id IS DISTINCT FROM EXCLUDED.area_id;\n"
    )

    out.append(
        "\n-- Rule areas of subsystem-area-intel.md section 7.3. Kind group, is_rule_area true.\n"
        "-- PostgreSQL makes each polygon from a seeded area. A rule area with a 'minus' area\n"
        f"-- excludes that area plus a buffer of {RULE_GAP_DEG} degrees, so the rule areas do not overlap.\n"
    )
    for r in RULE_AREAS:
        if r.minus is None:
            geom = "b.geom"
            minus_join = ""
        else:
            geom = (
                "ST_Multi(ST_CollectionExtract(ST_Difference(b.geom::geometry,\n"
                f"    ST_Buffer(m.geom::geometry, {RULE_GAP_DEG})), 3))::geography"
            )
            minus_join = f"\nJOIN core.area m ON m.slug = {_lit(r.minus)}"
        out.append(
            "INSERT INTO core.area AS a (slug, name, kind, region, geom, collect, block_m, is_rule_area,"
            " source_id, created_by, updated_by)\n"
            f"SELECT {_lit(r.slug)}, {_lit(r.name)}, 'group', {_lit(r.region)},\n"
            f"  {geom},\n"
            f"  false, {_lit(r.block_m)}, true, b.source_id, {_lit(ACTOR)}, {_lit(ACTOR)}\n"
            f"FROM core.area b{minus_join}\nWHERE b.slug = {_lit(r.base)}\n" + _upsert_tail()
        )

    out.append("\nCOMMIT;\n")
    return "".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the area seed SQL from the GeoJSON files.")
    parser.add_argument(
        "--check", action="store_true", help="Exit with 1 if the seed file is not up to date."
    )
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--out", type=Path, default=SEED_FILE)
    args = parser.parse_args(argv)
    try:
        sql = build_sql(*load(args.data_dir))
    except AreaSeedError as exc:
        print(f"areas_seed: {exc}", file=sys.stderr)
        return 2
    if args.check:
        current = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        if current != sql:
            print(
                f"areas_seed: {args.out} is not up to date. Run: uv run python -m scout.core.areas_seed",
                file=sys.stderr,
            )
            return 1
        print(f"areas_seed: {args.out} is up to date.")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(sql, encoding="utf-8")
    print(f"areas_seed: wrote {args.out}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
