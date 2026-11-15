"""Owner test kit L0a: RealtyAPI tests T1 to T5 (subsystem-listings.md section 5.6).

The script sends no request. It reads the files that the runbook commands saved and applies the
decision rules of section 5.6. It prints counts and decisions only. It prints no listing value.

Commands:
  t1       Apply the T1 rules to the values that the owner read on the RealtyAPI dashboard.
  polygon  Write the Lehi polygon (or another area polygon) for the T4 request. No request.
  probe    Evaluate the saved responses of T2, T3, T4 and T5.

Runbook: docs/rebuild/runbooks/tests/l0a-realtyapi-t1-t5.md
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from kit_common import CHECK, FAIL, INFO, PASS, KitError, Report, dig, emit, parse_headers, read_json

SCOUT_DIR = Path(__file__).resolve().parents[3]
AREA_FILES = (
    SCOUT_DIR / "data/areas/utah-municipalities.geojson",
    SCOUT_DIR / "data/areas/utah-counties.geojson",
    SCOUT_DIR / "data/areas/idaho-ada-county.geojson",
    SCOUT_DIR / "data/areas/idaho-ada-cities.geojson",
)
PLAN_FILE = SCOUT_DIR / "data/search_parts/realtyapi-redfin.json"

# Design values of subsystem-listings.md sections 5.5 and 5.6.
STEADY_CREDITS = 3700
PRO_FEE_USD = 49.0
CODE_CEILING_USD = 50.0
PRO_CREDIT_CAP = 19000
MAX_TEST_CREDITS = 10  # For all of L0a and L0b.
LEHI_FILTERED_COUNT = 558  # Lehi rows of the location search on 2026-11-14 (realtyapi-test.md).
ROW_LIMIT = 1000
EDGE_TOLERANCE_M = 100.0

# Request order of the probe. Each request uses the remaining credits of the request before it.
PROBE_ORDER = ("t5", "t2", "t3", "t4-lehi", "t4-slco")

Point = tuple[float, float]  # (longitude, latitude)


# --------------------------------------------------------------------------------------------- T1


def eval_t1(overage: str, topup: str, stored_card: str, credit_price: float, min_purchase: float) -> Report:
    """Apply the T1 rules. Each switch is "off", "on" or "cannot" (cannot be turned off).

    The stored card also accepts "removable" (Paddle permits removal after each purchase).
    """
    for name, value in (("overage", overage), ("topup", topup)):
        if value not in {"off", "on", "cannot"}:
            raise KitError(f"The value of --{name} must be off, on or cannot.")
    if stored_card not in {"off", "on", "cannot", "removable"}:
        raise KitError("The value of --stored-card must be off, on, cannot or removable.")
    if credit_price <= 0:
        raise KitError("The credit price must be more than 0.")

    rep = Report("L0a T1: RealtyAPI dashboard")
    rep.add("T1 (a) overage on a credit balance", INFO, overage)
    rep.add("T1 (b) automatic top-up", INFO, topup)
    rep.add("T1 (c) stored card in Paddle", INFO, stored_card)
    vendor_stop = overage == "off" and topup == "off" and stored_card in {"off", "removable"}
    if vendor_stop:
        rep.add("Vendor-side stop", PASS, "yes", "The zero balance is a vendor-side stop.")
    else:
        rep.add(
            "Vendor-side stop",
            CHECK,
            "no",
            "The app counter is the only guard. Set monthly_cap_usd at or below the purchased balance. "
            "Remove the stored card if possible.",
        )
    steady_usd = STEADY_CREDITS * credit_price
    if steady_usd < PRO_FEE_USD and min_purchase <= 50:
        cap = math.floor(CODE_CEILING_USD / credit_price)
        rep.add(
            "Billing method",
            PASS,
            f"{STEADY_CREDITS} x {credit_price} = {steady_usd:.2f} USD",
            f"Prepaid credits. Monthly credit cap floor(50 / {credit_price}) = {cap}.",
        )
    else:
        rep.add(
            "Billing method",
            PASS,
            f"{STEADY_CREDITS} x {credit_price} = {steady_usd:.2f} USD, minimum purchase {min_purchase} USD",
            f"PRO. Credit cap {PRO_CREDIT_CAP}, so no overage occurs. Cancel near the end of a cycle only.",
        )
    rep.notes.append(
        "Owner decision of 2026-11-14: a paid RealtyAPI plan is active (20,000 credits each month). "
        "Compare the billing result with that plan before you change jobs.provider."
    )
    return rep


# ---------------------------------------------------------------------------------------- polygon


def area_geometry(slug: str) -> dict[str, Any]:
    """Return the GeoJSON geometry of one area slug from scout/data/areas."""
    for path in AREA_FILES:
        if not path.is_file():
            continue
        for feat in read_json(path).get("features", []):
            if (feat.get("properties") or {}).get("slug") == slug:
                return feat["geometry"]
    raise KitError(f"No area with the slug {slug!r} in scout/data/areas.")


def outer_rings(geometry: dict[str, Any]) -> list[list[Point]]:
    kind = geometry.get("type")
    if kind not in ("Polygon", "MultiPolygon"):
        raise KitError("The area geometry must be a Polygon or a MultiPolygon.")
    polys = geometry["coordinates"] if kind == "MultiPolygon" else [geometry["coordinates"]]
    return [[(float(x), float(y)) for x, y, *_ in rings[0]] for rings in polys]


def ring_area(ring: list[Point]) -> float:
    return (
        abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True))) / 2
    )


def thin_ring(ring: list[Point], max_points: int) -> list[Point]:
    """Keep each n-th vertex so that the ring has max_points vertices or fewer. The ring stays closed."""
    if max_points < 4:
        raise KitError("The polygon needs 4 points or more.")
    open_ring = ring[:-1] if ring[0] == ring[-1] else ring[:]
    step = max(1, math.ceil(len(open_ring) / (max_points - 1)))
    kept = open_ring[::step]
    return [*kept, kept[0]]


def ring_contains(ring: list[Point], p: Point) -> bool:
    """Return True if the point is inside the ring (even-odd rule)."""
    x, y = p
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def distance_to_ring_m(ring: list[Point], p: Point) -> float:
    """Return the approximate distance in meters from the point to the nearest ring edge."""
    lat0 = math.radians(p[1])
    kx, ky = 111_320.0 * math.cos(lat0), 110_540.0

    def xy(q: Point) -> tuple[float, float]:
        return ((q[0] - p[0]) * kx, (q[1] - p[1]) * ky)

    best = math.inf
    for a, b in zip(ring, ring[1:], strict=False):
        ax, ay = xy(a)
        bx, by = xy(b)
        dx, dy = bx - ax, by - ay
        seg = dx * dx + dy * dy
        t = 0.0 if seg == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg))
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def make_polygon(slug: str, max_points: int, order: str, tile: str | None = None) -> dict[str, Any]:
    """Return the request polygon of an area, or the rectangle of one search tile of the plan file."""
    if tile:
        x0, y0, x1, y1 = _slco_bbox(tile)
        ring = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
        slug = tile
    else:
        rings = outer_rings(area_geometry(slug))
        ring = thin_ring(max(rings, key=ring_area), max_points)
    pairs = ring if order == "lonlat" else [(y, x) for x, y in ring]
    return {
        "area": slug,
        "order": order,
        "ring_lonlat": [list(p) for p in ring],
        "text": ",".join(f"{a:.6f} {b:.6f}" for a, b in pairs),
    }


# ------------------------------------------------------------------------------------------ probe


def _rows(doc: Any) -> list[dict[str, Any]]:
    rows = doc.get("searchResults") if isinstance(doc, dict) else None
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise KitError("searchResults is not a list.")
    return [r.get("homeData") or {} for r in rows if isinstance(r, dict)]


def _point(home: dict[str, Any]) -> Point | None:
    lat = dig(home, "addressInfo.centroid.centroid.latitude")
    lon = dig(home, "addressInfo.centroid.centroid.longitude")
    if isinstance(lat, int | float) and isinstance(lon, int | float):
        return (float(lon), float(lat))
    return None


def _remaining(folder: Path, name: str) -> tuple[int, int | None]:
    path = folder / f"{name}.headers"
    if not path.is_file():
        raise KitError(f"The file {path.name} does not exist. Save the headers with curl -D.")
    info = parse_headers(path.read_text(encoding="utf-8", errors="replace"))
    value = info["headers"].get("x-credits-remaining")
    return info["status"], (int(value) if value and value.strip().isdigit() else None)


def _slco_bbox(label: str) -> list[float]:
    """Return the bbox of one polygon part of the search part plan file."""
    for part in read_json(PLAN_FILE).get("parts", []):
        if part.get("label") == label and part.get("bbox"):
            return [float(v) for v in part["bbox"]]
    raise KitError(f"The plan file has no polygon part {label!r}.")


def eval_probe(folder: Path, start_balance: int | None, slco_tile: str, l0b_credits: int) -> Report:
    rep = Report("L0a T2 to T5: RealtyAPI probe")
    statuses: dict[str, int] = {}
    used: dict[str, int | None] = {}
    prev = start_balance
    for name in PROBE_ORDER:
        status, rem = _remaining(folder, name)
        statuses[name] = status
        used[name] = None if prev is None or rem is None else prev - rem
        prev = rem if rem is not None else None

    def credit_text(name: str) -> str:
        return "not known" if used[name] is None else str(used[name])

    # T2: a request with a wrong parameter.
    if statuses["t2"] < 400:
        rep.add(
            "T2 status", CHECK, statuses["t2"], "The wrong parameter did not fail. Use another bad value."
        )
    else:
        rep.add("T2 status", INFO, statuses["t2"])
    if used["t2"] is None:
        rep.add("T2 credits", CHECK, credit_text("t2"), "Credit use not known. Record the dashboard balance.")
    elif used["t2"] > 0:
        rep.add("T2 credits", PASS, used["t2"], "A failed request costs a credit. Add 5 % to the forecast.")
    else:
        rep.add("T2 credits", PASS, 0, "A failed request costs no credit.")

    # T3: a search with zero results.
    t3_rows = _rows(read_json(folder / "t3.json"))
    if t3_rows:
        rep.add(
            "T3 rows", CHECK, len(t3_rows), "The search was not empty. Use a smaller ZIP or a higher price."
        )
    if used["t3"] is None:
        rep.add("T3 credits", CHECK, credit_text("t3"), "Credit use not known.")
    elif used["t3"] > 0:
        rep.add("T3 credits", PASS, used["t3"], "An empty result costs a credit. Add 5 % to the forecast.")
    else:
        rep.add("T3 credits", PASS, 0, "An empty result costs no credit.")

    # T4: Lehi polygon.
    poly = read_json(folder / "lehi-polygon.json")
    sent_ring = [(float(x), float(y)) for x, y in poly["ring_lonlat"]]
    full_rings = outer_rings(area_geometry(poly.get("area", "ut-lehi")))
    lehi_doc = read_json(folder / "t4-lehi.json")
    lehi_rows = _rows(lehi_doc)
    points = [p for p in (_point(h) for h in lehi_rows) if p is not None]
    outside = [p for p in points if not ring_contains(sent_ring, p)]
    far = [p for p in outside if distance_to_ring_m(sent_ring, p) > EDGE_TOLERANCE_M]
    in_city = sum(1 for p in points if any(ring_contains(r, p) for r in full_rings))
    t4_ok = statuses["t4-lehi"] == 200 and bool(lehi_rows)
    rep.add("T4 Lehi status", PASS if t4_ok else FAIL, f"{statuses['t4-lehi']}, {len(lehi_rows)} rows")
    if not t4_ok:
        polygon_ok = False
    elif not outside:
        polygon_ok = True
        rep.add("T4 Lehi rows outside the polygon", PASS, 0)
    elif not far:
        polygon_ok = True
        rep.add(
            "T4 Lehi rows outside the polygon",
            CHECK,
            len(outside),
            f"Each outside row is within {EDGE_TOLERANCE_M:.0f} m of the edge. A person decides.",
        )
    else:
        polygon_ok = False
        rep.add("T4 Lehi rows outside the polygon", FAIL, f"{len(outside)} ({len(far)} far from the edge)")
    diff = in_city - LEHI_FILTERED_COUNT
    rep.add(
        "T4 Lehi rows inside the city polygon",
        INFO,
        f"{in_city} (location search on 2026-11-14: {LEHI_FILTERED_COUNT}, difference {diff:+d})",
    )

    # T4: one Salt Lake County tile.
    bbox = _slco_bbox(slco_tile)
    slco_doc = read_json(folder / "t4-slco.json")
    slco_rows = _rows(slco_doc)
    next_page = slco_doc.get("nextPage") if isinstance(slco_doc, dict) else None
    in_box = [
        p
        for p in (_point(h) for h in slco_rows)
        if p is not None and bbox[0] <= p[0] <= bbox[2] and bbox[1] <= p[1] <= bbox[3]
    ]
    tile_ok = statuses["t4-slco"] == 200 and len(slco_rows) < ROW_LIMIT and next_page is False
    rep.add(
        f"T4 SLCo tile {slco_tile}",
        PASS if tile_ok else FAIL,
        f"{len(slco_rows)} rows, nextPage {next_page}, {len(in_box)} inside the tile box",
    )
    if polygon_ok and tile_ok:
        rep.add("T4 decision", PASS, "", "Use bypolygon tiles for all areas (section 5.1).")
    else:
        rep.add(
            "T4 decision",
            FAIL if not polygon_ok else CHECK,
            "",
            "Use bylocation parts (section 5.1, rule 4). "
            "Follow scout/ops/runbooks/search-parts.md section 3.",
        )

    # T5: Ada County sold search.
    t5_rows = _rows(read_json(folder / "t5.json"))
    priced = sum(1 for h in t5_rows if dig(h, "priceInfo.amount") not in (None, ""))
    if not t5_rows:
        rep.add("T5 sold prices", FAIL, "0 rows", "The sold search returned no row. Check the parameters.")
    elif priced >= 0.9 * len(t5_rows):
        rep.add(
            "T5 sold prices", PASS, f"{priced} of {len(t5_rows)}", "Add the weekly Ada County sold search."
        )
    elif priced <= 0.1 * len(t5_rows):
        rep.add("T5 sold prices", PASS, f"{priced} of {len(t5_rows)}", "Record 'no sold prices'.")
    else:
        rep.add("T5 sold prices", CHECK, f"{priced} of {len(t5_rows)}", "Partial prices. The owner decides.")

    known = [v for v in used.values() if v is not None]
    total = sum(known) + l0b_credits
    if len(known) == len(used):
        verdict = PASS if total <= MAX_TEST_CREDITS else FAIL
        rep.add("Credits for L0a and L0b", verdict, f"{total} of {MAX_TEST_CREDITS}")
    else:
        rep.add("Credits for L0a and L0b", CHECK, f"{total} or more", "Read the dashboard for the total.")
    rep.notes.append("Credits are counted from x-credits-remaining in the saved headers, in the probe order.")
    return rep


# ------------------------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    t1 = sub.add_parser("t1", help="Apply the T1 rules.")
    t1.add_argument("--overage", required=True)
    t1.add_argument("--topup", required=True)
    t1.add_argument("--stored-card", required=True)
    t1.add_argument("--credit-price", type=float, required=True, help="USD for one credit")
    t1.add_argument("--min-purchase", type=float, required=True, help="Minimum credit purchase in USD")
    t1.add_argument("--out", type=Path)
    pg = sub.add_parser("polygon", help="Write the area polygon for T4.")
    pg.add_argument("--area", default="ut-lehi")
    pg.add_argument("--max-points", type=int, default=60)
    pg.add_argument("--order", choices=("lonlat", "latlon"), default="lonlat")
    pg.add_argument("--tile", help="Write the rectangle of this search part label instead of an area")
    pg.add_argument("--out", type=Path, required=True)
    pg.add_argument("--text-out", type=Path, help="Also write the polygon text to this file")
    pr = sub.add_parser("probe", help="Evaluate the saved T2 to T5 responses.")
    pr.add_argument("folder", type=Path)
    pr.add_argument("--start-balance", type=int, help="Dashboard credit balance before the first request")
    pr.add_argument("--slco-tile", default="ut-salt-lake-county-t01")
    pr.add_argument("--l0b-credits", type=int, default=0)
    pr.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "t1":
            rep = eval_t1(args.overage, args.topup, args.stored_card, args.credit_price, args.min_purchase)
            return emit(rep, args.out)
        if args.command == "polygon":
            doc = make_polygon(args.area, args.max_points, args.order, args.tile)
            args.out.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
            if args.text_out:
                args.text_out.write_text(doc["text"] + "\n", encoding="utf-8")
            print(f"Wrote {args.out} with {len(doc['ring_lonlat'])} points ({args.order}).")
            print("Polygon text:")
            print(doc["text"])
            return 0
        rep = eval_probe(args.folder, args.start_balance, args.slco_tile, args.l0b_credits)
        return emit(rep, args.out)
    except KitError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
