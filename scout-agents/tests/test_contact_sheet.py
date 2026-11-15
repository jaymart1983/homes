"""Contact sheet tests with synthetic images (AG-7 acceptance check)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import image_bytes, photo_key
from PIL import Image

import contact_sheet


def make_listing_folder(root: Path, count: int, listing_id: int = 5001) -> Path:
    folder = root / str(listing_id)
    medium = folder / "photos" / "medium"
    medium.mkdir(parents=True)
    (folder / "listing.json").write_text("{}", encoding="utf-8")
    for n in range(count):
        color = ((n * 37) % 255, (n * 91) % 255, (n * 53) % 255)
        size = (640, 460) if n % 3 else (460, 640)
        (medium / f"{n:03d}_{photo_key(listing_id, n)}.jpg").write_bytes(image_bytes(color, size))
    return folder


def test_29_images_give_2_sheets_and_the_second_is_cropped(tmp_path: Path) -> None:
    folder = make_listing_folder(tmp_path, 29)
    data = contact_sheet.build_for_listing(folder)
    assert [s["file"] for s in data["sheets"]] == ["sheet_1.jpg", "sheet_2.jpg"]
    with Image.open(folder / "sheets" / "sheet_1.jpg") as first:
        assert first.size == (1280, 1610)
    with Image.open(folder / "sheets" / "sheet_2.jpg") as second:
        assert second.size == (1280, 230)
    assert [len(s["tiles"]) for s in data["sheets"]] == [28, 1]
    assert data["sheets"][1]["tiles"][0] == {"seq": 28, "photo_key": photo_key(5001, 28)}
    assert data["cap_message"] is None
    assert data["photos_on_sheets"] == 29


def test_70_images_give_3_sheets_and_a_cap_message(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    folder = make_listing_folder(tmp_path, 70)
    assert contact_sheet.main([str(folder)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out["sheets"]) == 3
    assert out["photos_on_sheets"] == 60
    assert "70 photos" in out["cap_message"]
    assert "60 photos" in out["cap_message"]
    assert "10 photos are not on a sheet" in out["cap_message"]
    sizes = []
    for path in out["sheets"]:
        with Image.open(path) as img:
            sizes.append(img.size)
    assert sizes == [(1280, 1610), (1280, 1610), (1280, 230)]
    data = json.loads((folder / "sheets" / "sheets.json").read_text(encoding="utf-8"))
    assert data["photos_total"] == 70
    assert [t["seq"] for t in data["sheets"][2]["tiles"]] == [56, 57, 58, 59]


def test_exactly_28_images_give_one_full_sheet(tmp_path: Path) -> None:
    data = contact_sheet.build_for_listing(make_listing_folder(tmp_path, 28))
    assert [(s["width"], s["height"]) for s in data["sheets"]] == [(1280, 1610)]


def test_skip_leaves_out_the_first_photos(tmp_path: Path) -> None:
    folder = make_listing_folder(tmp_path, 70)
    data = contact_sheet.build_for_listing(folder, skip=40)
    assert data["photos_total"] == 30
    assert data["photos_on_sheets"] == 30
    assert [len(s["tiles"]) for s in data["sheets"]] == [28, 2]
    assert data["sheets"][0]["tiles"][0]["seq"] == 40
    assert data["cap_message"] is None


def test_no_photos_give_no_sheet(tmp_path: Path) -> None:
    folder = tmp_path / "5001"
    folder.mkdir()
    data = contact_sheet.build_for_listing(folder)
    assert data["sheets"] == []
    assert (folder / "sheets" / "sheets.json").is_file()


def test_tile_shows_the_seq_label(tmp_path: Path) -> None:
    folder = make_listing_folder(tmp_path, 1)
    contact_sheet.build_for_listing(folder)
    with Image.open(folder / "sheets" / "sheet_1.jpg") as sheet:
        raw = sheet.convert("RGB").crop((0, 0, 40, 40)).tobytes()
        pixels = [raw[i : i + 3] for i in range(0, len(raw), 3)]
        yellow = [p for p in pixels if p[0] > 180 and p[1] > 180 and p[2] < 100]
    assert yellow, "The seq label is not on the tile."


def test_broken_image_keeps_its_tile(tmp_path: Path) -> None:
    folder = make_listing_folder(tmp_path, 3)
    (folder / "photos" / "medium" / f"001_{photo_key(5001, 1)}.jpg").write_bytes(b"\xff\xd8\xffnot a real jpeg")
    data = contact_sheet.build_for_listing(folder)
    assert data["unreadable_seqs"] == [1]
    assert [t["seq"] for t in data["sheets"][0]["tiles"]] == [0, 1, 2]


def test_other_files_are_not_tiles(tmp_path: Path) -> None:
    folder = make_listing_folder(tmp_path, 2)
    medium = folder / "photos" / "medium"
    (medium / "notes.txt").write_text("x", encoding="utf-8")
    (medium / f"002_{photo_key(5001, 2)}.jpg.part").write_bytes(b"x")
    (medium / "cover.jpg").write_bytes(image_bytes())
    data = contact_sheet.build_for_listing(folder)
    assert data["photos_total"] == 2


def test_cli_refuses_a_folder_without_listing_json(tmp_path: Path) -> None:
    assert contact_sheet.main([str(tmp_path)]) == 2
