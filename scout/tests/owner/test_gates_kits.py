"""Tests for the AI-12, CH-11, E-13, P0-09 and M-GATE kits. Synthetic files only. No network request."""

from __future__ import annotations

import csv
import json
from datetime import date
from email.message import EmailMessage
from pathlib import Path

import area_intel_eval as ai
import calibration as cal
import capture_check as cap
import chat_gates_eval as cg
import mail_checks as mc
import pytest
from kit_common import CHECK, FAIL, INFO, PASS, KitError, parse_headers

# Documentation addresses (RFC 5737). No real address is in a test.
HOME_IP = "203.0.113.7"


def _by_item(rep):
    return {r.item: r for r in rep.results}


def _csv(path: Path, header: list[str], rows: list[list]) -> Path:
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return path


# ------------------------------------------------------------------------------------- common


def test_parse_headers_uses_last_block():
    info = parse_headers("HTTP/1.1 301 Moved\r\nlocation: x\r\n\r\nHTTP/2 200\r\nX-Credits-Remaining: 42\r\n")
    assert info["status"] == 200
    assert info["headers"]["x-credits-remaining"] == "42"
    with pytest.raises(KitError):
        parse_headers("no status")


# -------------------------------------------------------------------------------------- T-A1


def test_ta1_route_decisions(tmp_path):
    rows = []
    for _ in range(6):
        rows.append(["2026-12-01T10:00:00-07", "maps.slc.gov", "200", "ok"])
    rows.append(["2026-12-01T10:00:00-07", "gis.achdidaho.org", "429", "http_error"])
    rows += [["2026-12-02T10:00:00-07", "swidrdc.org", "500", "http_error"]] * 2
    rows.append(["2026-12-02T10:00:00-07", "example.org", "200", "ok"])
    path = _csv(tmp_path / "ledger.csv", ["at", "host", "status_code", "outcome"], rows)
    rep = ai.ta1(path, reports=10, days=2)
    items = _by_item(rep)
    assert items["maps.slc.gov"].verdict == PASS
    assert items["gis.achdidaho.org"].verdict == FAIL
    assert "7 days" in items["gis.achdidaho.org"].decision
    assert items["swidrdc.org"].verdict == CHECK
    assert items["example.org limit"].verdict == CHECK
    assert items["Reports and days"].verdict == PASS


def test_ta1_daily_limit(tmp_path):
    rows = [["2026-12-01T10:00:00-07", "adacountyassessor.org", "200", "ok"]] * 6
    path = _csv(tmp_path / "ledger.csv", ["at", "host", "status_code", "outcome"], rows)
    assert _by_item(ai.ta1(path, 10, 2))["adacountyassessor.org limit"].verdict == FAIL


# -------------------------------------------------------------------------------------- T-O1


def _to1(tmp_path, slc_closed: int, boise_closed: int) -> Path:
    rows = []
    for region, closed in (("salt_lake_county", slc_closed), ("boise_area", boise_closed)):
        for i in range(30):
            rows.append([region, i, "closed" if i < closed else "open"])
    return _csv(tmp_path / "to1.csv", ["region", "place_id", "check_result"], rows)


def test_to1_rates_and_decisions(tmp_path):
    rep = ai.to1(_to1(tmp_path, 3, 4), round_no=1)
    items = _by_item(rep)
    assert items["salt_lake_county false-open rate"].verdict == PASS  # 10 % is not more than 10 %
    assert items["boise_area false-open rate"].verdict == FAIL
    assert "Foursquare" in items["boise_area false-open rate"].decision
    rep2 = ai.to1(_to1(tmp_path, 0, 4), round_no=2)
    assert "low confidence" in _by_item(rep2)["boise_area false-open rate"].decision


def test_to1_bad_value(tmp_path):
    path = _csv(tmp_path / "to1.csv", ["region", "place_id", "check_result"], [["boise_area", 1, "maybe"]])
    with pytest.raises(KitError):
        ai.to1(path, 1)


# -------------------------------------------------------------------------------------- T-C1


def test_tc1_density_seed():
    areas = ["9th and 9th", "Sugar House", "downtown SLC", "Fort Union", "Lehi Main Street", "Hyde Park"]
    rep, seed = ai.tc1("suggested", 4, "density", 3.5, None, "exclude", areas)
    assert rep.verdict == PASS
    assert seed["min_units_acre"] == 3.5
    assert seed["min_res_units"] is None


def test_tc1_checks():
    rep, _ = ai.tc1("your_rule", 2, "density", 25, None, "include", ["a"])
    items = _by_item(rep)
    assert items["Minimum place count"].verdict == FAIL
    assert items["Homes per acre"].verdict == FAIL
    assert items["Areas judged"].verdict == CHECK
    with pytest.raises(KitError):
        ai.tc1("other", 3, "count", None, 1, "include", [])


# --------------------------------------------------------------------------------------- CH-11


def test_gs1():
    assert cg.gs1(True, 0, False, False, 100).verdict == PASS
    rep = cg.gs1(True, 10, True, False, 100)
    assert rep.verdict == FAIL
    assert any("Haiku fallback" in n for n in rep.notes)


def test_gs2_speed_and_projection(tmp_path):
    rows = [["2027-01-05T10:00:00Z", "chat", "1.00", "9000"]] * 3 + [
        ["2027-01-06T10:00:00Z", "chat_summary", "0.50", ""]
    ]
    rows.append(["2027-01-04T10:00:00Z", "chat", "99", "1000"])  # before the cycle
    path = _csv(tmp_path / "u.csv", ["created_at", "feature", "cost_usd", "first_token_ms"], rows)
    rep = cg.gs2(path, date(2027, 1, 5), 30, date(2027, 1, 11), route_b=False)
    items = _by_item(rep)
    assert items["Median first_token_ms"].verdict == PASS
    assert items["Cycle projection"].verdict == PASS  # 3.50 / 7 * 30 = 15
    rep_b = cg.gs2(path, date(2027, 1, 5), 30, date(2027, 1, 5), route_b=True)
    assert _by_item(rep_b)["Cycle projection"].verdict == FAIL  # 3.50 * 30 = 105 > 20


def _sheet(tmp_path, runs: dict[tuple[str, str], list[str]]) -> Path:
    rows = []
    for (client, prompt), values in runs.items():
        for n, v in enumerate(values, 1):
            d = "y" if prompt in {"3", "8"} else "na"
            rows.append([client, prompt, n, v, d, "y"])
    return _csv(tmp_path / "s.csv", ["client", "prompt", "run", "a", "d", "c"], rows)


def test_score_pass_fail_and_incomplete(tmp_path):
    runs = {
        ("claude-android", "1"): ["y", "y", "y", "y", "n"],
        ("claude-android", "3"): ["y"] * 5,
        ("gemini-iphone", "1"): ["y", "y", "y", "n", "n"],
        ("gemini-web", "1"): ["y"] * 3,
    }
    rep = cg.score(_sheet(tmp_path, runs), ["a", "d"], "T-MCP-B")
    items = _by_item(rep)
    assert items["claude-android"].verdict == PASS
    assert items["gemini-iphone"].verdict == FAIL
    assert items["gemini-web"].verdict == CHECK
    assert items["claude-android c"].verdict == INFO


def test_score_bad_value(tmp_path):
    path = _csv(tmp_path / "s.csv", ["client", "prompt", "run", "a"], [["x", "1", "1", "maybe"]])
    with pytest.raises(KitError):
        cg.score(path, ["a"], "t")


def test_gs5(tmp_path):
    rows = []
    for q in range(20):
        rows.append([q, "owner", "yes"])
        rows.append([q, "wife", "yes" if q < 16 else "no"])
    rep = cg.gs5(_csv(tmp_path / "r.csv", ["question", "rater", "acceptable"], rows))
    assert _by_item(rep)["Acceptable to both persons"].verdict == PASS
    rows[-3] = [18, "wife", "no"]
    rows[1] = [0, "wife", "no"]
    rep = cg.gs5(_csv(tmp_path / "r.csv", ["question", "rater", "acceptable"], rows))
    assert _by_item(rep)["Acceptable to both persons"].verdict == FAIL


# ---------------------------------------------------------------------------------------- E-13


SUMMARY = """# Capture summary for /mnt/x
# Bridges and subnets:
#   br-abc 172.20.0.0/16

## br-abc
dns   region1.v2.argotunnel.com                         12
dns   redfin.realtyapi.io                                 4
out   198.51.100.10 port 7844                          500
out   198.51.100.11 port 443                            40  CHECK
out   198.51.100.12 port 53                             10
reply 198.51.100.10 port 7844                          480
"""


def test_capture_phase0_flags_443_and_unknown_name():
    rep = cap.check(SUMMARY, 0, [])
    items = _by_item(rep)
    assert items["out 198.51.100.11 port 443"].verdict == CHECK
    assert items["dns redfin.realtyapi.io"].verdict == CHECK
    assert rep.verdict == CHECK


def test_capture_phase1_passes():
    rep = cap.check(SUMMARY, 1, [])
    assert rep.verdict == PASS


def test_capture_portal_name_fails():
    rep = cap.check(SUMMARY + "dns   ssl.cdn-redfin.com   2\n", 3, [])
    assert _by_item(rep)["dns ssl.cdn-redfin.com"].verdict == FAIL
    assert rep.verdict == FAIL


def test_capture_extra_host_and_wildcard():
    text = "dns   feeds.example.org  3\ndns   abc.r2.cloudflarestorage.com  1\nout 198.51.100.1 port 465 2\n"
    assert cap.check(text, 3, ["feeds.example.org"]).verdict == CHECK  # R2 and 465 come in phase 4
    assert cap.check(text, 4, ["feeds.example.org"]).verdict == PASS


def test_capture_empty_summary():
    with pytest.raises(KitError):
        cap.check("# nothing\n", 0, [])


# --------------------------------------------------------------------------------------- P0-09


def test_meters(tmp_path):
    rows = [
        ["P0-03", "fable_package", 10, 14, 40, 42, 2_000_000, 0],
        ["P0-04", "opus_package", 14, 14, 42, 43, 0, 500_000],
        ["phase 0", "phase", 10, 20, 40, 60, 4_000_000, 2_000_000],
    ]
    rep = cal.meters(_csv(tmp_path / "m.csv", list(cal.METER_COLUMNS), rows))
    items = _by_item(rep)
    assert "Fable tokens per Fable percent 500,000" in items["P0-03 (fable_package)"].value
    assert "Opus tokens per all-models percent 500,000" in items["P0-04 (opus_package)"].value
    assert items["All-models meter after the last row"].verdict == PASS


def test_meters_needs_both_packages(tmp_path):
    rows = [["x", "phase", 0, 1, 0, 0, 1, 1]]
    rep = cal.meters(_csv(tmp_path / "m.csv", list(cal.METER_COLUMNS), rows))
    items = _by_item(rep)
    assert items["x (phase)"].verdict == CHECK
    assert items["Row fable_package"].verdict == CHECK


def test_ci_minutes(tmp_path):
    run = {
        "databaseId": 1,
        "jobs": [
            {"startedAt": "2026-11-14T10:00:00Z", "completedAt": "2026-11-14T10:02:01Z"},
            {"startedAt": "2026-11-14T10:00:00Z", "completedAt": "2026-11-14T10:00:30Z"},
            {"startedAt": "2026-11-14T10:00:00Z", "completedAt": None},
        ],
    }
    path = tmp_path / "run.json"
    path.write_text(json.dumps(run))
    rep = cal.ci_minutes([path], done=2, total=10, monthly_limit=3)
    items = _by_item(rep)
    assert items["Minutes so far"].value == "4"
    assert items["Projection for the full build"].value.startswith("20 min")
    assert items["Monthly plan limit"].verdict == CHECK
    with pytest.raises(KitError):
        cal.ci_minutes([path], done=0, total=1, monthly_limit=None)


# -------------------------------------------------------------------------------------- M-GATE


def _eml(received: list[str], auth: str) -> bytes:
    msg = EmailMessage()
    for r in received:
        msg["Received"] = r
    msg["Authentication-Results"] = auth
    msg["From"] = "test@scoutguide.net"
    msg.set_content("test")
    return bytes(msg)


GOOD_AUTH = (
    "mx.google.com; dkim=pass header.i=@scoutguide.net header.s=cf; spf=pass; "
    "dmarc=pass (p=NONE) header.from=scoutguide.net"
)


def test_headers_pass_and_ip_not_printed():
    raw = _eml(["from smtp.mx.cloudflare.net ([198.51.100.20]) by mx.google.com"], GOOD_AUTH)
    rep = mc.check_headers(raw, HOME_IP)
    assert rep.verdict == PASS
    assert HOME_IP not in rep.markdown()


def test_headers_home_ip_and_failed_dkim():
    raw = _eml([f"from mail.scoutguide.net ([{HOME_IP}]) by relay"], "mx.google.com; dkim=fail; dmarc=fail")
    rep = mc.check_headers(raw, HOME_IP)
    items = _by_item(rep)
    assert items["Home IP in Received headers"].verdict == FAIL
    assert items["DKIM d=scoutguide.net"].verdict == FAIL
    assert items["DMARC"].verdict == FAIL
    assert HOME_IP not in rep.markdown()


def test_headers_similar_ip_is_not_a_match():
    raw = _eml(["from x ([203.0.113.70]) by y"], GOOD_AUTH)
    assert _by_item(mc.check_headers(raw, HOME_IP))["Home IP in Received headers"].verdict == PASS


def test_headers_bad_ip():
    with pytest.raises(KitError):
        mc.check_headers(_eml(["x"], GOOD_AUTH), "not-an-ip")


def test_hashes(tmp_path):
    sent, got = tmp_path / "sent", tmp_path / "got"
    sent.mkdir()
    got.mkdir()
    for name, data in (("a.bin", b"1"), ("b.bin", b"2"), ("c.bin", b"3")):
        (sent / name).write_bytes(data)
    (got / "a.bin").write_bytes(b"1")
    (got / "b.bin").write_bytes(b"X")
    items = _by_item(mc.compare_hashes(sent, got))
    assert items["Lost files"].value == "c.bin"
    assert items["Damaged files"].value == "b.bin"
    assert items["Lost files"].verdict == FAIL
