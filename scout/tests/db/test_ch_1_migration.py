"""Static checks of the CH-1 migration (PLAN.md section 13.7 row CH-1, subsystem-shared-chat.md 5.1 and 11).

The database checks are in scout/db/tests/ch_1_chat.sql. scout/ops/ci/migrations.sh runs them.
"""

import re
from pathlib import Path

from tests.db.test_migration_files import _created_tables, _up_part

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATIONS = SCOUT_DIR / "db" / "migrations"
READONLY_LIST = SCOUT_DIR / "db" / "readonly-tables.txt"

# subsystem-shared-chat.md 5.1. ops.ai_usage belongs to P0-03 (PLAN.md section 4.2, Chat row).
CH_1_TABLES = {"core.chat_thread", "core.chat_message", "core.chat_read"}
GRANT = re.compile(r"GRANT ([A-Z, ()a-z_]+?) ON ([a-z_., ]+) TO ([a-z_, ]+);")


def _ch_1_files() -> list[Path]:
    return sorted(MIGRATIONS.glob("*_ch_1_*.sql"))


def _up() -> str:
    return _up_part(_ch_1_files()[0].read_text())


def _down() -> str:
    return _ch_1_files()[0].read_text().split("-- migrate:down", 1)[1]


def _readonly_names() -> set[str]:
    names = set()
    for line in READONLY_LIST.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.add(line)
    return names


def _grants() -> list[tuple[str, set[str], set[str]]]:
    out = []
    for privs, tables, roles in GRANT.findall(_up()):
        out.append((privs, {t.strip() for t in tables.split(",")}, {r.strip() for r in roles.split(",")}))
    return out


def test_ch_1_has_one_migration_file_in_its_number_range() -> None:
    files = _ch_1_files()
    assert len(files) == 1, f"CH-1 must have exactly one migration file. Found: {files}"
    number = int(files[0].name.split("_", 1)[0])
    assert 840 <= number <= 849, f"CH-1 uses the migration numbers 0840 to 0849, not {number:04d}."


def test_ch_1_creates_exactly_its_tables() -> None:
    created = _created_tables(_ch_1_files()[0])
    assert created == CH_1_TABLES, (
        f"Missing: {sorted(CH_1_TABLES - created)}. Not in the CH-1 list: {sorted(created - CH_1_TABLES)}."
    )


def test_thread_kind_has_chat_and_journal() -> None:
    body = re.search(r"CREATE TABLE core\.chat_thread \((.*?)\n\);", _up(), re.S)
    assert body, "The migration must create core.chat_thread."
    kind = re.search(r"^\s*kind\s.*$", body.group(1), re.M)
    assert kind, "core.chat_thread must have the column kind (PLAN.md section 4.2, Chat row)."
    assert "'chat'" in kind.group(0) and "'journal'" in kind.group(0), "The kinds are chat and journal."


def test_chat_links_are_added_to_the_other_tables() -> None:
    up = _up()
    assert re.search(r"ALTER TABLE core\.scouting_note\b.*?ADD COLUMN source_message_id", up, re.S)
    assert re.search(r"ALTER TABLE core\.scouting_note\b.*?ADD COLUMN thread_id", up, re.S)
    assert re.search(r"ALTER TABLE jobs\.agent_job_watch\b.*?FOREIGN KEY \(thread_id\)", up, re.S), (
        "CH-1 must add the foreign key of jobs.agent_job_watch.thread_id (AG-1 left it to CH-1)."
    )
    assert re.search(r"ALTER TABLE ops\.ai_usage\b.*?FOREIGN KEY \(message_id\)", up, re.S), (
        "CH-1 must add the foreign key of ops.ai_usage.message_id (P0-03 left it to CH-1)."
    )


def test_ch_1_does_not_recreate_the_agent_columns() -> None:
    # AG-1 owns jobs.agent_job.origin, params and jobs.agent_job_watch (PLAN.md section 13.7 row AG-1).
    up = _up()
    assert not re.search(r"ALTER TABLE jobs\.agent_job\b(?!_)", up), "CH-1 must not change jobs.agent_job."
    assert "CREATE TABLE jobs." not in up


def test_no_role_can_delete_chat_rows() -> None:
    # subsystem-shared-chat.md 5.1 rule 1: no hard delete.
    for privs, tables, roles in _grants():
        if tables & CH_1_TABLES:
            assert "DELETE" not in privs and "TRUNCATE" not in privs and "ALL" not in privs, (
                f"No role can delete chat rows. The grant to {sorted(roles)} has '{privs}'."
            )


def test_query_data_cannot_read_the_chat() -> None:
    # Gemini sees threads only with mcp.threads_visible_to_gemini (subsystem-shared-chat.md 9.3).
    # query_data has no such switch, so scout_readonly gets no chat table.
    names = _readonly_names()
    assert not names & CH_1_TABLES, f"scout_readonly must not read: {sorted(names & CH_1_TABLES)}."
    for _privs, tables, roles in _grants():
        if tables & CH_1_TABLES:
            assert "scout_readonly" not in roles, "scout_readonly must not get a grant on a chat table."


def test_each_role_has_a_grant_decision() -> None:
    granted: dict[str, set[str]] = {t: set() for t in CH_1_TABLES}
    for _privs, tables, roles in _grants():
        for t in tables & CH_1_TABLES:
            granted[t] |= roles
    for t, roles in granted.items():
        assert {"scout_app", "scout_worker", "scout_explorer"} <= roles, f"{t}: grants are missing: {roles}."


def test_down_part_removes_each_object() -> None:
    down = _down()
    for table in CH_1_TABLES:
        assert table in down, f"The down part must drop {table}."
    for col in ("source_message_id", "thread_id"):
        assert re.search(rf"DROP COLUMN {col}", down), f"The down part must drop core.scouting_note.{col}."
    assert "agent_job_watch" in down and "ai_usage" in down, "The down part must drop the added foreign keys."
