"""OAUTH-UI unit tests of the Claude API key: the key rule, the key order and the worker key box."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from scout.auth import ai_key
from scout.egress import claude_api
from scout.jobs.config import ai_key_box_from_env

TEST_KEY = "sk-ant-test-" + "a1b2c3d4" * 4 + "wxyz"


def test_key_rule() -> None:
    assert ai_key.clean_key(f"  {TEST_KEY}\n") == TEST_KEY
    for bad in ("", "short", TEST_KEY + " x", TEST_KEY + "é", "k" * 301):
        with pytest.raises(ValueError) as info:
            ai_key.clean_key(bad)
        # The error text never holds the value.
        assert not bad or bad not in str(info.value)


def test_last4() -> None:
    assert ai_key.last4(TEST_KEY) == "wxyz"


def test_db_key_comes_first_and_the_file_is_the_fallback(tmp_path: Path) -> None:
    # No file: the database key works.
    assert claude_api.read_api_key(tmp_path, db_key=TEST_KEY) == TEST_KEY
    with pytest.raises(claude_api.ApiKeyMissing):
        claude_api.read_api_key(tmp_path)
    with pytest.raises(claude_api.ApiKeyMissing):
        claude_api.read_api_key(tmp_path, db_key="")
    (tmp_path / claude_api.KEY_FILE).write_text("file-key-value\n", encoding="utf-8")
    assert claude_api.read_api_key(tmp_path) == "file-key-value"
    assert claude_api.read_api_key(tmp_path, db_key=None) == "file-key-value"
    assert claude_api.read_api_key(tmp_path, db_key=TEST_KEY) == TEST_KEY


def test_worker_key_box_from_env(tmp_path: Path) -> None:
    assert ai_key_box_from_env({}) is None
    raw = base64.b64encode(b"\x02" * 32).decode()
    assert ai_key_box_from_env({"SCOUT_AI_KEY_STORE_KEY": raw}) is not None
    path = tmp_path / "ai_key_store_key"
    path.write_text(raw + "\n", encoding="utf-8")
    assert ai_key_box_from_env({"SCOUT_AI_KEY_STORE_KEY_FILE": str(path)}) is not None
    # A bad value gives None. The worker then uses the file secret only.
    assert ai_key_box_from_env({"SCOUT_AI_KEY_STORE_KEY": "not base64 !"}) is None
    assert ai_key_box_from_env({"SCOUT_AI_KEY_STORE_KEY": base64.b64encode(b"x" * 16).decode()}) is None


def test_worker_ignores_the_secret_store_key() -> None:
    # S5: the worker never uses SCOUT_SECRET_STORE_KEY, also when an old worker.env still holds it.
    raw = base64.b64encode(b"\x02" * 32).decode()
    assert ai_key_box_from_env({"SCOUT_SECRET_STORE_KEY": raw}) is None
