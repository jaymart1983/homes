"""Static checks of the AG-3 migration (PLAN.md section 13.7 row AG-3).

The database tests of the pool builder are in scout/tests/jobs/test_agents_pool.py.
"""

from pathlib import Path

from tests.db.test_migration_files import _created_tables, _up_part

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATION = SCOUT_DIR / "db" / "migrations" / "0860_ag_3_pool_build.sql"
READONLY_LIST = SCOUT_DIR / "db" / "readonly-tables.txt"


def test_the_ag_3_migration_creates_only_the_build_log() -> None:
    assert _created_tables(MIGRATION) == {"jobs.agent_pool_build"}


def test_query_data_cannot_read_the_build_log() -> None:
    up = _up_part(MIGRATION.read_text())
    assert "scout_readonly" not in up.split("-- Grants", 1)[1].replace(
        "scout_readonly (query_data) reads no jobs table", ""
    )
    listed = {line.strip() for line in READONLY_LIST.read_text().splitlines() if line.strip()}
    assert "jobs.agent_pool_build" not in listed


def test_the_worker_cannot_change_or_delete_a_build_row() -> None:
    up = _up_part(MIGRATION.read_text())
    assert "GRANT SELECT, INSERT ON jobs.agent_pool_build TO scout_worker;" in up
    assert "UPDATE ON jobs.agent_pool_build" not in up
    assert "DELETE ON jobs.agent_pool_build" not in up
