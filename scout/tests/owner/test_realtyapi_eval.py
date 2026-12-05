"""Tests for the L0a kit (scout/ops/tests/owner/realtyapi_eval.py). Synthetic files only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import realtyapi_eval as ev
from kit_common import CHECK, FAIL, PASS, KitError

SARATOGA_POINT = (-111.90, 40.35)  # Saratoga Springs area, outside Lehi.
SLCO_POINT = (-112.0, 40.7)  # Inside tile ut-salt-lake-county-t01.


def _inside_points(ring: list[tuple[float, float]], n: int) -> list[tuple[float, float]]:
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    out = []
    steps = 40
    for i in range(1, steps):
        for j in range(1, steps):
            p = (min(xs) + (max(xs) - min(xs)) * i / steps, min(ys) + (max(ys) - min(ys)) * j / steps)
            if ev.ring_contains(ring, p):
                out.append(p)
                if len(out) == n:
                    return out
    raise AssertionError("No inside point found.")


def _page(points: list[tuple[float, float]], next_page: bool = False, prices: int | None = None) -> dict:
    rows = []
    for i, (lon, lat) in enumerate(points):
        home = {
            "propertyId": str(1000 + i),
            "addressInfo": {"centroid": {"centroid": {"latitude": lat, "longitude": lon}}},
        }
        if prices is not None and i < prices:
            home["priceInfo"] = {"amount": "400000"}
        rows.append({"homeData": home})
    return {"message": "ok", "nextPage": next_page, "resultCount": len(rows), "searchResults": rows}


def _headers(status: int, remaining: int | None) -> str:
    text = f"HTTP/2 {status}\r\ncontent-type: application/json\r\n"
    if remaining is not None:
        text += f"x-credits-remaining: {remaining}\r\n"
    return text + "\r\n"


def _write_probe(
    tmp: Path,
    *,
    lehi_points: list[tuple[float, float]],
    slco_rows: int = 10,
    slco_next: bool = False,
    t2_cost: int = 0,
    t5_prices: int = 50,
) -> Path:
    poly = ev.make_polygon("ut-lehi", 60, "lonlat")
    (tmp / "lehi-polygon.json").write_text(json.dumps(poly))
    remaining = {
        "t5": 99,
        "t2": 99 - t2_cost,
        "t3": 99 - t2_cost,
        "t4-lehi": 98 - t2_cost,
        "t4-slco": 97 - t2_cost,
    }
    status = {"t5": 200, "t2": 400, "t3": 200, "t4-lehi": 200, "t4-slco": 200}
    for name in ev.PROBE_ORDER:
        (tmp / f"{name}.headers").write_text(_headers(status[name], remaining[name]))
    (tmp / "t3.json").write_text(json.dumps(_page([])))
    (tmp / "t4-lehi.json").write_text(json.dumps(_page(lehi_points)))
    (tmp / "t4-slco.json").write_text(json.dumps(_page([SLCO_POINT] * slco_rows, next_page=slco_next)))
    (tmp / "t5.json").write_text(json.dumps(_page([SLCO_POINT] * 50, prices=t5_prices)))
    return tmp


def _by_item(rep) -> dict[str, object]:
    return {r.item: r for r in rep.results}


def test_t1_prepaid_credits_and_vendor_stop():
    rep = ev.eval_t1("off", "off", "removable", 0.005, 25)
    items = _by_item(rep)
    assert items["Vendor-side stop"].verdict == PASS
    assert "Prepaid credits" in items["Billing method"].decision
    assert "10000" in items["Billing method"].decision


def test_t1_pro_when_steady_state_costs_49_usd_or_more():
    rep = ev.eval_t1("cannot", "off", "on", 0.0135, 25)
    items = _by_item(rep)
    assert items["Vendor-side stop"].verdict == CHECK
    assert "PRO" in items["Billing method"].decision
    assert "19000" in items["Billing method"].decision


def test_t1_refuses_bad_switch_value():
    with pytest.raises(KitError):
        ev.eval_t1("maybe", "off", "off", 0.005, 25)


def test_polygon_is_closed_and_thinned():
    poly = ev.make_polygon("ut-lehi", 30, "latlon")
    ring = poly["ring_lonlat"]
    assert len(ring) <= 30
    assert ring[0] == ring[-1]
    first = poly["text"].split(",")[0].split()
    assert float(first[0]) == pytest.approx(ring[0][1], abs=1e-6)  # latitude first


def test_polygon_unknown_area():
    with pytest.raises(KitError):
        ev.make_polygon("ut-davis-county", 30, "lonlat")


def test_probe_pass_uses_bypolygon(tmp_path):
    ring = [tuple(p) for p in ev.make_polygon("ut-lehi", 60, "lonlat")["ring_lonlat"]]
    folder = _write_probe(tmp_path, lehi_points=_inside_points(ring, 20))
    rep = ev.eval_probe(folder, start_balance=100, slco_tile="ut-salt-lake-county-t01", l0b_credits=0)
    items = _by_item(rep)
    assert items["T4 Lehi rows outside the polygon"].verdict == PASS
    assert "bypolygon" in items["T4 decision"].decision
    assert items["T2 credits"].decision == "A failed request costs no credit."
    assert "weekly Ada County sold search" in items["T5 sold prices"].decision
    assert items["Credits for L0a and L0b"].verdict == PASS
    assert items["Credits for L0a and L0b"].value.startswith("3 ")


def test_probe_rows_far_outside_the_polygon_select_location_parts(tmp_path):
    ring = [tuple(p) for p in ev.make_polygon("ut-lehi", 60, "lonlat")["ring_lonlat"]]
    folder = _write_probe(tmp_path, lehi_points=[*_inside_points(ring, 5), SARATOGA_POINT])
    rep = ev.eval_probe(folder, start_balance=100, slco_tile="ut-salt-lake-county-t01", l0b_credits=0)
    items = _by_item(rep)
    assert items["T4 Lehi rows outside the polygon"].verdict == FAIL
    assert "bylocation" in items["T4 decision"].decision
    assert rep.verdict == FAIL


def test_probe_full_tile_fails_and_failed_request_cost_is_recorded(tmp_path):
    ring = [tuple(p) for p in ev.make_polygon("ut-lehi", 60, "lonlat")["ring_lonlat"]]
    folder = _write_probe(
        tmp_path, lehi_points=_inside_points(ring, 5), slco_next=True, t2_cost=1, t5_prices=0
    )
    rep = ev.eval_probe(folder, start_balance=100, slco_tile="ut-salt-lake-county-t01", l0b_credits=0)
    items = _by_item(rep)
    assert items["T4 SLCo tile ut-salt-lake-county-t01"].verdict == FAIL
    assert "Add 5 %" in items["T2 credits"].decision
    assert "no sold prices" in items["T5 sold prices"].decision


def test_probe_without_start_balance_needs_a_person(tmp_path):
    ring = [tuple(p) for p in ev.make_polygon("ut-lehi", 60, "lonlat")["ring_lonlat"]]
    folder = _write_probe(tmp_path, lehi_points=_inside_points(ring, 5))
    rep = ev.eval_probe(folder, start_balance=None, slco_tile="ut-salt-lake-county-t01", l0b_credits=0)
    assert _by_item(rep)["Credits for L0a and L0b"].verdict == CHECK


def test_probe_missing_header_file(tmp_path):
    with pytest.raises(KitError):
        ev.eval_probe(tmp_path, start_balance=100, slco_tile="ut-salt-lake-county-t01", l0b_credits=0)


def test_main_returns_exit_codes(tmp_path, capsys):
    out = tmp_path / "poly.json"
    assert ev.main(["polygon", "--out", str(out)]) == 0
    assert json.loads(out.read_text())["area"] == "ut-lehi"
    assert ev.main(["probe", str(tmp_path / "missing")]) == 2
    assert (
        ev.main(
            [
                "t1",
                "--overage",
                "off",
                "--topup",
                "off",
                "--stored-card",
                "off",
                "--credit-price",
                "0.005",
                "--min-purchase",
                "20",
            ]
        )
        == 0
    )
    assert "Overall: PASS" in capsys.readouterr().out


def test_polygon_of_a_tile(tmp_path):
    doc = ev.make_polygon("ut-lehi", 60, "lonlat", "ut-salt-lake-county-t01")
    assert doc["area"] == "ut-salt-lake-county-t01"
    assert len(doc["ring_lonlat"]) == 5
    text_out = tmp_path / "t.txt"
    assert (
        ev.main(
            [
                "polygon",
                "--tile",
                "ut-salt-lake-county-t01",
                "--out",
                str(tmp_path / "t.json"),
                "--text-out",
                str(text_out),
            ]
        )
        == 0
    )
    assert text_out.read_text().startswith("-112.260669 40.647362,")
    with pytest.raises(KitError):
        ev.make_polygon("ut-lehi", 60, "lonlat", "no-such-tile")
