"""Worker settings from the environment (PLAN.md section 3.1, rule 4).

The worker holds no session key, no tunnel token and no scout_owner password.
Each value can come from the variable NAME or from a file. The variable NAME_FILE holds the file path.
The error messages give the variable names only. They never show a value.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from psycopg.conninfo import make_conninfo

REQUIRED_KEYS = ("SCOUT_DB_WORKER_PASSWORD",)

OPTIONAL_KEYS = {
    "SCOUT_DB_HOST": "db",
    "SCOUT_DB_PORT": "5432",
    "SCOUT_DB_NAME": "scoutguide",
    "SCOUT_DB_WORKER_USER": "scout_worker",
}


class WorkerConfigError(RuntimeError):
    """A required worker setting is missing or not valid. The worker must not start."""


@dataclass(frozen=True)
class WorkerSettings:
    """Validated worker settings. Repr hides the password."""

    db_password: str = field(repr=False)
    db_host: str = "db"
    db_port: int = 5432
    db_name: str = "scoutguide"
    db_user: str = "scout_worker"

    def conninfo(self, app_name: str = "scout-worker") -> str:
        """Return the libpq connection string of the role scout_worker."""
        return make_conninfo(
            host=self.db_host,
            port=self.db_port,
            dbname=self.db_name,
            user=self.db_user,
            password=self.db_password,
            application_name=app_name,
            connect_timeout=10,
        )


def _read(env: Mapping[str, str], name: str) -> str | None:
    """Return the value of NAME, or the content of the file in NAME_FILE. Return None if both are empty."""
    value = env.get(name)
    if value:
        return value.strip()
    path = env.get(f"{name}_FILE")
    if path:
        try:
            text = Path(path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise WorkerConfigError(f"Cannot read the file in {name}_FILE: {exc.strerror}.") from None
        return text or None
    return None


def load_worker_settings(env: Mapping[str, str] | None = None) -> WorkerSettings:
    """Read and validate the worker settings. Raise WorkerConfigError when a value is missing or bad."""
    env = os.environ if env is None else env
    missing = [name for name in REQUIRED_KEYS if not _read(env, name)]
    if missing:
        raise WorkerConfigError(
            "The worker cannot start. These required settings are missing: " + ", ".join(missing) + "."
        )
    opt = {name: (_read(env, name) or default) for name, default in OPTIONAL_KEYS.items()}
    try:
        port = int(opt["SCOUT_DB_PORT"])
    except ValueError:
        raise WorkerConfigError("SCOUT_DB_PORT must be a number.") from None
    return WorkerSettings(
        db_password=_read(env, "SCOUT_DB_WORKER_PASSWORD") or "",
        db_host=opt["SCOUT_DB_HOST"],
        db_port=port,
        db_name=opt["SCOUT_DB_NAME"],
        db_user=opt["SCOUT_DB_WORKER_USER"],
    )
