"""Static checks of the PC-1 migration (subsystem-property-context.md section 10, row PC-1).

scout/db/tests/pc_1_checks.sql holds the database checks. scout/ops/ci/migrations.sh runs them.
"""

import re
from pathlib import Path

DB_DIR = Path(__file__).resolve().parents[2] / "db"
MIGRATION = DB_DIR / "migrations" / "0300_pc_1_property_context.sql"
READONLY = DB_DIR / "readonly-tables.txt"

PC_1_TABLES = {
    "ref.tax_rate",
    "ref.tax_rule",
    "ref.insurance_param",
    "ref.insurance_band",
    "ref.flood_policy_cost",
    "core.parcel",
    "core.tax_history",
    "core.listing_context",
    "core.insurance_estimate",
    "core.insurance_quote",
}
CREATE_TABLE = re.compile(r"^\s*CREATE\s+TABLE\s+([a-z_][a-z0-9_.]*)", re.I | re.M)


def _up() -> str:
    return MIGRATION.read_text(encoding="utf-8").split("-- migrate:down", 1)[0]


def test_pc_1_creates_exactly_its_tables() -> None:
    assert set(CREATE_TABLE.findall(_up())) == PC_1_TABLES


def test_pc_1_does_not_create_the_permit_portal_table() -> None:
    # AI-1 replaces core.permit_portal by core.city_link (subsystem-area-intel.md section 6.1).
    assert "CREATE TABLE core.permit_portal" not in _up()


def test_quotes_are_not_readable_by_query_data() -> None:
    names = {line.split("#", 1)[0].strip() for line in READONLY.read_text(encoding="utf-8").splitlines()}
    assert "core.insurance_quote" not in names
    assert {t for t in PC_1_TABLES if t != "core.insurance_quote"} <= names
