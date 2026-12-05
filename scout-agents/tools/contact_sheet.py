#!/usr/bin/env python3
"""Build contact sheets from the medium photos of one listing (design section 6.3, step 2).

Usage:
  python3 tools/contact_sheet.py work/<listing_id> [--skip N]

Each sheet is a grid of 4 columns and 7 rows. Each tile is 320 x 230 pixels. A full sheet is
1280 x 1610 pixels. Each tile shows the seq number of its photo in the top left corner.
The last sheet is cropped to its filled rows. The sheets hold 60 photos or fewer (3 sheets).
--skip N leaves out the first N photos (the favorite agent reads the first 40 photos one by one).

The script writes work/<listing_id>/sheets/sheet_<n>.jpg and sheets.json.
It prints the sheet paths and the cap message. It never prints listing text.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import warnings
from pathlib import Path

import scout_common as sc

COLUMNS = 4
ROWS = 7
TILE_W = 320
TILE_H = 230
PER_SHEET = COLUMNS * ROWS
MAX_PHOTOS = 60
SHEET_W = COLUMNS * TILE_W
SHEET_H = ROWS * TILE_H
BACKGROUND = (32, 32, 32)
LABEL_SIZE = 28
MAX_IMAGE_PIXELS = 50_000_000


def _pil():
    try:
        from PIL import Image, ImageDraw, ImageFont, ImageOps
    except ImportError as exc:  # pragma: no cover - the CI installs Pillow
        raise RuntimeError(
            "Pillow is not installed. Run: pip install --require-hashes -r tools/requirements.txt"
        ) from exc
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    return Image, ImageDraw, ImageFont, ImageOps


def _font(image_font):
    try:
        return image_font.load_default(size=LABEL_SIZE)
    except TypeError:  # pragma: no cover - old Pillow without the size argument
        return image_font.load_default()


def list_photos(listing_folder: Path, size: str = "medium") -> list[tuple[int, str, Path]]:
    """Give (seq, photo_key, path) for each downloaded photo of the listing, sorted by seq."""
    folder = listing_folder / "photos" / size
    found = []
    if folder.is_dir():
        for path in folder.iterdir():
            parsed = sc.parse_photo_stem(path.name)
            if parsed and path.is_file() and path.suffix in sc.IMAGE_TYPES.values():
                found.append((parsed[0], parsed[1], path))
    return sorted(found)


def cap_message(total: int, shown: int) -> str | None:
    if total <= shown:
        return None
    return (
        f"The listing has {total} photos for the sheets. The sheets show {shown} photos. "
        f"{total - shown} photos are not on a sheet."
    )


def _tile(image_mod, image_ops, path: Path):
    """Give one tile image, or None when the file is not a readable image."""
    try:
        with image_mod.open(path) as img:
            img.draft("RGB", (TILE_W * 2, TILE_H * 2))
            img = image_ops.exif_transpose(img)
            img = img.convert("RGB")
            return image_ops.contain(img, (TILE_W, TILE_H))
    except Exception:  # noqa: BLE001 - a broken photo becomes an empty tile, the run continues
        return None


def build_sheets(photos: list[tuple[int, str, Path]], out_dir: Path, skip: int = 0) -> dict:
    """Build the sheets and give the sheets.json data."""
    image_mod, image_draw, image_font, image_ops = _pil()
    font = _font(image_font)
    selected = photos[skip:]
    total = len(selected)
    shown = selected[:MAX_PHOTOS]
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("sheet_*.jpg"):
        old.unlink()
    sheets = []
    unreadable = []
    for index in range(math.ceil(len(shown) / PER_SHEET)):
        chunk = shown[index * PER_SHEET : (index + 1) * PER_SHEET]
        rows = math.ceil(len(chunk) / COLUMNS)
        sheet = image_mod.new("RGB", (SHEET_W, rows * TILE_H), BACKGROUND)
        draw = image_draw.Draw(sheet)
        tiles = []
        for pos, (seq, key, path) in enumerate(chunk):
            x = (pos % COLUMNS) * TILE_W
            y = (pos // COLUMNS) * TILE_H
            tile = _tile(image_mod, image_ops, path)
            if tile is None:
                unreadable.append(seq)
                draw.line([(x, y), (x + TILE_W - 1, y + TILE_H - 1)], fill=(160, 0, 0), width=3)
            else:
                sheet.paste(tile, (x + (TILE_W - tile.width) // 2, y + (TILE_H - tile.height) // 2))
            label = str(seq)
            box = draw.textbbox((0, 0), label, font=font)
            draw.rectangle([x, y, x + box[2] - box[0] + 12, y + box[3] - box[1] + 10], fill=(0, 0, 0))
            draw.text((x + 6 - box[0], y + 5 - box[1]), label, font=font, fill=(255, 255, 0))
            draw.rectangle([x, y, x + TILE_W - 1, y + TILE_H - 1], outline=(90, 90, 90))
            tiles.append({"seq": seq, "photo_key": key})
        name = f"sheet_{index + 1}.jpg"
        sheet.save(out_dir / name, "JPEG", quality=85)
        sheets.append({"file": name, "width": sheet.width, "height": sheet.height, "tiles": tiles})
    data = {
        "skip": skip,
        "photos_total": total,
        "photos_on_sheets": len(shown),
        "cap_message": cap_message(total, len(shown)),
        "unreadable_seqs": unreadable,
        "sheets": sheets,
    }
    sc.write_json(out_dir / "sheets.json", data)
    return data


def build_for_listing(listing_folder: Path, skip: int = 0) -> dict:
    return build_sheets(list_photos(listing_folder), listing_folder / "sheets", skip=skip)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build contact sheets for one listing.")
    parser.add_argument("listing_folder")
    parser.add_argument("--skip", type=int, default=0, help="Leave out the first N photos.")
    args = parser.parse_args(argv)
    folder = Path(args.listing_folder)
    if not (folder / "listing.json").is_file():
        print("REFUSED: The folder has no listing.json.", file=sys.stderr)
        return 2
    if args.skip < 0:
        print("REFUSED: --skip must be 0 or more.", file=sys.stderr)
        return 2
    data = build_for_listing(folder, skip=args.skip)
    out = {
        "sheets": [str(folder / "sheets" / s["file"]) for s in data["sheets"]],
        "photos_on_sheets": data["photos_on_sheets"],
        "cap_message": data["cap_message"],
    }
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
