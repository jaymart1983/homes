"""Check of work package L4: no raw RealtyAPI test response is in git (subsystem-listings.md 8.3, item 7).

The raw responses hold MLS content. They stay in the gitignored folder .realtyapi-samples/.
Rules of this check:
1. Git ignores the folder .realtyapi-samples/. No tracked path is in it.
2. Each tracked JSON file with a RealtyAPI response key is a test fixture in scout/tests/fixtures/.
   Each file in scout/tests/fixtures/redfin_synthetic/ has the "_fixture" marker of a synthetic file.
   The package that owns another fixture folder checks the files of that folder.
3. No tracked file is a compressed JSON file (the first load saved detail responses as .json.gz).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
FIXTURES_ROOT = "scout/tests/fixtures/"
FIXTURE_DIR = FIXTURES_ROOT + "redfin_synthetic/"
SAMPLE_DIR = ".realtyapi-samples/"
# Keys that only a RealtyAPI Redfin or Zillow response has.
RESPONSE_KEYS = ('"searchResults"', '"homeData"', '"aboveTheFold"', '"belowTheFold"', '"zpid"')


def _git(*args: str) -> str:
    if shutil.which("git") is None or not (REPO / ".git").exists():
        pytest.skip("Git or the repository is not available.")
    return subprocess.run(["git", "-C", str(REPO), *args], check=True, capture_output=True, text=True).stdout


def tracked_files() -> list[str]:
    return [line for line in _git("ls-files", "-z").split("\0") if line]


def test_git_ignores_the_sample_folder() -> None:
    out = _git("check-ignore", "--no-index", "-v", SAMPLE_DIR + "r1.json")
    assert ".gitignore" in out


def test_no_tracked_file_is_in_the_sample_folder() -> None:
    assert [f for f in tracked_files() if f.startswith(SAMPLE_DIR) or "/.realtyapi-samples/" in f] == []


def test_each_tracked_response_file_is_a_synthetic_fixture() -> None:
    found = []
    for name in tracked_files():
        if name.endswith((".json.gz", ".jsonl.gz")):
            found.append(name)
            continue
        if not name.endswith(".json"):
            continue
        path = REPO / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if not any(key in text for key in RESPONSE_KEYS):
            continue
        if not name.startswith(FIXTURES_ROOT):
            found.append(name)
            continue
        if name.startswith(FIXTURE_DIR):
            data = json.loads(text)
            if not str(data.get("_fixture", "")).startswith("Synthetic test data"):
                found.append(name)
    assert found == [], f"These tracked files look like raw RealtyAPI responses: {found}"


def test_each_fixture_file_has_the_synthetic_marker() -> None:
    folder = REPO / FIXTURE_DIR
    files = sorted(folder.glob("*.json"))
    assert files
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert str(data.get("_fixture", "")).startswith("Synthetic test data"), path.name
