"""Static checks of the AiR migration 1260_air.sql (AIR-PLAN stream S3).

scout/ops/ci/migrations.sh applies the file and runs the migration rule (comments, owner, grants).
The database tests of the tables are in tests/app/test_air_*_db.py and tests/jobs/test_air_*_db.py.
"""

from __future__ import annotations

import re
from pathlib import Path

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATION = SCOUT_DIR / "db" / "migrations" / "1260_air.sql"
READONLY = SCOUT_DIR / "db" / "readonly-tables.txt"
TABLES = {
    "core.air_thread",
    "core.air_run",
    "core.air_message",
    "core.air_run_item",
    "ops.air_event",
    "ops.ai_reservation",
}


def _parts() -> tuple[str, str]:
    text = MIGRATION.read_text(encoding="utf-8")
    up, down = text.split("-- migrate:down", 1)
    assert up.lstrip().startswith("-- migrate:up")
    return up, down


def test_tables_and_number_range() -> None:
    up, _ = _parts()
    assert 1260 <= int(MIGRATION.name.split("_", 1)[0]) <= 1279
    created = set(re.findall(r"CREATE TABLE ([a-z_]+\.[a-z_]+)", up))
    assert created == TABLES


def test_each_table_has_comments_owner_role_and_grants() -> None:
    up, _ = _parts()
    assert "SET LOCAL ROLE scout_owner;" in up
    for table in TABLES:
        assert f"COMMENT ON TABLE {table} IS" in up, table
        assert re.search(rf"GRANT [A-Z, ]+ ON {re.escape(table)} TO [a-z_, ]*scout_(app|worker)", up), table


def test_no_readonly_grant_and_no_auth_grant() -> None:
    up, _ = _parts()
    assert "scout_readonly" not in up.split("-- Grants", 1)[1]
    assert not re.search(r"GRANT .* ON auth\.", up)
    listed = READONLY.read_text(encoding="utf-8")
    assert not any(table in listed for table in TABLES)


def test_ai_usage_check_is_a_superset() -> None:
    up, _ = _parts()
    check = re.search(r"ADD CONSTRAINT ai_usage_feature_check CHECK \(feature IN \((.*?)\)\);", up, re.S)
    assert check is not None
    features = set(re.findall(r"'([a-z_]+)'", check.group(1)))
    assert features == {
        "chat",
        "chat_summary",
        "parser",
        "parser_summary",
        "journal",
        "air_chat",
        "air_summary",
        "air_research",
        "air_web",
    }


def test_settings_rows() -> None:
    up, _ = _parts()
    for key, value in (
        ("ai.monthly_cap_usd", "'100'"),
        ("air.chat_model", "'\"claude-sonnet-5-5\"'"),
        ("air.research_model", "'\"claude-opus-5-5\"'"),
        ("air.max_listings_per_run", "'60'"),
        ("air.max_photos_per_listing", "'40'"),
    ):
        assert f"('{key}', {value}::jsonb" in up, key


def test_file_foreign_keys_wait_for_core_file() -> None:
    up, _ = _parts()
    assert "to_regclass('core.file') IS NOT NULL" in up
    assert "REFERENCES core.file(id) ON DELETE CASCADE" in up


def test_down_drops_each_table() -> None:
    _, down = _parts()
    for table in TABLES:
        assert f"DROP TABLE {table};" in down, table
