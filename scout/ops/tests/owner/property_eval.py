"""Owner test kit PC-10: property tests T1, T2 and T3 (subsystem-property-context.md 4.4 and 5.3).

The script sends no request. The runbook gives the curl commands for the free county GIS hosts.

Commands:
  apn-points   T1. Read the stored RealtyAPI detail files (0 credits). Pick listings in one area that
               have an APN. Write a CSV with the APN, the point and the county parcel query URL.
  apn-compare  T1. Compare each listing APN with the parcel ID that the county layer returned.
  shovels      T2. Apply the Shovels pass rule to the record CSV of the owner.
  tax-district T3. Find a Lehi TAX_DISTRICT code in the Utah tax-area rate file.

Runbook: docs/rebuild/runbooks/tests/pc10-property-t1-t3.md
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from kit_common import (
    CHECK,
    FAIL,
    INFO,
    PASS,
    KitError,
    Report,
    as_bool,
    as_int,
    dig,
    emit,
    pct,
    read_csv,
    read_json,
)
from realtyapi_eval import area_geometry, outer_rings, ring_contains

APN_PATH = "belowTheFold.publicRecordsInfo.basicInfo.apn"

# County parcel layers (subsystem-property-context.md 5.1). Point query, no owner field.
LAYERS: dict[str, dict[str, Any]] = {
    "lehi": {
        "area": "ut-lehi",
        "url": "https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah_LIR/FeatureServer/0/query",
        "id_field": "PARCEL_ID",
        "out_fields": "PARCEL_ID,TAX_DISTRICT",
    },
    "ada": {
        "area": "id-ada-county",
        "url": "https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5/query",
        "id_field": "PARCEL",
        "out_fields": "PARCEL,PROPUNIT,CODEAREA",
    },
}
OWNER_FIELD_RE = re.compile(r"(?i)owner|own_|care_|applicant|contact|phone|e_?mail|mgr")

SHOVELS_CREDIT_LIMIT = 400
SHOVELS_QUERIES = 30
SHOVELS_PASS_MIN = 4
SHOVELS_GROUP = 5


def normalize_apn(raw: str) -> str:
    """Normalize an APN: upper case, letters and digits only (subsystem-property-context.md 5.3)."""
    return re.sub(r"[^A-Z0-9]", "", str(raw).upper())


def point_query_url(county: str, lon: float, lat: float) -> str:
    layer = LAYERS[county]
    if OWNER_FIELD_RE.search(layer["out_fields"]):
        raise KitError("The out fields contain an owner field. Remove it.")
    params = {
        "geometry": f"{lon:.7f},{lat:.7f}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": layer["out_fields"],
        "returnGeometry": "false",
        "f": "json",
    }
    return f"{layer['url']}?{urlencode(params)}"


def _detail_apn(path: Path) -> str | None:
    doc = read_json(path)
    for root in (dig(doc, "details"), dig(doc, "data.details"), doc):
        value = dig(root, APN_PATH)
        if isinstance(value, str | int) and str(value).strip():
            return str(value).strip()
    return None


def apn_points(folder: Path, county: str, count: int) -> list[dict[str, str]]:
    """Return rows for the first listings (by propertyId) in the county area with a stored APN."""
    if county not in LAYERS:
        raise KitError("The county must be lehi or ada.")
    rings = outer_rings(area_geometry(LAYERS[county]["area"]))
    points: dict[str, tuple[float, float]] = {}
    for page in sorted(folder.glob("*_p[0-9]*.json")):
        for row in read_json(page).get("searchResults") or []:
            home = (row or {}).get("homeData") or {}
            lat = dig(home, "addressInfo.centroid.centroid.latitude")
            lon = dig(home, "addressInfo.centroid.centroid.longitude")
            pid = home.get("propertyId")
            if pid and isinstance(lat, int | float) and isinstance(lon, int | float):
                p = (float(lon), float(lat))
                if any(ring_contains(r, p) for r in rings):
                    points[str(pid)] = p
    detail_dir = folder / "detail"
    out: list[dict[str, str]] = []
    for pid in sorted(points):
        path = next(
            (p for p in (detail_dir / f"{pid}.json.gz", detail_dir / f"{pid}.json") if p.is_file()), None
        )
        if path is None:
            continue
        apn = _detail_apn(path)
        if not apn:
            continue
        lon, lat = points[pid]
        out.append(
            {
                "county": county,
                "property_id": pid,
                "apn_raw": apn,
                "lon": f"{lon:.7f}",
                "lat": f"{lat:.7f}",
                "query_url": point_query_url(county, lon, lat),
                "layer_file": f"t1-{county}-{pid}.json",
            }
        )
        if len(out) >= count:
            break
    if not out:
        raise KitError(f"No stored detail file with an APN was found for {county}.")
    return out


def apn_compare(pairs_csv: Path) -> Report:
    rows = read_csv(pairs_csv, ["county", "property_id", "apn_raw", "layer_file"])
    rep = Report("PC-10 T1: APN format check")
    by_county: dict[str, list[bool]] = defaultdict(list)
    for row in rows:
        county = row["county"]
        if county not in LAYERS:
            raise KitError(f"Unknown county {county!r} in {pairs_csv.name}.")
        doc = read_json(pairs_csv.parent / row["layer_file"])
        item = f"{county} {row['property_id']}"
        if isinstance(doc, dict) and doc.get("error"):
            rep.add(item, FAIL, "error object", "The layer returned an error. Send the query again later.")
            continue
        feats = doc.get("features") or [] if isinstance(doc, dict) else []
        ids = [normalize_apn((f.get("attributes") or {}).get(LAYERS[county]["id_field"], "")) for f in feats]
        ids = [i for i in ids if i]
        want = normalize_apn(row["apn_raw"])
        if not ids:
            rep.add(item, CHECK, "no parcel at the point", "Try the next listing.")
            continue
        match = want in ids
        by_county[county].append(match)
        value = f"listing {want}, layer {', '.join(ids)}"
        if match:
            rep.add(item, PASS, value, "Keys match after normalization.")
        else:
            hint = (
                "Same digits without leading zeros."
                if want.lstrip("0") in {i.lstrip("0") for i in ids}
                else ""
            )
            rep.add(item, INFO, value, f"Keys differ. {hint}".strip())
    for county in sorted(LAYERS):
        results = by_county.get(county)
        if not results:
            rep.add(f"Decision {county}", CHECK, "no compared listing", "Test at least one listing.")
        elif all(results):
            rep.add(f"Decision {county}", PASS, f"{len(results)} match", "Use the APN query for this county.")
        else:
            rep.add(
                f"Decision {county}",
                PASS,
                f"{results.count(True)} of {len(results)} match",
                "Write a format map in PC-2, or use the point query only.",
            )
    return rep


def shovels(record_csv: Path, first_query_credits: int | None) -> Report:
    cols = ["area", "group", "permit_found", "issue_date", "description", "credits"]
    rows = read_csv(record_csv, cols)
    rep = Report("PC-10 T2: Shovels free plan")
    total = sum(as_int(r["credits"] or "0", "credits") for r in rows)
    if first_query_credits is not None:
        projected = first_query_credits * SHOVELS_QUERIES
        verdict = PASS if projected <= SHOVELS_CREDIT_LIMIT else FAIL
        rep.add(
            "Credit projection",
            verdict,
            f"{first_query_credits} x {SHOVELS_QUERIES} = {projected}",
            "Continue." if verdict == PASS else "Stop after the first query. Record 'not tested'.",
        )
    rep.add(
        "Credits used", PASS if total <= SHOVELS_CREDIT_LIMIT else FAIL, f"{total} of {SHOVELS_CREDIT_LIMIT}"
    )
    areas = sorted({r["area"] for r in rows})
    for area in areas:
        new = [r for r in rows if r["area"] == area and r["group"] == "new"]
        rnd = [r for r in rows if r["area"] == area and r["group"] == "random"]
        good = sum(
            1
            for r in new
            if as_bool(r["permit_found"], "permit_found")
            and as_bool(r["issue_date"], "issue_date")
            and as_bool(r["description"], "description")
        )
        hits = sum(1 for r in rnd if as_bool(r["permit_found"], "permit_found"))
        rep.add(f"{area} random hit rate", INFO, f"{hits} of {len(rnd)} ({pct(hits, len(rnd))})")
        if len(new) < SHOVELS_GROUP:
            rep.add(f"{area} result", PASS, f"{len(new)} new houses", "not tested (fewer than 5 new houses)")
        elif good >= SHOVELS_PASS_MIN:
            rep.add(
                f"{area} result", PASS, f"{good} of {len(new)}", "pass: enable Shovels for this area only"
            )
        else:
            rep.add(
                f"{area} result",
                PASS,
                f"{good} of {len(new)}",
                "fail: portal links only, no new test for 6 months",
            )
    rep.notes.append("Never upgrade to a paid Shovels plan.")
    return rep


def _code_forms(code: str) -> set[str]:
    base = re.sub(r"\s+", "", code).upper()
    return {base, base.lstrip("0") or "0", base.replace("-", "")}


def tax_district(code: str, rates_csv: Path, code_column: str, rate_column: str) -> Report:
    rows = read_csv(rates_csv, [code_column, rate_column])
    rep = Report("PC-10 T3: Lehi tax district code")
    exact = [r for r in rows if r[code_column] == code]
    forms = _code_forms(code)
    normal = [r for r in rows if _code_forms(r[code_column]) & forms]
    if exact:
        rep.add(
            "Code match", PASS, f"{code} -> rate {exact[0][rate_column]}", "Codes match. Use them directly."
        )
    elif normal:
        rep.add(
            "Code match",
            PASS,
            f"{code} -> {normal[0][code_column]} rate {normal[0][rate_column]}",
            "Codes match after normalization. Write the format map in PC-11.",
        )
    else:
        rep.add(
            "Code match",
            PASS,
            f"{code} not found",
            "Write a format map in PC-11, or show 'rate not available'.",
        )
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    ap = sub.add_parser("apn-points")
    ap.add_argument("folder", type=Path, help="Folder with the search pages and detail/<propertyId>.json.gz")
    ap.add_argument("--county", choices=sorted(LAYERS), required=True)
    ap.add_argument("--count", type=int, default=3)
    ap.add_argument("--csv-out", type=Path, required=True)
    ac = sub.add_parser("apn-compare")
    ac.add_argument("pairs_csv", type=Path)
    ac.add_argument("--out", type=Path)
    sh = sub.add_parser("shovels")
    sh.add_argument("record_csv", type=Path)
    sh.add_argument("--first-query-credits", type=int)
    sh.add_argument("--out", type=Path)
    td = sub.add_parser("tax-district")
    td.add_argument("--code", required=True)
    td.add_argument("--rates", type=Path, required=True)
    td.add_argument("--code-column", default="tax_area")
    td.add_argument("--rate-column", default="rate")
    td.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "apn-points":
            rows = apn_points(args.folder, args.county, args.count)
            mode = "a" if args.csv_out.exists() else "w"
            with args.csv_out.open(mode, newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
                if mode == "w":
                    writer.writeheader()
                writer.writerows(rows)
            print(f"Wrote {len(rows)} rows for {args.county} to {args.csv_out}.")
            return 0
        if args.command == "apn-compare":
            return emit(apn_compare(args.pairs_csv), args.out)
        if args.command == "shovels":
            return emit(shovels(args.record_csv, args.first_query_credits), args.out)
        return emit(tax_district(args.code, args.rates, args.code_column, args.rate_column), args.out)
    except KitError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
