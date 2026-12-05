"""News feed API (work package NEWS-01, proposal-data-first.md section 9.5).

Routes:
- GET  /api/news               feed tiles with filters: region, category, text. Keyset paging.
- GET  /api/news/meta          regions and the categories with counts (for the filter chips).
- POST /api/news/{id}/hide     hide a tile for both persons. POST /api/news/{id}/unhide shows it again.
- GET  /api/news/feeds         the publisher feed list with the last read result and the provider switches.
- POST /api/news/feeds, PATCH /api/news/feeds/{id}, DELETE /api/news/feeds/{id}: admin only.

Rules:
- Each route needs a full session. Each change needs the CSRF token and the app origin.
- The server checks the URL scheme of each link again before it sends the link (http or https only).
  A link that fails the check goes out as null. The web app checks it a third time.
- A feed URL must be https on a host name, not a portal and not news.google.com.
- Each change writes an ops.audit_log row with the actor user:<id>.
- The app sends no request to a feed. Only the worker reads the feeds through scout.egress.
"""

from __future__ import annotations

import base64
import re
from datetime import datetime
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from psycopg import errors as pg_errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator

from scout.api.db import Pools
from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_admin, require_user
from scout.auth.sessions import SessionInfo
from scout.connectors.news_rss import CATEGORIES, MAX_ENABLED_FEEDS, REGIONS, UnsafeLink, safe_link
from scout.egress.deny import is_egress_denied_host

PoolsDep = Annotated[Pools, Depends(get_pools)]

router = APIRouter(
    prefix="/api/news", tags=["news"], dependencies=[Depends(require_user), Depends(check_change)]
)

PAGE_DEFAULT = 30
PAGE_MAX = 100
MAX_QUERY_LEN = 100
FEED_URL_RE = re.compile(
    r"^https://(?P<host>[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+)"
    r"(/[^\s#\\]*)?$"
)
ITEM_FIELDS = (
    "id",
    "title",
    "publisher",
    "summary",
    "url",
    "category",
    "published_at",
    "region",
    "source",
    "hidden",
)
FEED_FIELDS = (
    "id",
    "name",
    "feed_url",
    "host",
    "region",
    "category",
    "area_filter",
    "match_terms",
    "enabled",
    "note",
    "last_fetched_at",
    "last_status",
    "last_http_status",
    "last_item_count",
    "last_error",
    "updated_at",
    "updated_by",
)


def _actor(session: SessionInfo) -> str:
    return f"user:{session.user_id}"


def checked_link(url: Any) -> str | None:
    """Return the link when it passes the URL scheme check, else None."""
    try:
        return safe_link(url)
    except UnsafeLink:
        return None


def _cursor_encode(at: datetime, item_id: int) -> str:
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{item_id}".encode()).decode().rstrip("=")


def _cursor_decode(cursor: str) -> tuple[datetime, int]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        at_text, id_text = raw.rsplit("|", 1)
        return datetime.fromisoformat(at_text), int(id_text)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The cursor is not valid.") from None


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@router.get("")
async def list_news(
    pools: PoolsDep,
    region: Annotated[str | None, Query(pattern=r"^(utah|boise)$")] = None,
    category: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{0,31}$")] = None,
    q: Annotated[str | None, Query(max_length=MAX_QUERY_LEN)] = None,
    hidden: bool = False,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = PAGE_DEFAULT,
) -> dict[str, Any]:
    """Return news tiles, newest first. hidden=true lists the hidden tiles only."""
    where = ["n.hidden_at IS NOT NULL" if hidden else "n.hidden_at IS NULL"]
    params: dict[str, Any] = {"limit": limit + 1}
    if region:
        where.append("n.region = %(region)s")
        params["region"] = region
    if category:
        where.append("n.category = %(category)s")
        params["category"] = category
    text = (q or "").strip()
    if text:
        where.append(
            "(n.title ILIKE %(q)s ESCAPE '\\' OR n.summary ILIKE %(q)s ESCAPE '\\' "
            "OR n.publisher ILIKE %(q)s ESCAPE '\\')"
        )
        params["q"] = _like(text)
    if cursor:
        at, item_id = _cursor_decode(cursor)
        where.append("(coalesce(n.published_at, n.first_seen_at), n.id) < (%(at)s, %(cid)s)")
        params.update(at=at, cid=item_id)
    sql = f"""
        SELECT n.id, n.title, n.publisher, n.summary, n.url, n.category, n.published_at, n.region,
               s.slug AS source, n.hidden_at IS NOT NULL AS hidden,
               coalesce(n.published_at, n.first_seen_at) AS sort_at
          FROM core.news_item n JOIN core.source s ON s.id = n.source_id
         WHERE {" AND ".join(where)}
         ORDER BY coalesce(n.published_at, n.first_seen_at) DESC, n.id DESC
         LIMIT %(limit)s
    """  # noqa: S608 - the WHERE parts are constants. Values are parameters.
    async with pools.app.connection() as conn:
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(sql, params)  # type: ignore[arg-type]
        rows = await cur.fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    items = []
    for row in rows:
        item = {k: row[k] for k in ITEM_FIELDS}
        item["url"] = checked_link(row["url"])
        items.append(item)
    next_cursor = _cursor_encode(rows[-1]["sort_at"], rows[-1]["id"]) if more and rows else None
    return scrub({"items": items, "next_cursor": next_cursor})


@router.get("/meta")
async def news_meta(pools: PoolsDep) -> dict[str, Any]:
    """Return the regions and the categories of the visible items with their counts."""
    async with pools.app.connection() as conn:
        cur = await conn.execute(
            """
            SELECT n.category, count(*) FROM core.news_item n
             WHERE n.hidden_at IS NULL AND n.category IS NOT NULL
             GROUP BY n.category ORDER BY count(*) DESC, n.category
            """
        )
        rows = await cur.fetchall()
    return {
        "regions": list(REGIONS),
        "categories": [{"key": r[0], "count": int(r[1])} for r in rows],
        "feed_categories": list(CATEGORIES),
    }


async def _set_hidden(pools: Any, item_id: int, session: SessionInfo, hide: bool) -> dict[str, Any]:
    actor = _actor(session)
    async with pools.app.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT hidden_at IS NOT NULL FROM core.news_item WHERE id = %s FOR UPDATE", (item_id,)
        )
        row = await cur.fetchone()
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The news item does not exist.")
        if bool(row[0]) != hide:
            await conn.execute(
                """
                UPDATE core.news_item
                   SET hidden_at = CASE WHEN %(hide)s THEN now() END,
                       hidden_by = CASE WHEN %(hide)s THEN %(actor)s END
                 WHERE id = %(id)s
                """,
                {"hide": hide, "actor": actor, "id": item_id},
            )
            await conn.execute(
                """
                INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action)
                VALUES (%s, 'ui', %s, 'core.news_item', %s, %s)
                """,
                (
                    actor,
                    f"/api/news/{item_id}/{'hide' if hide else 'unhide'}",
                    str(item_id),
                    "hide" if hide else "unhide",
                ),
            )
    return {"id": item_id, "hidden": hide}


@router.post("/{item_id}/hide")
async def hide_item(
    item_id: int, session: Annotated[SessionInfo, Depends(require_user)], pools: PoolsDep
) -> dict[str, Any]:
    """Hide a news tile. A hidden tile stays hidden after the next feed read."""
    return await _set_hidden(pools, item_id, session, True)


@router.post("/{item_id}/unhide")
async def unhide_item(
    item_id: int, session: Annotated[SessionInfo, Depends(require_user)], pools: PoolsDep
) -> dict[str, Any]:
    """Show a hidden news tile again."""
    return await _set_hidden(pools, item_id, session, False)


# ------------------------------------------------------------------ publisher feed list


def check_feed_url(value: str) -> str:
    """Return the feed URL when it passes the rules. Raise ValueError with the reason."""
    url = value.strip()
    if len(url) > 500:
        raise ValueError("The feed URL is longer than 500 characters.")
    match = FEED_URL_RE.match(url)
    if not match:
        raise ValueError(
            "The feed URL must start with https://, have a host name in lower case, "
            "and have no port, no user name, no space and no fragment."
        )
    host = match.group("host")
    if host.replace(".", "").isdigit():
        raise ValueError("The feed URL must have a host name, not an IP address.")
    if is_egress_denied_host(host):
        raise ValueError(f"The host {host} is on the portal deny list. Scout never reads it.")
    if host == "news.google.com":
        raise ValueError("Google News has its own provider switch. Do not add it as a publisher feed.")
    return url


class FeedIn(BaseModel):
    """A new publisher feed or a change. Each field of a change is optional."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    feed_url: str | None = Field(default=None, max_length=500)
    region: str | None = Field(default=None, pattern=r"^(utah|boise)$")
    category: str | None = None
    area_filter: bool | None = None
    match_terms: list[Annotated[str, Field(min_length=1, max_length=40)]] | None = Field(
        default=None, max_length=30
    )
    enabled: bool | None = None
    note: str | None = Field(default=None, max_length=500)

    model_config = {"extra": "forbid"}

    @field_validator("feed_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return None if v is None else check_feed_url(v)

    @field_validator("category")
    @classmethod
    def _category(cls, v: str | None) -> str | None:
        if v is not None and v not in CATEGORIES:
            raise ValueError(f"The category must be one of: {', '.join(CATEGORIES)}.")
        return v

    @field_validator("name", "note")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return None if v is None else v.strip()

    @field_validator("match_terms")
    @classmethod
    def _terms(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        terms = [t.strip() for t in v if t.strip()]
        return list(dict.fromkeys(terms))


def _feed_out(row: dict[str, Any]) -> dict[str, Any]:
    return {k: row[k] for k in FEED_FIELDS}


_FEED_SELECT = f"SELECT {', '.join(FEED_FIELDS)} FROM core.news_feed"  # noqa: S608 - constant field list.


def _db_error(exc: psycopg.Error) -> HTTPException:
    diag = exc.diag
    if diag.message_hint == "news_feed_limit":
        return HTTPException(
            status.HTTP_409_CONFLICT,
            f"The feed list has {MAX_ENABLED_FEEDS} enabled feeds. Disable a feed first.",
        )
    if isinstance(exc, pg_errors.UniqueViolation):
        return HTTPException(status.HTTP_409_CONFLICT, "A feed with this URL exists already.")
    if isinstance(exc, pg_errors.CheckViolation):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "A feed value is not valid.")
    raise exc


async def _audit(conn: Any, actor: str, route: str, feed_id: int, action: str, old: Any, new: Any) -> None:
    await conn.execute(
        """
        INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, old_value, new_value)
        VALUES (%s, 'ui', %s, 'core.news_feed', %s, %s, %s, %s)
        """,
        (
            actor,
            route,
            str(feed_id),
            action,
            None if old is None else Jsonb(old),
            None if new is None else Jsonb(new),
        ),
    )


@router.get("/feeds")
async def list_feeds(pools: PoolsDep) -> dict[str, Any]:
    """Return the publisher feed list and the switches of the two news providers."""
    async with pools.app.connection() as conn:
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(_FEED_SELECT + " ORDER BY region, name, id")  # type: ignore[arg-type]
        feeds = [_feed_out(r) for r in await cur.fetchall()]
        await cur.execute(
            """
            SELECT key, enabled, paused_until, pause_reason, daily_request_budget
              FROM jobs.provider WHERE key IN ('news-publishers', 'news-google') ORDER BY key
            """
        )
        providers = await cur.fetchall()
    return {"feeds": feeds, "providers": providers, "max_enabled": MAX_ENABLED_FEEDS}


@router.post("/feeds", status_code=status.HTTP_201_CREATED)
async def create_feed(
    body: FeedIn, session: Annotated[SessionInfo, Depends(require_admin)], pools: PoolsDep
) -> dict[str, Any]:
    """Add a publisher feed. Admin only."""
    if not body.name or not body.feed_url or not body.region:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "A new feed needs a name, a feed URL and a region."
        )
    actor = _actor(session)
    values = {
        "name": body.name,
        "feed_url": body.feed_url,
        "region": body.region,
        "category": body.category or "local",
        "area_filter": True if body.area_filter is None else body.area_filter,
        "match_terms": body.match_terms or [],
        "enabled": bool(body.enabled),
        "note": body.note or None,
    }
    try:
        async with pools.app.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(
                """
                INSERT INTO core.news_feed (name, feed_url, region, category, area_filter, match_terms,
                                            enabled, note, created_by, updated_by)
                VALUES (%(name)s, %(feed_url)s, %(region)s, %(category)s, %(area_filter)s, %(match_terms)s,
                        %(enabled)s, %(note)s, %(actor)s, %(actor)s)
                RETURNING id
                """,
                {**values, "actor": actor},
            )
            row = await cur.fetchone()
            assert row is not None
            await _audit(conn, actor, "/api/news/feeds", row["id"], "insert", None, values)
            await cur.execute(_FEED_SELECT + " WHERE id = %s", (row["id"],))  # type: ignore[arg-type]
            created = await cur.fetchone()
    except psycopg.Error as exc:
        raise _db_error(exc) from None
    assert created is not None
    return _feed_out(created)


@router.patch("/feeds/{feed_id}")
async def update_feed(
    feed_id: int,
    body: FeedIn,
    session: Annotated[SessionInfo, Depends(require_admin)],
    pools: PoolsDep,
) -> dict[str, Any]:
    """Change a publisher feed. Admin only."""
    changes = body.model_dump(exclude_unset=True)
    if any(v is None for k, v in changes.items() if k != "note"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Only the note can be empty.")
    if not changes:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The request changes no field.")
    actor = _actor(session)
    route = f"/api/news/feeds/{feed_id}"
    try:
        async with pools.app.connection() as conn, conn.transaction():
            cur = conn.cursor(row_factory=dict_row)
            await cur.execute(_FEED_SELECT + " WHERE id = %s FOR UPDATE", (feed_id,))  # type: ignore[arg-type]
            old = await cur.fetchone()
            if old is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "The feed does not exist.")
            sets = ", ".join(f"{k} = %({k})s" for k in changes)
            await cur.execute(
                f"""
                UPDATE core.news_feed SET {sets}, updated_at = now(), updated_by = %(actor)s
                 WHERE id = %(id)s
                """,  # noqa: S608 - the column names come from the FeedIn model.
                {**changes, "actor": actor, "id": feed_id},
            )
            for key, value in changes.items():
                if old[key] != value:
                    await conn.execute(
                        """
                        INSERT INTO ops.audit_log (actor, channel, route, table_name, row_id, action, field,
                                                   old_value, new_value)
                        VALUES (%s, 'ui', %s, 'core.news_feed', %s, 'update', %s, %s, %s)
                        """,
                        (actor, route, str(feed_id), key, Jsonb(old[key]), Jsonb(value)),
                    )
            await cur.execute(_FEED_SELECT + " WHERE id = %s", (feed_id,))  # type: ignore[arg-type]
            new = await cur.fetchone()
    except psycopg.Error as exc:
        raise _db_error(exc) from None
    assert new is not None
    return _feed_out(new)


@router.delete("/feeds/{feed_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_feed(
    feed_id: int, session: Annotated[SessionInfo, Depends(require_admin)], pools: PoolsDep
) -> Response:
    """Remove a publisher feed. Admin only. The news items of the feed stay."""
    actor = _actor(session)
    async with pools.app.connection() as conn, conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        await cur.execute(
            "DELETE FROM core.news_feed WHERE id = %s RETURNING name, feed_url, region, enabled", (feed_id,)
        )
        old = await cur.fetchone()
        if old is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The feed does not exist.")
        await _audit(conn, actor, f"/api/news/feeds/{feed_id}", feed_id, "delete", dict(old), None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
