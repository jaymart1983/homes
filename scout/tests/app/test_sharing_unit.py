"""Unit tests for sharing permission resolution and scope filtering logic."""

from __future__ import annotations

from scout.core import sharing


def test_normalize_scope() -> None:
    assert sharing.normalize_scope(None) == "all"
    assert sharing.normalize_scope("all") == "all"
    assert sharing.normalize_scope("MINE") == "mine"
    assert sharing.normalize_scope("shared") == "shared"
    assert sharing.normalize_scope("unknown") == "all"


def test_best_permission_prefers_edit_over_view() -> None:
    assert sharing.best_permission(None, None) is None
    assert sharing.best_permission("view", None) == "view"
    assert sharing.best_permission(None, "edit") == "edit"
    assert sharing.best_permission("view", "edit") == "edit"
    assert sharing.best_permission("edit", "view") == "edit"


def test_resolve_access_hierarchy() -> None:
    # Owner always gets 'owner'.
    assert (
        sharing.resolve_access(
            user_id=1,
            owner_user_id=1,
            item_id=10,
            acct_shares={},
            item_shares={},
        )
        == "owner"
    )
    # Private item without share returns None.
    assert (
        sharing.resolve_access(
            user_id=2,
            owner_user_id=1,
            item_id=10,
            acct_shares={},
            item_shares={},
        )
        is None
    )
    # Account view + item edit => edit wins.
    assert (
        sharing.resolve_access(
            user_id=2,
            owner_user_id=1,
            item_id=10,
            acct_shares={1: "view"},
            item_shares={10: "edit"},
        )
        == "edit"
    )
    # Seed item with no owner is readable when seed_readable=True.
    assert (
        sharing.resolve_access(
            user_id=2,
            owner_user_id=None,
            item_id=10,
            acct_shares={},
            item_shares={},
            seed_readable=True,
        )
        == "view"
    )


def test_matches_scope() -> None:
    assert sharing.matches_scope("all", is_mine=True)
    assert sharing.matches_scope("all", is_mine=False)
    assert sharing.matches_scope("mine", is_mine=True)
    assert not sharing.matches_scope("mine", is_mine=False)
    assert not sharing.matches_scope("shared", is_mine=True)
    assert sharing.matches_scope("shared", is_mine=False)
