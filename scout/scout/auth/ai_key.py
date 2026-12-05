"""The Claude API key in the database: Settings, section "AI Service" (work package OAUTH-UI).

Rules:
- The key is a row in auth.secret (key anthropic_api_key). The value is encrypted with the AI key store key
  SCOUT_AI_KEY_STORE_KEY (SecretBox, AES-256-GCM). The context text binds the ciphertext to this row.
- The AI key store key encrypts this row only. The app and the worker hold it. The worker does not hold
  SCOUT_SECRET_STORE_KEY, so it cannot decrypt the OAuth, TOTP or mail secrets (ops.sh check S5).
- The app reads and writes the row as scout_app. The worker has no right on the schema auth. It reads the
  encrypted value through ops.ai_service_key_enc() (migration 0282) and decrypts it.
- No function returns or logs the full key. The status shows the last 4 characters only.
- The worker uses the database key first and the file secret /run/secrets/anthropic_key as the fallback
  (scout.egress.claude_api.read_api_key).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from scout.auth.crypto import DecryptError, SecretBox

log = logging.getLogger("scout.ai_key")

SECRET_NAME = "anthropic_api_key"  # noqa: S105 (a row name, not a secret)
CONTEXT = f"auth.secret.value_enc:{SECRET_NAME}"
MIN_KEY_LENGTH = 20
MAX_KEY_LENGTH = 300
# Printable ASCII with no space. An Anthropic key has the form sk-ant-....
_KEY_RE = re.compile(r"^[\x21-\x7e]+$")


def clean_key(value: str) -> str:
    """Return the key with no outer white space. Raise ValueError for a bad key.

    The error text never holds the value.
    """
    key = value.strip()
    if not MIN_KEY_LENGTH <= len(key) <= MAX_KEY_LENGTH:
        raise ValueError(f"The key must have {MIN_KEY_LENGTH} to {MAX_KEY_LENGTH} characters.")
    if not _KEY_RE.fullmatch(key):
        raise ValueError("The key must have printable ASCII characters and no space.")
    return key


def last4(key: str) -> str:
    """Return the last 4 characters of the key. Never more."""
    return key[-4:]


def _status(key: str | None, updated_at: datetime | None) -> dict[str, Any]:
    if key is None:
        return {"set": False, "last4": None, "updated_at": None}
    return {"set": True, "last4": last4(key), "updated_at": updated_at}


async def status(conn: AsyncConnection, box: SecretBox | None) -> dict[str, Any]:
    """Return the state of the key: set or not set, the last 4 characters and the time of the change.

    A None box means that the app has no SCOUT_AI_KEY_STORE_KEY.
    Then a stored row shows as set with no characters.
    """
    cur = await conn.execute("SELECT value_enc, updated_at FROM auth.secret WHERE key = %s", (SECRET_NAME,))
    row = await cur.fetchone()
    if row is None:
        return _status(None, None)
    if box is None:
        return {"set": True, "last4": None, "updated_at": row[1]}
    try:
        key = box.decrypt(bytes(row[0]), CONTEXT).decode("utf-8")
    except (DecryptError, UnicodeDecodeError):
        # The AI key store key changed, or the row is from before SCOUT_AI_KEY_STORE_KEY.
        # Show the row as set, with no characters. The admin sets the key again.
        log.warning(
            "The stored Claude API key cannot be decrypted with SCOUT_AI_KEY_STORE_KEY. Set the key again."
        )
        return {"set": True, "last4": None, "updated_at": row[1]}
    return _status(key, row[1])


async def store(conn: AsyncConnection, box: SecretBox, key: str, actor: str) -> dict[str, Any]:
    """Encrypt and store the key. Replace an old key. Return the new state."""
    key = clean_key(key)
    cur = await conn.execute(
        """
        INSERT INTO auth.secret (key, value_enc, updated_by) VALUES (%s, %s, %s)
        ON CONFLICT (key) DO UPDATE
           SET value_enc = EXCLUDED.value_enc, updated_at = now(), updated_by = EXCLUDED.updated_by
        RETURNING updated_at
        """,
        (SECRET_NAME, box.encrypt(key.encode("utf-8"), CONTEXT), actor),
    )
    row = await cur.fetchone()
    assert row is not None
    return _status(key, row[0])


async def remove(conn: AsyncConnection) -> bool:
    """Delete the key. Return False when no key was set."""
    cur = await conn.execute("DELETE FROM auth.secret WHERE key = %s", (SECRET_NAME,))
    return cur.rowcount == 1


async def worker_claude_key(conn: AsyncConnection, box: SecretBox) -> str | None:
    """Return the key for the worker (role scout_worker), or None when no usable key is set.

    The function reads the encrypted value through ops.ai_service_key_enc(). A value that does not
    decrypt gives None and a warning. The caller then uses the file secret.
    """
    cur = await conn.execute("SELECT ops.ai_service_key_enc()")
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return None
    try:
        return box.decrypt(bytes(row[0]), CONTEXT).decode("utf-8")
    except (DecryptError, UnicodeDecodeError):
        log.warning(
            "The stored Claude API key cannot be decrypted. Check SCOUT_AI_KEY_STORE_KEY of the worker."
            " The worker uses the key file."
        )
        return None
