"""Static checks of the AI-1 migration (subsystem-area-intel.md section 11, row AI-1).

scout/db/tests/ai_1_checks.sql holds the database checks. scout/ops/ci/migrations.sh runs them.
"""

import csv
import re
from pathlib import Path

SCOUT_DIR = Path(__file__).resolve().parents[2]
DB_DIR = SCOUT_DIR / "db"
MIGRATIONS = DB_DIR / "migrations"
MIGRATION = MIGRATIONS / "0320_ai_1_area_intel.sql"
READONLY = DB_DIR / "readonly-tables.txt"
PERMIT_PORTALS = SCOUT_DIR / "data" / "permit_portals.csv"
AREA_SEED = DB_DIR / "seeds" / "areas.sql"

AI_1_TABLES = {
    "core.gis_layer",
    "core.city_link",
    "core.listing_report",
    "core.listing_report_layer",
    "core.permit",
    "core.activity_item",
    "core.plan_item",
    "core.listing_item_link",
    "core.parcel_district",
    "core.parcel_document",
    "core.parcel_point",
    "core.cluster_rule",
    "core.amenity_cluster",
    "core.amenity_cluster_place",
}
CREATE_TABLE = re.compile(r"^\s*CREATE\s+TABLE\s+([a-z_][a-z0-9_.]*)", re.I | re.M)
# The CHECK of core.city_link.url and of the optional URL columns.
URL_RULE = re.compile(r"^https?://\S+$")


def _up(path: Path = MIGRATION) -> str:
    return path.read_text(encoding="utf-8").split("-- migrate:down", 1)[0]


def _readonly_names() -> set[str]:
    return {line.split("#", 1)[0].strip() for line in READONLY.read_text(encoding="utf-8").splitlines()} - {
        ""
    }


def test_ai_1_uses_its_version_range() -> None:
    files = sorted(p.name for p in MIGRATIONS.glob("*_ai_1_*.sql"))
    assert files == ["0320_ai_1_area_intel.sql"]
    assert 320 <= int(files[0][:4]) <= 329


def test_ai_1_creates_exactly_its_tables() -> None:
    assert set(CREATE_TABLE.findall(_up())) == AI_1_TABLES


def test_no_other_migration_creates_an_ai_1_table() -> None:
    for path in MIGRATIONS.glob("*.sql"):
        if path == MIGRATION:
            continue
        assert not set(CREATE_TABLE.findall(_up(path))) & AI_1_TABLES, path.name


def test_ai_1_tables_are_readable_by_query_data() -> None:
    assert AI_1_TABLES <= _readonly_names()


def test_place_status_is_generated_in_the_first_place_migration() -> None:
    # The first migration that creates core.place defines status as a generated column (design 6.6).
    creators = [p for p in sorted(MIGRATIONS.glob("*.sql")) if "core.place" in CREATE_TABLE.findall(_up(p))]
    assert [p.name for p in creators] == ["0006_p0_03_places_events_news.sql"]
    text = _up(creators[0])
    assert re.search(r"^\s*status\s+text\s+NOT NULL\s+GENERATED ALWAYS AS \(", text, re.M)
    # No later migration drops or replaces the column.
    for path in sorted(MIGRATIONS.glob("*.sql")):
        body = path.read_text(encoding="utf-8")
        assert not re.search(r"ALTER\s+TABLE\s+core\.place\b[^;]*\bstatus\b", body, re.I | re.S), path.name


def test_ai_1_does_not_change_core_place() -> None:
    # P0-03 owns core.place and core.place_category. Look at the SQL lines only, not the comments.
    up = "\n".join(line for line in _up().splitlines() if not line.lstrip().startswith("--"))
    assert not re.search(r"ALTER\s+TABLE\s+core\.place\b", up, re.I)
    assert not re.search(
        r"(ALTER\s+TABLE|INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+core\.place_category\b", up, re.I
    )


def test_permit_portal_rows_fit_core_city_link() -> None:
    # core.city_link replaces core.permit_portal. Each PC-6a row must fit its columns and checks.
    seed = AREA_SEED.read_text(encoding="utf-8")
    rows = list(csv.DictReader(PERMIT_PORTALS.open(encoding="utf-8")))
    assert len(rows) == 32
    keys = set()
    for row in rows:
        slug = row["area_slug"]
        assert f"'{slug}'" in seed, f"No core.area row in the area seed for {slug}."
        assert URL_RULE.match(row["portal_url"]), row["portal_url"]
        for col in ("search_url", "source_url"):
            assert not row[col] or URL_RULE.match(row[col]), row[col]
        assert row["public_search"] in ("yes", "no", "unknown")
        assert row["verified"] in ("true", "false")
        assert len(row["note"]) <= 2000
        assert (slug, "permit_portal") not in keys
        keys.add((slug, "permit_portal"))


def test_item_link_needs_exactly_one_item() -> None:
    assert "CHECK (num_nonnulls(permit_id, activity_item_id, plan_item_id) = 1)" in _up()


def test_gis_layer_refuses_owner_fields() -> None:
    # The same pattern as the AI-2 unit test (subsystem-area-intel.md section 11, row AI-2).
    assert "owner|own_|care_|applicant|contact|phone|e_?mail|mgr" in _up()


def test_comments_and_style() -> None:
    up = _up()
    for table in AI_1_TABLES:
        assert f"COMMENT ON TABLE {table} IS" in up, table
    # Simplified Technical English rule of CLAUDE.md section 9: no semicolon inside a SQL comment.
    for line in MIGRATION.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("--"):
            assert ";" not in line, line
