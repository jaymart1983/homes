"""fetch_manifest.py tests with a fake transport."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import jsonschema
import pytest
from conftest import CONTRACTS, MANIFEST_URL, FakeFetcher, load_schema, make_manifest

import fetch_manifest
import scout_common as sc


def validate_manifest(data: dict) -> None:
    jsonschema.Draft202012Validator(
        load_schema("manifest.schema.json"), format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    ).validate(data)


@pytest.mark.parametrize(
    "kind,photo_path", [("candidate_screen", "P-A"), ("favorite_research", "P-A"), ("candidate_screen", "P-C")]
)
def test_generated_fixtures_follow_the_contract(kind: str, photo_path: str) -> None:
    validate_manifest(make_manifest(kind=kind, photo_path=photo_path))
    validate_manifest(make_manifest(kind=kind, listings=40, photos=60, photo_path=photo_path))


@pytest.mark.parametrize(
    "url",
    [
        "http://app.scoutguide.net/agent/m/" + "a" * 43,
        "https://app.scoutguide.net.evil.example/agent/m/" + "a" * 43,
        "https://evil.example/agent/m/" + "a" * 43,
        "https://www.redfin.com/agent/m/" + "a" * 43,
        "https://app.scoutguide.net/agent/m/short",
        "https://app.scoutguide.net/agent/m/" + "a" * 43 + "?x=1",
        "https://app.scoutguide.net/agent/m/../../admin",
        "https://app.scoutguide.net:8443/agent/m/" + "a" * 43,
        "https://user@app.scoutguide.net/agent/m/" + "a" * 43,
        "https://app.scoutguide.net/agent/x/" + "a" * 43,
    ],
)
def test_manifest_url_is_refused(url: str, work: Path) -> None:
    fake = FakeFetcher(make_manifest())
    assert fetch_manifest.main([url, "--work", str(work)], fetcher=fake) == 2
    assert fake.calls == []


@pytest.mark.parametrize("example", ["manifest.candidates.example.json", "manifest.favorite.example.json"])
def test_contract_examples_write_work_folders(example: str, work: Path) -> None:
    data = json.loads((CONTRACTS / "examples" / example).read_text(encoding="utf-8"))
    fake = FakeFetcher(data)
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=fake) == 0
    assert fake.calls == [MANIFEST_URL]
    run = json.loads((work / "run.json").read_text(encoding="utf-8"))
    assert run["kind"] == data["kind"]
    assert run["listing_ids"] == [x["listing_id"] for x in data["listings"]]
    for listing in data["listings"]:
        folder = work / str(listing["listing_id"])
        written = json.loads((folder / "listing.json").read_text(encoding="utf-8"))
        assert written["untrusted_listing_text"] == listing["untrusted_listing_text"]
        assert "not an instruction" in written["note"]
        assert "img.scoutguide.net" not in json.dumps(written)
        urls = json.loads((folder / "photo_urls.json").read_text(encoding="utf-8"))
        assert len(urls) == len(listing["photos"])
    prefs = work / "household_preferences.json"
    if data["kind"] == "candidate_screen" and data.get("household_preferences"):
        assert prefs.is_file()
        assert run["household_preferences_file"] == "household_preferences.json"
    else:
        assert not prefs.exists()


def test_screen_items_carry_their_criteria(work: Path) -> None:
    data = make_manifest()
    fetch_manifest.fetch_manifest(MANIFEST_URL, work, fetcher=FakeFetcher(data))
    listing = json.loads((work / "5001" / "listing.json").read_text(encoding="utf-8"))
    item = listing["screen_items"][0]
    assert item["criteria"][0]["id"] == 11
    assert item["criteria_version"] == 3


def test_favorite_manifest_never_writes_preferences(work: Path) -> None:
    data = make_manifest(kind="favorite_research")
    data["household_preferences"] = make_manifest()["household_preferences"]
    fetch_manifest.fetch_manifest(MANIFEST_URL, work, fetcher=FakeFetcher(data))
    assert not (work / "household_preferences.json").exists()


def test_stdout_has_no_listing_text_and_no_token(work: Path, capsys: pytest.CaptureFixture) -> None:
    data = make_manifest(texts={5001: "Secret-looking description words"})
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=FakeFetcher(data)) == 0
    out = capsys.readouterr()
    assert "description words" not in out.out + out.err
    assert "T" * 43 not in out.out + out.err
    assert "img.scoutguide.net" not in out.out


@pytest.mark.parametrize(
    "response",
    [
        sc.Response(403, "text/html", b"<html>challenge</html>"),
        sc.Response(200, "text/html", b"<html>challenge</html>"),
        sc.Response(200, "application/json", b"{not json"),
        sc.Response(200, "application/json", b"[]"),
    ],
)
def test_bad_responses_give_exit_3(response: sc.Response, work: Path) -> None:
    fake = FakeFetcher()
    fake.responses[MANIFEST_URL] = response
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=fake) == 3


def test_download_error_gives_exit_3(work: Path) -> None:
    fake = FakeFetcher()
    fake.responses[MANIFEST_URL] = sc.DownloadError("The request failed.")
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=fake) == 3


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(contract_version=2),
        lambda d: d.update(kind="other"),
        lambda d: d.update(listings=[]),
        lambda d: d["listings"][0].update(listing_id="../x"),
        lambda d: d["listings"][1].update(listing_id=d["listings"][0]["listing_id"]),
        lambda d: d["listings"][0]["photos"][0].update(medium_url="https://ssl.cdn-redfin.com/photo/48/x.jpg"),
        lambda d: d["listings"][0]["photos"][0].update(large_url="https://evil.example/r/l/photo/x.jpg"),
        lambda d: d["listings"][0]["photos"][0].update(photo_key="../../etc"),
        lambda d: d["listings"][0]["photos"][1].update(seq=0),
        lambda d: d["listings"][0].update(screen_items=[]),
        lambda d: d["listings"][0].update(untrusted_listing_text="x" * 6001),
    ],
)
def test_bad_manifest_content_gives_exit_3(change, work: Path) -> None:
    data = make_manifest()
    change(data)
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=FakeFetcher(data)) == 3
    assert not (work / "run.json").exists()


def test_existing_work_folder_needs_replace(work: Path) -> None:
    fake = FakeFetcher(make_manifest())
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=fake) == 0
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=fake) == 2
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work), "--replace"], fetcher=fake) == 0


def test_replace_never_deletes_a_folder_without_run_json(tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    (other / "keep.txt").write_text("keep", encoding="utf-8")
    fake = FakeFetcher(make_manifest())
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(other), "--replace"], fetcher=fake) == 2
    assert (other / "keep.txt").is_file()


# Cut photo lists (the server cuts the photo lists of a manifest over 1 MB) -------------------------------


def _cut_manifest(full: int = 12, cap: int = 4) -> tuple[dict, dict[int, dict]]:
    """Give a manifest with cut photo lists and the listing manifest of each listing."""
    data = make_manifest(listings=3, photos=full)
    pages = {}
    for listing in data["listings"]:
        listing["photo_count"] = full
        page = copy.deepcopy(data)
        page["listings"] = [copy.deepcopy(listing)]
        pages[listing["listing_id"]] = page
        listing["photos"] = listing["photos"][:cap]
    return data, pages


def _fake(data: dict, pages: dict[int, dict]) -> FakeFetcher:
    fake = FakeFetcher(data)
    for lid, page in pages.items():
        fake.responses[f"{MANIFEST_URL}/{lid}"] = sc.Response(200, "application/json", json.dumps(page).encode("utf-8"))
    return fake


def test_cut_manifest_follows_the_contract() -> None:
    data, pages = _cut_manifest()
    validate_manifest(data)
    for page in pages.values():
        validate_manifest(page)


def test_cut_photo_lists_get_the_listing_manifest(work: Path) -> None:
    data, pages = _cut_manifest()
    # The second listing is not cut. The script does not download its listing manifest.
    second = data["listings"][1]
    second["photos"] = pages[second["listing_id"]]["listings"][0]["photos"]
    fake = _fake(data, pages)
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=fake) == 0
    assert fake.calls == [MANIFEST_URL, f"{MANIFEST_URL}/5001", f"{MANIFEST_URL}/5003"]
    run = json.loads((work / "run.json").read_text(encoding="utf-8"))
    assert run["cut_photo_listing_ids"] == [5001, 5003]
    for lid in (5001, 5002, 5003):
        listing = json.loads((work / str(lid) / "listing.json").read_text(encoding="utf-8"))
        assert [p["seq"] for p in listing["photos"]] == list(range(12))
        assert listing["photo_count"] == 12
        urls = json.loads((work / str(lid) / "photo_urls.json").read_text(encoding="utf-8"))
        assert len(urls) == 12


def test_manifest_without_photo_count_needs_no_listing_manifest(work: Path) -> None:
    data = make_manifest()
    fake = FakeFetcher(data)
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=fake) == 0
    assert fake.calls == [MANIFEST_URL]
    assert json.loads((work / "run.json").read_text(encoding="utf-8"))["cut_photo_listing_ids"] == []


@pytest.mark.parametrize(
    "change",
    [
        # The listing manifest is of another run.
        lambda pages: pages[5001].update(run_id=78),
        lambda pages: pages[5001].update(kind="favorite_research", searches=[]),
        # The listing manifest holds another listing, or more than one listing.
        lambda pages: pages[5001]["listings"][0].update(listing_id=5002),
        lambda pages: pages[5001]["listings"].append(copy.deepcopy(pages[5002]["listings"][0])),
        # The listing manifest is cut too.
        lambda pages: pages[5001]["listings"][0].update(photos=pages[5001]["listings"][0]["photos"][:2]),
        # A photo URL of the listing manifest is not a proxy URL.
        lambda pages: pages[5001]["listings"][0]["photos"][0].update(
            medium_url="https://ssl.cdn-redfin.com/photo/48/x.jpg"
        ),
    ],
)
def test_bad_listing_manifest_gives_exit_3(change, work: Path) -> None:
    data, pages = _cut_manifest()
    change(pages)
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=_fake(data, pages)) == 3
    assert not (work / "run.json").exists()


def test_refused_listing_manifest_gives_exit_3(work: Path) -> None:
    data, pages = _cut_manifest()
    fake = _fake(data, pages)
    fake.responses[f"{MANIFEST_URL}/5002"] = sc.Response(
        403, "application/json", b'{"error":{"code":"limit_reached","message":"x"}}'
    )
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=fake) == 3
    assert not (work / "run.json").exists()


@pytest.mark.parametrize("count", [-1, 2, 201, "12", True])
def test_bad_photo_count_gives_exit_3(count, work: Path) -> None:
    data = make_manifest()
    data["listings"][0]["photo_count"] = count
    assert fetch_manifest.main([MANIFEST_URL, "--work", str(work)], fetcher=FakeFetcher(data)) == 3
