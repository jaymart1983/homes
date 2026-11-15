"""Owner test kits AI-12a and AI-12b (subsystem-area-intel.md sections 8.4, 10, 11 and 12).

The script sends no request.

Commands:
  ta1  T-A1. Read the ledger export of the 10 test reports. Give a route decision for each host (8.4).
  to1  T-O1. Read the check sheet of the 60 "open" places. Give the false-open rate for each region.
  tc1  T-C1. Check the cluster values that the couple selected. Write the seed candidate as JSON.

Runbook: docs/rebuild/runbooks/tests/ai12-area-intel.md
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from kit_common import CHECK, FAIL, INFO, PASS, KitError, Report, as_int, emit, pct, read_csv

# Daily limits of each host (subsystem-area-intel.md 8.1, design values).
HOST_DAILY_LIMIT = {
    "apps.saltlakecounty.gov": 300,
    "maps.slc.gov": 100,
    "services1.arcgis.com": 300,
    "services.arcgis.com": 100,
    "services2.arcgis.com": 200,
    "services5.arcgis.com": 100,
    "services9.arcgis.com": 50,
    "gis2.southjordanutah.gov": 50,
    "gis.achdidaho.org": 100,
    "gisp.itd.idaho.gov": 50,
    "swidrdc.org": 50,
    "www.udottraffic.utah.gov": 50,
    "511.idaho.gov": 50,
    "adacountyassessor.org": 5,
}
REPORTS_PLANNED = 10
DAYS_PLANNED = 2
ERROR_OUTCOMES = {"http_error", "network_error", "timeout"}

FALSE_OPEN_LIMIT = 0.10
SAMPLE_PER_REGION = 30
REGIONS = ("salt_lake_county", "boise_area")

PRESETS = ("your_rule", "suggested")
RES_MODES = ("count", "density", "off")
TC1_AREAS = 6


def ta1(ledger_csv: Path, reports: int, days: int) -> Report:
    rows = read_csv(ledger_csv, ["at", "host", "status_code", "outcome"])
    rep = Report("AI-12a T-A1: area report hosts")
    rep.add(
        "Reports and days",
        PASS if reports >= REPORTS_PLANNED and days >= DAYS_PLANNED else CHECK,
        f"{reports} reports over {days} days",
        "" if reports >= REPORTS_PLANNED else "The test needs 2 reports in each of the 5 areas.",
    )
    by_host: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in rows:
        by_host[r["host"].lower()].append(r)
    for host in sorted(by_host):
        hr = by_host[host]
        blocked = [r for r in hr if r["status_code"] in {"403", "429"}]
        errors = [r for r in hr if r["outcome"] in ERROR_OUTCOMES and r["status_code"] not in {"403", "429"}]
        denied = [r for r in hr if r["outcome"] == "denied"]
        per_day = Counter(r["at"][:10] for r in hr)
        limit = HOST_DAILY_LIMIT.get(host)
        value = f"{len(hr)} requests, max {max(per_day.values())} on one day, {len(errors)} errors"
        if denied:
            rep.add(host, FAIL, value, "The egress client refused requests. Check the provider host list.")
        elif blocked:
            rep.add(
                host,
                FAIL,
                f"{value}, {len(blocked)} blocks",
                "Stop the test on this host. Pause the provider. Retry once after 7 days with one request. "
                "If it fails again, set its layers to off and show the agency link.",
            )
        elif len(errors) >= 2:
            rep.add(
                host,
                CHECK,
                value,
                "Retry these layers on the next day with backoff. If they fail again, set them to off. "
                "Record the reason in state_note.",
            )
        else:
            rep.add(host, PASS, value, "Keep the live route for this host.")
        if limit is None:
            rep.add(f"{host} limit", CHECK, "not in section 8.1", "Check the provider row of this host.")
        elif max(per_day.values()) > limit:
            rep.add(f"{host} limit", FAIL, f"over {limit} on one day")
    rep.notes.append("No result of this test starts a weekly or nightly import (section 8.4).")
    return rep


def to1(sheet_csv: Path, round_no: int) -> Report:
    rows = read_csv(sheet_csv, ["region", "place_id", "check_result"])
    rep = Report(f"AI-12b T-O1: open status, round {round_no}")
    for region in REGIONS:
        rr = [r for r in rows if r["region"] == region]
        results = Counter(r["check_result"].lower() for r in rr)
        unknown = set(results) - {"open", "closed", "unknown"}
        if unknown:
            raise KitError(f"check_result must be open, closed or unknown, not {sorted(unknown)}.")
        checked = results["open"] + results["closed"]
        if len(rr) < SAMPLE_PER_REGION:
            rep.add(f"{region} sample", CHECK, f"{len(rr)} places", f"Check {SAMPLE_PER_REGION} places.")
        if checked == 0:
            rep.add(f"{region} false-open rate", CHECK, "no checked place")
            continue
        rate = results["closed"] / checked
        value = f"{results['closed']} closed of {checked} checked ({pct(results['closed'], checked)})"
        if rate <= FALSE_OPEN_LIMIT:
            rep.add(f"{region} false-open rate", PASS, value, "Keep the current votes.")
        elif round_no == 1:
            rep.add(
                f"{region} false-open rate",
                FAIL,
                value,
                "Enable Foursquare as a third vote for this region (owner action 3.8 for Boise). "
                "Repeat the check.",
            )
        else:
            rep.add(
                f"{region} false-open rate",
                FAIL,
                value,
                "Show 'Open status: low confidence' for this region. 'Mark closed' stays the final check.",
            )
    rep.notes.append("Mark each closed place with 'Mark closed' in the app as well.")
    return rep


def tc1(
    preset: str,
    min_count: int,
    res_mode: str,
    min_units_acre: float | None,
    min_res_units: int | None,
    chains: str,
    areas: list[str],
) -> tuple[Report, dict]:
    rep = Report("AI-12b T-C1: cluster preset and values")
    if preset not in PRESETS:
        raise KitError(f"The preset must be one of {', '.join(PRESETS)}.")
    if res_mode not in RES_MODES:
        raise KitError(f"The homes mode must be one of {', '.join(RES_MODES)}.")
    if chains not in {"include", "exclude"}:
        raise KitError("chains must be include or exclude.")
    rep.add("Default preset", PASS, preset)
    rep.add("Minimum place count", PASS if min_count >= 3 else FAIL, min_count, "The owner rule starts at 3.")
    if res_mode == "density":
        ok = min_units_acre is not None and 0 <= min_units_acre <= 20
        rep.add("Homes per acre", PASS if ok else FAIL, min_units_acre, "The slider range is 0 to 20.")
    elif res_mode == "count":
        ok = min_res_units is not None and min_res_units >= 1
        rep.add("Minimum homes", PASS if ok else FAIL, min_res_units)
    else:
        rep.add("Homes test", INFO, "off")
    rep.add("Chains", INFO, chains)
    rep.add(
        "Areas judged",
        PASS if len(areas) >= TC1_AREAS else CHECK,
        f"{len(areas)}: {', '.join(areas)}",
        "" if len(areas) >= TC1_AREAS else f"Judge {TC1_AREAS} areas.",
    )
    seed = {
        "test": "T-C1",
        "default_preset": preset,
        "min_count": min_count,
        "res_mode": res_mode,
        "min_units_acre": min_units_acre if res_mode == "density" else None,
        "min_res_units": min_res_units if res_mode == "count" else None,
        "chains": chains,
        "areas_judged": areas,
    }
    return rep, seed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    a = sub.add_parser("ta1")
    a.add_argument("ledger_csv", type=Path)
    a.add_argument("--reports", type=int, required=True)
    a.add_argument("--days", type=int, required=True)
    a.add_argument("--out", type=Path)
    o = sub.add_parser("to1")
    o.add_argument("sheet_csv", type=Path)
    o.add_argument("--round", type=int, choices=(1, 2), default=1)
    o.add_argument("--out", type=Path)
    c = sub.add_parser("tc1")
    c.add_argument("--preset", required=True)
    c.add_argument("--min-count", type=int, required=True)
    c.add_argument("--res-mode", required=True)
    c.add_argument("--min-units-acre", type=float)
    c.add_argument("--min-res-units", type=int)
    c.add_argument("--chains", required=True)
    c.add_argument("--area", action="append", default=[], help="One area that the couple judged. Repeat it.")
    c.add_argument("--seed-out", type=Path, required=True)
    c.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "ta1":
            return emit(ta1(args.ledger_csv, args.reports, args.days), args.out)
        if args.command == "to1":
            return emit(to1(args.sheet_csv, args.round), args.out)
        rep, seed = tc1(
            args.preset,
            as_int(str(args.min_count), "min-count"),
            args.res_mode,
            args.min_units_acre,
            args.min_res_units,
            args.chains,
            args.area,
        )
        args.seed_out.write_text(json.dumps(seed, indent=1) + "\n", encoding="utf-8")
        return emit(rep, args.out)
    except KitError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
