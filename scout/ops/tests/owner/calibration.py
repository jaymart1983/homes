"""Owner test kit P0-09: meter calibration (PLAN.md section 14.1) and GitHub Actions minutes.

The script sends no request.

Commands:
  meters      Read the meter sheet. Give tokens per meter percent for Fable and for Opus.
  ci-minutes  Read the JSON of "gh run view --json jobs" for each run. Give the minutes and a projection.

Runbook: docs/rebuild/runbooks/tests/p0-09-gate.md
"""

from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime
from pathlib import Path

from kit_common import CHECK, INFO, PASS, KitError, Report, as_float, emit, read_csv, read_json

METER_COLUMNS = (
    "label",
    "kind",
    "fable_before",
    "fable_after",
    "all_before",
    "all_after",
    "fable_tokens",
    "opus_tokens",
)
KINDS = {"fable_package", "opus_package", "phase"}
RESERVE_PERCENT = 30.0


def meters(sheet_csv: Path) -> Report:
    rows = read_csv(sheet_csv, list(METER_COLUMNS))
    rep = Report("P0-09 calibration: tokens for each meter percent")
    kinds_seen = set()
    for r in rows:
        if r["kind"] not in KINDS:
            raise KitError(f"kind must be one of {', '.join(sorted(KINDS))}.")
        kinds_seen.add(r["kind"])
        d_fable = as_float(r["fable_after"], "fable_after") - as_float(r["fable_before"], "fable_before")
        d_all = as_float(r["all_after"], "all_after") - as_float(r["all_before"], "all_before")
        f_tok = as_float(r["fable_tokens"] or "0", "fable_tokens")
        o_tok = as_float(r["opus_tokens"] or "0", "opus_tokens")
        label = f"{r['label']} ({r['kind']})"
        if d_all <= 0:
            rep.add(
                label,
                CHECK,
                f"meter change {d_all}",
                "The all-models meter did not move. Use a larger package.",
            )
            continue
        parts = [f"all-models +{d_all:g} %", f"Fable +{d_fable:g} %"]
        if r["kind"] == "fable_package" and d_fable > 0:
            parts.append(f"Fable tokens per Fable percent {f_tok / d_fable:,.0f}")
            parts.append(f"Fable tokens per all-models percent {f_tok / d_all:,.0f}")
        if r["kind"] == "opus_package":
            parts.append(f"Opus tokens per all-models percent {o_tok / d_all:,.0f}")
        if r["kind"] == "phase":
            parts.append(f"all tokens per all-models percent {(f_tok + o_tok) / d_all:,.0f}")
        rep.add(label, PASS, ", ".join(parts))
    for need in ("fable_package", "opus_package"):
        if need not in kinds_seen:
            rep.add(f"Row {need}", CHECK, "missing", "Record one Fable package and one Opus package.")
    last = rows[-1] if rows else None
    if last:
        headroom = 100.0 - as_float(last["all_after"], "all_after")
        verdict = PASS if headroom >= RESERVE_PERCENT else CHECK
        rep.add(
            "All-models meter after the last row", verdict, f"{100 - headroom:g} % used", "Keep 30 % free."
        )
    rep.notes.append("Replace assumptions A1 and A2 of PLAN.md 14.1 with these values.")
    return rep


def _minutes(job: dict) -> int:
    start, end = job.get("startedAt"), job.get("completedAt")
    if not start or not end:
        return 0
    t0 = datetime.fromisoformat(start.replace("Z", "+00:00"))
    t1 = datetime.fromisoformat(end.replace("Z", "+00:00"))
    # GitHub rounds each job up to the next whole minute.
    return max(1, math.ceil((t1 - t0).total_seconds() / 60)) if t1 > t0 else 0


def ci_minutes(files: list[Path], done: int, total: int, monthly_limit: int | None) -> Report:
    if done <= 0 or total < done:
        raise KitError("Give --packages-done more than 0 and --packages-total not less than it.")
    rep = Report("P0-09 GitHub Actions minutes")
    sum_min = 0
    for f in files:
        doc = read_json(f)
        runs = doc if isinstance(doc, list) else [doc]
        for run in runs:
            jobs = run.get("jobs") or []
            minutes = sum(_minutes(j) for j in jobs)
            sum_min += minutes
            rep.add(f"run {run.get('databaseId', f.name)}", INFO, f"{minutes} min, {len(jobs)} jobs")
    projection = sum_min / done * total
    rep.add("Minutes so far", PASS, sum_min)
    rep.add("Projection for the full build", PASS, f"{projection:,.0f} min ({done} of {total} packages)")
    if monthly_limit:
        verdict = PASS if sum_min <= monthly_limit else CHECK
        rep.add("Monthly plan limit", verdict, f"{sum_min} of {monthly_limit} min used")
    rep.notes.append("Private repositories bill each job. Public repositories do not.")
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("meters")
    m.add_argument("sheet_csv", type=Path)
    m.add_argument("--out", type=Path)
    c = sub.add_parser("ci-minutes")
    c.add_argument("run_json", type=Path, nargs="+")
    c.add_argument("--packages-done", type=int, required=True)
    c.add_argument("--packages-total", type=int, required=True)
    c.add_argument("--monthly-limit", type=int)
    c.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "meters":
            return emit(meters(args.sheet_csv), args.out)
        rep = ci_minutes(args.run_json, args.packages_done, args.packages_total, args.monthly_limit)
        return emit(rep, args.out)
    except KitError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
