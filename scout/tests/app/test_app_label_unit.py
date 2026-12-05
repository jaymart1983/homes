"""The app name of app-test (owner, 2026-11-19): the manifest and index.html get the env names."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scout.api.app import app_label_response

MANIFEST = Path(__file__).resolve().parents[2] / "web" / "static" / "manifest.webmanifest"
INDEX = '<head><meta name="apple-mobile-web-app-title" content="Scout" /></head>'


def test_no_name_keeps_the_build_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCOUT_APP_NAME", raising=False)
    assert app_label_response(MANIFEST, 200) is None


def test_manifest_and_index_get_the_test_names(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SCOUT_APP_NAME", "Scout Guide (Test)")
    monkeypatch.setenv("SCOUT_APP_SHORT_NAME", "Scout Test")
    got = json.loads(app_label_response(MANIFEST, 200).body)  # type: ignore[union-attr]
    assert (got["name"], got["short_name"]) == ("Scout Guide (Test)", "Scout Test")
    index = tmp_path / "index.html"
    index.write_text(INDEX, encoding="utf-8")
    html = app_label_response(index, 200).body.decode()  # type: ignore[union-attr]
    assert 'content="Scout Test"' in html
    other = tmp_path / "robots.txt"
    other.write_text("x", encoding="utf-8")
    assert app_label_response(other, 200) is None
