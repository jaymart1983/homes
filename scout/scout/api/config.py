"""App settings from the environment (proposal-data-first.md section 12.1).

Authentication is always on. No setting turns it off.
The app refuses to start without the session key, the secret store key and the database passwords.

Each value can come from the variable NAME or from a file. The variable NAME_FILE holds the file path.
The error messages give the variable names only. They never show a value.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

# Required values. The app does not start if one of them is missing.
REQUIRED_KEYS = (
    "SCOUT_SESSION_KEY",
    "SCOUT_SECRET_STORE_KEY",
    "SCOUT_DB_APP_PASSWORD",
    "SCOUT_DB_EXPLORER_PASSWORD",
    "SCOUT_DB_READONLY_PASSWORD",
)

# Optional values with a default.
OPTIONAL_KEYS = {
    "SCOUT_DB_HOST": "db",
    "SCOUT_DB_PORT": "5432",
    "SCOUT_DB_NAME": "scoutguide",
    "SCOUT_DB_APP_USER": "scout_app",
    "SCOUT_DB_EXPLORER_USER": "scout_explorer",
    "SCOUT_DB_READONLY_USER": "scout_readonly",
    "SCOUT_PUBLIC_ORIGIN": "https://app.scoutguide.net",
    # cloudflared runs in the app container. Only its local address can set the visitor address header.
    "SCOUT_TRUSTED_PROXIES": "127.0.0.1/32,::1/128",
    "SCOUT_WEB_DIR": "/opt/scout/web",
}

# Optional secret with no default. Empty turns the feature off.
# SCOUT_AI_KEY_STORE_KEY encrypts the Claude API key of Settings, "AI Service", only.
# The worker gets this key and not SCOUT_SECRET_STORE_KEY (ops.sh check S5).
AI_KEY_STORE_KEY = "SCOUT_AI_KEY_STORE_KEY"

ALL_KEYS = frozenset(REQUIRED_KEYS) | frozenset(OPTIONAL_KEYS) | {AI_KEY_STORE_KEY}

MIN_SESSION_KEY_BYTES = 32


class ConfigError(RuntimeError):
    """A required setting is missing or not valid. The app must not start."""


@dataclass(frozen=True)
class Settings:
    """Validated app settings. Repr hides each secret value."""

    session_key: bytes = field(repr=False)
    secret_store_key: bytes = field(repr=False)
    db_app_password: str = field(repr=False)
    db_explorer_password: str = field(repr=False)
    db_readonly_password: str = field(repr=False)
    db_host: str = "db"
    db_port: int = 5432
    db_name: str = "scoutguide"
    db_app_user: str = "scout_app"
    db_explorer_user: str = "scout_explorer"
    db_readonly_user: str = "scout_readonly"
    public_origin: str = "https://app.scoutguide.net"
    trusted_proxies: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    web_dir: str = "/opt/scout/web"
    # None means that no AI key store key is set. Then the app cannot store a Claude API key.
    ai_key_store_key: bytes | None = field(default=None, repr=False)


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
            raise ConfigError(f"Cannot read the file in {name}_FILE: {exc.strerror}.") from None
        return text or None
    return None


def _decode_key(name: str, value: str) -> bytes:
    """Decode a key in base64 or base64url form. Return the raw bytes."""
    padded = value + "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(padded.replace("+", "-").replace("/", "_"))
    except (binascii.Error, ValueError):
        raise ConfigError(f"{name} is not valid base64. Make a key with: openssl rand -base64 32") from None


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Read and validate the settings. Raise ConfigError when a required value is missing or bad."""
    env = os.environ if env is None else env
    values = {name: _read(env, name) for name in REQUIRED_KEYS}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ConfigError(
            "The app cannot start. These required settings are missing: "
            + ", ".join(missing)
            + ". Authentication is always on. No setting turns it off."
        )

    session_key = _decode_key("SCOUT_SESSION_KEY", values["SCOUT_SESSION_KEY"] or "")
    if len(session_key) < MIN_SESSION_KEY_BYTES:
        raise ConfigError(f"SCOUT_SESSION_KEY must hold {MIN_SESSION_KEY_BYTES} bytes or more.")
    secret_store_key = _decode_key("SCOUT_SECRET_STORE_KEY", values["SCOUT_SECRET_STORE_KEY"] or "")
    if len(secret_store_key) != 32:
        raise ConfigError("SCOUT_SECRET_STORE_KEY must hold exactly 32 bytes (AES-256).")
    if secret_store_key == session_key[:32]:
        raise ConfigError("SCOUT_SESSION_KEY and SCOUT_SECRET_STORE_KEY must be two different keys.")
    ai_key_store_key = None
    ai_value = _read(env, AI_KEY_STORE_KEY)
    if ai_value:
        ai_key_store_key = _decode_key(AI_KEY_STORE_KEY, ai_value)
        if len(ai_key_store_key) != 32:
            raise ConfigError(f"{AI_KEY_STORE_KEY} must hold exactly 32 bytes (AES-256).")
        if ai_key_store_key in (secret_store_key, session_key[:32]):
            raise ConfigError(
                f"{AI_KEY_STORE_KEY} must differ from SCOUT_SECRET_STORE_KEY and SCOUT_SESSION_KEY."
            )

    opt = {name: (_read(env, name) or default) for name, default in OPTIONAL_KEYS.items()}
    try:
        port = int(opt["SCOUT_DB_PORT"])
    except ValueError:
        raise ConfigError("SCOUT_DB_PORT must be a number.") from None
    origin = opt["SCOUT_PUBLIC_ORIGIN"].rstrip("/")
    # A local test on the Mac can use http://localhost:PORT. Browsers treat localhost as a secure context.
    local_http = re.fullmatch(r"http://(localhost|127\.0\.0\.1)(:[0-9]{1,5})?", origin) is not None
    if not origin.startswith("https://") and not local_http:
        raise ConfigError(
            "SCOUT_PUBLIC_ORIGIN must start with https://, or be http://localhost:PORT for a local test."
        )
    try:
        proxies = tuple(
            ipaddress.ip_network(part.strip(), strict=False)
            for part in opt["SCOUT_TRUSTED_PROXIES"].split(",")
            if part.strip()
        )
    except ValueError:
        raise ConfigError(
            "SCOUT_TRUSTED_PROXIES must be a list of networks, for example 127.0.0.1/32."
        ) from None

    return Settings(
        session_key=session_key,
        secret_store_key=secret_store_key,
        db_app_password=values["SCOUT_DB_APP_PASSWORD"] or "",
        db_explorer_password=values["SCOUT_DB_EXPLORER_PASSWORD"] or "",
        db_readonly_password=values["SCOUT_DB_READONLY_PASSWORD"] or "",
        db_host=opt["SCOUT_DB_HOST"],
        db_port=port,
        db_name=opt["SCOUT_DB_NAME"],
        db_app_user=opt["SCOUT_DB_APP_USER"],
        db_explorer_user=opt["SCOUT_DB_EXPLORER_USER"],
        db_readonly_user=opt["SCOUT_DB_READONLY_USER"],
        public_origin=origin,
        trusted_proxies=proxies,
        web_dir=opt["SCOUT_WEB_DIR"],
        ai_key_store_key=ai_key_store_key,
    )
