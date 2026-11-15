"""TOTP codes (RFC 6238, SHA-1, 6 digits, 30 seconds) and recovery codes."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP_SECONDS = 30
DIGITS = 6
# Accept the code of the step before and the step after the current step (clock drift).
WINDOW = 1
RECOVERY_CODE_COUNT = 10
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def new_secret() -> bytes:
    """Return a new random TOTP secret of 20 bytes."""
    return secrets.token_bytes(20)


def secret_base32(secret: bytes) -> str:
    """Return the secret in base32 with no padding, for the authenticator app."""
    return base64.b32encode(secret).decode().rstrip("=")


def code_at(secret: bytes, step: int) -> str:
    """Return the TOTP code for one time step."""
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10**DIGITS)).zfill(DIGITS)


def matched_step(secret: bytes, code: str, now: float | None = None) -> int | None:
    """Return the time step that the code matches in the window around the current time, or None.

    A caller can store the step and refuse the same step or an earlier step later (no replay).
    """
    code = code.strip().replace(" ", "")
    if len(code) != DIGITS or not code.isdigit():
        return None
    step = int((time.time() if now is None else now) // STEP_SECONDS)
    found: int | None = None
    for delta in range(-WINDOW, WINDOW + 1):
        # Compare each step. Do not stop early, so the time does not show which step matched.
        if hmac.compare_digest(code_at(secret, step + delta), code) and found is None:
            found = step + delta
    return found


def verify_code(secret: bytes, code: str, now: float | None = None) -> bool:
    """Return True when the code matches a step in the window around the current time."""
    return matched_step(secret, code, now) is not None


def provisioning_uri(secret: bytes, username: str, issuer: str = "Scout Guide") -> str:
    """Return the otpauth URI for a QR code."""
    label = quote(f"{issuer}:{username}")
    return (
        f"otpauth://totp/{label}?secret={secret_base32(secret)}&issuer={quote(issuer)}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"
    )


def new_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """Return new recovery codes in the form xxxx-xxxx-xxxx (about 59 bits each)."""
    return [
        "-".join("".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4)) for _ in range(3))
        for _ in range(count)
    ]


def normalize_recovery_code(code: str) -> str:
    """Return the code in lower case with the hyphens at the standard places."""
    raw = "".join(ch for ch in code.lower() if ch.isalnum())
    return "-".join(raw[i : i + 4] for i in range(0, len(raw), 4))
