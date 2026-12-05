"""Key use for auth: token hashes with the session key, encryption with the secret store key.

- The session key signs hashes of session tokens, CSRF tokens and login names (HMAC-SHA256).
- The secret store key encrypts TOTP secrets and other secrets (AES-256-GCM).
The two keys are separate (proposal-data-first.md section 12.1).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_FORMAT_V1 = b"\x01"
_NONCE_BYTES = 12


class DecryptError(ValueError):
    """The ciphertext is not valid for this key and this context."""


def new_token(nbytes: int = 32) -> str:
    """Return a random URL-safe token."""
    return secrets.token_urlsafe(nbytes)


def keyed_hash(key: bytes, purpose: str, value: str) -> bytes:
    """Return HMAC-SHA256 of the value. The purpose text separates the uses of one key."""
    return hmac.new(key, purpose.encode() + b"\x00" + value.encode(), hashlib.sha256).digest()


class SecretBox:
    """AES-256-GCM encryption with the secret store key.

    The context text is bound to the ciphertext as associated data. A ciphertext for one user
    cannot be moved to another user.
    """

    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("The secret store key must hold 32 bytes.")
        self._aead = AESGCM(key)

    def encrypt(self, plaintext: bytes, context: str) -> bytes:
        """Encrypt the plaintext. Return version byte, nonce and ciphertext."""
        nonce = os.urandom(_NONCE_BYTES)
        return _FORMAT_V1 + nonce + self._aead.encrypt(nonce, plaintext, context.encode())

    def decrypt(self, blob: bytes, context: str) -> bytes:
        """Decrypt a value from encrypt(). Raise DecryptError when the key or the context is wrong."""
        if len(blob) < 1 + _NONCE_BYTES + 16 or blob[:1] != _FORMAT_V1:
            raise DecryptError("The ciphertext has an unknown format.")
        nonce, body = blob[1 : 1 + _NONCE_BYTES], blob[1 + _NONCE_BYTES :]
        try:
            return self._aead.decrypt(nonce, body, context.encode())
        except InvalidTag:
            raise DecryptError("The ciphertext is not valid for this key and context.") from None
