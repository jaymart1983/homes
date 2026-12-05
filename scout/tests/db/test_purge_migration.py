"""Static checks of the AIR-PLAN S1 purge migrations 1200 and 1219.

The database test is in scout/tests/jobs/test_s1_purge_db.py (CI job worker). It applies the migrations
to old data and checks the result.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.db.test_migration_files import _created_tables, _up_part

SCOUT_DIR = Path(__file__).resolve().parents[2]
MIGRATIONS = SCOUT_DIR / "db" / "migrations"
PURGE = MIGRATIONS / "1200_purge_plan_mail_compare.sql"
REPAIR = MIGRATIONS / "1219_repair_parcel_point_hold_kind.sql"
READONLY_LIST = SCOUT_DIR / "db" / "readonly-tables.txt"

DROPPED = {
    "ops.chat_push_held",
    "ops.chat_push_window",
    "ops.chat_push_cursor",
    "core.chat_turn",
    "ops.chat_event",
    "ops.chat_delta",
    "ops.chat_presence",
    "core.chat_read",
    "core.journal_entry",
    "core.preference_item",
    "core.scouting_note_link",
    "core.scouting_note",
    "core.note_topic",
    "core.chat_message",
    "core.chat_thread",
    "core.mail_link",
    "core.mail_alert_item",
    "ops.mail_alert_state",
    "ops.mail_ai_keyword",
    "ops.mail_ai_policy",
    "ops.mail_image_sender",
    "ops.mail_send",
    "ops.mail_ingest_state",
    "ops.mail_alert_sender",
    "ops.mail_ingest",
    "ops.mail_accounts",
    "core.market_stat",
}
# Tables that other code still uses. The purge must not drop them.
KEPT = {"core.submission", "core.submission_item", "core.metric_def", "core.area_metric", "ops.ai_usage"}


def _dropped_tables(text: str) -> set[str]:
    up = _up_part(text)
    out: set[str] = set()
    for block in re.findall(r"DROP TABLE\s+(.*?);", up, re.S | re.I):
        body = re.sub(r"--[^\n]*", "", block)
        out |= {name.strip().lower() for name in body.split(",") if name.strip()}
    return out


def test_purge_drops_exactly_the_planned_tables() -> None:
    dropped = _dropped_tables(PURGE.read_text())
    assert dropped == DROPPED
    assert not dropped & KEPT


def test_purge_creates_no_table_and_uses_no_cascade() -> None:
    code = re.sub(r"--[^\n]*", "", _up_part(PURGE.read_text()))
    assert _created_tables(PURGE) == set()
    assert "CASCADE" not in code.upper()


def test_each_dropped_table_was_created_by_an_older_migration() -> None:
    created: set[str] = set()
    unlogged = re.compile(r"^\s*CREATE\s+UNLOGGED\s+TABLE\s+([a-z_][a-z0-9_.]*)", re.I | re.M)
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < PURGE.name:
            created |= _created_tables(path)
            created |= {n.lower() for n in unlogged.findall(_up_part(path.read_text()))}
    assert DROPPED <= created


def test_readonly_list_marks_each_dropped_table() -> None:
    listed = {
        line.split("#", 1)[0].strip()
        for line in READONLY_LIST.read_text().splitlines()
        if line.split("#", 1)[0].strip()
    }
    # A dropped table is not a live entry. The "~" line keeps it listed for the migrations before 1200.
    assert not listed & DROPPED
    marked = {name[1:] for name in listed if name.startswith("~")}
    assert marked == {
        "core.market_stat",
        "core.note_topic",
        "core.scouting_note",
        "core.scouting_note_link",
        "core.journal_entry",
        "core.preference_item",
    }
    assert marked <= DROPPED


def test_purge_keeps_the_mail_channel_of_the_outbox() -> None:
    up = _up_part(PURGE.read_text())
    assert "outbox_channel_check" not in up
    assert "DELETE FROM ops.outbox WHERE channel = 'mail' AND state IN ('pending', 'failed');" in up


def test_purge_cannot_be_rolled_back_by_accident() -> None:
    down = PURGE.read_text().split("-- migrate:down", 1)[1]
    assert "RAISE EXCEPTION" in down


def test_repair_is_idempotent_by_definition() -> None:
    up = _up_part(REPAIR.read_text())
    assert "ADD COLUMN IF NOT EXISTS hold_kind" in up
    # The state CHECK has another name on production. The migration finds it by its definition.
    assert "ILIKE '%hold_kind IS NOT NULL%'" in up
    assert _created_tables(REPAIR) == set()
