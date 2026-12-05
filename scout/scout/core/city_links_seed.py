"""City link seed builder (subsystem-area-intel.md sections 6.1 and 11, work package AI-13).

Two files feed the table core.city_link:

- scout/data/permit_portals.csv (PC-6a): one permit_portal row for each area, and one permit_report
  row for each area with a list of issued permits.
- scout/data/city_links.yaml: the other link kinds (agendas, general_plan, recorder_search, open_houses).

This module reads and checks both files. It writes the SQL seed scout/db/seeds/city_links.sql.
The seed needs no network. Load it after the area seed with psql:

    psql -X -v ON_ERROR_STOP=1 -d scoutguide -f scout/db/seeds/city_links.sql

The seed is idempotent. It inserts each link or updates it by (area, kind). It does not delete a row.
Each seed row has verified = false. The verified flag of permit_portals.csv is not copied.
It does not clear the verified flag of a row that a person verified, while the URL stays the same.

Usage:
    python -m scout.core.city_links_seed            Write scout/db/seeds/city_links.sql.
    python -m scout.core.city_links_seed --check    Exit with 1 if city_links.sql is not up to date.

This module opens no network connection. The app shows each link. The server never fetches it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from scout.core import areas_seed
from scout.records.property_context_seed import PERMIT_PORTALS_FILE, SeedError, load_permit_portals

PROJECT_DIR = Path(__file__).resolve().parents[2]
LINKS_FILE = PROJECT_DIR / "data" / "city_links.yaml"
SEED_FILE = PROJECT_DIR / "db" / "seeds" / "city_links.sql"

# Kinds of core.city_link (migration 0320_ai_1_area_intel.sql).
CSV_KINDS = ("permit_portal", "permit_report")
YAML_KINDS = ("agendas", "general_plan", "recorder_search", "open_houses")
PUBLIC_SEARCH = frozenset({"yes", "no", "unknown"})
# The CHECK of core.city_link: an http or https URL with no white space. The seed accepts https only.
URL_RE = re.compile(r"^https://\S+$")
NOTE_MAX = 2000
YAML_KEYS = frozenset({"area", "kind", "url", "verified", "verified_on", "software", "note", "source"})


class CityLinkSeedError(ValueError):
    """A seed file has a value that is not valid."""


@dataclass(frozen=True)
class Link:
    """One row of core.city_link."""

    area: str
    kind: str
    url: str
    software: str | None
    verified: bool
    verified_on: dt.date | None
    public_search: str | None
    search_url: str | None
    source_url: str | None
    note: str | None
    origin: str


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise CityLinkSeedError(msg)


def _opt(value: object) -> str | None:
    """Return a stripped text, or None for an empty value."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _url(value: object, where: str, col: str, *, required: bool) -> str | None:
    text = _opt(value)
    if text is None:
        _require(not required, f"{where}: the column {col} is empty.")
        return None
    _require(bool(URL_RE.match(text)), f"{where}: the column {col} must be an https URL with no space.")
    return text


def _note(value: object, where: str) -> str | None:
    text = _opt(value)
    _require(text is None or len(text) <= NOTE_MAX, f"{where}: the note has more than {NOTE_MAX} characters.")
    _require(text is None or "\x00" not in text, f"{where}: the note has a NUL character.")
    return text


def _date(value: object, where: str) -> dt.date | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError as exc:
        raise CityLinkSeedError(f"{where}: the date {value!r} is not an ISO date.") from exc


def links_from_csv(path: Path = PERMIT_PORTALS_FILE) -> list[Link]:
    """Return the permit_portal and permit_report links of the PC-6a file."""
    try:
        rows = load_permit_portals(path)
    except SeedError as exc:
        raise CityLinkSeedError(str(exc)) from exc
    out: list[Link] = []
    for i, row in enumerate(rows, start=2):
        where = f"{path.name} line {i}"
        slug = _opt(row.get("area_slug"))
        _require(slug is not None, f"{where}: the column area_slug is empty.")
        assert slug is not None
        if row["status"] == "not_found":
            # A row with no link gives no core.city_link row.
            continue
        # The CSV flag means that an official page linked to the portal (PC-6a). It does not mean that
        # a person opened the portal and confirmed it. So each seed row has verified = false
        # (design row AI-13). The check of the CSV values stays.
        csv_verified = row["verified"] == "true"
        csv_verified_on = _date(row.get("verified_on"), where)
        _require(
            not csv_verified or csv_verified_on is not None, f"{where}: a verified row needs verified_on."
        )
        public_search = _opt(row.get("public_search"))
        _require(
            public_search is None or public_search in PUBLIC_SEARCH,
            f"{where}: public_search must be yes, no or unknown.",
        )
        out.append(
            Link(
                area=slug,
                kind="permit_portal",
                url=_url(row["portal_url"], where, "portal_url", required=True) or "",
                software=_opt(row.get("software")),
                verified=False,
                verified_on=None,
                public_search=public_search,
                search_url=_url(row.get("search_url"), where, "search_url", required=False),
                source_url=_url(row.get("source_url"), where, "source_url", required=False),
                note=_note(row.get("note"), where),
                origin=where,
            )
        )
        report = _url(row.get("issued_report_url"), where, "issued_report_url", required=False)
        if report is not None:
            fmt = _opt(row.get("issued_report_format"))
            formats = ", ".join(f.strip() for f in fmt.split(";")) if fmt else "not stated"
            # The report link is not verified.
            out.append(
                Link(
                    area=slug,
                    kind="permit_report",
                    url=report,
                    software=None,
                    verified=False,
                    verified_on=None,
                    public_search=None,
                    search_url=None,
                    source_url=None,
                    note=f"Lists of issued permits. Format: {formats}.",
                    origin=where,
                )
            )
    return out


def links_from_yaml(path: Path = LINKS_FILE) -> list[Link]:
    """Return the links of city_links.yaml."""
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    _require(isinstance(doc, dict) and isinstance(doc.get("links"), list), f"{path.name}: no list 'links'.")
    out: list[Link] = []
    for n, item in enumerate(doc["links"], start=1):
        where = f"{path.name} item {n}"
        _require(isinstance(item, dict), f"{where}: the item is not a mapping.")
        unknown = sorted(set(item) - YAML_KEYS)
        _require(not unknown, f"{where}: unknown keys {unknown}.")
        area = _opt(item.get("area"))
        _require(area is not None, f"{where}: the key area is empty.")
        kind = item.get("kind")
        _require(
            kind in YAML_KINDS,
            f"{where}: the kind must be one of {list(YAML_KINDS)}. Put permit links in permit_portals.csv.",
        )
        verified = item.get("verified", False)
        _require(isinstance(verified, bool), f"{where}: verified must be true or false.")
        verified_on = _date(item.get("verified_on"), where)
        _require(not verified or verified_on is not None, f"{where}: a verified item needs verified_on.")
        _require(verified or verified_on is None, f"{where}: an unverified item has no verified_on.")
        out.append(
            Link(
                area=area or "",
                kind=str(kind),
                url=_url(item.get("url"), where, "url", required=True) or "",
                software=_opt(item.get("software")),
                verified=verified,
                verified_on=verified_on,
                public_search=None,
                search_url=None,
                source_url=None,
                note=_note(item.get("note"), where),
                origin=where,
            )
        )
    return out


def load(
    csv_path: Path = PERMIT_PORTALS_FILE,
    yaml_path: Path = LINKS_FILE,
    area_dir: Path = areas_seed.DATA_DIR,
) -> list[Link]:
    """Read and check both files. Return the links in a stable order."""
    try:
        _, areas = areas_seed.load(area_dir)
    except areas_seed.AreaSeedError as exc:
        raise CityLinkSeedError(str(exc)) from exc
    slugs = {a.slug for a in areas}
    links = links_from_csv(csv_path) + links_from_yaml(yaml_path)
    seen: dict[tuple[str, str], str] = {}
    for link in links:
        _require(link.area in slugs, f"{link.origin}: the area {link.area} is not in scout/data/areas/.")
        key = (link.area, link.kind)
        _require(key not in seen, f"{link.origin}: the area {link.area} has a second {link.kind} link.")
        seen[key] = link.origin
    return sorted(links, key=lambda x: (x.area, x.kind))


def _lit(value: object) -> str:
    """Return a SQL literal."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dt.date):
        return f"DATE '{value.isoformat()}'"
    text = str(value)
    _require("\x00" not in text, "A value has a NUL character.")
    return "'" + text.replace("'", "''") + "'"


def build_sql(links: list[Link]) -> str:
    """Return the full seed SQL. The output depends only on the input, so a check can compare it."""
    _require(bool(links), "The seed has no link.")
    rows = ",\n".join(
        "  ("
        + ", ".join(
            _lit(v)
            for v in (
                x.area,
                x.kind,
                x.url,
                x.software,
                x.verified,
                x.verified_on,
                x.public_search,
                x.search_url,
                x.source_url,
                x.note,
            )
        )
        + ")"
        for x in links
    )
    # A row keeps verified = true from a person while its URL stays the same.
    keep = "(c.url = EXCLUDED.url AND c.verified AND NOT EXCLUDED.verified)"
    return (
        "-- City link seed (subsystem-area-intel.md section 6.1, work package AI-13).\n"
        "-- Generated by scout/scout/core/city_links_seed.py from scout/data/permit_portals.csv\n"
        "-- and scout/data/city_links.yaml. Do not edit.\n"
        "-- Regenerate: cd scout && uv run python -m scout.core.city_links_seed\n"
        "-- Load after areas.sql: psql -X -v ON_ERROR_STOP=1 -d <database> -f scout/db/seeds/city_links.sql\n"
        "-- Owner step: scout/ops/runbooks/city-links.md.\n"
        "-- The seed needs no network. It is idempotent. It does not delete a row.\n"
        "-- Each seed row has verified = false. Only a person sets the flag after the load.\n"
        "-- It does not clear the verified flag of a row while the URL stays the same.\n"
        "-- The app shows each link. The server never fetches it.\n"
        "BEGIN;\n"
        "SET LOCAL ROLE scout_owner;\n"
        "\n"
        "INSERT INTO core.city_link AS c (area_id, kind, url, software, verified, verified_on,\n"
        "                                 public_search, search_url, source_url, note)\n"
        # The casts give each column its type also when each value of the column is NULL.
        "SELECT a.id, v.kind, v.url, v.software, v.verified::boolean, v.verified_on::date,\n"
        "       v.public_search,\n"
        "       v.search_url, v.source_url, v.note\n"
        "FROM (VALUES\n"
        f"{rows}\n"
        ") AS v(area, kind, url, software, verified, verified_on, public_search, search_url,\n"
        "       source_url, note)\n"
        "JOIN core.area a ON a.slug = v.area\n"
        "ON CONFLICT (area_id, kind) DO UPDATE SET\n"
        "  url = EXCLUDED.url,\n"
        "  software = EXCLUDED.software,\n"
        f"  verified = CASE WHEN {keep} THEN true ELSE EXCLUDED.verified END,\n"
        f"  verified_on = CASE WHEN {keep} THEN c.verified_on ELSE EXCLUDED.verified_on END,\n"
        "  public_search = EXCLUDED.public_search,\n"
        "  search_url = EXCLUDED.search_url,\n"
        "  source_url = EXCLUDED.source_url,\n"
        "  note = EXCLUDED.note\n"
        "WHERE (c.url, c.software, c.public_search, c.search_url, c.source_url, c.note)\n"
        "        IS DISTINCT FROM (EXCLUDED.url, EXCLUDED.software, EXCLUDED.public_search,\n"
        "                          EXCLUDED.search_url, EXCLUDED.source_url, EXCLUDED.note)\n"
        f"   OR (NOT {keep} AND (c.verified, c.verified_on)\n"
        "        IS DISTINCT FROM (EXCLUDED.verified, EXCLUDED.verified_on));\n"
        "\n"
        "COMMIT;\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the city link seed SQL from the data files.")
    parser.add_argument(
        "--check", action="store_true", help="Exit with 1 if the seed file is not up to date."
    )
    parser.add_argument("--csv", type=Path, default=PERMIT_PORTALS_FILE)
    parser.add_argument("--yaml", type=Path, default=LINKS_FILE)
    parser.add_argument("--out", type=Path, default=SEED_FILE)
    args = parser.parse_args(argv)
    try:
        sql = build_sql(load(args.csv, args.yaml))
    except (CityLinkSeedError, OSError, yaml.YAMLError) as exc:
        print(f"city_links_seed: {exc}", file=sys.stderr)
        return 2
    if args.check:
        current = args.out.read_text(encoding="utf-8") if args.out.exists() else ""
        if current != sql:
            hint = "Run: uv run python -m scout.core.city_links_seed"
            print(f"city_links_seed: {args.out} is not up to date. {hint}", file=sys.stderr)
            return 1
        print(f"city_links_seed: {args.out} is up to date.")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(sql, encoding="utf-8")
    print(f"city_links_seed: wrote {args.out}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
