"""Owner test kit L0b: photo test T6 (subsystem-listings.md section 5.6).

The script sends no request. It never opens a photo URL.

Commands:
  pick-current  Print 5 current photo source URLs from the saved search pages, as "current <url>" lines.
                The URLs are portal image URLs. Do not open them. Sign them in the app container only.
  evaluate      Apply the T6 rules to the result file of the curl loop in the runbook.

Result file format, one line for each URL: "<group> <http code> <content type>".
<group> is "current" or "old".

Runbook: docs/rebuild/runbooks/tests/l0b-photo-t6.md
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from kit_common import CHECK, FAIL, INFO, PASS, KitError, Report, dig, emit, read_json

PHOTO_PREFIX = "https://ssl.cdn-redfin.com/photo/"
CURRENT_COUNT = 5
OLD_COUNT = 20
OLD_MIN_OK = 15


def pick_current(folder: Path, count: int) -> list[str]:
    """Return the cover photo URL of the first listings (sorted by propertyId) in the search pages."""
    pages = sorted(folder.glob("*_p[0-9]*.json"))
    if not pages:
        raise KitError(f"No search page (*_p<n>.json) in {folder}.")
    found: dict[str, str] = {}
    for page in pages:
        for row in read_json(page).get("searchResults") or []:
            home = (row or {}).get("homeData") or {}
            pid = home.get("propertyId")
            urls = dig(home, "photoUrls.mediumRes") or []
            if pid and urls and isinstance(urls[0], str) and urls[0].startswith(PHOTO_PREFIX):
                found.setdefault(str(pid), urls[0])
    if len(found) < count:
        raise KitError(f"Only {len(found)} listings with a photo URL were found.")
    return [found[k] for k in sorted(found)[:count]]


def parse_results(text: str) -> dict[str, list[tuple[int, str]]]:
    groups: dict[str, list[tuple[int, str]]] = {"current": [], "old": []}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) < 2 or parts[0] not in groups or not parts[1].isdigit():
            raise KitError(f"Line {n} must be '<current|old> <http code> <content type>'.")
        groups[parts[0]].append((int(parts[1]), parts[2] if len(parts) > 2 else ""))
    return groups


def evaluate(text: str) -> Report:
    groups = parse_results(text)
    rep = Report("L0b T6: photos through the deployed Worker")

    def ok(item: tuple[int, str]) -> bool:
        return item[0] == 200 and item[1].lower().startswith("image/")

    cur, old = groups["current"], groups["old"]
    cur_ok = sum(1 for i in cur if ok(i))
    old_ok = sum(1 for i in old if ok(i))
    if len(cur) != CURRENT_COUNT:
        rep.add("Current URLs tested", CHECK, len(cur), f"The test needs {CURRENT_COUNT} current URLs.")
    if cur and cur_ok == len(cur) and len(cur) == CURRENT_COUNT:
        rep.add("Current URLs", PASS, f"{cur_ok} of {len(cur)} HTTP 200 image", "Image proxy route.")
    else:
        codes = ", ".join(str(c) for c, _ in cur if c != 200) or "none"
        rep.add(
            "Current URLs",
            FAIL,
            f"{cur_ok} of {len(cur)} (other codes: {codes})",
            "Stop. Ask the owner to select a picture path from section 7.4. "
            "No direct links without an owner yes.",
        )
    if len(old) != OLD_COUNT:
        rep.add("Old URLs tested", CHECK, len(old), f"The test needs {OLD_COUNT} old URLs.")
    if old_ok >= OLD_MIN_OK:
        rep.add("Old URLs", PASS, f"{old_ok} of {len(old)}", "Old URLs survive. No extra step.")
    else:
        rep.add(
            "Old URLs",
            INFO,
            f"{old_ok} of {len(old)}",
            "Photos disappear after a sale or a change. The R2 copy of the photo filter set covers this "
            "(owner decision 2026-11-14).",
        )
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    pc = sub.add_parser("pick-current")
    pc.add_argument("folder", type=Path)
    pc.add_argument("--count", type=int, default=CURRENT_COUNT)
    ev = sub.add_parser("evaluate")
    ev.add_argument("results", type=Path)
    ev.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "pick-current":
            for url in pick_current(args.folder, args.count):
                print(f"current {url}")
            return 0
        if not args.results.is_file():
            raise KitError(f"The file {args.results} does not exist.")
        return emit(evaluate(args.results.read_text(encoding="utf-8")), args.out)
    except KitError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
