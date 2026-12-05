"""Static checks of the AG-2 migration (PLAN.md section 13.7 row AG-2).

The database checks are in tests/app/test_ag_2_criteria_db.py.
"""

from pathlib import Path

from tests.db.test_migration_files import _created_tables, _up_part

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATIONS = SCOUT_DIR / "db" / "migrations"
READONLY_LIST = SCOUT_DIR / "db" / "readonly-tables.txt"


def _files() -> list[Path]:
    return sorted(MIGRATIONS.glob("*_ag_2_*.sql"))


def test_ag_2_has_one_migration_file_in_its_range() -> None:
    files = _files()
    assert len(files) == 1, f"AG-2 must have exactly one migration file. Found: {files}"
    version = int(files[0].name.split("_", 1)[0])
    assert 850 <= version <= 859, f"AG-2 must use a version from 0850 to 0859. Found: {files[0].name}"


def test_ag_2_creates_only_the_version_table() -> None:
    assert _created_tables(_files()[0]) == {"core.criteria_version"}


def test_ag_2_trigger_guards_each_writer() -> None:
    up = _up_part(_files()[0].read_text())
    assert "BEFORE INSERT OR UPDATE ON core.photo_criterion" in up
    assert "FOR EACH ROW EXECUTE FUNCTION core.photo_criterion_guard()" in up
    for name in (
        "photo_criterion_active_limit",
        "photo_criterion_search_limit",
        "photo_criterion_search_fixed",
    ):
        assert name in up
    assert "SECURITY DEFINER SET search_path = pg_catalog" in up
    assert "REVOKE ALL ON FUNCTION core.photo_criterion_guard() FROM PUBLIC" in up


def test_version_table_is_read_only_for_each_role() -> None:
    up = _up_part(_files()[0].read_text())
    grants = [line for line in up.splitlines() if line.startswith("GRANT") and "criteria_version" in line]
    assert grants == [
        "GRANT SELECT ON core.criteria_version TO scout_app, scout_worker, scout_explorer, scout_readonly;"
    ]
    names = {ln.split("#", 1)[0].strip() for ln in READONLY_LIST.read_text().splitlines()}
    assert "core.criteria_version" in names
