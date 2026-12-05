"""Static checks of the AG-1 migration (PLAN.md section 13.7 row AG-1, subsystem-ai-agents.md section 12).

The database checks are in scout/db/tests/ag_1_checks.sql and scout/db/tests/ag_1_upgrade_test.sh.
"""

import re
from pathlib import Path

from tests.db.test_migration_files import _created_tables, _up_part

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATIONS = SCOUT_DIR / "db" / "migrations"
READONLY_LIST = SCOUT_DIR / "db" / "readonly-tables.txt"

# PLAN.md section 4.2 (Agents row) and the AG-1 delta (jobs.agent_job_watch).
AG_1_TABLES = {
    "jobs.agent_job",
    "jobs.agent_run",
    "jobs.agent_job_watch",
    "core.photo_criterion",
    "core.screen_item",
    "core.photo_finding",
    "core.candidate",
    "core.research_report",
    "core.finding_feedback",
}
# query_data reads candidates and research reports (PLAN.md section 4.1), plus the criteria and findings.
AG_1_READONLY = {"core.photo_criterion", "core.photo_finding", "core.candidate", "core.research_report"}
# Tables that query_data must not read: jobs tables other than jobs.run and jobs.provider_usage,
# the internal pool queue, and the free-text feedback of each person.
AG_1_NOT_READONLY = {
    "jobs.agent_job",
    "jobs.agent_run",
    "jobs.agent_job_watch",
    "core.screen_item",
    "core.finding_feedback",
}


def _ag_1_files() -> list[Path]:
    return sorted(MIGRATIONS.glob("*_ag_1_*.sql"))


def _ag_1_up() -> str:
    return _up_part(_ag_1_files()[0].read_text())


def _readonly_names() -> set[str]:
    names = set()
    for line in READONLY_LIST.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.add(line)
    return names


def test_ag_1_has_two_migration_files_in_its_range() -> None:
    files = _ag_1_files()
    assert len(files) == 2, f"AG-1 must have two migration files (tables, saved search keys). Found: {files}"
    for f in files:
        version = int(f.name.split("_", 1)[0])
        assert 810 <= version <= 819, f"AG-1 must use a version from 0810 to 0819. Found: {f.name}"


def test_saved_search_keys_have_no_delete_action() -> None:
    """Criteria, pool items and candidates must stay. Thus no key cascades or clears the search id."""
    fk_file = _ag_1_files()[1]
    assert not _created_tables(fk_file), "The saved search key file must create no table."
    up = _up_part(fk_file.read_text())
    for table in ("core.photo_criterion", "core.screen_item", "core.candidate"):
        assert re.search(
            rf"ALTER TABLE {re.escape(table)}\s+ADD CONSTRAINT \w+\s+"
            r"FOREIGN KEY \(saved_search_id\) REFERENCES core\.saved_search\(id\);",
            up,
        ), f"{table}.saved_search_id needs a foreign key to core.saved_search with no ON DELETE action."
    code = "\n".join(line.split("--", 1)[0] for line in up.splitlines())
    assert "ON DELETE" not in code.upper(), "The saved search keys must have no ON DELETE action."


def test_ag_1_creates_exactly_its_tables() -> None:
    created = _created_tables(_ag_1_files()[0])
    assert created == AG_1_TABLES, (
        f"Missing: {sorted(AG_1_TABLES - created)}. Not in the AG-1 list: {sorted(created - AG_1_TABLES)}."
    )


def test_agent_job_has_origin_and_params() -> None:
    up = _ag_1_up()
    body = re.search(r"CREATE TABLE jobs\.agent_job \((.*?)\n\);", up, re.S)
    assert body, "The migration must create jobs.agent_job."
    for col in ("origin", "params"):
        assert re.search(rf"^\s*{col}\s", body.group(1), re.M), f"jobs.agent_job must have the column {col}."
    for origin in ("favorite", "schedule", "chat", "mcp", "button"):
        assert f"'{origin}'" in body.group(1), f"jobs.agent_job.origin must allow '{origin}'."


def test_open_job_unique_index_exists() -> None:
    up = _ag_1_up()
    assert re.search(
        r"CREATE UNIQUE INDEX agent_job_open_ux ON jobs\.agent_job \(kind, coalesce\(listing_id, 0\)\)\s*"
        r"WHERE state IN \('queued', 'fired', 'claimed'\)",
        up,
    ), "The open-job unique index must cover kind and listing for the states queued, fired and claimed."


def test_photo_finding_is_append_only_for_the_app_roles() -> None:
    up = _ag_1_up()
    grants = re.findall(r"GRANT ([A-Z, ]+) ON ([a-z_., ]+) TO ([a-z_, ]+);", up)
    for privs, tables, roles in grants:
        if "core.photo_finding" in [t.strip() for t in tables.split(",")]:
            assert "UPDATE" not in privs and "DELETE" not in privs, (
                f"core.photo_finding is append-only. The grant '{privs}' to {roles} is too wide."
            )


def test_no_role_can_delete_agent_results() -> None:
    up = _ag_1_up()
    no_delete = {
        "jobs.agent_job",
        "jobs.agent_run",
        "core.candidate",
        "core.research_report",
        "core.photo_finding",
    }
    for privs, tables, roles in re.findall(r"GRANT ([A-Z, ]+) ON ([a-z_., ]+) TO ([a-z_, ]+);", up):
        names = {t.strip() for t in tables.split(",")}
        if names & no_delete:
            assert "DELETE" not in privs and "TRUNCATE" not in privs, (
                f"No role can delete rows of {sorted(names & no_delete)}. The grant to {roles} has '{privs}'."
            )


def test_readonly_list_has_the_agent_result_tables() -> None:
    names = _readonly_names()
    assert AG_1_READONLY <= names, f"Missing in readonly-tables.txt: {sorted(AG_1_READONLY - names)}."
    assert not names & AG_1_NOT_READONLY, (
        f"scout_readonly must not read: {sorted(names & AG_1_NOT_READONLY)}."
    )


def test_down_part_removes_each_table() -> None:
    text = _ag_1_files()[0].read_text()
    down = text.split("-- migrate:down", 1)[1]
    for table in AG_1_TABLES:
        assert table in down, f"The down part must drop {table}."
