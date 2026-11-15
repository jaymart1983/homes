#!/usr/bin/env python3
"""Download the listing photos of the run and build the contact sheets (design sections 4.3 and 6.3).

Usage:
  python3 tools/fetch_photos.py --work work [--p-b]
  python3 tools/fetch_photos.py --work work --size large --keys <listing_id>:<key>,<key> [--keys ...]
  python3 tools/fetch_photos.py --work work --size medium --keys <listing_id>:<key>,<key> [--keys ...]

Run it in the foreground with the Bash timeout 600000. The script stops itself after 9 minutes.

Rules:
- The script downloads only from img.scoutguide.net. With --p-b and photo path P-B in run.json, it
  downloads from ssl.cdn-redfin.com instead. It refuses each other host. It does not follow a redirect.
- 4 parallel requests. 20-second timeout for each request.
- Run mode (no --keys): medium photos of each listing, 60 or fewer for a candidate run and 100 or fewer
  for a favorite run. Then contact sheets. At the end it writes work/done.json with the counts.
  A photo that was not downloaded counts as a failure.
- Keys mode (--keys): only the named photos. 10 medium or 6 large photos or fewer for each listing.
  At the end it writes work/keys_<size>_done.json.

Exit codes: 0 = done, 2 = refused input, 3 = photo error (more than 20 percent of the photos of the
first 5 listings failed). The script prints counts and file paths only.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import contact_sheet
import scout_common as sc

RUN_CAP = {"candidate_screen": 60, "favorite_research": 100}
SHEET_SKIP = {"candidate_screen": 0, "favorite_research": 40}
KEYS_CAP = {"medium": 10, "large": 6}
FIRST_LISTINGS = 5
MAX_FAILURE_SHARE = 0.20


@dataclass
class Task:
    listing_id: int
    seq: int
    photo_key: str
    url: str
    size: str


def _load_run(work: Path) -> dict:
    path = work / "run.json"
    if not path.is_file():
        raise sc.RefusedError("work/run.json does not exist. Run fetch_manifest.py first.")
    run = sc.read_json(path)
    if not isinstance(run, dict) or run.get("contract_version") != sc.CONTRACT_VERSION:
        raise sc.RefusedError("work/run.json is not valid.")
    return run


def _photo_urls(work: Path, listing_id: int) -> list[dict]:
    data = sc.read_json(sc.listing_dir(work, listing_id) / "photo_urls.json")
    if not isinstance(data, list):
        raise sc.RefusedError("photo_urls.json is not a list.")
    return data


def _download(
    task: Task,
    work: Path,
    p_b: bool,
    fetcher: sc.Fetcher,
    clock: Callable[[], float],
    deadline: float,
) -> str:
    """Download one photo. Give 'done', 'refused', 'deadline' or 'failed'."""
    if clock() >= deadline:
        return "deadline"
    try:
        url = sc.check_photo_url(task.url, p_b=p_b)
        sc.check_fetch_host(url, p_b=p_b)
        stem = sc.photo_stem(task.seq, task.photo_key)
    except sc.RefusedError:
        return "refused"
    folder = sc.listing_dir(work, task.listing_id) / "photos" / task.size
    if any(p.suffix in sc.IMAGE_TYPES.values() for p in folder.glob(stem + ".*")):
        # An earlier call downloaded this photo. Send no new request.
        return "done"
    try:
        resp = fetcher(url, sc.REQUEST_TIMEOUT_S, sc.MAX_PHOTO_BYTES, deadline)
    except sc.DownloadError:
        return "failed"
    except Exception:  # noqa: BLE001 - one bad photo must not stop the run
        return "failed"
    if resp.status != 200:
        return "failed"
    ext = sc.image_extension(resp.content_type, resp.body)
    if ext is None:
        return "failed"
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"{stem}{ext}.part"
    tmp.write_bytes(resp.body)
    tmp.replace(folder / f"{stem}{ext}")
    return "done"


def _run_tasks(
    tasks: list[Task],
    work: Path,
    p_b: bool,
    fetcher: sc.Fetcher,
    clock: Callable[[], float],
    deadline: float,
    workers: int,
) -> list[str]:
    if not tasks:
        return []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda t: _download(t, work, p_b, fetcher, clock, deadline), tasks))


def _counts(tasks: list[Task], results: list[str], listing_ids: list[int]) -> dict[str, dict]:
    counts = {
        str(lid): {"requested": 0, "done": 0, "failed": 0, "refused": 0, "not_attempted": 0} for lid in listing_ids
    }
    for task, result in zip(tasks, results, strict=True):
        entry = counts[str(task.listing_id)]
        entry["requested"] += 1
        if result == "done":
            entry["done"] += 1
            continue
        entry["failed"] += 1
        if result == "refused":
            entry["refused"] += 1
        elif result == "deadline":
            entry["not_attempted"] += 1
    return counts


def _check_p_b(run: dict, p_b: bool) -> None:
    if p_b and run.get("photo_path") != "P-B":
        raise sc.RefusedError("The --p-b flag needs photo_path P-B in work/run.json.")
    if not p_b and run.get("photo_path") == "P-B":
        raise sc.RefusedError("The run uses photo path P-B. Run the script again with --p-b.")


def run_mode(
    work: Path,
    p_b: bool = False,
    fetcher: sc.Fetcher = sc.http_get,
    clock: Callable[[], float] = time.monotonic,
    deadline_s: float = sc.PHOTO_DEADLINE_S,
    workers: int = sc.DOWNLOAD_WORKERS,
) -> tuple[int, dict]:
    """Download the medium photos of each listing and build the sheets. Give (exit code, done data)."""
    started = clock()
    deadline = started + deadline_s
    run = _load_run(work)
    _check_p_b(run, p_b)
    kind = run["kind"]
    listing_ids = [int(x) for x in run["listing_ids"]]
    tasks: list[Task] = []
    in_manifest: dict[int, int] = {}
    for lid in listing_ids:
        photos = _photo_urls(work, lid)
        in_manifest[lid] = len(photos)
        if run["photo_path"] == "P-C":
            continue
        for photo in photos[: RUN_CAP[kind]]:
            tasks.append(Task(lid, photo["seq"], photo["photo_key"], photo["medium_url"], "medium"))
    results = _run_tasks(tasks, work, p_b, fetcher, clock, deadline, workers)
    counts = _counts(tasks, results, listing_ids)
    for lid in listing_ids:
        counts[str(lid)]["photos_in_manifest"] = in_manifest[lid]
        folder = sc.listing_dir(work, lid)
        try:
            sheets = contact_sheet.build_for_listing(folder, skip=SHEET_SKIP[kind])
            counts[str(lid)]["sheets"] = [str(folder / "sheets" / s["file"]) for s in sheets["sheets"]]
            counts[str(lid)]["cap_message"] = sheets["cap_message"]
        except Exception as exc:  # noqa: BLE001 - record the sheet error, the screener can use text
            counts[str(lid)]["sheets"] = []
            counts[str(lid)]["sheet_error"] = type(exc).__name__
    first = [counts[str(lid)] for lid in listing_ids[:FIRST_LISTINGS]]
    requested = sum(c["requested"] for c in first)
    failed = sum(c["failed"] for c in first)
    share = failed / requested if requested else 0.0
    photo_error = share > MAX_FAILURE_SHARE
    totals = {
        k: sum(c[k] for c in counts.values()) for k in ("requested", "done", "failed", "refused", "not_attempted")
    }
    done = {
        "kind": kind,
        "photo_path": run["photo_path"],
        "elapsed_s": round(clock() - started, 1),
        "deadline_s": deadline_s,
        "stopped_at_deadline": any(r == "deadline" for r in results),
        "failure_share_first_5": round(share, 3),
        "photo_error": photo_error,
        "totals": totals,
        "listings": counts,
    }
    sc.write_json(work / "done.json", done)
    return (3 if photo_error else 0), done


def _parse_keys(values: list[str]) -> dict[int, list[str]]:
    wanted: dict[int, list[str]] = {}
    for value in values:
        lid_text, sep, keys_text = value.partition(":")
        if not sep or not lid_text.isdigit():
            raise sc.RefusedError("Use --keys <listing_id>:<key>,<key>.")
        keys = [k for k in keys_text.split(",") if k]
        for key in keys:
            if not sc.PHOTO_KEY_RE.match(key):
                raise sc.RefusedError("A photo key does not have the form <mlsId>_<n>_<version>.")
        wanted.setdefault(int(lid_text), [])
        wanted[int(lid_text)].extend(k for k in keys if k not in wanted[int(lid_text)])
    return wanted


def keys_mode(
    work: Path,
    size: str,
    key_args: list[str],
    p_b: bool = False,
    fetcher: sc.Fetcher = sc.http_get,
    clock: Callable[[], float] = time.monotonic,
    deadline_s: float = sc.PHOTO_DEADLINE_S,
    workers: int = sc.DOWNLOAD_WORKERS,
) -> tuple[int, dict]:
    """Download only the named photos in one size. Give (exit code, result data)."""
    started = clock()
    deadline = started + deadline_s
    run = _load_run(work)
    _check_p_b(run, p_b)
    if run["photo_path"] == "P-C":
        raise sc.RefusedError("The run uses photo path P-C. It has no photos.")
    wanted = _parse_keys(key_args)
    tasks: list[Task] = []
    unknown: dict[str, list[str]] = {}
    for lid, keys in wanted.items():
        if lid not in run["listing_ids"]:
            raise sc.RefusedError(f"Listing {lid} is not a listing of this run.")
        if len(keys) > KEYS_CAP[size]:
            raise sc.RefusedError(f"Use {KEYS_CAP[size]} {size} photos or fewer for each listing.")
        by_key = {p["photo_key"]: p for p in _photo_urls(work, lid)}
        for key in keys:
            photo = by_key.get(key)
            if photo is None:
                unknown.setdefault(str(lid), []).append(key)
                continue
            tasks.append(Task(lid, photo["seq"], key, photo[f"{size}_url"], size))
    results = _run_tasks(tasks, work, p_b, fetcher, clock, deadline, workers)
    counts = _counts(tasks, results, list(wanted))
    files: dict[str, list[str]] = {}
    for task, result in zip(tasks, results, strict=True):
        if result == "done":
            folder = sc.listing_dir(work, task.listing_id) / "photos" / size
            stem = sc.photo_stem(task.seq, task.photo_key)
            files.setdefault(str(task.listing_id), []).extend(str(p) for p in sorted(folder.glob(stem + ".*")))
    data = {
        "size": size,
        "elapsed_s": round(clock() - started, 1),
        "stopped_at_deadline": any(r == "deadline" for r in results),
        "listings": counts,
        "unknown_keys": unknown,
        "files": files,
    }
    sc.write_json(work / f"keys_{size}_done.json", data)
    return 0, data


def main(
    argv: list[str] | None = None,
    fetcher: sc.Fetcher = sc.http_get,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    parser = argparse.ArgumentParser(description="Download the run photos from img.scoutguide.net.")
    parser.add_argument("--work", default="work")
    parser.add_argument("--p-b", action="store_true", help="Photo path P-B. Needs photo_path P-B in run.json.")
    parser.add_argument("--size", choices=("medium", "large"), default="medium")
    parser.add_argument("--keys", action="append", default=[], help="<listing_id>:<key>,<key>")
    args = parser.parse_args(argv)
    work = Path(args.work)
    try:
        if args.keys:
            code, data = keys_mode(work, args.size, args.keys, p_b=args.p_b, fetcher=fetcher, clock=clock)
            print(json.dumps({"listings": data["listings"], "files": data["files"]}, indent=2))
            return code
        if args.size != "medium":
            raise sc.RefusedError("The run mode downloads medium photos only. Use --keys for large photos.")
        code, done = run_mode(work, p_b=args.p_b, fetcher=fetcher, clock=clock)
    except sc.RefusedError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({k: done[k] for k in ("totals", "photo_error", "stopped_at_deadline")}, indent=2))
    print(f"Wrote {work / 'done.json'}")
    if code == 3:
        print("PHOTO ERROR: More than 20 percent of the photos of the first 5 listings failed.", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
