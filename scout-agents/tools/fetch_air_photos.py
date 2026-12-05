#!/usr/bin/env python3
"""Download the photos of one listing of an AiR research run and build its contact sheets.

Usage:
  python3 tools/fetch_air_photos.py --work work --list-url "<photo_list_url>" --listing <id> --list-only
  python3 tools/fetch_air_photos.py --work work --list-url "<photo_list_url>" --listing <id> --max 12 \
      [--seqs 0,1,4,9]
  python3 tools/fetch_air_photos.py --work work --list-url "<photo_list_url>" --listing <id> --size large \
      --seqs 3,7

photo_list_url comes from the Scout Agent tool get_air_research_run. Never write it to a file.
Run the script in the foreground with the Bash timeout 600000. The script stops itself after 9 minutes.

Rules:
- The script reads the photo list of the listing from <photo_list_url>/<listing_id> on the Scout app host.
  Then it downloads the photos only from img.scoutguide.net (scout_common.check_photo_url). It refuses
  each other host. It does not follow a redirect. 4 parallel requests. 20-second timeout for each request.
- List mode (--list-only): print the seq and the room tag of each photo. No photo download.
  Use it to pick the photos that matter for the task (round 4: a smart subset, gentle on the photo host).
- Medium mode: --max photos or fewer (40 by default, 60 at most), in seq order, then contact sheets.
  With --seqs, only those photos (--max or fewer).
- Large mode: only the photos of --seqs, 6 or fewer.
- It writes work/air/<listing_id>/photos/<size>/<seq>_<key>.<ext>, the sheets in work/air/<listing_id>/sheets/
  and work/air/<listing_id>/done_<size>.json. It never writes the list URL or a photo URL to a file.
- It prints the counts and the file paths. It never prints a URL or listing text.

Exit codes: 0 = done, 2 = refused input or refused list, 3 = photo error (more than 20 percent failed).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path

import contact_sheet
import fetch_photos
import scout_common as sc

# The production app and the test app of Scout.
APP_HOSTS = (sc.APP_HOST, "app-test.scoutguide.net")
LIST_PATH_RE = re.compile(r"^/agent/air/[A-Za-z0-9_-]{43}$")
MAX_LIST_BYTES = 512 * 1024
DEFAULT_MAX = 40
HARD_MAX = 60
LARGE_MAX = 6
MAX_FAILURE_SHARE = 0.20


def check_list_url(url: str) -> str:
    """Return the URL when it is a Scout AiR photo list URL. Raise RefusedError for each other URL."""
    parsed = sc._split_https(url)
    if sc._host(parsed) not in APP_HOSTS:
        raise sc.RefusedError("The list host must be the Scout app host.")
    if parsed.query or parsed.fragment or not LIST_PATH_RE.match(parsed.path):
        raise sc.RefusedError("The list URL must have the form https://<app host>/agent/air/<token>.")
    return url.rstrip("/")


def read_list(url: str, listing_id: int, fetcher: sc.Fetcher, deadline: float) -> dict:
    """Download and check the photo list of one listing."""
    sc.listing_dir(Path("."), listing_id)
    resp = fetcher(f"{check_list_url(url)}/{listing_id}", sc.REQUEST_TIMEOUT_S, MAX_LIST_BYTES, deadline)
    if resp.status != 200:
        code = ""
        try:
            code = json.loads(resp.body or b"{}").get("error", {}).get("code", "")
        except (ValueError, AttributeError):
            code = ""
        suffix = f" {code}" if code else ""
        raise sc.RefusedError(f"Scout refused the photo list (HTTP {resp.status}{suffix}).")
    data = json.loads(resp.body)
    if not isinstance(data, dict) or data.get("listing_id") != listing_id or not isinstance(data.get("photos"), list):
        raise sc.RefusedError("The photo list is not valid.")
    return data


def photo_index(list_url: str, listing_id: int, fetcher: sc.Fetcher = sc.http_get, deadline_s: float = 60.0) -> dict:
    """Return the seq and the room tag of each photo of one listing. No URL and no download."""
    data = read_list(list_url, listing_id, fetcher, time.monotonic() + deadline_s)
    rows = sorted(
        (p for p in data["photos"] if isinstance(p, dict) and isinstance(p.get("seq"), int)), key=lambda p: p["seq"]
    )
    photos = []
    for p in rows:
        tag = p.get("room_tag")
        photos.append({"seq": p["seq"], "room_tag": tag[:40] if isinstance(tag, str) and tag else None})
    return {
        "listing_id": listing_id,
        "filter_passes": bool(data.get("filter_passes")),
        "photos_in_list": len(photos),
        "photos": photos,
    }


def _tasks(data: dict, size: str, limit: int, seqs: set[int] | None) -> list[fetch_photos.Task]:
    tasks: list[fetch_photos.Task] = []
    rows = [p for p in data["photos"] if isinstance(p, dict) and isinstance(p.get("seq"), int)]
    for photo in sorted(rows, key=lambda p: p["seq"]):
        seq = photo["seq"]
        if seqs is not None and seq not in seqs:
            continue
        key = photo.get("photo_key") or f"nokey_{seq}_0"
        url = photo.get(f"{size}_url") or photo.get("medium_url")
        if not isinstance(key, str) or not sc.PHOTO_KEY_RE.match(key) or not isinstance(url, str):
            continue
        tasks.append(fetch_photos.Task(int(data["listing_id"]), seq, key, url, size))
        if len(tasks) >= limit:
            break
    return tasks


def fetch(
    work: Path,
    list_url: str,
    listing_id: int,
    size: str = "medium",
    limit: int = DEFAULT_MAX,
    seqs: set[int] | None = None,
    fetcher: sc.Fetcher = sc.http_get,
    clock: Callable[[], float] = time.monotonic,
    deadline_s: float = sc.PHOTO_DEADLINE_S,
    workers: int = sc.DOWNLOAD_WORKERS,
) -> tuple[int, dict]:
    """Download the photos of one listing (and build its sheets in medium mode). Give (exit code, data)."""
    if size == "large":
        if not seqs or len(seqs) > LARGE_MAX:
            raise sc.RefusedError(f"Large mode needs --seqs with 1 to {LARGE_MAX} numbers.")
        limit = LARGE_MAX
    elif not 1 <= limit <= HARD_MAX:
        raise sc.RefusedError(f"--max must be from 1 to {HARD_MAX}.")
    elif seqs is not None and len(seqs) > limit:
        raise sc.RefusedError("--seqs has more numbers than --max.")
    started = clock()
    deadline = started + deadline_s
    data = read_list(list_url, listing_id, fetcher, deadline)
    tasks = _tasks(data, size, limit, seqs)
    air = work / "air"
    results = fetch_photos._run_tasks(tasks, air, False, fetcher, clock, deadline, workers)
    done = sum(1 for r in results if r == "done")
    folder = sc.listing_dir(air, listing_id)
    out: dict = {
        "listing_id": listing_id,
        "size": size,
        "filter_passes": bool(data.get("filter_passes")),
        "photos_in_list": len(data["photos"]),
        "requested": len(tasks),
        "done": done,
        "failed": len(results) - done,
        "files": [],
        "sheets": [],
        "elapsed_s": 0.0,
    }
    for task, result in zip(tasks, results, strict=True):
        if result == "done":
            stem = sc.photo_stem(task.seq, task.photo_key)
            out["files"].extend(str(p) for p in sorted((folder / "photos" / size).glob(stem + ".*")))
    if size == "medium" and out["files"]:
        try:
            sheets = contact_sheet.build_for_listing(folder, skip=0)
            out["sheets"] = [str(folder / "sheets" / s["file"]) for s in sheets["sheets"]]
        except Exception as exc:  # noqa: BLE001 - the single photos are still usable
            out["sheet_error"] = type(exc).__name__
    share = out["failed"] / len(tasks) if tasks else 0.0
    out["photo_error"] = share > MAX_FAILURE_SHARE
    out["elapsed_s"] = round(clock() - started, 1)
    sc.write_json(folder / f"done_{size}.json", out)
    return (3 if out["photo_error"] else 0), out


def _parse_seqs(text: str | None) -> set[int] | None:
    if not text:
        return None
    seqs = set()
    for part in text.split(","):
        if not part.isdigit() or int(part) > 999:
            raise sc.RefusedError("--seqs must be numbers from 0 to 999, separated by commas.")
        seqs.add(int(part))
    return seqs


def main(
    argv: list[str] | None = None,
    fetcher: sc.Fetcher = sc.http_get,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    parser = argparse.ArgumentParser(description="Download the photos of one AiR run listing.")
    parser.add_argument("--work", default="work")
    parser.add_argument("--list-url", required=True, help="photo_list_url of get_air_research_run.")
    parser.add_argument("--listing", type=int, required=True)
    parser.add_argument("--size", choices=("medium", "large"), default="medium")
    parser.add_argument("--max", type=int, default=DEFAULT_MAX)
    parser.add_argument("--seqs", help="The seq numbers to download, for example 3,7.")
    parser.add_argument("--list-only", action="store_true", help="Print the seq and room tag of each photo.")
    args = parser.parse_args(argv)
    try:
        if args.list_only:
            print(json.dumps(photo_index(args.list_url, args.listing, fetcher), indent=2))
            return 0
        code, data = fetch(
            Path(args.work),
            args.list_url,
            args.listing,
            size=args.size,
            limit=args.max,
            seqs=_parse_seqs(args.seqs),
            fetcher=fetcher,
            clock=clock,
        )
    except sc.RefusedError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    except (sc.DownloadError, ValueError) as exc:
        print(f"REFUSED: The photo list download failed ({type(exc).__name__}).", file=sys.stderr)
        return 2
    print(json.dumps(data, indent=2))
    if code == 3:
        print("PHOTO ERROR: More than 20 percent of the photos failed.", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
