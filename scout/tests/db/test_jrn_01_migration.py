"""Static checks of the JRN-01 migration (PLAN.md sections 4.5 and 13.7 row JRN-01).

The database behavior is in tests/plan/test_jrn01_journal_db.py. scout/ops/ci/plan-db-tests.sh runs it.
"""

import re
from pathlib import Path

from tests.db.test_migration_files import _created_tables, _up_part

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATIONS = SCOUT_DIR / "db" / "migrations"
READONLY_LIST = SCOUT_DIR / "db" / "readonly-tables.txt"

JRN_01_TABLES = {"core.journal_entry", "core.preference_item"}


def _files() -> list[Path]:
    return sorted(MIGRATIONS.glob("*_jrn_01_*.sql"))


def _up() -> str:
    return _up_part(_files()[0].read_text())


def _readonly_names() -> set[str]:
    names = set()
    for line in READONLY_LIST.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.add(line)
    return names


def test_jrn_01_has_one_migration_file_in_its_number_range() -> None:
    files = _files()
    assert len(files) == 1, f"JRN-01 must have exactly one migration file. Found: {files}"
    number = int(files[0].name.split("_", 1)[0])
    assert 890 <= number <= 899, f"JRN-01 uses the migration numbers 0890 to 0899, not {number:04d}."


def test_jrn_01_creates_exactly_its_tables() -> None:
    assert _created_tables(_files()[0]) == JRN_01_TABLES


def test_each_table_and_column_has_a_comment() -> None:
    up = _up()
    for table in JRN_01_TABLES:
        assert f"COMMENT ON TABLE {table} IS" in up, table
        body = re.search(rf"CREATE TABLE {re.escape(table)} \((.*?)\n\);", up, re.S)
        assert body, table
        for line in body.group(1).splitlines():
            m = re.match(r"\s+([a-z_]+)\s+(bigint|int|text|smallint|boolean|jsonb|timestamptz)\b", line)
            if m:
                assert f"COMMENT ON COLUMN {table}.{m.group(1)} IS" in up, f"{table}.{m.group(1)}"


def test_readonly_grants_match_the_list() -> None:
    up = _up()
    listed = _readonly_names()
    for table in JRN_01_TABLES:
        assert table in listed, f"{table} must be in db/readonly-tables.txt."
        assert re.search(
            rf"GRANT SELECT ON [a-z_., ]*{re.escape(table)}[a-z_., ]* TO [a-z_, ]*scout_readonly;", up
        )


def test_no_auth_grant_and_no_delete_grant() -> None:
    up = _up()
    assert "ON auth." not in up and "ON SCHEMA auth" not in up
    assert "DELETE ON" not in up


def test_one_done_entry_for_each_period_and_lock_trigger() -> None:
    up = _up()
    assert re.search(
        r"CREATE UNIQUE INDEX \w+ ON core\.journal_entry \(kind, period_key\) WHERE state = 'done'", up
    )
    assert "current_user = 'scout_worker'" in up and "BEFORE UPDATE ON core.preference_item" in up


def test_provider_row_is_disabled_after_install() -> None:
    up = _up()
    row = re.search(r"INSERT INTO jobs\.provider \(([^)]*)\)", up)
    assert row and "enabled" not in row.group(1), "The provider row must use the default enabled = false."
    assert "'anthropic-api'" in up and "ARRAY['api.anthropic.com']" in up and "ARRAY['/v1/messages']" in up
