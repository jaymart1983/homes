"""Unit tests of the photo keys (work package AG-3, subsystem-ai-agents.md sections 6.2 and 6.5).

Acceptance check: photo_key parses 2196291_11_4 from a URL file name.
The tests use URL text only. No test sends a request.
"""

from __future__ import annotations

import pytest

from scout.ingest.photo_keys import file_stem, parse_photo_key, photo_set_hash, photo_set_member

BASE = "https://ssl.cdn-redfin.com/photo/92"


@pytest.mark.parametrize(
    ("url", "key"),
    [
        (f"{BASE}/bigphoto/291/2196291_11_4.jpg", "2196291_11_4"),
        (f"{BASE}/mbphotov3/291/genMid.2196291_11_4.jpg", "2196291_11_4"),
        (f"{BASE}/islphoto/291/genIslnoResize.2196291_11_4.jpg", "2196291_11_4"),
        (f"{BASE}/bigphoto/291/2196291_11_4.webp?v=2#x", "2196291_11_4"),
        ("https://ssl.cdn-redfin.com/photo/284/bigphoto/021/IN12345_1_2.jpg", "IN12345_1_2"),
        ("https://ssl.cdn-redfin.com/photo/48/bigphoto/123/12345678_0_1.jpg", "12345678_0_1"),
        ("https://ssl.cdn-redfin.com/photo/48/bigphoto/123/A-1234_0_1.JPG", "A-1234_0_1"),
        # A path with no host also works. The parser reads the last path segment only.
        ("/photo/48/bigphoto/123/12345678_5_1.jpg", "12345678_5_1"),
    ],
)
def test_parse_photo_key_reads_the_file_name(url: str, key: str) -> None:
    assert parse_photo_key(url) == key


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        f"{BASE}/bigphoto/291/",
        f"{BASE}/bigphoto/291/cover.jpg",
        f"{BASE}/bigphoto/291/2196291_11.jpg",
        f"{BASE}/bigphoto/291/2196291_11_4_9.jpg",
        f"{BASE}/bigphoto/291/2196291_11_12345.jpg",
        f"{BASE}/bigphoto/291/{'9' * 41}_1_1.jpg",
        f"{BASE}/bigphoto/291/2196291_x_4.jpg",
        f"{BASE}/bigphoto/291/21962 91_1_4.jpg",
        # The key is in the file name, not in a folder name.
        f"{BASE}/2196291_11_4/photo.jpg",
    ],
)
def test_parse_photo_key_gives_none_for_other_names(url: str | None) -> None:
    assert parse_photo_key(url) is None


def test_the_key_is_stable_when_the_photos_change_order() -> None:
    # The listing agent moves photo 11 to the front. The seq changes, the file name stays.
    assert parse_photo_key(f"{BASE}/bigphoto/291/2196291_11_4.jpg") == "2196291_11_4"


def test_the_key_matches_the_database_and_contract_patterns() -> None:
    import re

    key = parse_photo_key(f"{BASE}/mbphotov3/291/genMid.2196291_11_4.jpg")
    assert key is not None
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key)
    assert re.fullmatch(r"[A-Za-z0-9-]{1,40}_[0-9]{1,4}_[0-9]{1,4}", key)


def test_photo_set_hash_ignores_the_order() -> None:
    a = photo_set_hash(["2196291_1_4", "2196291_0_4", "2196291_2_4"])
    b = photo_set_hash(["2196291_2_4", "2196291_1_4", "2196291_0_4"])
    assert a == b
    assert len(a) == 64
    assert all(c in "0123456789abcdef" for c in a)


def test_photo_set_hash_changes_with_a_new_photo_or_a_new_version() -> None:
    base = photo_set_hash(["2196291_0_4", "2196291_1_4"])
    assert photo_set_hash(["2196291_0_4", "2196291_1_4", "2196291_2_4"]) != base
    # A new photo version (the last number) is a new photo set.
    assert photo_set_hash(["2196291_0_5", "2196291_1_4"]) != base


def test_photo_set_hash_ignores_duplicates() -> None:
    assert photo_set_hash(["2196291_0_4", "2196291_0_4"]) == photo_set_hash(["2196291_0_4"])


def test_photo_set_hash_of_no_photos_is_stable() -> None:
    assert photo_set_hash([]) == photo_set_hash([])
    assert photo_set_hash([]) != photo_set_hash(["2196291_0_4"])


def test_photo_set_member_uses_the_key_then_the_file_name() -> None:
    assert photo_set_member("2196291_0_4", f"{BASE}/bigphoto/291/other_9_9.jpg") == "2196291_0_4"
    assert photo_set_member(None, f"{BASE}/bigphoto/291/2196291_3_4.jpg") == "2196291_3_4"
    # No key in the name: the member is the file name with a prefix, so that it never looks like a key.
    assert photo_set_member(None, f"{BASE}/bigphoto/291/cover.jpg") == "file:cover.jpg"
    assert photo_set_member(None, None) is None


def test_file_stem_has_no_query_and_no_folders() -> None:
    assert file_stem(f"{BASE}/bigphoto/291/genMid.2196291_11_4.jpg?x=1") == "genMid.2196291_11_4.jpg"
    assert file_stem(f"{BASE}/bigphoto/291/") is None
    assert file_stem(None) is None
