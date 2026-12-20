"""Per-user data isolation and whole-account / item-level sharing rules.

Every user's personal Scout data (Files, Saved Searches, Saved Areas, Listing Marks/Ratings/Notes,
Mortgage Profile & Lender Offers) is private by default.

Collaboration works at two levels:
1. Whole-account sharing (core.account_share): owner grants another user 'view' or 'edit' access to
   all of their personal Scout data (except private AiR main chat).
2. Granular item sharing (core.item_share): owner grants another user 'view' or 'edit' access to one
   specific item:
   - 'file': core.file.id
   - 'saved_search': core.saved_search.id
   - 'saved_area': core.saved_area.id
   - 'listing_mark': core.listing.id (shares owner's favorites, ratings, and notes on that listing)
   - 'mortgage': owner's user_id (shares owner's mortgage profile and lender offers)

When both an account share and an item share apply, the higher permission ('edit' > 'view') wins.
"""

from __future__ import annotations

from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.rows import dict_row

Scope = Literal["all", "mine", "shared"]
ItemType = Literal["file", "saved_search", "saved_area", "listing_mark", "mortgage"]
Permission = Literal["view", "edit"]
AccessLevel = Literal["owner", "edit", "view"]

VALID_SCOPES = frozenset({"all", "mine", "shared"})
VALID_ITEM_TYPES = frozenset({"file", "saved_search", "saved_area", "listing_mark", "mortgage"})
VALID_PERMISSIONS = frozenset({"view", "edit"})

_RANK = {"view": 1, "edit": 2, "owner": 3}


def normalize_scope(raw: str | None) -> Scope:
    """Normalize a scope query parameter to 'all', 'mine', or 'shared'."""
    val = (raw or "all").strip().lower()
    if val == "mine":
        return "mine"
    if val == "shared":
        return "shared"
    return "all"


def best_permission(a: str | None, b: str | None) -> Permission | None:
    """Return the higher of two permissions ('edit' > 'view')."""
    ra = _RANK.get(a or "", 0)
    rb = _RANK.get(b or "", 0)
    if max(ra, rb) == 0:
        return None
    return "edit" if max(ra, rb) >= 2 else "view"


def matches_scope(scope: Scope, *, is_mine: bool) -> bool:
    """Return True when an item belongs in the requested scope view."""
    if scope == "mine":
        return is_mine
    if scope == "shared":
        return not is_mine
    return True


async def account_shares_incoming(conn: AsyncConnection, user_id: int) -> dict[int, Permission]:
    """Return {owner_user_id: permission} for accounts shared WITH user_id."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT s.owner_user_id, s.permission
              FROM core.account_share s
              JOIN auth.app_user u ON u.id = s.owner_user_id
             WHERE s.shared_with_user_id = %s
               AND u.disabled_at IS NULL
            """,
            (user_id,),
        )
        rows = await cur.fetchall()
    return {int(r["owner_user_id"]): r["permission"] for r in rows}


async def item_shares_incoming(
    conn: AsyncConnection, user_id: int, item_type: ItemType
) -> dict[int, Permission]:
    """Return {item_id: best_permission} for items of item_type shared WITH user_id."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT s.item_id, s.permission
              FROM core.item_share s
              JOIN auth.app_user u ON u.id = s.owner_user_id
             WHERE s.shared_with_user_id = %s
               AND s.item_type = %s
               AND u.disabled_at IS NULL
            """,
            (user_id, item_type),
        )
        rows = await cur.fetchall()
    out: dict[int, Permission] = {}
    for row in rows:
        item_id = int(row["item_id"])
        perm = best_permission(out.get(item_id), row["permission"])
        if perm is not None:
            out[item_id] = perm
    return out


async def listing_mark_shares_incoming(
    conn: AsyncConnection, user_id: int, listing_id: int | None = None
) -> dict[tuple[int, int], Permission]:
    """Return {(listing_id, owner_user_id): permission} for listing_mark shares granted to user_id."""
    async with conn.cursor(row_factory=dict_row) as cur:
        if listing_id is not None:
            await cur.execute(
                """
                SELECT s.item_id AS listing_id, s.owner_user_id, s.permission
                  FROM core.item_share s
                  JOIN auth.app_user u ON u.id = s.owner_user_id
                 WHERE s.shared_with_user_id = %s
                   AND s.item_type = 'listing_mark'
                   AND s.item_id = %s
                   AND u.disabled_at IS NULL
                """,
                (user_id, listing_id),
            )
        else:
            await cur.execute(
                """
                SELECT s.item_id AS listing_id, s.owner_user_id, s.permission
                  FROM core.item_share s
                  JOIN auth.app_user u ON u.id = s.owner_user_id
                 WHERE s.shared_with_user_id = %s
                   AND s.item_type = 'listing_mark'
                   AND u.disabled_at IS NULL
                """,
                (user_id,),
            )
        rows = await cur.fetchall()
    return {(int(r["listing_id"]), int(r["owner_user_id"])): r["permission"] for r in rows}


def resolve_access(
    *,
    user_id: int,
    owner_user_id: int | None,
    item_id: int,
    acct_shares: dict[int, Permission],
    item_shares: dict[int, Permission],
    seed_readable: bool = False,
) -> AccessLevel | None:
    """Compute effective access ('owner', 'edit', 'view', or None) from preloaded share maps."""
    if owner_user_id is not None and owner_user_id == user_id:
        return "owner"
    if owner_user_id is None and seed_readable:
        return "view"
    acct_perm = acct_shares.get(owner_user_id) if owner_user_id is not None else None
    item_perm = item_shares.get(item_id)
    best = best_permission(acct_perm, item_perm)
    return best


async def check_item_access(
    conn: AsyncConnection,
    *,
    user_id: int,
    item_type: ItemType,
    item_id: int,
    owner_user_id: int | None,
    need_edit: bool = False,
    seed_readable: bool = False,
) -> AccessLevel | None:
    """Return effective access level for one item, or None if unauthorized."""
    if owner_user_id is not None and owner_user_id == user_id:
        return "owner"
    if owner_user_id is None:
        if seed_readable and not need_edit:
            return "view"
        return None

    acct_perm: str | None = None
    cur = await conn.execute(
        """
        SELECT s.permission
          FROM core.account_share s
          JOIN auth.app_user u ON u.id = s.owner_user_id
         WHERE s.owner_user_id = %s
           AND s.shared_with_user_id = %s
           AND u.disabled_at IS NULL
        """,
        (owner_user_id, user_id),
    )
    row = await cur.fetchone()
    if row is not None:
        acct_perm = str(row[0])

    item_perm: str | None = None
    cur2 = await conn.execute(
        """
        SELECT s.permission
          FROM core.item_share s
          JOIN auth.app_user u ON u.id = s.owner_user_id
         WHERE s.owner_user_id = %s
           AND s.shared_with_user_id = %s
           AND s.item_type = %s
           AND s.item_id = %s
           AND u.disabled_at IS NULL
        """,
        (owner_user_id, user_id, item_type, item_id),
    )
    row2 = await cur2.fetchone()
    if row2 is not None:
        item_perm = str(row2[0])

    best = best_permission(acct_perm, item_perm)
    if best is None:
        return None
    if need_edit and best != "edit":
        return None
    return best


async def users_with_item_access(
    conn: AsyncConnection,
    *,
    item_type: ItemType,
    item_id: int,
    owner_user_id: int | None,
) -> set[int]:
    """Return user IDs of active human users who have access to this item (owner + collaborators)."""
    recipients: set[int] = set()
    if owner_user_id is None:
        return recipients
    recipients.add(owner_user_id)
    cur = await conn.execute(
        """
        SELECT u.id
          FROM auth.app_user u
         WHERE u.disabled_at IS NULL
           AND u.role IN ('admin', 'member')
           AND (
             EXISTS (
               SELECT 1 FROM core.account_share s
                WHERE s.owner_user_id = %s AND s.shared_with_user_id = u.id
             )
             OR EXISTS (
               SELECT 1 FROM core.item_share i
                WHERE i.owner_user_id = %s
                  AND i.shared_with_user_id = u.id
                  AND i.item_type = %s
                  AND i.item_id = %s
             )
           )
        """,
        (owner_user_id, owner_user_id, item_type, item_id),
    )
    for row in await cur.fetchall():
        recipients.add(int(row[0]))
    return recipients


async def list_shareable_people(conn: AsyncConnection, exclude_user_id: int) -> list[dict[str, Any]]:
    """Return active human users available to share with (excluding the caller)."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, display_name, email, username
              FROM auth.app_user
             WHERE id <> %s
               AND disabled_at IS NULL
               AND role IN ('admin', 'member')
             ORDER BY lower(display_name), id
            """,
            (exclude_user_id,),
        )
        return await cur.fetchall()


async def list_account_shares(conn: AsyncConnection, user_id: int) -> dict[str, list[dict[str, Any]]]:
    """Return outgoing (my data shared with others) and incoming (shared with me) account shares."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT s.id,
                   s.shared_with_user_id AS user_id,
                   u.display_name,
                   u.email,
                   u.username,
                   s.permission,
                   s.created_at,
                   s.updated_at
              FROM core.account_share s
              JOIN auth.app_user u ON u.id = s.shared_with_user_id
             WHERE s.owner_user_id = %s
               AND u.disabled_at IS NULL
             ORDER BY lower(u.display_name), s.id
            """,
            (user_id,),
        )
        outgoing = await cur.fetchall()
        await cur.execute(
            """
            SELECT s.id,
                   s.owner_user_id AS user_id,
                   u.display_name,
                   u.email,
                   u.username,
                   s.permission,
                   s.created_at,
                   s.updated_at
              FROM core.account_share s
              JOIN auth.app_user u ON u.id = s.owner_user_id
             WHERE s.shared_with_user_id = %s
               AND u.disabled_at IS NULL
             ORDER BY lower(u.display_name), s.id
            """,
            (user_id,),
        )
        incoming = await cur.fetchall()
    return {"outgoing": outgoing, "incoming": incoming}


async def upsert_account_share(
    conn: AsyncConnection,
    *,
    owner_user_id: int,
    shared_with_user_id: int,
    permission: Permission,
) -> dict[str, Any]:
    """Grant or update a whole-account share."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO core.account_share (owner_user_id, shared_with_user_id, permission)
            VALUES (%s, %s, %s)
            ON CONFLICT (owner_user_id, shared_with_user_id) DO UPDATE
               SET permission = EXCLUDED.permission,
                   updated_at = now()
            RETURNING id, owner_user_id, shared_with_user_id, permission, created_at, updated_at
            """,
            (owner_user_id, shared_with_user_id, permission),
        )
        row = await cur.fetchone()
    assert row is not None
    return row


async def delete_account_share(
    conn: AsyncConnection, *, owner_user_id: int, shared_with_user_id: int
) -> bool:
    """Revoke a whole-account share between owner and recipient."""
    cur = await conn.execute(
        """
        DELETE FROM core.account_share
         WHERE owner_user_id = %s AND shared_with_user_id = %s
        """,
        (owner_user_id, shared_with_user_id),
    )
    return cur.rowcount > 0


async def verify_item_ownership(
    conn: AsyncConnection, *, owner_user_id: int, item_type: ItemType, item_id: int
) -> bool:
    """Return True if owner_user_id owns (or may share their marks on) the referenced item."""
    if item_type == "mortgage":
        return item_id == owner_user_id
    if item_type == "listing_mark":
        cur = await conn.execute("SELECT 1 FROM core.listing WHERE id = %s", (item_id,))
        return await cur.fetchone() is not None
    if item_type == "file":
        cur = await conn.execute(
            "SELECT 1 FROM core.file WHERE id = %s AND owner_user_id = %s AND deleted_at IS NULL",
            (item_id, owner_user_id),
        )
        return await cur.fetchone() is not None
    if item_type == "saved_search":
        cur = await conn.execute(
            "SELECT 1 FROM core.saved_search WHERE id = %s AND user_id = %s",
            (item_id, owner_user_id),
        )
        return await cur.fetchone() is not None
    if item_type == "saved_area":
        cur = await conn.execute(
            "SELECT 1 FROM core.saved_area WHERE id = %s AND user_id = %s AND deleted_at IS NULL",
            (item_id, owner_user_id),
        )
        return await cur.fetchone() is not None
    return False


async def list_item_shares(
    conn: AsyncConnection,
    user_id: int,
    *,
    item_type: ItemType | None = None,
    item_id: int | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """List outgoing and incoming item shares for user_id, optionally filtered by item_type/item_id."""
    out_conds = ["s.owner_user_id = %s", "u.disabled_at IS NULL"]
    out_params: list[Any] = [user_id]
    in_conds = ["s.shared_with_user_id = %s", "u.disabled_at IS NULL"]
    in_params: list[Any] = [user_id]
    if item_type is not None:
        out_conds.append("s.item_type = %s")
        out_params.append(item_type)
        in_conds.append("s.item_type = %s")
        in_params.append(item_type)
    if item_id is not None:
        out_conds.append("s.item_id = %s")
        out_params.append(item_id)
        in_conds.append("s.item_id = %s")
        in_params.append(item_id)

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT s.id, s.item_type, s.item_id, s.permission,
                   s.shared_with_user_id AS user_id,
                   u.display_name, u.email, u.username,
                   s.created_at, s.updated_at
              FROM core.item_share s
              JOIN auth.app_user u ON u.id = s.shared_with_user_id
             WHERE {" AND ".join(out_conds)}
             ORDER BY lower(u.display_name), s.id
            """,  # noqa: S608 - out_conds contains only static SQL fragments.
            tuple(out_params),
        )
        outgoing = await cur.fetchall()
        await cur.execute(
            f"""
            SELECT s.id, s.item_type, s.item_id, s.permission,
                   s.owner_user_id AS user_id,
                   u.display_name, u.email, u.username,
                   s.created_at, s.updated_at
              FROM core.item_share s
              JOIN auth.app_user u ON u.id = s.owner_user_id
             WHERE {" AND ".join(in_conds)}
             ORDER BY lower(u.display_name), s.id
            """,  # noqa: S608 - in_conds contains only static SQL fragments.
            tuple(in_params),
        )
        incoming = await cur.fetchall()
    return {"outgoing": outgoing, "incoming": incoming}


async def upsert_item_share(
    conn: AsyncConnection,
    *,
    owner_user_id: int,
    shared_with_user_id: int,
    item_type: ItemType,
    item_id: int,
    permission: Permission,
) -> dict[str, Any]:
    """Grant or update an item-level share."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO core.item_share
                   (owner_user_id, shared_with_user_id, item_type, item_id, permission)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (owner_user_id, shared_with_user_id, item_type, item_id) DO UPDATE
               SET permission = EXCLUDED.permission,
                   updated_at = now()
            RETURNING id, owner_user_id, shared_with_user_id, item_type, item_id, permission,
                      created_at, updated_at
            """,
            (owner_user_id, shared_with_user_id, item_type, item_id, permission),
        )
        row = await cur.fetchone()
    assert row is not None
    return row


async def delete_item_share(conn: AsyncConnection, *, user_id: int, share_id: int) -> bool:
    """Delete an item share if caller is either the owner or the recipient."""
    cur = await conn.execute(
        """
        DELETE FROM core.item_share
         WHERE id = %s AND (owner_user_id = %s OR shared_with_user_id = %s)
        """,
        (share_id, user_id, user_id),
    )
    return cur.rowcount > 0
