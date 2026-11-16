"""Settings for all tests.

Argon2id with the production settings takes about 140 ms for each hash and each password check.
The tests make and log in many users, so the tests use Argon2id with low cost settings (about 1 ms).
The hash format stays the same ($argon2id$...). The app in production always uses the default settings.
Set SCOUT_TEST_REAL_ARGON2=1 to test with the production settings.
"""

from __future__ import annotations

import os

from argon2 import PasswordHasher

from scout.auth import passwords

if os.environ.get("SCOUT_TEST_REAL_ARGON2") != "1":
    passwords._hasher = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)
    passwords._DUMMY_HASH = passwords._hasher.hash("scout-dummy-password-for-timing")
