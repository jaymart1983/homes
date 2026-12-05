"""Database backup job of the worker (work package DB-BACKUP, scout/ops/runbooks/db-backup.md).

ops.db_backup (connector db-backup, each day at the time of the setting backup.time, sends no request):
1. It opens a session as the role scout_backup (pg_read_all_data, read only) and exports a snapshot.
2. It runs pg_dump -Fc of the app database in that snapshot. It encrypts the output while it reads it.
   The format is the format of scout/ops/backup/backup-lib.sh: openssl enc -aes-256-cbc -pbkdf2
   -iter 600000 -md sha256 with the passphrase file. A plain dump never touches the disk.
3. It counts the rows of each table in the same snapshot (the COUNT_SQL of backup-lib.sh).
4. It decrypts the file into pg_restore --list. The list must have entries.
5. It writes a manifest with the SHA-256 and the size of the file. The manifest moves last,
   so a set with a manifest is complete. restore-test.sh --set <manifest> can test the set.
6. It keeps the newest set of N days, N ISO weeks and N months (settings backup.keep_*).
   It removes the other sets.
7. It writes one ops.backup_log row (target "worker") for the dump and one for the prune step.
   The rows use their own connection, so a failed run keeps its error row.

The app code is in GitHub. Thus the job backs up the database only. The roles are not in the set:
the migration 0001_p0_03_roles.sql makes them again before a restore.

Settings (table ops.setting, the app writes them in Admin > Settings > Backups):
- backup.enabled: true turns the schedule row on. Default: false.
- backup.time: "HH:MM" in America/Denver. Default: "03:30".
- backup.keep_daily, backup.keep_weekly, backup.keep_monthly. Defaults: 7, 4 and 6.

Worker environment:
- SCOUT_DB_BACKUP_PASSWORD (or SCOUT_DB_BACKUP_PASSWORD_FILE): the password of the role scout_backup.
- SCOUT_BACKUP_PASSPHRASE_FILE: the passphrase file. Default: /run/secrets/backup_passphrase.
- The folder /backups is a bind mount of the host folder SCOUT_DB_BACKUP_DIR (compose.yml).

Command for the owner, in the worker container:
  python -m scout.jobs.db_backup run
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import os
import re
import shutil
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

import psycopg
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from psycopg import AsyncConnection
from psycopg.conninfo import make_conninfo
from psycopg_pool import AsyncConnectionPool

from scout.ingest.connector import Candidate, Connector, RawItem
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.jobs.config import WorkerConfigError, _read, load_worker_settings
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

CONNECTOR_KEY = "db-backup"
SCHEDULE_KIND = "ops.db_backup"
SOURCE_SLUG = "scout-db-backup"
LOCAL_TZ = "America/Denver"
BACKUP_ROLE = "scout_backup"
#: The target of the job rows in ops.backup_log. backup.sh on the host writes "local".
LOG_TARGET = "worker"

SETTING_ENABLED = "backup.enabled"
SETTING_TIME = "backup.time"
SETTING_KEEP_DAILY = "backup.keep_daily"
SETTING_KEEP_WEEKLY = "backup.keep_weekly"
SETTING_KEEP_MONTHLY = "backup.keep_monthly"
SETTING_KEYS = (SETTING_ENABLED, SETTING_TIME, SETTING_KEEP_DAILY, SETTING_KEEP_WEEKLY, SETTING_KEEP_MONTHLY)

#: Limits of the retention numbers. Each daily set is about one dump of the database.
KEEP_LIMITS = {"keep_daily": (1, 60), "keep_weekly": (0, 52), "keep_monthly": (0, 36)}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
STAMP_RE = re.compile(r"^\d{8}T\d{6}Z$")

DEFAULT_OUT_DIR = Path("/backups")
DEFAULT_PASSPHRASE_FILE = "/run/secrets/backup_passphrase"  # noqa: S105 - a file path, not a secret.
#: The Debian package postgresql-client-16 puts the programs here. The image has no other version.
PG_BIN = Path("/usr/lib/postgresql/16/bin")

# The encryption of backup-lib.sh: openssl enc -aes-256-cbc -salt -pbkdf2 -iter 600000 -md sha256.
PBKDF2_ITERATIONS = 600_000
SALT_MAGIC = b"Salted__"
CHUNK = 1 << 20
#: Error texts in ops.backup_log and jobs.run are short. A program error text can be long.
MAX_ERROR = 500
#: A work folder of a stopped run stays. The next run removes it after this time.
STALE_WORK_S = 24 * 3600

# The same SQL as COUNT_SQL in scout/ops/backup/backup-lib.sh. restore-test.sh compares the two texts.
COUNT_SQL = """SELECT coalesce(jsonb_object_agg(t.name, t.n), '{}'::jsonb)::text FROM (
  SELECT format('%I.%I', schemaname, tablename) AS name,
         (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM %I.%I', schemaname, tablename), false, true, '')))[1]::text::bigint AS n
    FROM pg_tables
   WHERE schemaname NOT IN ('pg_catalog', 'information_schema')) t;"""  # noqa: E501


class BackupError(RuntimeError):
    """A backup step failed. The text names the step. It never holds a secret."""


# ------------------------------------------------------------------------------------------ settings


@dataclass(frozen=True)
class BackupSettings:
    """The backup settings of ops.setting with their defaults."""

    enabled: bool = False
    time: str = "03:30"
    keep_daily: int = 7
    keep_weekly: int = 4
    keep_monthly: int = 6

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ValueError("backup.enabled must be true or false.")
        if not isinstance(self.time, str) or not TIME_RE.match(self.time):
            raise ValueError("backup.time must be HH:MM (24 hours).")
        for name, (low, high) in KEEP_LIMITS.items():
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"backup.{name} must be a whole number from {low} to {high}.")

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "time": self.time,
            "keep_daily": self.keep_daily,
            "keep_weekly": self.keep_weekly,
            "keep_monthly": self.keep_monthly,
        }

    def rows(self) -> list[tuple[str, Any]]:
        """Return the (key, value) pairs for ops.setting."""
        return [
            (SETTING_ENABLED, self.enabled),
            (SETTING_TIME, self.time),
            (SETTING_KEEP_DAILY, self.keep_daily),
            (SETTING_KEEP_WEEKLY, self.keep_weekly),
            (SETTING_KEEP_MONTHLY, self.keep_monthly),
        ]


def settings_from_rows(rows: Mapping[str, Any]) -> BackupSettings:
    """Build the settings from the ops.setting values. A bad or absent value gives the default."""
    default = BackupSettings()
    values = default.as_dict()
    for key, value in rows.items():
        name = key.removeprefix("backup.")
        if name not in values:
            continue
        try:
            BackupSettings(**{**default.as_dict(), name: value})
        except ValueError:
            log.warning("The setting %s has a bad value. The job uses the default.", key)
            continue
        values[name] = value
    return BackupSettings(**values)


async def read_settings(conn: AsyncConnection) -> BackupSettings:
    """Read the backup settings from ops.setting."""
    cur = await conn.execute("SELECT key, value FROM ops.setting WHERE key = ANY(%s)", (list(SETTING_KEYS),))
    return settings_from_rows({str(k): v for k, v in await cur.fetchall()})


def next_due(now: datetime, hhmm: str, tz: str = LOCAL_TZ) -> datetime:
    """Return the next time after now with the local clock time hhmm. The result is in UTC.

    The time is a wall clock time. Thus the job runs at the same local time before and after a DST change.
    """
    zone = ZoneInfo(tz)
    local = now.astimezone(zone)
    hour, minute = (int(p) for p in hhmm.split(":"))
    day = local.date()
    for _ in range(3):
        candidate = datetime.combine(day, dtime(hour, minute), tzinfo=zone)
        if candidate > local:
            return candidate.astimezone(UTC)
        day += timedelta(days=1)
    raise AssertionError("No next time found.")  # pragma: no cover - three days always hold one.


async def update_schedule(
    conn: AsyncConnection, settings: BackupSettings, *, now: datetime | None = None
) -> None:
    """Set enabled and the next due time of the schedule row ops.db_backup from the settings.

    The app calls this after a settings change. The job calls it after each run.
    """
    due = next_due(now or datetime.now(UTC), settings.time)
    await conn.execute(
        """
        UPDATE jobs.schedule SET enabled = %s, next_due_at = %s, updated_at = now()
         WHERE kind = %s AND area_id IS NULL
        """,
        (settings.enabled, due, SCHEDULE_KIND),
    )


# ----------------------------------------------------------------------------------------- retention


def retention_keep(stamps: Iterable[str], daily: int, weekly: int, monthly: int) -> set[str]:
    """Return the stamps to keep: the newest set of each of the newest days, ISO weeks and months.

    This is the rule of retention_keep in scout/ops/backup/backup-lib.sh with variable numbers.
    """
    keep: set[str] = set()
    seen_day: set[str] = set()
    seen_week: set[tuple[int, int]] = set()
    seen_month: set[str] = set()
    for s in sorted({s for s in stamps if STAMP_RE.match(s)}, reverse=True):
        day, month = s[:8], s[:6]
        iso = date(int(s[:4]), int(s[4:6]), int(s[6:8])).isocalendar()
        week = (iso.year, iso.week)
        if day not in seen_day:
            seen_day.add(day)
            if len(seen_day) <= daily:
                keep.add(s)
        if week not in seen_week:
            seen_week.add(week)
            if len(seen_week) <= weekly:
                keep.add(s)
        if month not in seen_month:
            seen_month.add(month)
            if len(seen_month) <= monthly:
                keep.add(s)
    return keep


def list_stamps(folder: Path) -> list[str]:
    """Return the stamps of the complete sets in the folder, newest first. A complete set has a manifest."""
    if not folder.is_dir():
        return []
    stamps = []
    for path in folder.glob("scout-*.manifest"):
        stamp = path.name.removeprefix("scout-").removesuffix(".manifest")
        if STAMP_RE.match(stamp):
            stamps.append(stamp)
    return sorted(stamps, reverse=True)


def prune(folder: Path, settings: BackupSettings) -> tuple[int, int]:
    """Remove the sets that the retention rule does not keep. Return (removed, kept)."""
    stamps = list_stamps(folder)
    keep = retention_keep(stamps, settings.keep_daily, settings.keep_weekly, settings.keep_monthly)
    removed = 0
    for stamp in stamps:
        if stamp in keep:
            continue
        # The manifest goes first. Thus a stopped prune leaves no set that looks complete.
        (folder / f"scout-{stamp}.manifest").unlink(missing_ok=True)
        for path in folder.glob(f"scout-{stamp}.*"):
            path.unlink(missing_ok=True)
        removed += 1
    now = time.time()
    for work in folder.glob(".work-*"):
        if work.is_dir() and now - work.stat().st_mtime > STALE_WORK_S:
            shutil.rmtree(work, ignore_errors=True)
    return removed, len(keep)


# ---------------------------------------------------------------------------------------- encryption


def read_passphrase(path: Path) -> bytes:
    """Read the passphrase as openssl -pass file: reads it: the first line with no line end."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise BackupError(f"The worker cannot read the passphrase file {path}: {exc.strerror}.") from None
    first = data.split(b"\n", 1)[0]
    if not first:
        raise BackupError(f"The passphrase file {path} is empty.")
    return first


def _key_iv(passphrase: bytes, salt: bytes) -> tuple[bytes, bytes]:
    raw = hashlib.pbkdf2_hmac("sha256", passphrase, salt, PBKDF2_ITERATIONS, 48)
    return raw[:32], raw[32:]


class Encryptor:
    """Stream encryption in the openssl enc format (header "Salted__" and an 8-byte salt)."""

    def __init__(self, passphrase: bytes, *, salt: bytes | None = None) -> None:
        self._salt = salt or os.urandom(8)
        key, iv = _key_iv(passphrase, self._salt)
        self._cipher = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        self._pad = padding.PKCS7(128).padder()

    @property
    def header(self) -> bytes:
        return SALT_MAGIC + self._salt

    def update(self, data: bytes) -> bytes:
        return self._cipher.update(self._pad.update(data))

    def finalize(self) -> bytes:
        return self._cipher.update(self._pad.finalize()) + self._cipher.finalize()


def decrypt_chunks(path: Path, passphrase: bytes) -> Iterator[bytes]:
    """Yield the plain data of a file in the openssl enc format."""
    with path.open("rb") as f:
        head = f.read(16)
        if len(head) != 16 or not head.startswith(SALT_MAGIC):
            raise BackupError(f"The file {path.name} is not in the openssl enc format.")
        key, iv = _key_iv(passphrase, head[8:])
        dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        unpad = padding.PKCS7(128).unpadder()
        while chunk := f.read(CHUNK):
            out = unpad.update(dec.update(chunk))
            if out:
                yield out
        try:
            tail = unpad.update(dec.finalize()) + unpad.finalize()
        except ValueError:
            raise BackupError(
                f"The file {path.name} does not decrypt. The passphrase can be wrong."
            ) from None
        if tail:
            yield tail


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


# -------------------------------------------------------------------------------------------- config


@dataclass(frozen=True)
class BackupConfig:
    """Settings of the backup process from the worker environment. Repr hides the password."""

    password: str = field(repr=False)
    host: str = "db"
    port: int = 5432
    dbname: str = "scoutguide"
    user: str = BACKUP_ROLE
    out_dir: Path = DEFAULT_OUT_DIR
    passphrase_file: Path = Path(DEFAULT_PASSPHRASE_FILE)
    pg_dump: Sequence[str] = ("pg_dump",)
    pg_restore: Sequence[str] = ("pg_restore",)
    #: Server address for pg_dump when it differs from host and port. Tests run pg_dump in the db container.
    dump_host: str | None = None
    dump_port: int | None = None

    def conninfo(self) -> str:
        return make_conninfo(
            host=self.host,
            port=self.port,
            dbname=self.dbname,
            user=self.user,
            password=self.password,
            application_name="scout-db-backup",
            connect_timeout=10,
        )

    @property
    def daily_dir(self) -> Path:
        return self.out_dir / "daily"


def _tool(name: str) -> tuple[str, ...]:
    path = PG_BIN / name
    return (str(path),) if path.is_file() else (name,)


def load_backup_config(env: Mapping[str, str] | None = None) -> BackupConfig:
    """Read the backup settings of the worker. Raise BackupError with the variable names only."""
    env = os.environ if env is None else env
    try:
        password = _read(env, "SCOUT_DB_BACKUP_PASSWORD")
        worker = load_worker_settings(env)
    except WorkerConfigError as exc:
        raise BackupError(str(exc)) from None
    if not password:
        raise BackupError(
            "The worker has no SCOUT_DB_BACKUP_PASSWORD. Read scout/ops/runbooks/db-backup.md, step 3."
        )
    return BackupConfig(
        password=password,
        host=worker.db_host,
        port=worker.db_port,
        dbname=worker.db_name,
        passphrase_file=Path(env.get("SCOUT_BACKUP_PASSPHRASE_FILE") or DEFAULT_PASSPHRASE_FILE),
        pg_dump=_tool("pg_dump"),
        pg_restore=_tool("pg_restore"),
    )


#: The job reads its config with this function. Tests replace it.
config_loader: Callable[[], BackupConfig] = load_backup_config


# ---------------------------------------------------------------------------------------- log rows


async def _log_start(pool: AsyncConnectionPool, kind: str) -> int | None:
    try:
        async with pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO ops.backup_log (kind, target) VALUES (%s, %s) RETURNING id", (kind, LOG_TARGET)
            )
            row = await cur.fetchone()
            return int(row[0]) if row else None
    except psycopg.Error:
        log.exception("The worker cannot write an ops.backup_log row.")
        return None


async def _log_finish(
    pool: AsyncConnectionPool,
    row_id: int | None,
    outcome: str,
    *,
    file_name: str | None = None,
    size: int | None = None,
    sha256: str | None = None,
    counts: str | None = None,
    error: str | None = None,
) -> None:
    if row_id is None:
        return
    try:
        async with pool.connection() as conn:
            await conn.execute(
                """
                UPDATE ops.backup_log
                   SET finished_at = now(), outcome = %s, file_name = %s, size_bytes = %s, sha256 = %s,
                       row_counts = %s::jsonb, error = %s
                 WHERE id = %s
                """,
                (outcome, file_name, size, sha256, counts, (error or None) and error[:MAX_ERROR], row_id),
            )
    except psycopg.Error:
        log.exception("The worker cannot complete the ops.backup_log row %s.", row_id)


# ---------------------------------------------------------------------------------------- the backup


@dataclass
class BackupResult:
    """Result of one backup."""

    stamp: str
    dump_path: Path
    manifest_path: Path
    size: int
    sha256: str
    entries: int
    removed: int
    kept: int


def _tail(data: bytes) -> str:
    text = data.decode("utf-8", "replace").strip()
    return text[-MAX_ERROR:]


def _pg_env(cfg: BackupConfig) -> dict[str, str]:
    env = dict(os.environ)
    # The password goes in the environment of the child, not in the command line.
    env.update(PGPASSWORD=cfg.password, PGAPPNAME="scout-db-backup", PGCONNECT_TIMEOUT="10")
    return env


async def _dump(cfg: BackupConfig, snapshot: str, target: Path, passphrase: bytes) -> tuple[int, str]:
    """Run pg_dump -Fc in the snapshot. Encrypt the output into target. Return (size, sha256)."""
    args = [
        *cfg.pg_dump,
        "--format=custom",
        f"--snapshot={snapshot}",
        "--no-password",
        "--host",
        cfg.dump_host or cfg.host,
        "--port",
        str(cfg.dump_port or cfg.port),
        "--username",
        cfg.user,
        "--dbname",
        cfg.dbname,
    ]
    enc = await asyncio.to_thread(Encryptor, passphrase)
    digest = hashlib.sha256()
    size = 0
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_pg_env(cfg),
        )
    except OSError as exc:
        raise BackupError(f"The worker cannot start pg_dump: {exc.strerror}.") from None
    assert proc.stdout is not None and proc.stderr is not None
    err_task = asyncio.create_task(proc.stderr.read())
    plain = 0
    try:
        with target.open("xb") as out:
            os.chmod(target, 0o600)

            def put(data: bytes) -> None:
                nonlocal size
                if data:
                    out.write(data)
                    digest.update(data)
                    size += len(data)

            put(enc.header)
            while chunk := await proc.stdout.read(CHUNK):
                plain += len(chunk)
                put(enc.update(chunk))
            put(enc.finalize())
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        err_task.cancel()
        raise
    rc = await proc.wait()
    err = await err_task
    if rc != 0:
        raise BackupError(f"pg_dump ended with exit code {rc}: {_tail(err)}")
    if plain == 0:
        raise BackupError("pg_dump wrote no data.")
    return size, digest.hexdigest()


async def verify(cfg: BackupConfig, path: Path, passphrase: bytes) -> int:
    """Decrypt the file into pg_restore --list. Return the count of archive entries."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cfg.pg_restore,
            "--list",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise BackupError(f"The worker cannot start pg_restore: {exc.strerror}.") from None
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    stdin = proc.stdin

    async def feed() -> None:
        try:
            for chunk in decrypt_chunks(path, passphrase):
                stdin.write(chunk)
                await stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            stdin.close()

    feeder = asyncio.create_task(feed())
    out, err = await asyncio.gather(proc.stdout.read(), proc.stderr.read())
    rc = await proc.wait()
    await feeder
    if rc != 0:
        raise BackupError(f"pg_restore --list ended with exit code {rc}: {_tail(err)}")
    entries = sum(
        1 for line in out.decode("utf-8", "replace").splitlines() if line.strip() and not line.startswith(";")
    )
    if entries == 0:
        raise BackupError("pg_restore --list found no entries in the new dump.")
    return entries


def _check_folder(cfg: BackupConfig) -> None:
    if not cfg.out_dir.is_dir():
        raise BackupError(
            f"The backup folder {cfg.out_dir} does not exist. Read scout/ops/runbooks/db-backup.md, step 1."
        )
    try:
        cfg.daily_dir.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        raise BackupError(
            f"The worker cannot write in {cfg.out_dir}: {exc.strerror}. "
            "Read scout/ops/runbooks/db-backup.md, step 1."
        ) from None
    if not os.access(cfg.daily_dir, os.W_OK):
        raise BackupError(
            f"The worker cannot write in {cfg.daily_dir}. Read scout/ops/runbooks/db-backup.md, step 1."
        )


async def run_backup(
    pool: AsyncConnectionPool, cfg: BackupConfig, settings: BackupSettings, *, now: datetime | None = None
) -> BackupResult:
    """Make one encrypted, checked set and prune the folder. Write the ops.backup_log rows.

    pool is a pool of the worker role. It writes the log rows only.
    """
    row = await _log_start(pool, "dump")
    try:
        result = await _make_set(cfg, settings, now=now)
    except BaseException as exc:
        text = str(exc) if isinstance(exc, BackupError) else f"{type(exc).__name__}: {exc}"
        if isinstance(exc, asyncio.CancelledError):
            text = "The backup stopped before the end. The worker stopped or the run took too long."
        await asyncio.shield(_log_finish(pool, row, "error", error=text))
        raise
    await _log_finish(
        pool,
        row,
        "ok",
        file_name=result.dump_path.name,
        size=result.size,
        sha256=result.sha256,
        counts=result.counts,
    )
    prune_row = await _log_start(pool, "prune")
    try:
        removed, kept = await asyncio.to_thread(prune, cfg.daily_dir, settings)
    except OSError as exc:
        await _log_finish(pool, prune_row, "error", error=f"The prune step failed: {exc}")
        raise BackupError(f"The set is complete, but the prune step failed: {exc}") from None
    await _log_finish(pool, prune_row, "ok", file_name=f"removed {removed} set(s), kept {kept}")
    log.info(
        "The backup %s is complete: %s bytes, %s archive entries. "
        "The prune step removed %s set(s) and kept %s.",
        result.stamp,
        result.size,
        result.entries,
        removed,
        kept,
    )
    return BackupResult(
        stamp=result.stamp,
        dump_path=result.dump_path,
        manifest_path=result.manifest_path,
        size=result.size,
        sha256=result.sha256,
        entries=result.entries,
        removed=removed,
        kept=kept,
    )


@dataclass
class _NewSet:
    stamp: str
    dump_path: Path
    manifest_path: Path
    size: int
    sha256: str
    entries: int
    counts: str


async def _make_set(cfg: BackupConfig, settings: BackupSettings, *, now: datetime | None) -> _NewSet:
    passphrase = read_passphrase(cfg.passphrase_file)
    _check_folder(cfg)
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    folder = cfg.daily_dir
    dump_name = f"scout-{stamp}.dump.enc"
    manifest_name = f"scout-{stamp}.manifest"
    if (folder / manifest_name).exists():
        raise BackupError(f"The set {stamp} exists. Wait one second and start the job again.")
    work = Path(await asyncio.to_thread(_mkdtemp, folder, stamp))
    try:
        dump_tmp = work / dump_name
        try:
            snap_conn = await psycopg.AsyncConnection.connect(cfg.conninfo())
        except psycopg.OperationalError as exc:
            raise BackupError(
                f"The worker cannot connect as {cfg.user}: {_short(exc)} "
                "Read scout/ops/runbooks/db-backup.md."
            ) from None
        async with snap_conn:
            await snap_conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cur = await snap_conn.execute("SELECT pg_export_snapshot(), current_setting('server_version')")
            snap_row = await cur.fetchone()
            assert snap_row is not None
            snapshot, server_version = str(snap_row[0]), str(snap_row[1])
            size, sha = await _dump(cfg, snapshot, dump_tmp, passphrase)
            cur = await snap_conn.execute(COUNT_SQL)  # type: ignore[arg-type]
            count_row = await cur.fetchone()
            counts = str(count_row[0]) if count_row else "{}"
            await snap_conn.execute("COMMIT")
        entries = await verify(cfg, dump_tmp, passphrase)
        manifest = "".join(
            f"{line}\n"
            for line in (
                f"stamp={stamp}",
                f"database={cfg.dbname}",
                f"server_version={server_version.split()[0]}",
                "mode=worker",
                f"file={dump_name} {sha} {size}",
                f"row_counts={counts}",
            )
        )
        manifest_tmp = work / manifest_name
        manifest_tmp.write_text(manifest, encoding="utf-8")
        os.chmod(manifest_tmp, 0o600)
        # The manifest moves last. A set with a manifest is complete.
        os.replace(dump_tmp, folder / dump_name)
        os.replace(manifest_tmp, folder / manifest_name)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return _NewSet(
        stamp=stamp,
        dump_path=folder / dump_name,
        manifest_path=folder / manifest_name,
        size=size,
        sha256=sha,
        entries=entries,
        counts=counts,
    )


def _mkdtemp(folder: Path, stamp: str) -> str:
    return tempfile.mkdtemp(prefix=f".work-{stamp}.", dir=folder)


def _short(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return (text if text.endswith(".") else text + ".")[:MAX_ERROR]


# ----------------------------------------------------------------------------------------- connector


@register_connector
class DbBackupConnector(Connector):
    """Back up the app database into the backup folder. It sends no request."""

    key: ClassVar[str] = CONNECTOR_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = None
    run_kind: ClassVar[str] = "deliver"
    max_duration_s: ClassVar[float] = 4 * 3600.0

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        return []

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return []

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        settings = await read_settings(conn)
        pool = ctx.http.pool
        try:
            cfg = config_loader()
        except BackupError as exc:
            row = await _log_start(pool, "dump")
            await _log_finish(pool, row, "error", error=str(exc))
            raise
        try:
            result = await run_backup(pool, cfg, settings)
        finally:
            # The next run is at the next local time of the setting, also after a DST change.
            if settings.enabled:
                await update_schedule(conn, settings)
        ctx.counters.rows_created += 1
        ctx.mark_complete()
        log.info("Backup set %s: %s.", result.stamp, result.dump_path)


register_schedule_kind(SCHEDULE_KIND, CONNECTOR_KEY)


# ------------------------------------------------------------------------------------------ commands


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Database backup of the worker (DB-BACKUP). It sends no request."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="Make one backup set now and prune the folder.")
    return parser


async def _amain(args: argparse.Namespace) -> int:
    from scout.ingest.runner import RunError, execute_run

    try:
        settings = load_worker_settings()
    except WorkerConfigError as exc:
        log.error("%s", exc)
        return 2
    pool = AsyncConnectionPool(
        settings.conninfo("scout-db-backup-cmd"),
        min_size=1,
        max_size=3,
        kwargs={"autocommit": True},
        open=False,
    )
    await pool.open(wait=True, timeout=60)
    try:
        try:
            result = await execute_run(pool, DbBackupConnector(), requested_by="command:ops.db_backup")
        except RunError as exc:
            log.error("The backup ended with outcome %s: %s", exc.result.outcome, exc.result.error)
            return 1
        print(f"Run {result.run_id} ended {result.outcome}.")
        return 0 if result.outcome == "ok" else 1
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    raise SystemExit(main())
