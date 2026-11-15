"""DL-01 grep test: push, MCP and mail templates get each Scout URL from scout/scout/core/links.py.

PLAN.md section 7.5: one builder makes each URL for MCP, push, mail templates and chat chips.
The test reads the source files. It fails when a file writes a Scout URL by hand:
- the app host name app.scoutguide.net,
- a path form of section 7.5 in a string (for example "/l/", f"{origin}/s/{id}" or "/map?"),
- an in-app query form that the deep links replace (for example "/?listing=" or "/plan?note=").
It also fails when a file that sets scout_url, or the push module, does not import scout.core.links.

The mail packages (phase 4) and the chat packages (phase 5) do not exist yet. The test reads them when
they exist: each file under scout/scout/mail/, scout/scout/ai/ and each folder named templates.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scout.core import links

PACKAGE = Path(__file__).resolve().parents[2] / "scout"
BUILDER = PACKAGE / "core" / "links.py"
TEXT_SUFFIXES = {".py", ".md", ".txt", ".html", ".jinja", ".j2", ".eml", ".json", ".yaml", ".yml"}

# Areas of the rule. Each entry is a folder (all text files in it) or one file.
SCOPE = [
    PACKAGE / "mcp",  # MCP results and prompts
    PACKAGE / "jobs" / "push.py",  # Web Push payloads (MOB-01)
    PACKAGE / "jobs",  # later push and notification jobs
    PACKAGE / "mail",  # mail templates (phase 4)
    PACKAGE / "ai",  # chat chips and AI prompts (phase 5)
]

FORBIDDEN = {
    "app host name": re.compile(r"app\.scoutguide\.net"),
    "hand-written path form": re.compile(r"""["'}]/[lpeans]/"""),
    "hand-written map link": re.compile(r"""["'}]/map(?:\?|["'])"""),
    "in-app query form": re.compile(r"""[?&](?:listing|note)=[{"'0-9]"""),
    "Plan note link": re.compile(r"/plan\?note="),
}
SETS_SCOUT_URL = re.compile(r"""["']scout_url["']\s*(?::|\]\s*=)""")
IMPORTS_LINKS = re.compile(
    r"from scout\.core import (?:\([^)]*\blinks\b|[^\n]*\blinks\b)|import scout\.core\.links"
)


def _files() -> list[Path]:
    found: set[Path] = set()
    for entry in SCOPE:
        if entry.is_file():
            found.add(entry)
        elif entry.is_dir():
            found.update(p for p in entry.rglob("*") if p.is_file() and p.suffix in TEXT_SUFFIXES)
    found.update(
        p
        for d in PACKAGE.rglob("templates")
        if d.is_dir()
        for p in d.rglob("*")
        if p.is_file() and p.suffix in TEXT_SUFFIXES
    )
    found.discard(BUILDER)
    return sorted(found)


def _hits(text: str) -> list[str]:
    out = []
    for no, line in enumerate(text.splitlines(), 1):
        for name, rx in FORBIDDEN.items():
            if rx.search(line):
                out.append(f"line {no}: {name}: {line.strip()}")
    return out


def test_scope_has_the_known_users() -> None:
    names = {p.relative_to(PACKAGE).as_posix() for p in _files()}
    for must in ("jobs/push.py", "mcp/server.py", "mcp/tools/send_to_scout.py", "mcp/tools/rows.py"):
        assert must in names


def test_no_hand_written_scout_url() -> None:
    problems = []
    for path in _files():
        for hit in _hits(path.read_text(encoding="utf-8")):
            problems.append(f"{path.relative_to(PACKAGE)} {hit}")
    assert problems == [], "Use scout.core.links for each Scout URL:\n" + "\n".join(problems)


def test_each_file_that_sets_scout_url_imports_the_builder() -> None:
    missing = [
        str(p.relative_to(PACKAGE))
        for p in _files()
        if p.suffix == ".py"
        and SETS_SCOUT_URL.search(p.read_text(encoding="utf-8"))
        and not IMPORTS_LINKS.search(p.read_text(encoding="utf-8"))
    ]
    assert missing == []


def test_push_module_uses_the_builder() -> None:
    text = (PACKAGE / "jobs" / "push.py").read_text(encoding="utf-8")
    assert IMPORTS_LINKS.search(text)
    assert "links.listing_url(" in text and "links.app_path(" in text


@pytest.mark.parametrize(
    "bad",
    [
        'url = "https://app.scoutguide.net/l/4"',
        '"scout_url": f"{ctx.origin}/s/{result.submission_id}",',
        "path = '/p/' + str(place_id)",
        'f"{origin}/map?c={lat},{lon},14"',
        "f\"/?listing={int(row['id'])}\"",
        'href = "/plan?note=5"',
        '"/a/" + slug',
    ],
)
def test_the_rule_finds_known_bad_forms(bad: str) -> None:
    assert _hits(bad), bad


@pytest.mark.parametrize(
    "good",
    [
        "links.listing_url(row['id'], origin)",
        '"scout_url": links.submission_url(result.submission_id, ctx.origin),',
        'IMG = "https://img.scoutguide.net/p/abc"',  # the photo host is not the app host
        '"Give the scout_url of each record that you name."',
        "links.app_path(links.feed_url())",
    ],
)
def test_the_rule_passes_builder_calls(good: str) -> None:
    assert not _hits(good), good


def test_imports_rule() -> None:
    assert IMPORTS_LINKS.search("from scout.core import links\n")
    assert IMPORTS_LINKS.search("from scout.core import (\n    links,\n    submissions,\n)")
    assert IMPORTS_LINKS.search("from scout.core import saved_search as ss, links\n")
    assert not IMPORTS_LINKS.search("from scout.core import marks\n")


# The builder itself ---------------------------------------------------------------------------------


def test_app_path_of_each_form() -> None:
    assert links.app_path(links.listing_url(7)) == "/l/7"
    assert links.app_path(links.listing_gallery_url(7)) == "/l/7?view=photos"
    assert links.app_path(links.feed_url()) == "/feed"
    assert links.app_path(links.home_url()) == "/"
    assert links.app_path(links.map_url(center=(40.5, -111.9), zoom=12, sel=("place", 3))) == (
        "/map?c=40.50000,-111.90000,12&sel=place:3"
    )


@pytest.mark.parametrize("value", ["/l/7", "//evil.example/l/7", "javascript:alert(1)", "https://"])
def test_app_path_refuses_a_value_that_is_not_a_full_url(value: str) -> None:
    with pytest.raises(links.LinkError):
        links.app_path(value)
