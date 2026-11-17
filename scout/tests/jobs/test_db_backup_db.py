"""DB-BACKUP database tests: the backup job ops.db_backup through the real framework (set SCOUT_TEST_PG_URL).

scout/ops/ci/worker.sh starts an empty postgis/postgis:16-3.6 server, sets SCOUT_TEST_PG_URL and sets
SCOUT_TEST_PG_CONTAINER to the container name. The tests with a real dump then run pg_dump and pg_restore of
the server image with "docker exec". On a computer with pg_dump 16 or newer, the tests use that pg_dump.
The other tests use small fake programs. Each run uses a temporary folder.

Checks:
- The role scout_backup reads each schema (auth included) and cannot write.
- A run writes an encrypted set: the dump and the manifest. The dump decrypts into pg_restore --list.
  The manifest has the SHA-256, the size and the row counts. ops.backup_log gets a dump row and a prune row.
- The run sets the next due time of the schedule row from backup.time.
- A failed step writes an error row with no secret, and leaves no complete set and no work folder.
- The prune step keeps the newest sets of the settings.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import stat
import subprocess
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from scout.ingest.registry import get_connector
from scout.ingest.runner import RunError, RunResult, execute_run
from scout.jobs import db_backup as job
from tests.jobs import fakes

BACKUP_PASSWORD = "bk-role-test-" + os.urandom(6).hex()
PASSPHRASE = b"test-only backup passphrase 0123456789"


def _real_tools(dsn: str) -> dict | None:
    """Return the pg_dump settings of a real PostgreSQL 16 client, or None."""
    ctr = os.environ.get("SCOUT_TEST_PG_CONTAINER")
    if ctr and shutil.which("docker"):
        return {
            "pg_dump": ("docker", "exec", "-i", "-e", "PGPASSWORD", ctr, "pg_dump"),
            "pg_restore": ("docker", "exec", "-i", ctr, "pg_restore"),
            "dump_host": "127.0.0.1",
            "dump_port": 5432,
        }
    exe = shutil.which("pg_dump")
    if exe:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout
        major = int(out.split()[-1].split(".")[0]) if out.split() else 0
        if major >= 16 and shutil.which("pg_restore"):
            return {"pg_dump": ("pg_dump",), "pg_restore": ("pg_restore",)}
    return None


def _fake_tools(tmp: Path, *, list_text: str = "1; 0 0 TABLE public x scout_owner\n") -> dict:
    """Write a fake pg_dump and a fake pg_restore. pg_dump checks the snapshot argument."""
    dump = tmp / "fake_pg_dump"
    dump.write_text(
        "#!/bin/sh\n"
        'case "$*" in *--snapshot=*) ;; *) echo "no snapshot" >&2; exit 3 ;; esac\n'
        '[ -n "$PGPASSWORD" ] || { echo "no password" >&2; exit 4; }\n'
        "printf 'PGDMP fake dump data'\n"
    )
    restore = tmp / "fake_pg_restore"
    restore.write_text(f"#!/bin/sh\ncat >/dev/null\nprintf ';\\n; Archive\\n{list_text}'\n")
    for f in (dump, restore):
        f.chmod(f.stat().st_mode | stat.S_IXUSR)
    return {"pg_dump": (str(dump),), "pg_restore": (str(restore),)}


@pytest.fixture
def backup_db(db: dict[str, str]) -> Iterator[dict[str, str]]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            sql.SQL("ALTER ROLE scout_backup LOGIN PASSWORD {}").format(sql.Literal(BACKUP_PASSWORD))
        )
        conn.execute("DELETE FROM ops.backup_log")
        conn.execute("DELETE FROM ops.setting WHERE key LIKE 'backup.%'")
        conn.execute(
            "INSERT INTO jobs.schedule (kind, run_interval, enabled) VALUES ('ops.db_backup', '1 day', false)"
        )
    yield db


def _config(db: Mapping[str, str], tmp: Path, tools: dict, **extra: object) -> job.BackupConfig:
    params = conninfo_to_dict(db["dsn"])
    pass_file = tmp / "backup_passphrase"
    pass_file.write_bytes(PASSPHRASE + b"\n")
    out = tmp / "backups"
    out.mkdir(exist_ok=True)
    return job.BackupConfig(
        password=BACKUP_PASSWORD,
        host=str(params.get("host", "127.0.0.1")),
        port=int(params.get("port", 5432)),
        dbname=db["name"],
        out_dir=out,
        passphrase_file=pass_file,
        **tools,
        **extra,  # type: ignore[arg-type]
    )


async def _run(dsn: str) -> RunResult:
    pool = fakes.worker_pool(dsn)
    await pool.open(wait=True, timeout=30)
    try:
        return await execute_run(pool, get_connector(job.CONNECTOR_KEY), requested_by="test:db-backup")
    finally:
        await pool.close()


def run_job(db: Mapping[str, str], cfg: job.BackupConfig, monkeypatch: pytest.MonkeyPatch) -> RunResult:
    monkeypatch.setattr(job, "config_loader", lambda: cfg)
    return asyncio.run(_run(db["worker"]))


def _log_rows(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute(
        "SELECT kind, target, outcome, file_name, size_bytes, sha256, row_counts, error"
        " FROM ops.backup_log ORDER BY id"
    ).fetchall()


# ------------------------------------------------------------------------------------------- the role


def test_backup_role_reads_each_schema_and_cannot_write(backup_db: dict[str, str]) -> None:
    with psycopg.connect(backup_db["dsn"], autocommit=True) as su:
        row = su.execute(
            "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolconnlimit,"
            " pg_has_role('scout_backup', 'pg_read_all_data', 'MEMBER')"
            " FROM pg_roles WHERE rolname = 'scout_backup'"
        ).fetchone()
        assert row == (True, False, False, False, 3, True)
    params = conninfo_to_dict(backup_db["dsn"])
    params.update(user="scout_backup", password=BACKUP_PASSWORD)
    with psycopg.connect(**params, autocommit=True) as conn:
        assert conn.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
        conn.execute("SELECT count(*) FROM auth.app_user")
        conn.execute("SELECT count(*) FROM ops.setting")
        conn.execute("SELECT count(*) FROM jobs.procrastinate_jobs")
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("DELETE FROM ops.backup_log")
        conn.execute("SET default_transaction_read_only = off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM ops.backup_log")


def test_backup_log_accepts_the_worker_target(backup_db: dict[str, str]) -> None:
    with psycopg.connect(backup_db["worker"], autocommit=True) as conn:
        conn.execute("INSERT INTO ops.backup_log (kind, target) VALUES ('dump', 'worker')")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO ops.backup_log (kind, target) VALUES ('dump', 'elsewhere')")


# ------------------------------------------------------------------------------------------- full run


def test_full_backup_with_real_pg_dump(
    backup_db: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = _real_tools(backup_db["dsn"])
    if tools is None:
        pytest.skip("No pg_dump 16 and no SCOUT_TEST_PG_CONTAINER. worker.sh sets the container name.")
    with psycopg.connect(backup_db["dsn"], autocommit=True) as su:
        su.execute(
            "INSERT INTO auth.app_user (username, display_name, role) VALUES ('bk-test', 'BK', 'member')"
        )
        su.execute(
            "INSERT INTO ops.setting (key, value, updated_by) VALUES"
            " ('backup.enabled', 'true', 'test'), ('backup.time', '\"04:15\"', 'test')"
        )
    try:
        cfg = _config(backup_db, tmp_path, tools)
        result = run_job(backup_db, cfg, monkeypatch)
        assert result.outcome == "ok", result.error
        assert result.requests_made == 0
        sets = job.list_stamps(cfg.daily_dir)
        assert len(sets) == 1
        stamp = sets[0]
        dump = cfg.daily_dir / f"scout-{stamp}.dump.enc"
        manifest = cfg.daily_dir / f"scout-{stamp}.manifest"
        assert stat.S_IMODE(dump.stat().st_mode) == 0o600 and stat.S_IMODE(manifest.stat().st_mode) == 0o600
        values = dict(line.split("=", 1) for line in manifest.read_text().splitlines())
        sha = hashlib.sha256(dump.read_bytes()).hexdigest()
        assert (
            values["stamp"] == stamp
            and values["database"] == backup_db["name"]
            and values["mode"] == "worker"
        )
        assert values["file"] == f"{dump.name} {sha} {dump.stat().st_size}"
        counts = json.loads(values["row_counts"])
        assert counts["auth.app_user"] >= 1 and "ops.setting" in counts
        assert dump.read_bytes()[:8] == b"Salted__" and b"PGDMP" not in dump.read_bytes()[:64]
        # The dump decrypts. pg_restore --list shows the auth table.
        plain = b"".join(job.decrypt_chunks(dump, PASSPHRASE))
        assert plain[:5] == b"PGDMP"
        listing = subprocess.run(
            [*tools["pg_restore"], "--list"], input=plain, capture_output=True, check=True
        )
        assert b"TABLE auth app_user" in listing.stdout
        assert not list(cfg.daily_dir.glob(".work-*"))
        with psycopg.connect(backup_db["dsn"], autocommit=True) as su:
            rows = _log_rows(su)
            assert [(r[0], r[1], r[2]) for r in rows] == [("dump", "worker", "ok"), ("prune", "worker", "ok")]
            assert rows[0][3] == dump.name and rows[0][4] == dump.stat().st_size and rows[0][5] == sha
            assert rows[0][6]["auth.app_user"] >= 1
            due = su.execute("SELECT next_due_at FROM jobs.schedule WHERE kind = 'ops.db_backup'").fetchone()
            assert due is not None and due[0] == job.next_due(datetime.now(UTC), "04:15")
            assert su.execute(
                "SELECT kind, outcome FROM jobs.run WHERE id = %s", (result.run_id,)
            ).fetchone() == (
                "deliver",
                "ok",
            )
    finally:
        with psycopg.connect(backup_db["dsn"], autocommit=True) as su:
            su.execute("DELETE FROM auth.app_user WHERE username = 'bk-test'")


def test_run_with_fake_tools_and_prune(
    backup_db: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(backup_db, tmp_path, _fake_tools(tmp_path))
    cfg.daily_dir.mkdir()
    for d in range(1, 6):
        stamp = f"202601{d:02d}T033000Z"
        (cfg.daily_dir / f"scout-{stamp}.dump.enc").write_bytes(b"old")
        (cfg.daily_dir / f"scout-{stamp}.manifest").write_text(f"stamp={stamp}\n")
    with psycopg.connect(backup_db["dsn"], autocommit=True) as su:
        su.execute(
            "INSERT INTO ops.setting (key, value, updated_by) VALUES ('backup.keep_daily', '2', 'test'),"
            " ('backup.keep_weekly', '0', 'test'), ('backup.keep_monthly', '0', 'test')"
        )
    result = run_job(backup_db, cfg, monkeypatch)
    assert result.outcome == "ok", result.error
    stamps = job.list_stamps(cfg.daily_dir)
    assert len(stamps) == 2 and stamps[1] == "20260105T033000Z"
    with psycopg.connect(backup_db["dsn"], autocommit=True) as su:
        rows = _log_rows(su)
        assert rows[1][:3] == ("prune", "worker", "ok") and rows[1][3] == "removed 4 set(s), kept 2"
        # The schedule stays off. The run does not change it.
        assert su.execute(
            "SELECT enabled, next_due_at FROM jobs.schedule WHERE kind = 'ops.db_backup'"
        ).fetchone() == (
            False,
            None,
        )


def test_failed_verify_writes_an_error_row_and_no_set(
    backup_db: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _config(backup_db, tmp_path, _fake_tools(tmp_path, list_text=""))
    with pytest.raises(RunError) as info:
        run_job(backup_db, cfg, monkeypatch)
    assert "no entries" in (info.value.result.error or "")
    assert job.list_stamps(cfg.daily_dir) == []
    assert not list(cfg.daily_dir.glob("*"))
    with psycopg.connect(backup_db["dsn"], autocommit=True) as su:
        rows = _log_rows(su)
        assert len(rows) == 1 and rows[0][:3] == ("dump", "worker", "error")
        assert "no entries" in rows[0][7]


def test_wrong_password_gives_an_error_row_with_no_secret(
    backup_db: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrong = "wrong-" + os.urandom(6).hex()
    cfg = replace(_config(backup_db, tmp_path, _fake_tools(tmp_path)), password=wrong)
    with pytest.raises(RunError):
        run_job(backup_db, cfg, monkeypatch)
    with psycopg.connect(backup_db["dsn"], autocommit=True) as su:
        rows = _log_rows(su)
        assert rows[-1][:3] == ("dump", "worker", "error")
        assert "cannot connect as scout_backup" in rows[-1][7] and wrong not in rows[-1][7]
        assert BACKUP_PASSWORD not in rows[-1][7]


def test_missing_config_gives_an_error_row(
    backup_db: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_config() -> job.BackupConfig:
        raise job.BackupError("The worker has no SCOUT_DB_BACKUP_PASSWORD.")

    monkeypatch.setattr(job, "config_loader", no_config)
    with pytest.raises(RunError):
        asyncio.run(_run(backup_db["worker"]))
    with psycopg.connect(backup_db["dsn"], autocommit=True) as su:
        rows = _log_rows(su)
        assert rows == [
            ("dump", "worker", "error", None, None, None, None, "The worker has no SCOUT_DB_BACKUP_PASSWORD.")
        ]
