"""Database test of the AIR-PLAN S1 purge (migration 1200) and the hold_kind repair (migration 1219).

The test makes its own database. It applies each migration before 1200, writes rows of the old features,
then applies 1200 and 1219. It checks that the dropped objects are gone, that the kept tables are intact,
and that the chat ties of the agent stack are cut. It runs only when SCOUT_TEST_PG_URL is set
(scout/ops/ci/worker.sh sets it).
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from tests.db.test_purge_migration import DROPPED, KEPT
from tests.jobs.conftest import _up_part

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
PURGE = "1200_purge_plan_mail_compare.sql"
REPAIR = "1219_repair_parcel_point_hold_kind.sql"

SEED_SQL = """
INSERT INTO auth.app_user (username, display_name, role) VALUES ('s1purge', 'S1', 'member');
INSERT INTO core.chat_message (thread_id, author_kind, kind, body, state)
  SELECT id, 'system', 'system', 'Old line.', 'done' FROM core.chat_thread WHERE kind = 'journal';
INSERT INTO jobs.agent_job (kind, requested_by, origin) VALUES ('candidate_screen', 'user:1', 'chat');
INSERT INTO jobs.agent_job_watch (job_id, thread_id, message_id, created_by)
  SELECT (SELECT max(id) FROM jobs.agent_job), m.thread_id, m.id, (SELECT max(id) FROM auth.app_user)
    FROM core.chat_message m;
INSERT INTO ops.ai_usage (feature, message_id, model, input_tokens, cache_write_tokens, cache_read_tokens,
                          output_tokens, cost_usd)
  SELECT 'chat', max(id), 'claude-sonnet-5-5', 1, 0, 0, 1, 0.001 FROM core.chat_message;
INSERT INTO ops.outbox (channel, payload, state)
  VALUES ('mail', '{}', 'pending'), ('mail', '{}', 'failed'), ('mail', '{}', 'sent'),
         ('push', '{}', 'pending');
INSERT INTO ops.setting (key, value, updated_by)
  VALUES ('mail.test', 'true', 'test'), ('chat.test', 'true', 'test');
-- Production has runs of the removed schedules (run_schedule_id_fkey). Seed one run on each kind.
INSERT INTO jobs.schedule (kind, run_interval) VALUES ('mail.ingest', interval '1 hour');
INSERT INTO jobs.run (kind, requested_by, schedule_id)
  SELECT 'pull', 's1purge-test', id FROM jobs.schedule WHERE kind IN ('mail.ingest', 'market.app_stats');
INSERT INTO ops.review_item (kind, refs, summary) VALUES
  ('needs_research', '{"handler": "submission_research"}', 'old'),
  ('needs_research', '{}', 'kept'),
  ('preference_conflict', '{}', 'old');
"""


def _apply(conn: psycopg.Connection, name: str) -> None:
    with conn.transaction():
        conn.execute(_up_part((MIGRATIONS / name).read_text(encoding="utf-8")))  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def purged() -> Iterator[str]:
    """Yield the DSN of a database with old data after the migrations 1200 and 1219."""
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "s1purge_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    dsn = make_conninfo(**dict(conninfo_to_dict(url), dbname=name))
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name < PURGE:
                    _apply(conn, path.name)
            conn.execute(SEED_SQL)  # type: ignore[arg-type]
            _apply(conn, PURGE)
            _apply(conn, REPAIR)
        yield dsn
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _one(dsn: str, query: str, *args: object) -> object:
    with psycopg.connect(dsn) as conn:
        row = conn.execute(query, args or None).fetchone()  # type: ignore[arg-type]
    return row[0] if row else None


def test_dropped_tables_are_gone_and_kept_tables_stay(purged: str) -> None:
    for table in sorted(DROPPED):
        assert _one(purged, "SELECT to_regclass(%s)", table) is None, table
    for table in sorted(KEPT | {"jobs.agent_job", "jobs.agent_job_watch", "ops.outbox"}):
        assert _one(purged, "SELECT to_regclass(%s)", table) is not None, table


def test_no_function_of_the_old_features_is_left(purged: str) -> None:
    left = _one(
        purged,
        "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
        " WHERE n.nspname IN ('core', 'ops', 'jobs')"
        "   AND p.proname ~ '(chat|scouting_note|preference_item|mail)'",
    )
    assert left == 0


def test_agent_stack_has_no_chat_tie(purged: str) -> None:
    columns = _one(
        purged,
        "SELECT array_agg(column_name::text ORDER BY column_name) FROM information_schema.columns"
        " WHERE table_schema = 'jobs' AND table_name = 'agent_job_watch'",
    )
    assert columns == ["created_at", "created_by", "job_id"]
    assert _one(purged, "SELECT count(*) FROM jobs.agent_job_watch") == 0
    triggers = _one(purged, "SELECT count(*) FROM pg_trigger WHERE tgname = 'agent_job_z_chat_event'")
    assert triggers == 0
    # A state change of a job still works with no chat table.
    with psycopg.connect(purged) as conn:
        conn.execute("UPDATE jobs.agent_job SET not_before = now() + interval '1 hour'")
    fk = _one(purged, "SELECT count(*) FROM pg_constraint WHERE conname = 'ai_usage_message_fk'")
    assert fk == 0
    assert _one(purged, "SELECT count(*) FROM ops.ai_usage WHERE feature = 'chat'") == 1


def test_rows_of_the_removed_features_are_gone(purged: str) -> None:
    with psycopg.connect(purged) as conn:
        outbox = conn.execute("SELECT channel, state FROM ops.outbox ORDER BY id").fetchall()
        review = conn.execute("SELECT summary, state FROM ops.review_item ORDER BY id").fetchall()
        settings = conn.execute(
            "SELECT count(*) FROM ops.setting WHERE key ~ '^(mail|chat|journal)\\.'"
            " OR key = 'submissions.important_fields'"
        ).fetchone()
        schedules = conn.execute("SELECT count(*) FROM jobs.schedule WHERE kind LIKE 'market.%'").fetchone()
        column = conn.execute(
            "SELECT count(*) FROM information_schema.columns"
            " WHERE table_schema = 'core' AND table_name = 'area' AND column_name = 'compare_default'"
        ).fetchone()
    assert outbox == [("mail", "sent"), ("push", "pending")]
    assert review == [("old", "expired"), ("kept", "open"), ("old", "expired")]
    assert settings == (0,) and schedules == (0,) and column == (0,)
    # The old runs stay as history with no schedule link.
    with psycopg.connect(purged) as conn:
        runs = conn.execute(
            "SELECT count(*), count(schedule_id) FROM jobs.run WHERE requested_by = 's1purge-test'"
        ).fetchone()
        mail = conn.execute("SELECT count(*) FROM jobs.schedule WHERE kind LIKE 'mail.%'").fetchone()
    assert runs == (2, 0) and mail == (0,)


def test_repair_changes_nothing_on_a_fresh_table(purged: str) -> None:
    checks = _one(
        purged,
        "SELECT count(*) FROM pg_constraint WHERE conrelid = 'jobs.parcel_point_import'::regclass"
        " AND pg_get_constraintdef(oid) ILIKE '%hold_kind%'",
    )
    assert checks == 2


def test_repair_adds_the_missing_column_and_checks(purged: str) -> None:
    with psycopg.connect(purged, autocommit=True) as conn:
        # The old 0470 of production had no hold_kind. Dropping the column also drops both CHECKs.
        conn.execute("ALTER TABLE jobs.parcel_point_import DROP COLUMN hold_kind")
        for _ in range(2):
            _apply(conn, REPAIR)
        defs = [
            r[0]
            for r in conn.execute(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
                " WHERE conrelid = 'jobs.parcel_point_import'::regclass"
                "   AND pg_get_constraintdef(oid) ILIKE '%hold_kind%' ORDER BY 1"
            ).fetchall()
        ]
        comment = conn.execute(
            "SELECT col_description('jobs.parcel_point_import'::regclass, attnum) FROM pg_attribute"
            " WHERE attrelid = 'jobs.parcel_point_import'::regclass AND attname = 'hold_kind'"
        ).fetchone()
    assert len(defs) == 2
    assert any("IS NOT NULL" in d for d in defs) and any("'limit'" in d for d in defs)
    assert comment is not None and comment[0].startswith("Kind of the hold")
