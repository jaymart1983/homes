"""fetch_photos.py tests with a fake transport and a fake clock (AG-7 acceptance checks)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import MANIFEST_URL, FakeFetcher, make_manifest, photo_key

import fetch_manifest
import fetch_photos
import scout_common as sc


def prepare(work: Path, **kwargs) -> tuple[dict, FakeFetcher]:
    data = make_manifest(**kwargs)
    fake = FakeFetcher(data)
    fetch_manifest.fetch_manifest(MANIFEST_URL, work, fetcher=fake)
    fake.calls.clear()
    return data, fake


def done_json(work: Path) -> dict:
    return json.loads((work / "done.json").read_text(encoding="utf-8"))


def set_url(work: Path, listing_id: int, index: int, field: str, url: str) -> None:
    path = work / str(listing_id) / "photo_urls.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data[index][field] = url
    path.write_text(json.dumps(data), encoding="utf-8")


# ---------------------------------------------------------------------------
# Host rules
# ---------------------------------------------------------------------------

REFUSED_URLS = [
    "https://ssl.cdn-redfin.com/photo/48/islphoto/291/x.jpg",
    "https://photos.zillowstatic.com/fp/x.jpg",
    "https://ap.rdcpix.com/x.jpg",
    "https://evil.example/r/m/photo/48/x.jpg",
    "https://img.scoutguide.net.evil.example/r/m/photo/48/x.jpg",
    "https://evil.example/img.scoutguide.net/r/m/photo/48/x.jpg",
    "http://img.scoutguide.net/r/m/photo/48/x.jpg",
    "https://img.scoutguide.net:8443/r/m/photo/48/x.jpg",
    "https://user:pw@img.scoutguide.net/r/m/photo/48/x.jpg",
    "https://img.scoutguide.net/admin/status",
    "https://img.scoutguide.net/r/m/other/x.jpg",
    "https://app.scoutguide.net/r/m/photo/48/x.jpg",
    "ftp://img.scoutguide.net/r/m/photo/48/x.jpg",
    "https://img.scoutguide.net/r/m/photo/48/x y.jpg",
]


@pytest.mark.parametrize("url", REFUSED_URLS)
def test_check_photo_url_refuses_each_other_host(url: str) -> None:
    with pytest.raises(sc.RefusedError):
        sc.check_photo_url(url)


def test_check_photo_url_accepts_the_photo_worker() -> None:
    url = "https://img.scoutguide.net/r/m/photo/48/islphoto/291/2196291_0_4.jpg?a=1&e=1&s=x"
    assert sc.check_photo_url(url) == url
    assert sc.check_photo_url("https://IMG.SCOUTGUIDE.NET./r/l/photo/48/x.jpg")


def test_p_b_rewrites_to_the_source_host_only_with_the_flag() -> None:
    url = "https://img.scoutguide.net/r/l/photo/48/bigphoto/291/2196291_0_4.jpg?a=1&e=1&s=x"
    assert sc.check_photo_url(url, p_b=True) == "https://ssl.cdn-redfin.com/photo/48/bigphoto/291/2196291_0_4.jpg"
    with pytest.raises(sc.RefusedError):
        sc.check_fetch_host("https://ssl.cdn-redfin.com/photo/48/x.jpg")
    sc.check_fetch_host("https://ssl.cdn-redfin.com/photo/48/x.jpg", p_b=True)
    with pytest.raises(sc.RefusedError):
        sc.check_fetch_host("https://www.redfin.com/photo/48/x.jpg", p_b=True)
    with pytest.raises(sc.RefusedError):
        sc.check_photo_url("https://img.scoutguide.net/r/l/photo/48/../x.jpg", p_b=True)


def test_run_refuses_each_other_host_and_sends_no_request(work: Path) -> None:
    _, fake = prepare(work, listings=1, photos=len(REFUSED_URLS) + 1)
    for index, url in enumerate(REFUSED_URLS):
        set_url(work, 5001, index, "medium_url", url)
    code, done = fetch_photos.run_mode(work, fetcher=fake, workers=1)
    assert all(u.startswith("https://img.scoutguide.net/r/m/photo/") for u in fake.calls)
    assert len(fake.calls) == 1
    counts = done["listings"]["5001"]
    assert counts["refused"] == len(REFUSED_URLS)
    assert counts["done"] == 1
    assert code == 3  # more than 20 percent failed in the first 5 listings


def test_p_b_flag_downloads_from_the_source_host(work: Path) -> None:
    _, fake = prepare(work, listings=1, photos=2, photo_path="P-B")
    assert fetch_photos.main(["--work", str(work)], fetcher=fake) == 2
    assert fake.calls == []
    assert fetch_photos.main(["--work", str(work), "--p-b"], fetcher=fake) == 0
    assert fake.calls and all(u.startswith("https://ssl.cdn-redfin.com/photo/") for u in fake.calls)


def test_p_b_flag_needs_a_p_b_run(work: Path) -> None:
    _, fake = prepare(work, listings=1, photos=2, photo_path="P-A")
    assert fetch_photos.main(["--work", str(work), "--p-b"], fetcher=fake) == 2
    assert fake.calls == []


def test_redirects_are_refused() -> None:
    handler = sc._NoRedirect()
    with pytest.raises(sc.DownloadError):
        handler.redirect_request(None, None, 302, "Found", {}, "https://www.redfin.com/")


# ---------------------------------------------------------------------------
# Run mode, done.json and the deadline
# ---------------------------------------------------------------------------


def test_run_writes_done_json_with_counts(work: Path) -> None:
    _, fake = prepare(work, listings=3, photos=4)
    fake.responses[json.loads((work / "5002" / "photo_urls.json").read_text())[0]["medium_url"]] = sc.Response(
        404, "", b""
    )
    fake.responses[json.loads((work / "5003" / "photo_urls.json").read_text())[1]["medium_url"]] = sc.Response(
        200, "text/html", b"<html></html>"
    )
    assert fetch_photos.main(["--work", str(work)], fetcher=fake) == 0
    done = done_json(work)
    assert done["totals"] == {"requested": 12, "done": 10, "failed": 2, "refused": 0, "not_attempted": 0}
    assert done["listings"]["5002"]["failed"] == 1
    assert done["listings"]["5003"]["failed"] == 1
    assert done["photo_error"] is False
    assert len(list((work / "5001" / "photos" / "medium").glob("*.jpg"))) == 4
    assert done["listings"]["5001"]["sheets"] == [str(work / "5001" / "sheets" / "sheet_1.jpg")]


def test_forty_listing_run(work: Path) -> None:
    _, fake = prepare(work, listings=40, photos=3)
    assert fetch_photos.main(["--work", str(work)], fetcher=fake) == 0
    done = done_json(work)
    assert len(done["listings"]) == 40
    assert done["totals"]["done"] == 120


def test_candidate_run_caps_at_60_photos(work: Path) -> None:
    _, fake = prepare(work, listings=1, photos=70)
    fetch_photos.run_mode(work, fetcher=fake)
    done = done_json(work)
    assert done["listings"]["5001"]["requested"] == 60
    assert done["listings"]["5001"]["photos_in_manifest"] == 70
    assert len(fake.calls) == 60
    assert len(done["listings"]["5001"]["sheets"]) == 3


def test_favorite_run_sheets_start_after_40_photos(work: Path) -> None:
    _, fake = prepare(work, kind="favorite_research", photos=70)
    fetch_photos.run_mode(work, fetcher=fake)
    sheets = json.loads((work / "5001" / "sheets" / "sheets.json").read_text(encoding="utf-8"))
    assert sheets["skip"] == 40
    assert sheets["photos_on_sheets"] == 30
    assert sheets["sheets"][0]["tiles"][0]["seq"] == 40


def test_deadline_is_9_minutes() -> None:
    assert sc.PHOTO_DEADLINE_S == 540
    assert sc.REQUEST_TIMEOUT_S == 20
    assert sc.DOWNLOAD_WORKERS == 4


def test_run_stops_after_9_minutes_and_writes_done_json(work: Path) -> None:
    _, fake = prepare(work, listings=2, photos=10)
    now = [0.0]

    def clock() -> float:
        now[0] += 61.0  # each check of the clock is 61 seconds later
        return now[0]

    code, done = fetch_photos.run_mode(work, fetcher=fake, clock=clock, workers=1)
    assert done["stopped_at_deadline"] is True
    assert len(fake.calls) < 20
    totals = done["totals"]
    assert totals["requested"] == 20
    assert totals["done"] == len(fake.calls)
    assert totals["not_attempted"] == 20 - len(fake.calls)
    assert totals["failed"] == totals["not_attempted"]
    assert (work / "done.json").is_file()
    assert code == 3


def test_photo_error_above_20_percent_in_the_first_5_listings(work: Path) -> None:
    _, fake = prepare(work, listings=6, photos=5)
    # 6 failures of 25 photos in the first 5 listings = 24 percent.
    for lid in (5001, 5002, 5003):
        urls = json.loads((work / str(lid) / "photo_urls.json").read_text())
        for photo in urls[:2]:
            fake.responses[photo["medium_url"]] = sc.Response(503, "", b"")
    assert fetch_photos.main(["--work", str(work)], fetcher=fake) == 3
    assert done_json(work)["photo_error"] is True


def test_no_photo_error_at_20_percent(work: Path) -> None:
    _, fake = prepare(work, listings=6, photos=5)
    # 5 failures of 25 photos = 20 percent. Failures in listing 6 do not count.
    for lid in (5001, 5002):
        urls = json.loads((work / str(lid) / "photo_urls.json").read_text())
        for photo in urls[: 3 if lid == 5001 else 2]:
            fake.responses[photo["medium_url"]] = sc.Response(503, "", b"")
    for photo in json.loads((work / "5006" / "photo_urls.json").read_text()):
        fake.responses[photo["medium_url"]] = sc.Response(503, "", b"")
    assert fetch_photos.main(["--work", str(work)], fetcher=fake) == 0
    assert done_json(work)["failure_share_first_5"] == 0.2


def test_p_c_run_sends_no_request(work: Path) -> None:
    _, fake = prepare(work, listings=2, photo_path="P-C")
    assert fetch_photos.main(["--work", str(work)], fetcher=fake) == 0
    assert fake.calls == []
    done = done_json(work)
    assert done["totals"]["requested"] == 0
    assert done["photo_error"] is False


def test_exceptions_in_the_transport_count_as_failures(work: Path) -> None:
    _, fake = prepare(work, listings=1, photos=5)
    url = json.loads((work / "5001" / "photo_urls.json").read_text())[0]["medium_url"]
    fake.responses[url] = sc.DownloadError("The download took too long.")
    fetch_photos.run_mode(work, fetcher=fake)
    assert done_json(work)["listings"]["5001"]["failed"] == 1


def test_run_without_manifest_is_refused(work: Path) -> None:
    assert fetch_photos.main(["--work", str(work)], fetcher=FakeFetcher()) == 2


def test_stdout_has_no_photo_url(work: Path, capsys: pytest.CaptureFixture) -> None:
    _, fake = prepare(work, listings=1, photos=2)
    fetch_photos.main(["--work", str(work)], fetcher=fake)
    out = capsys.readouterr()
    assert "img.scoutguide.net" not in out.out + out.err
    assert "sig5001" not in out.out + out.err


# ---------------------------------------------------------------------------
# Keys mode
# ---------------------------------------------------------------------------


def test_keys_mode_downloads_large_photos(work: Path) -> None:
    _, fake = prepare(work, listings=2, photos=5)
    code = fetch_photos.main(
        [
            "--work",
            str(work),
            "--size",
            "large",
            "--keys",
            f"5001:{photo_key(5001, 1)},{photo_key(5001, 2)}",
            "--keys",
            f"5002:{photo_key(5002, 0)}",
        ],
        fetcher=fake,
    )
    assert code == 0
    assert len(fake.calls) == 3
    assert all("/r/l/photo/" in u for u in fake.calls)
    data = json.loads((work / "keys_large_done.json").read_text(encoding="utf-8"))
    assert len(data["files"]["5001"]) == 2
    assert (work / "5001" / "photos" / "large" / f"001_{photo_key(5001, 1)}.jpg").is_file()


def test_keys_mode_sends_no_request_for_a_downloaded_photo(work: Path) -> None:
    _, fake = prepare(work, listings=1, photos=3)
    fetch_photos.run_mode(work, fetcher=fake)
    fake.calls.clear()
    code, data = fetch_photos.keys_mode(
        work, "medium", [f"5001:{photo_key(5001, 0)},{photo_key(5001, 2)}"], fetcher=fake
    )
    assert fake.calls == []
    assert data["listings"]["5001"]["done"] == 2


@pytest.mark.parametrize(
    "keys",
    [
        ["9999:6001_0_1"],
        ["5001:../../x"],
        ["5001"],
        ["x:6001_0_1"],
        ["5001:" + ",".join(photo_key(5001, n) for n in range(7))],
    ],
)
def test_keys_mode_refuses_bad_keys(keys: list[str], work: Path) -> None:
    _, fake = prepare(work, listings=1, photos=8)
    argv = ["--work", str(work), "--size", "large"]
    for value in keys:
        argv += ["--keys", value]
    assert fetch_photos.main(argv, fetcher=fake) == 2
    assert fake.calls == []


def test_keys_mode_reports_unknown_keys(work: Path) -> None:
    _, fake = prepare(work, listings=1, photos=2)
    _, data = fetch_photos.keys_mode(work, "large", [f"5001:{photo_key(5001, 0)},6001_99_1"], fetcher=fake)
    assert data["unknown_keys"] == {"5001": ["6001_99_1"]}
    assert len(fake.calls) == 1


def test_run_mode_refuses_large_size(work: Path) -> None:
    _, fake = prepare(work, listings=1, photos=2)
    assert fetch_photos.main(["--work", str(work), "--size", "large"], fetcher=fake) == 2
