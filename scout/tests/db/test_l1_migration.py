"""Static checks of the L1 migration (PLAN.md section 13.2 row L1, subsystem-listings.md section 4.2).

The database checks are in scout/db/tests/l1_checks.sql and scout/db/tests/l1_upgrade_test.sh.
"""

import re
from pathlib import Path

from tests.db.test_migration_files import _created_tables, _up_part

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATIONS = SCOUT_DIR / "db" / "migrations"
READONLY_LIST = SCOUT_DIR / "db" / "readonly-tables.txt"

L1_TABLES = {"core.listing_external_id", "core.listing_photo", "core.listing_detail", "jobs.search_part"}
L1_LISTING_COLUMNS = {
    "is_builder_plan",
    "listing_kind",
    "photo_count",
    "detail_state",
    "in_band",
    "price_known",
}
PORTAL_URL_TABLES = {"core.listing_photo", "core.listing_external_id"}


def _l1_files() -> list[Path]:
    return sorted(MIGRATIONS.glob("*_l1_*.sql"))


def _readonly_names() -> set[str]:
    names = set()
    for line in READONLY_LIST.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.add(line)
    return names


def test_l1_has_one_migration_file() -> None:
    assert len(_l1_files()) == 1, f"L1 must have exactly one migration file. Found: {_l1_files()}"


def test_l1_creates_exactly_its_tables() -> None:
    created = _created_tables(_l1_files()[0])
    assert created == L1_TABLES, (
        f"Missing: {sorted(L1_TABLES - created)}. Not in the L1 list: {sorted(created - L1_TABLES)}."
    )


def test_l1_adds_the_listing_columns() -> None:
    up = _up_part(_l1_files()[0].read_text())
    added = set(re.findall(r"ADD COLUMN\s+([a-z_]+)", up))
    assert L1_LISTING_COLUMNS <= added, f"Missing core.listing columns: {sorted(L1_LISTING_COLUMNS - added)}."
    assert "'coming_soon'" in up, "The L1 migration must add the status coming_soon."


def test_query_data_cannot_read_portal_urls() -> None:
    names = _readonly_names()
    assert not names & PORTAL_URL_TABLES, (
        f"scout_readonly must not read portal URL tables: {sorted(names & PORTAL_URL_TABLES)}."
    )
    assert "jobs.search_part" not in names, (
        "scout_readonly reads no jobs table other than jobs.run and jobs.provider_usage."
    )
    assert "core.listing_detail" in names, "scout_readonly must read core.listing_detail."
