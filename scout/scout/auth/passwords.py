"""Password hashes with Argon2id (proposal-data-first.md section 12.1)."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 256

_hasher = PasswordHasher()
# A fixed hash for unknown user names. The verify step then takes the same time for each name.
_DUMMY_HASH = _hasher.hash("scout-dummy-password-for-timing")


def hash_password(password: str) -> str:
    """Return an Argon2id hash of the password."""
    return _hasher.hash(password)


def verify_password(pw_hash: str | None, password: str) -> bool:
    """Return True when the password matches the hash. A null hash never matches."""
    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        return _hasher.verify(pw_hash or _DUMMY_HASH, password) and pw_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(pw_hash: str) -> bool:
    """Return True when the hash uses older Argon2 parameters."""
    try:
        return _hasher.check_needs_rehash(pw_hash)
    except InvalidHashError:
        return True


def password_problem(password: str) -> str | None:
    """Return a reason when the new password is not acceptable. Return None when it is acceptable."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"The password must have {MIN_PASSWORD_LENGTH} characters or more."
    if len(password) > MAX_PASSWORD_LENGTH:
        return f"The password must have {MAX_PASSWORD_LENGTH} characters or fewer."
    return None
