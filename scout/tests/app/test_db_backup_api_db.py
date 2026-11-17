"""DB-BACKUP tests of Admin > Settings > Backups (set SCOUT_TEST_PG_URL).

Rules:
- GET /api/settings/backup gives the settings (defaults when no row exists), the next run and the last 10
  runs of the worker job. Rows of backup.sh on the host (target "local") do not show.
- PUT /api/settings/backup saves the settings in ops.setting with one audit row for each changed key.
  The schedule row ops.db_backup follows: enabled and the next due time at backup.time in America/Denver.
- POST /api/settings/backup/run queues one connector job db-backup. A second tap gives "already".
- Each route is for the admin only and needs the CSRF token for a change.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

from scout.api.app import create_app
from scout.api.config import Settings
from scout.jobs import db_backup as job
from tests.app.conftest import ORIGIN
from tests.app.test_mcp00_oauth_db import enroll
from tests.app.test_mcp01_oauth_db import _csrf, login

URL = "/api/settings/backup"
RUN_URL = "/api/settings/backup/run"
GOOD = {"enabled": True, "time": "04:45", "keep_daily": 5, "keep_weekly": 3, "keep_monthly": 2}


@pytest.fixture(autouse=True)
def _clean(superuser: psycopg.Connection) -> Iterator[None]:
    def clean() -> None:
        superuser.execute("DELETE FROM ops.setting WHERE key LIKE 'backup.%'")
        superuser.execute("DELETE FROM ops.backup_log")
        superuser.execute("DELETE FROM jobs.procrastinate_jobs WHERE lock = 'connector:db-backup'")
        superuser.execute(
            "UPDATE jobs.schedule SET enabled = false, next_due_at = NULL WHERE kind = 'ops.db_backup'"
        )

    clean()
    yield
    clean()


@pytest.fixture
def admin(db_settings: Settings, superuser: psycopg.Connection) -> Iterator[TestClient]:
    username, secret = enroll(superuser, db_settings, role="admin")
    with TestClient(create_app(db_settings), base_url=ORIGIN) as c:
        login(c, username, secret)
        yield c


def test_defaults_and_install_state(admin: TestClient, superuser: psycopg.Connection) -> None:
    r = admin.get(URL)
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["settings"] == {
        "enabled": False,
        "time": "03:30",
        "keep_daily": 7,
        "keep_weekly": 4,
        "keep_monthly": 6,
    }
    assert body["timezone"] == "America/Denver" and body["next_run_at"] is None
    assert body["runs"] == [] and body["job"] is None
    assert body["limits"]["keep_daily"] == {"min": 1, "max": 60}
    # The migration adds the schedule row off, with no provider.
    assert superuser.execute(
        "SELECT provider_key, run_interval, enabled FROM jobs.schedule WHERE kind = 'ops.db_backup'"
    ).fetchone() == (None, timedelta(days=1), False)


def test_save_sets_the_schedule_and_writes_audit_rows(
    admin: TestClient, superuser: psycopg.Connection
) -> None:
    before = superuser.execute(
        "SELECT count(*) FROM ops.audit_log WHERE route = 'PUT /api/settings/backup'"
    ).fetchone()
    r = admin.put(URL, json=GOOD, headers=_csrf(admin))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["settings"] == GOOD
    assert sorted(body["changed"]) == sorted(job.SETTING_KEYS)
    enabled, due = superuser.execute(
        "SELECT enabled, next_due_at FROM jobs.schedule WHERE kind = 'ops.db_backup'"
    ).fetchone()
    assert enabled is True
    assert due == job.next_due(datetime.now(UTC), "04:45")
    assert body["next_run_at"] == due.isoformat()
    values = dict(
        superuser.execute("SELECT key, value FROM ops.setting WHERE key LIKE 'backup.%'").fetchall()
    )
    assert values == {
        "backup.enabled": True,
        "backup.time": "04:45",
        "backup.keep_daily": 5,
        "backup.keep_weekly": 3,
        "backup.keep_monthly": 2,
    }
    after = superuser.execute(
        "SELECT count(*) FROM ops.audit_log WHERE route = 'PUT /api/settings/backup'"
    ).fetchone()
    assert after[0] - before[0] == 5
    # The same values again change nothing.
    r = admin.put(URL, json=GOOD, headers=_csrf(admin))
    assert r.json()["changed"] == []
    # Off keeps the due time but the schedule does not start a job.
    r = admin.put(URL, json={**GOOD, "enabled": False}, headers=_csrf(admin))
    assert r.json()["changed"] == ["backup.enabled"] and r.json()["next_run_at"] is None
    assert superuser.execute("SELECT enabled FROM jobs.schedule WHERE kind = 'ops.db_backup'").fetchone() == (
        False,
    )


@pytest.mark.parametrize(
    "change",
    [
        {"time": "4:45"},
        {"time": "24:00"},
        {"keep_daily": 0},
        {"keep_weekly": 53},
        {"keep_monthly": "2"},
        {"enabled": "true"},
        {"extra": 1},
    ],
)
def test_bad_settings_are_refused(admin: TestClient, superuser: psycopg.Connection, change: dict) -> None:
    r = admin.put(URL, json={**GOOD, **change}, headers=_csrf(admin))
    assert r.status_code == 422, r.text
    assert superuser.execute("SELECT count(*) FROM ops.setting WHERE key LIKE 'backup.%'").fetchone() == (0,)


def test_run_now_queues_one_job(admin: TestClient, superuser: psycopg.Connection) -> None:
    r = admin.post(RUN_URL, headers=_csrf(admin))
    assert r.status_code == 200, r.text
    assert r.json()["queued"] == "queued" and r.json()["job"] == "waiting"
    r = admin.post(RUN_URL, headers=_csrf(admin))
    assert r.json()["queued"] == "already"
    rows = superuser.execute(
        "SELECT queue_name, task_name, lock, queueing_lock, args, status FROM jobs.procrastinate_jobs"
        " WHERE lock = 'connector:db-backup'"
    ).fetchall()
    assert len(rows) == 1
    queue, task, lock, qlock, args, status = rows[0]
    assert (queue, task, lock, qlock, status) == (
        "default",
        "scout:connector.run",
        "connector:db-backup",
        "run:db-backup:-",
        "todo",
    )
    assert args["connector"] == "db-backup" and args["requested_by"].startswith("user:")
    assert args["params"] == {} and args["area_id"] is None
    # A running job also gives "already".
    superuser.execute(
        "UPDATE jobs.procrastinate_jobs SET status = 'doing' WHERE lock = 'connector:db-backup'"
    )
    r = admin.post(RUN_URL, headers=_csrf(admin))
    assert r.json()["queued"] == "already" and r.json()["job"] == "running"


def test_runs_show_the_last_10_worker_rows(admin: TestClient, superuser: psycopg.Connection) -> None:
    superuser.execute(
        """
        INSERT INTO ops.backup_log (kind, target, started_at, finished_at, outcome, size_bytes, error)
        SELECT 'dump', 'worker', now() - g * interval '1 day',
               now() - g * interval '1 day' + interval '1 minute',
               CASE WHEN g = 2 THEN 'error' ELSE 'ok' END, CASE WHEN g = 2 THEN NULL ELSE 1000 * g END,
               CASE WHEN g = 2 THEN 'pg_dump ended with exit code 1.' END
          FROM generate_series(1, 12) g
        """
    )
    superuser.execute("INSERT INTO ops.backup_log (kind, target, outcome) VALUES ('dump', 'local', 'ok')")
    superuser.execute("INSERT INTO ops.backup_log (kind, target, outcome) VALUES ('prune', 'worker', 'ok')")
    superuser.execute("INSERT INTO ops.backup_log (kind, target) VALUES ('dump', 'worker')")
    runs = admin.get(URL).json()["runs"]
    assert len(runs) == 10
    assert runs[0]["result"] == "running" and runs[0]["finished_at"] is None
    assert runs[1]["result"] == "ok" and runs[1]["size_bytes"] == 1000
    assert runs[2]["result"] == "error" and runs[2]["error"] == "pg_dump ended with exit code 1."


def test_routes_are_for_the_admin_with_csrf(admin: TestClient, superuser, db_settings) -> None:
    assert admin.put(URL, json=GOOD, headers={"Origin": ORIGIN}).status_code == 403
    assert admin.post(RUN_URL, headers={"Origin": ORIGIN}).status_code == 403
    with TestClient(create_app(db_settings), base_url=ORIGIN) as anon:
        assert anon.get(URL).status_code == 401
    username, secret = enroll(superuser, db_settings, role="member")
    with TestClient(create_app(db_settings), base_url=ORIGIN) as member:
        login(member, username, secret)
        assert member.get(URL).status_code == 403
        assert member.put(URL, json=GOOD, headers=_csrf(member)).status_code == 403
        assert member.post(RUN_URL, headers=_csrf(member)).status_code == 403
    assert superuser.execute("SELECT count(*) FROM ops.setting WHERE key LIKE 'backup.%'").fetchone() == (0,)
    assert superuser.execute(
        "SELECT count(*) FROM jobs.procrastinate_jobs WHERE lock = 'connector:db-backup'"
    ).fetchone() == (0,)
