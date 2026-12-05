"""Tests for the L0b kit (photo_t6_eval.py) and the PC-10 kit (property_eval.py). Synthetic files only."""

from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path

import photo_t6_eval as t6
import property_eval as pe
import pytest
import realtyapi_eval as ev
from kit_common import CHECK, FAIL, INFO, PASS, KitError

# Synthetic photo paths. No test opens a URL.
FAKE_PHOTO = "https://ssl.cdn-redfin.com/photo/999/islphoto/000/genIslnoResize.TEST{n}_0_0.jpg"


def _by_item(rep):
    return {r.item: r for r in rep.results}


# -------------------------------------------------------------------------------------------- T6


def test_t6_pass_with_old_url_loss():
    lines = ["current 200 image/jpeg"] * 5 + ["old 200 image/jpeg"] * 14 + ["old 404 text/plain"] * 6
    rep = t6.evaluate("\n".join(lines))
    items = _by_item(rep)
    assert items["Current URLs"].verdict == PASS
    assert items["Current URLs"].decision == "Image proxy route."
    assert items["Old URLs"].verdict == INFO
    assert rep.verdict == PASS


def test_t6_current_failure_stops():
    lines = ["current 200 image/jpeg"] * 4 + ["current 403 text/html"] + ["old 200 image/jpeg"] * 20
    rep = t6.evaluate("\n".join(lines))
    assert _by_item(rep)["Current URLs"].verdict == FAIL
    assert "Stop" in _by_item(rep)["Current URLs"].decision


def test_t6_wrong_counts_need_a_person():
    rep = t6.evaluate("current 200 image/jpeg\nold 200 image/jpeg\n")
    items = _by_item(rep)
    assert items["Current URLs tested"].verdict == CHECK
    assert items["Old URLs tested"].verdict == CHECK


def test_t6_200_with_html_is_not_an_image():
    rep = t6.evaluate("\n".join(["current 200 text/html"] * 5 + ["old 200 image/jpeg"] * 20))
    assert _by_item(rep)["Current URLs"].verdict == FAIL


def test_t6_bad_line():
    with pytest.raises(KitError):
        t6.evaluate("new 200 image/jpeg")


def test_t6_pick_current(tmp_path):
    rows = [
        {"homeData": {"propertyId": str(n), "photoUrls": {"mediumRes": [FAKE_PHOTO.format(n=n)]}}}
        for n in (3, 1, 2)
    ]
    rows.append({"homeData": {"propertyId": "9", "photoUrls": {"mediumRes": ["https://example.org/x.jpg"]}}})
    (tmp_path / "lehi_p1.json").write_text(json.dumps({"searchResults": rows}))
    urls = t6.pick_current(tmp_path, 3)
    assert urls == [FAKE_PHOTO.format(n=n) for n in (1, 2, 3)]
    with pytest.raises(KitError):
        t6.pick_current(tmp_path, 4)


# ------------------------------------------------------------------------------------ PC-10 T1


def test_normalize_apn():
    assert pe.normalize_apn("07-25-301-003-0000") == "07253010030000"
    assert pe.normalize_apn("r0044300030") == "R0044300030"
    assert pe.normalize_apn(" 42:123.1420 ") == "421231420"


def test_point_query_url_has_no_owner_field_and_states_insr():
    url = pe.point_query_url("ada", -116.2, 43.6)
    assert "inSR=4326" in url
    assert "returnGeometry=false" in url
    assert "OWNER" not in url.upper()
    assert url.startswith("https://services2.arcgis.com/dgGjZc6xAH5m5JyP/")


def _inside(slug: str) -> tuple[float, float]:
    ring = max(ev.outer_rings(ev.area_geometry(slug)), key=ev.ring_area)
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    for i in range(1, 30):
        for j in range(1, 30):
            p = (min(xs) + (max(xs) - min(xs)) * i / 30, min(ys) + (max(ys) - min(ys)) * j / 30)
            if ev.ring_contains(ring, p):
                return p
    raise AssertionError("no inside point")


def test_apn_points_reads_gzip_details(tmp_path):
    lon, lat = _inside("ut-lehi")
    rows = [
        {
            "homeData": {
                "propertyId": pid,
                "addressInfo": {"centroid": {"centroid": {"latitude": lat, "longitude": lon}}},
            }
        }
        for pid in ("11", "12", "13")
    ]
    rows.append(
        {
            "homeData": {
                "propertyId": "14",
                "addressInfo": {"centroid": {"centroid": {"latitude": 43.6, "longitude": -116.2}}},
            }
        }
    )
    (tmp_path / "lehi_p1.json").write_text(json.dumps({"searchResults": rows}))
    (tmp_path / "detail").mkdir()
    apn = {"belowTheFold": {"publicRecordsInfo": {"basicInfo": {"apn": "421231420"}}}}
    (tmp_path / "detail" / "11.json.gz").write_bytes(gzip.compress(json.dumps({"details": apn}).encode()))
    (tmp_path / "detail" / "12.json").write_text(json.dumps({"details": {}}))  # no APN
    (tmp_path / "detail" / "14.json").write_text(json.dumps({"details": apn}))  # outside Lehi
    out = pe.apn_points(tmp_path, "lehi", 3)
    assert [r["property_id"] for r in out] == ["11"]
    assert out[0]["apn_raw"] == "421231420"
    assert out[0]["layer_file"] == "t1-lehi-11.json"


def _pairs(tmp_path: Path, rows: list[dict], layers: dict[str, object]) -> Path:
    path = tmp_path / "pairs.csv"
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["county", "property_id", "apn_raw", "layer_file"])
        w.writeheader()
        w.writerows(rows)
    for name, doc in layers.items():
        (tmp_path / name).write_text(json.dumps(doc))
    return path


def test_apn_compare_match_and_mismatch(tmp_path):
    rows = [
        {"county": "ada", "property_id": "1", "apn_raw": "r0044300030", "layer_file": "a.json"},
        {"county": "lehi", "property_id": "2", "apn_raw": "42-123-1420", "layer_file": "b.json"},
    ]
    layers = {
        "a.json": {"features": [{"attributes": {"PARCEL": "R0044300030 "}}]},
        "b.json": {"features": [{"attributes": {"PARCEL_ID": "584210001"}}]},
    }
    rep = pe.apn_compare(_pairs(tmp_path, rows, layers))
    items = _by_item(rep)
    assert items["ada 1"].verdict == PASS
    assert items["Decision ada"].decision == "Use the APN query for this county."
    assert items["lehi 2"].verdict == INFO
    assert "format map" in items["Decision lehi"].decision


def test_apn_compare_error_object_and_no_parcel(tmp_path):
    rows = [
        {"county": "ada", "property_id": "1", "apn_raw": "R1", "layer_file": "a.json"},
        {"county": "lehi", "property_id": "2", "apn_raw": "2", "layer_file": "b.json"},
    ]
    layers = {"a.json": {"error": {"code": 400}}, "b.json": {"features": []}}
    rep = pe.apn_compare(_pairs(tmp_path, rows, layers))
    items = _by_item(rep)
    assert items["ada 1"].verdict == FAIL
    assert items["lehi 2"].verdict == CHECK


# ------------------------------------------------------------------------------------ PC-10 T2


def _shovels_csv(tmp_path: Path, rows: list[tuple]) -> Path:
    path = tmp_path / "shovels.csv"
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["area", "group", "permit_found", "issue_date", "description", "credits"])
        w.writerows(rows)
    return path


def test_shovels_rules(tmp_path):
    rows = [("slco", "new", "yes", "yes", "yes", 3)] * 4 + [("slco", "new", "no", "no", "no", 1)]
    rows += [("ada", "new", "yes", "yes", "no", 2)] * 5
    rows += [("lehi", "new", "yes", "yes", "yes", 2)] * 3
    rows += [("slco", "random", "yes", "yes", "yes", 2), ("slco", "random", "no", "no", "no", 1)]
    rep = pe.shovels(_shovels_csv(tmp_path, rows), first_query_credits=3)
    items = _by_item(rep)
    assert items["slco result"].decision.startswith("pass")
    assert items["ada result"].decision.startswith("fail")
    assert items["lehi result"].decision.startswith("not tested")
    assert items["slco random hit rate"].value.startswith("1 of 2")
    assert items["Credit projection"].verdict == PASS


def test_shovels_projection_over_limit(tmp_path):
    rep = pe.shovels(_shovels_csv(tmp_path, [("slco", "new", "no", "no", "no", 20)]), first_query_credits=20)
    assert _by_item(rep)["Credit projection"].verdict == FAIL


# ------------------------------------------------------------------------------------ PC-10 T3


def test_tax_district(tmp_path):
    path = tmp_path / "rates.csv"
    path.write_text("tax_area,rate\n045,0.0101\n12-A,0.0099\n")
    assert "directly" in _by_item(pe.tax_district("045", path, "tax_area", "rate"))["Code match"].decision
    assert "normalization" in _by_item(pe.tax_district("45", path, "tax_area", "rate"))["Code match"].decision
    assert (
        "normalization" in _by_item(pe.tax_district("12A ", path, "tax_area", "rate"))["Code match"].decision
    )
    assert (
        "not available" in _by_item(pe.tax_district("999", path, "tax_area", "rate"))["Code match"].decision
    )


def test_tax_district_missing_column(tmp_path):
    path = tmp_path / "rates.csv"
    path.write_text("code,value\n1,2\n")
    with pytest.raises(KitError):
        pe.tax_district("1", path, "tax_area", "rate")
