"""The repository has no secret and no listing data (AG-7 acceptance check)."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import jsonschema
import pytest
from conftest import CONTRACTS, REPO

SKIP_DIRS = {".venv", ".git", "__pycache__", ".pytest_cache", ".ruff_cache"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".avif", ".bmp", ".tif", ".tiff"}
SECRET_PATTERNS = {
    "Anthropic key": re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"),
    "GitHub token": re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"),
    "GitHub fine-grained token": re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
    "AWS key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "Slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "bearer token": re.compile(r"Bearer\s+[A-Za-z0-9._~+/-]{24,}"),
    "RapidAPI key": re.compile(r"(?i)x-rapidapi-key\s*[:=]\s*['\"]?[A-Za-z0-9]{20,}"),
    "Cloudflare token": re.compile(r"(?i)cf[_-]?api[_-]?token\s*[:=]\s*['\"]?[A-Za-z0-9_-]{30,}"),
}
SECRET_NAMES = ("CREDENTIALS.local.txt", ".env", "realtyapi", "claude-api_scout-guide-ai")
PORTAL_PHOTO_URL = re.compile(
    r"https?://[A-Za-z0-9.-]*(cdn-redfin|rdcpix|zillowstatic|redfin|zillow|realtor|homes|trulia)\.com/\S+",
    re.IGNORECASE,
)
LISTING_DATA_DIRS = ("tests/fixtures/", "contracts/examples/")


def files() -> list[Path]:
    out = []
    for root, dirs, names in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            out.append(Path(root) / name)
    return out


def rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def text_of(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def test_no_secret_in_any_file() -> None:
    hits = []
    for path in files():
        text = text_of(path)
        if text is None:
            continue
        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(text):
                hits.append(f"{rel(path)}: {label}")
    assert hits == []


def test_no_secret_file() -> None:
    names = {p.name for p in files()}
    assert not names & set(SECRET_NAMES)
    assert not [n for n in names if n.startswith("github_pat") or n.endswith((".pem", ".key"))]


def test_no_photo_file() -> None:
    assert [rel(p) for p in files() if p.suffix.lower() in IMAGE_SUFFIXES] == []


def test_no_binary_or_large_file() -> None:
    for path in files():
        assert path.stat().st_size < 512 * 1024, rel(path)
        assert text_of(path) is not None, f"{rel(path)} is not UTF-8 text"


def test_no_work_folder_data() -> None:
    work = REPO / "work"
    assert not work.exists() or not any(work.rglob("*")), "The work folder has files. Delete them."
    assert "work/" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_listing_data_only_in_synthetic_fixtures() -> None:
    hits = []
    for path in files():
        if path.suffix != ".json" or path.name.endswith(".schema.json") or rel(path).startswith(LISTING_DATA_DIRS):
            continue
        text = text_of(path) or ""
        if '"untrusted_listing_text"' in text or '"listings"' in text:
            hits.append(rel(path))
    assert hits == []


def test_no_portal_url_outside_tests() -> None:
    hits = []
    for path in files():
        if rel(path).startswith("tests/"):
            continue
        text = text_of(path) or ""
        for match in PORTAL_PHOTO_URL.finditer(text):
            hits.append(f"{rel(path)}: {match.group(0)}")
    assert hits == []


# ---------------------------------------------------------------------------
# Contract copy
# ---------------------------------------------------------------------------


def sums() -> dict[str, str]:
    out = {}
    for line in (CONTRACTS / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        digest, name = line.split(None, 1)
        out[name.strip()] = digest
    return out


def test_contract_hashes_match_the_files() -> None:
    listed = sums()
    found = sorted(
        p.relative_to(CONTRACTS).as_posix() for p in CONTRACTS.rglob("*") if p.is_file() and p.name != "SHA256SUMS"
    )
    assert sorted(listed) == found
    for name, digest in listed.items():
        assert hashlib.sha256((CONTRACTS / name).read_bytes()).hexdigest() == digest, name


@pytest.mark.skipif(not os.environ.get("SCOUT_CONTRACT_DIR"), reason="Set SCOUT_CONTRACT_DIR to compare.")
def test_contract_is_an_exact_copy_of_the_scout_contract() -> None:
    scout = Path(os.environ["SCOUT_CONTRACT_DIR"])
    assert (scout / "SHA256SUMS").read_bytes() == (CONTRACTS / "SHA256SUMS").read_bytes()
    assert test_contract_hashes_match_the_files() is None


@pytest.mark.parametrize(
    "schema,example",
    [
        ("manifest.schema.json", "manifest.candidates.example.json"),
        ("manifest.schema.json", "manifest.favorite.example.json"),
        ("screen_results.schema.json", "screen_results.example.json"),
        ("verified_findings.schema.json", "verified_findings.example.json"),
        ("report.schema.json", "report.example.json"),
    ],
)
def test_contract_examples_validate(schema: str, example: str) -> None:
    validator = jsonschema.Draft202012Validator(
        json.loads((CONTRACTS / schema).read_text(encoding="utf-8")),
        format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER,
    )
    validator.validate(json.loads((CONTRACTS / "examples" / example).read_text(encoding="utf-8")))
