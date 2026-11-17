"""DB-BACKUP unit tests: settings, schedule time, retention, encryption format and config (no database).

The retention and the encryption must agree with scout/ops/backup/backup-lib.sh. restore-test.sh and the
owner restore steps then work on the sets of the worker job too. The tests compare with the shell library
and with the openssl program when they exist.
"""

from __future__ import annotations

import os
import random
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout.ingest.registry import get_connector
from scout.jobs import db_backup as job
from scout.jobs import runtime
from scout.jobs.kinds import get_schedule_kind

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "ops" / "backup" / "backup-lib.sh"
MIGRATION = ROOT / "db" / "migrations" / "1121_db_backup.sql"
PASS = b"test-only passphrase " + b"x" * 20


# -------------------------------------------------------------------------------------------- settings


def test_settings_defaults() -> None:
    s = job.settings_from_rows({})
    assert s.as_dict() == {
        "enabled": False,
        "time": "03:30",
        "keep_daily": 7,
        "keep_weekly": 4,
        "keep_monthly": 6,
    }


def test_settings_from_rows_uses_good_values_and_skips_bad_values() -> None:
    s = job.settings_from_rows(
        {
            "backup.enabled": True,
            "backup.time": "23:05",
            "backup.keep_daily": 3,
            "backup.keep_weekly": "4",  # A string is not a number.
            "backup.keep_monthly": 99,  # Over the limit.
        }
    )
    assert (s.enabled, s.time, s.keep_daily, s.keep_weekly, s.keep_monthly) == (True, "23:05", 3, 4, 6)
    assert job.settings_from_rows({"backup.enabled": 1}).enabled is False
    assert job.settings_from_rows({"backup.time": "24:00"}).time == "03:30"


@pytest.mark.parametrize(
    "values",
    [
        {"time": "3:30"},
        {"time": "03:60"},
        {"keep_daily": 0},
        {"keep_weekly": -1},
        {"keep_monthly": 37},
        {"enabled": "yes"},
        {"keep_daily": True},
    ],
)
def test_bad_settings_are_refused(values: dict) -> None:
    with pytest.raises(ValueError):
        job.BackupSettings(**values)


def test_rows_use_the_setting_keys() -> None:
    keys = [k for k, _ in job.BackupSettings().rows()]
    assert keys == list(job.SETTING_KEYS)
    assert all(re.match(r"^[a-z][a-z0-9_.]{0,79}$", k) for k in keys)


# ------------------------------------------------------------------------------------------ next run


def _denver(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    from zoneinfo import ZoneInfo

    return datetime(y, m, d, hh, mm, tzinfo=ZoneInfo("America/Denver"))


def test_next_due_today_or_tomorrow() -> None:
    now = _denver(2026, 11, 16, 2, 0)
    assert job.next_due(now, "03:30") == _denver(2026, 11, 16, 3, 30).astimezone(UTC)
    now = _denver(2026, 11, 16, 3, 30)
    assert job.next_due(now, "03:30") == _denver(2026, 11, 17, 3, 30).astimezone(UTC)
    assert job.next_due(now, "03:30").tzinfo == UTC


def test_next_due_keeps_the_local_time_over_dst() -> None:
    # 2026-03-08: Denver goes from UTC-7 to UTC-6. 2026-11-01: back to UTC-7.
    spring = job.next_due(_denver(2026, 3, 7, 12, 0), "03:30")
    assert spring == datetime(2026, 3, 8, 9, 30, tzinfo=UTC)
    fall = job.next_due(_denver(2026, 10, 31, 12, 0), "03:30")
    assert fall == datetime(2026, 11, 1, 10, 30, tzinfo=UTC)
    # 02:30 does not exist on 2026-03-08. The result is a real time on that day.
    gap = job.next_due(_denver(2026, 3, 7, 12, 0), "02:30")
    assert gap.date() == datetime(2026, 3, 8).date()


# ------------------------------------------------------------------------------------------ retention


def _stamps(n: int, seed: int = 7) -> list[str]:
    rnd = random.Random(seed)  # noqa: S311 - test data only.
    start = datetime(2025, 1, 1, tzinfo=UTC)
    out = {
        (start + timedelta(days=rnd.randint(0, 600), seconds=rnd.randint(0, 86399))).strftime(
            "%Y%m%dT%H%M%SZ"
        )
        for _ in range(n)
    }
    return sorted(out, reverse=True)


def test_retention_keeps_newest_of_each_period() -> None:
    days = [f"202611{d:02d}T033000Z" for d in range(1, 17)] + ["20261116T120000Z"]
    keep = job.retention_keep(days, 3, 0, 0)
    assert keep == {"20261116T120000Z", "20261115T033000Z", "20261114T033000Z"}
    keep = job.retention_keep(days, 1, 2, 1)
    # Week 2026-W46 (Nov 9 to 15) and 2026-W47 (Nov 16). The month gives the newest set again.
    assert keep == {"20261116T120000Z", "20261115T033000Z"}
    assert job.retention_keep(["bad", "20261116T120000Z"], 1, 0, 0) == {"20261116T120000Z"}


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed.")
def test_retention_agrees_with_backup_lib() -> None:
    probe = subprocess.run(["date", "-u", "-d", "2026-01-01", "+%G"], capture_output=True, text=True)  # noqa: S607
    if probe.returncode != 0:
        pytest.skip("GNU date is not installed.")
    stamps = _stamps(400)
    out = subprocess.run(
        ["bash", "-c", 'source "$1"; retention_keep', "_", str(LIB)],  # noqa: S607
        input="\n".join(stamps) + "\n",
        capture_output=True,
        text=True,
        check=True,
    )
    assert set(out.stdout.split()) == job.retention_keep(stamps, 7, 4, 6)


def test_count_sql_is_the_sql_of_backup_lib() -> None:
    text = LIB.read_text(encoding="utf-8")
    match = re.search(r'COUNT_SQL="(.*?)"\n', text, re.S)
    assert match
    assert " ".join(match.group(1).split()) == " ".join(job.COUNT_SQL.split())


def _make_set(folder: Path, stamp: str, *, complete: bool = True) -> None:
    (folder / f"scout-{stamp}.dump.enc").write_bytes(b"x")
    if complete:
        (folder / f"scout-{stamp}.manifest").write_text(f"stamp={stamp}\n")


def test_prune_removes_old_sets_and_stale_work_folders(tmp_path: Path) -> None:
    stamps = [f"202611{d:02d}T033000Z" for d in range(1, 11)]
    for s in stamps:
        _make_set(tmp_path, s)
    _make_set(tmp_path, "20250101T000000Z", complete=False)  # No manifest: not a set. The prune keeps it.
    old_work = tmp_path / ".work-20261101T033000Z.abc"
    old_work.mkdir()
    os.utime(old_work, (time.time() - 3 * 86400, time.time() - 3 * 86400))
    new_work = tmp_path / ".work-20261110T033000Z.def"
    new_work.mkdir()
    removed, kept = job.prune(tmp_path, job.BackupSettings(keep_daily=3, keep_weekly=0, keep_monthly=0))
    assert (removed, kept) == (7, 3)
    assert job.list_stamps(tmp_path) == ["20261110T033000Z", "20261109T033000Z", "20261108T033000Z"]
    assert not (tmp_path / "scout-20261101T033000Z.dump.enc").exists()
    assert (tmp_path / "scout-20250101T000000Z.dump.enc").exists()
    assert not old_work.exists() and new_work.exists()


# ----------------------------------------------------------------------------------------- encryption


def _encrypt(data: bytes, passphrase: bytes = PASS) -> bytes:
    enc = job.Encryptor(passphrase)
    out = enc.header
    for i in range(0, len(data), 1000):
        out += enc.update(data[i : i + 1000])
    return out + enc.finalize()


@pytest.mark.parametrize("size", [0, 1, 15, 16, 17, 70_001])
def test_encrypt_and_decrypt_round_trip(tmp_path: Path, size: int) -> None:
    data = os.urandom(size)
    path = tmp_path / "x.enc"
    path.write_bytes(_encrypt(data))
    assert path.read_bytes().startswith(b"Salted__")
    assert b"".join(job.decrypt_chunks(path, PASS)) == data
    # A wrong passphrase gives a valid PKCS7 pad in about 1 of 256 runs (the salt is random).
    # Then the output is noise, and the pg_restore --list check of the job finds the problem.
    try:
        wrong = b"".join(job.decrypt_chunks(path, b"wrong passphrase"))
    except job.BackupError as exc:
        assert "does not decrypt" in str(exc)
    else:
        assert size == 0 or wrong != data


def test_decrypt_refuses_a_plain_file(tmp_path: Path) -> None:
    path = tmp_path / "plain"
    path.write_bytes(b"PGDMP plain dump")
    with pytest.raises(job.BackupError, match="openssl enc format"):
        list(job.decrypt_chunks(path, PASS))


def test_passphrase_is_the_first_line(tmp_path: Path) -> None:
    f = tmp_path / "pass"
    f.write_bytes(PASS + b"\nsecond line\n")
    assert job.read_passphrase(f) == PASS
    f.write_bytes(b"\n")
    with pytest.raises(job.BackupError, match="empty"):
        job.read_passphrase(f)
    with pytest.raises(job.BackupError, match="cannot read"):
        job.read_passphrase(tmp_path / "missing")


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl is not installed.")
def test_format_agrees_with_openssl(tmp_path: Path) -> None:
    """The same command lines as encrypt_to and decrypt_from in backup-lib.sh."""
    pass_file = tmp_path / "backup_passphrase"
    pass_file.write_bytes(PASS + b"\n")
    data = os.urandom(50_000)
    ours = tmp_path / "ours.enc"
    ours.write_bytes(_encrypt(data))
    opts = ["-aes-256-cbc", "-pbkdf2", "-iter", "600000", "-md", "sha256", "-pass", f"file:{pass_file}"]
    plain = subprocess.run(
        ["openssl", "enc", "-d", *opts, "-in", str(ours)],  # noqa: S607
        capture_output=True,
        check=True,
    ).stdout
    assert plain == data
    theirs = tmp_path / "theirs.enc"
    subprocess.run(
        ["openssl", "enc", "-salt", *opts, "-out", str(theirs)],  # noqa: S607
        input=data,
        check=True,
    )
    assert b"".join(job.decrypt_chunks(theirs, job.read_passphrase(pass_file))) == data


# --------------------------------------------------------------------------------------------- config


def test_config_needs_the_backup_password(tmp_path: Path) -> None:
    env = {"SCOUT_DB_WORKER_PASSWORD": "w-secret-value"}
    with pytest.raises(job.BackupError) as info:
        job.load_backup_config(env)
    assert "SCOUT_DB_BACKUP_PASSWORD" in str(info.value) and "w-secret-value" not in str(info.value)
    pw = tmp_path / "pw"
    pw.write_text("b-secret-value\n")
    cfg = job.load_backup_config(
        {
            **env,
            "SCOUT_DB_BACKUP_PASSWORD_FILE": str(pw),
            "SCOUT_DB_HOST": "dbhost",
            "SCOUT_DB_NAME": "scoutguide",
        }
    )
    assert cfg.password == "b-secret-value" and cfg.user == "scout_backup" and cfg.host == "dbhost"
    assert cfg.out_dir == Path("/backups") and cfg.passphrase_file == Path("/run/secrets/backup_passphrase")
    assert "b-secret-value" not in repr(cfg)
    assert "user=scout_backup" in cfg.conninfo()


def test_config_without_worker_settings_names_the_variable() -> None:
    with pytest.raises(job.BackupError, match="SCOUT_DB_WORKER_PASSWORD"):
        job.load_backup_config({"SCOUT_DB_BACKUP_PASSWORD": "x"})


def test_missing_folder_is_a_clear_error(tmp_path: Path) -> None:
    cfg = job.BackupConfig(password="x", out_dir=tmp_path / "absent")
    with pytest.raises(job.BackupError, match="does not exist"):
        job._check_folder(cfg)
    cfg = job.BackupConfig(password="x", out_dir=tmp_path)
    job._check_folder(cfg)
    assert cfg.daily_dir.is_dir() and (cfg.daily_dir.stat().st_mode & 0o777) == 0o700


# ------------------------------------------------------------------------------------- registration


def test_connector_and_schedule_kind() -> None:
    connector = get_connector(job.CONNECTOR_KEY)
    assert connector.provider_key is None and connector.source_slug == "scout-db-backup"
    entry = get_schedule_kind("ops.db_backup")
    assert entry is not None and entry.connector == job.CONNECTOR_KEY and not entry.reprocess
    assert "scout.jobs.db_backup" in runtime.CONNECTOR_MODULES
    up = MIGRATION.read_text(encoding="utf-8").split("-- migrate:down")[0]
    # The schedule is off after install. The admin turns it on in Admin > Settings > Backups.
    assert "('ops.db_backup', NULL, NULL, '{}', interval '1 day', false)" in up
