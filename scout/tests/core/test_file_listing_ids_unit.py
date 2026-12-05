"""Unit tests of the listings of a File in the File list (owner, 2026-11-18: the File tabs on the map)."""

from scout.core.files import listing_ids


def test_own_listing_first_then_chips_once_each() -> None:
    body = "Picks: [[listing:7]], [[listing:3]] and [[listing:7]] again. A place: [[place:9]]."
    assert listing_ids(3, body) == [3, 7]


def test_no_listing() -> None:
    assert listing_ids(None, "No chips here.") == []
    assert listing_ids(None, "") == []


def test_limit() -> None:
    body = " ".join(f"[[listing:{i}]]" for i in range(1, 20))
    assert listing_ids(None, body, limit=5) == [1, 2, 3, 4, 5]
