"""Static checks of the CH-0 migration (PLAN.md section 13.4 row CH-0, subsystem-shared-chat.md 5.2).

The database checks are in scout/db/tests/ch0_scouting_plan.sql. scout/ops/ci/migrations.sh runs them.
"""

from pathlib import Path

from tests.db.test_migration_files import _created_tables, _up_part

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATIONS = SCOUT_DIR / "db" / "migrations"
READONLY_LIST = SCOUT_DIR / "db" / "readonly-tables.txt"

CH0_TABLES = {"core.note_topic", "core.scouting_note", "core.scouting_note_link"}


def _ch0_files() -> list[Path]:
    return sorted(MIGRATIONS.glob("*_ch0_*.sql"))


def _readonly_names() -> set[str]:
    names = set()
    for line in READONLY_LIST.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.add(line)
    return names


def test_ch0_has_one_migration_file_in_its_number_range() -> None:
    files = _ch0_files()
    assert len(files) == 1, f"CH-0 must have exactly one migration file. Found: {files}"
    number = int(files[0].name.split("_", 1)[0])
    assert 210 <= number <= 219, f"CH-0 uses the migration numbers 0210 to 0219, not {number:04d}."


def test_ch0_creates_exactly_its_tables() -> None:
    created = _created_tables(_ch0_files()[0])
    assert created == CH0_TABLES, (
        f"Missing: {sorted(CH0_TABLES - created)}. Not in the CH-0 list: {sorted(created - CH0_TABLES)}."
    )


def test_ch0_has_no_chat_columns_and_the_new_kinds() -> None:
    up = _up_part(_ch0_files()[0].read_text())
    assert "source_message_id" not in up and "thread_id" not in up, "CH-1 adds the chat columns, not CH-0."
    assert "'session_summary'" in up and "'feedback'" in up, (
        "The note kinds session_summary and feedback are missing."
    )
    assert "finding_feedback" not in up, "core.finding_feedback belongs to AG-1."


def test_query_data_can_read_the_notes() -> None:
    assert CH0_TABLES <= _readonly_names()
    assert "core.plan_person" not in _readonly_names(), "scout_readonly must not read the person view."
