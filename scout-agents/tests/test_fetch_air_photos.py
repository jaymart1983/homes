"""fetch_air_photos.py tests with a fake transport (AiR cloud research). No test sends a request."""

from __future__ import annotations

import json
from pathlib import Path

import fetch_air_photos as fap
import pytest
from conftest import JPEG

import scout_common as sc

TOKEN = "A" * 43
LIST_URL = f"https://app.scoutguide.net/agent/air/{TOKEN}"


def photo_list(listing_id: int, n: int, host: str = sc.PHOTO_HOST) -> dict:
    return {
        "listing_id": listing_id,
        "filter_passes": True,
        "photos": [
            {
                "seq": i,
                "photo_key": f"{listing_id + 1000}_{i}_1",
                "medium_url": f"https://{host}/r/m/photo/48/x/{listing_id}_{i}.jpg?e=1&s=a",
                "large_url": f"https://{host}/r/l/photo/48/x/{listing_id}_{i}.jpg?e=1&s=a",
            }
            for i in range(n)
        ],
    }


class Fetcher:
    def __init__(self, data: dict | None, status: int = 200) -> None:
        self.data = data
        self.status = status
        self.calls: list[str] = []

    def __call__(self, url, timeout_s, max_bytes, deadline=None):
        self.calls.append(url)
        if url.startswith(LIST_URL):
            if self.status != 200:
                return sc.Response(self.status, "application/json", b'{"error": {"code": "not_in_claim"}}')
            return sc.Response(200, "application/json", json.dumps(self.data).encode())
        return sc.Response(200, "image/jpeg", JPEG)


@pytest.mark.parametrize(
    "url",
    [
        f"https://evil.example/agent/air/{TOKEN}",
        f"http://app.scoutguide.net/agent/air/{TOKEN}",
        f"https://app.scoutguide.net/agent/m/{TOKEN}",
        f"https://app.scoutguide.net/agent/air/{TOKEN}?x=1",
        "https://app.scoutguide.net/agent/air/short",
        f"https://www.redfin.com/agent/air/{TOKEN}",
    ],
)
def test_list_url_refuses_other_urls(url: str) -> None:
    with pytest.raises(sc.RefusedError):
        fap.check_list_url(url)


def test_list_url_accepts_the_app_hosts() -> None:
    assert fap.check_list_url(LIST_URL) == LIST_URL
    test_url = f"https://app-test.scoutguide.net/agent/air/{TOKEN}"
    assert fap.check_list_url(test_url) == test_url


def test_medium_mode_downloads_and_builds_sheets(tmp_path: Path) -> None:
    fake = Fetcher(photo_list(12, 50))
    code, data = fap.fetch(tmp_path, LIST_URL, 12, limit=40, fetcher=fake)
    assert code == 0 and data["done"] == 40 and data["requested"] == 40
    assert len(data["files"]) == 40 and data["sheets"]
    assert fake.calls[0] == f"{LIST_URL}/12"
    assert all(c.startswith(f"https://{sc.PHOTO_HOST}/r/m/") for c in fake.calls[1:])
    assert (tmp_path / "air" / "12" / "done_medium.json").is_file()
    # No file holds the list URL token or a photo URL.
    for path in tmp_path.rglob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert TOKEN not in text and "https://" not in text


def test_large_mode_needs_a_few_seqs(tmp_path: Path) -> None:
    fake = Fetcher(photo_list(12, 10))
    code, data = fap.fetch(tmp_path, LIST_URL, 12, size="large", seqs={3, 7}, fetcher=fake)
    assert code == 0 and data["done"] == 2
    assert all("/r/l/" in c for c in fake.calls[1:])
    with pytest.raises(sc.RefusedError):
        fap.fetch(tmp_path, LIST_URL, 12, size="large", seqs=None, fetcher=fake)
    with pytest.raises(sc.RefusedError):
        fap.fetch(tmp_path, LIST_URL, 12, size="large", seqs=set(range(7)), fetcher=fake)


def test_portal_photo_urls_are_refused(tmp_path: Path) -> None:
    fake = Fetcher(photo_list(12, 5, host="ssl.cdn-redfin.com"))
    code, data = fap.fetch(tmp_path, LIST_URL, 12, fetcher=fake)
    assert code == 3 and data["done"] == 0
    assert len(fake.calls) == 1


def test_a_refused_list_gives_exit_code_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = Fetcher(None, status=403)
    code = fap.main(["--work", str(tmp_path), "--list-url", LIST_URL, "--listing", "12"], fetcher=fake)
    assert code == 2
    err = capsys.readouterr().err
    assert "not_in_claim" in err and TOKEN not in err


def test_a_list_for_another_listing_is_refused(tmp_path: Path) -> None:
    fake = Fetcher(photo_list(13, 3))
    with pytest.raises(sc.RefusedError):
        fap.fetch(tmp_path, LIST_URL, 12, fetcher=fake)


def test_list_only_gives_seqs_and_room_tags_with_no_url(capsys: pytest.CaptureFixture[str]) -> None:
    data = photo_list(12, 3)
    data["photos"][1]["room_tag"] = "Backyard"
    fake = Fetcher(data)
    assert fap.main(["--list-url", LIST_URL, "--listing", "12", "--list-only"], fetcher=fake) == 0
    out = capsys.readouterr().out
    shown = json.loads(out)
    assert shown["photos"] == [
        {"seq": 0, "room_tag": None},
        {"seq": 1, "room_tag": "Backyard"},
        {"seq": 2, "room_tag": None},
    ]
    assert "https://" not in out and TOKEN not in out
    assert len(fake.calls) == 1


def test_medium_mode_takes_a_chosen_subset(tmp_path: Path) -> None:
    fake = Fetcher(photo_list(12, 30))
    code, data = fap.fetch(tmp_path, LIST_URL, 12, limit=12, seqs={0, 4, 9}, fetcher=fake)
    assert code == 0 and data["done"] == 3 and data["requested"] == 3
    assert all("/r/m/" in c for c in fake.calls[1:]) and len(fake.calls) == 4
    with pytest.raises(sc.RefusedError):
        fap.fetch(tmp_path, LIST_URL, 12, limit=2, seqs={0, 4, 9}, fetcher=fake)
