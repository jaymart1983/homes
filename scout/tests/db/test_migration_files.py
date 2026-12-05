"""Static checks of the dbmate migration files (PLAN.md sections 4.1 and 13.2, package P0-03).

The database checks are in scout/db/tests/. scout/ops/ci/migrations.sh runs them.
"""

import re
from collections import defaultdict
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"

# P0-03 creates exactly these tables (PLAN.md section 13.2, row P0-03).
P0_03_TABLES = {
    # Auth
    "auth.app_user",
    "auth.recovery_code",
    "auth.session",
    "auth.login_attempt",
    "auth.oauth_client",
    "auth.oauth_code",
    "auth.oauth_token",
    "auth.secret",
    # Provenance
    "core.source",
    "jobs.run",
    "raw.record",
    "jobs.request_log",
    "ops.audit_log",
    "ops.mcp_call",
    # Areas
    "core.area",
    "core.area_external_id",
    # Listings (base)
    "core.listing",
    "core.listing_event",
    # Places
    "core.place",
    "core.place_category",
    # Events and news
    "core.event",
    "core.news_item",
    # Marks
    "core.note",
    # Reference
    "core.ref_layer",
    "core.ref_feature",
    "core.metric_def",
    "core.market_stat",
    "core.area_metric",
    # Write safety
    "ops.change_set",
    "ops.review_item",
    "core.submission",
    "core.submission_item",
    # Operations
    "jobs.provider",
    "jobs.schedule",
    "ops.notification",
    "ops.push_subscription",
    "ops.outbox",
    "ops.setting",
    "ops.backup_log",
    "ops.home_ip_log",
    "ops.geocode_cache",
    "ops.table_meta",
    "ops.ai_usage",
    # Jobs: the Procrastinate tables
    "jobs.procrastinate_workers",
    "jobs.procrastinate_jobs",
    "jobs.procrastinate_periodic_defers",
    "jobs.procrastinate_events",
}

CREATE_TABLE = re.compile(r"^\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_][a-z0-9_.]*)", re.I | re.M)
SEARCH_PATH_JOBS = "SET LOCAL search_path TO jobs, public;"


def _up_part(text: str) -> str:
    return text.split("-- migrate:down", 1)[0]


def _created_tables(path: Path) -> set[str]:
    up = _up_part(path.read_text())
    names = set()
    for name in CREATE_TABLE.findall(up):
        name = name.lower()
        if "." not in name:
            # Only the Procrastinate files create a table with no schema. Their search_path is jobs.
            assert name.startswith("procrastinate_"), f"{path.name}: the table {name} has no schema name."
            name = f"jobs.{name}"
        names.add(name)
    return names


def _files() -> list[Path]:
    return sorted(MIGRATIONS.glob("*.sql"))


def test_each_file_has_up_and_down() -> None:
    for path in _files():
        text = path.read_text()
        assert text.startswith("-- migrate:up"), f"{path.name}: the file must start with '-- migrate:up'."
        assert "-- migrate:down" in text, f"{path.name}: the file has no '-- migrate:down' part."


def test_p0_03_creates_exactly_its_tables() -> None:
    created: set[str] = set()
    for path in _files():
        if "_p0_03_" in path.name:
            created |= _created_tables(path)
    assert created == P0_03_TABLES, (
        f"Missing: {sorted(P0_03_TABLES - created)}. Not in the P0-03 list: {sorted(created - P0_03_TABLES)}."
    )


def test_each_table_has_one_owner_migration() -> None:
    owners: dict[str, list[str]] = defaultdict(list)
    for path in _files():
        for name in _created_tables(path):
            owners[name].append(path.name)
    twice = {name: files for name, files in owners.items() if len(files) > 1}
    assert not twice, f"These tables are created in more than one migration: {twice}"


def test_procrastinate_files_use_the_jobs_search_path() -> None:
    for path in _files():
        up = _up_part(path.read_text())
        if not re.search(r"\bprocrastinate_", up):
            continue
        if not re.search(r"^\s*(CREATE|ALTER|DROP)\b.*\bprocrastinate_", up, re.M | re.I):
            continue
        assert SEARCH_PATH_JOBS in up, f"{path.name}: a Procrastinate file must contain '{SEARCH_PATH_JOBS}'."
        assert "SET search_path = jobs, public" in up, (
            f"{path.name}: a Procrastinate file must set search_path on each Procrastinate function."
        )


def test_owner_role_for_each_table_migration() -> None:
    for path in _files():
        up = _up_part(path.read_text())
        if CREATE_TABLE.search(up):
            assert "SET LOCAL ROLE scout_owner;" in up, f"{path.name}: create tables as scout_owner."
            assert up.rstrip().endswith("RESET ROLE;"), f"{path.name}: end the up part with 'RESET ROLE;'."
