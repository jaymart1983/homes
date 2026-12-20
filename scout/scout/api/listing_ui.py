"""API of the listing experience (work package UI-01, PLAN.md sections 9.2 to 9.4).

Routes:
- GET  /api/marks                           Marks of both persons on one record type (optional one id).
- PUT  /api/marks/{entity_type}/{entity_id} Change the caller's own marks (scout.core.marks).
- GET  /api/saved-searches                  Listing saved searches of both persons.
- POST /api/saved-searches                  Create a saved search for the caller.
- PUT  /api/saved-searches/{id}             Replace one of the caller's own saved searches.
- DELETE /api/saved-searches/{id}           Delete one of the caller's own saved searches.
- GET  /api/saved-searches/{id}/matches     New listings of a saved search in the last N days.
- GET  /api/feed/summary                    New, active and removed counts for one area (Feed > New).
- GET  /api/feed/new                        Saved search matches, price changes and favorites (Feed > New).
- GET  /api/areas/{id}/listing-ids          Ids of the visible listings inside one area (map area filter).
- GET  /api/listings/{id}/provenance        Provenance drawer of the listing panel.

Rules:
- Each route needs a full session. Each change route needs the CSRF token and the app Origin.
- No route sends a request to a data source or a portal. Each response goes through the output filter.
- No response holds a portal URL or a photo URL. The provenance drawer shows ids and times only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from psycopg.rows import dict_row

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.auth.sessions import SessionInfo
from scout.core import candidates as candidates_core
from scout.core import marks as marks_core
from scout.core import saved_search as ss
from scout.core import sharing

router = APIRouter(
    prefix="/api", tags=["listing-ui"], dependencies=[Depends(require_user), Depends(check_change)]
)

User = Annotated[SessionInfo, Depends(require_user)]
EntityType = Annotated[str, Path(pattern=r"^(listing|place|event|area|news_item)$")]
Days = Annotated[int, Query(ge=1, le=90)]
FEED_DAYS = 7
FEED_LIMIT = 50


def _since(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


# Marks -------------------------------------------------------------------------------------------


@router.get("/marks")
async def get_marks(
    request: Request,
    user: User,
    entity_type: Annotated[str, Query(pattern=r"^(listing|place|event|area|news_item)$")] = "listing",
    entity_id: Annotated[int | None, Query(ge=1)] = None,
    scope: Annotated[sharing.Scope, Query()] = "all",
) -> dict:
    """Return visible marks (own, AI, and shared) on records of one type, or on one record."""
    ids = None if entity_id is None else [entity_id]
    async with get_pools(request).app.connection() as conn:
        rows = await marks_core.list_marks(
            conn,
            entity_type=entity_type,
            entity_ids=ids,
            viewer_user_id=user.user_id,
            scope=scope,
        )
    return scrub({"marks": rows})


@router.put("/marks/{entity_type}/{entity_id}")
async def put_mark(
    entity_type: EntityType,
    entity_id: Annotated[int, Path(ge=1)],
    change: marks_core.MarkChange,
    request: Request,
    user: User,
) -> dict:
    """Change the caller's own marks on one record. A rating on a record that is not a listing gets 422."""
    async with get_pools(request).app.connection() as conn:
        try:
            # AG-9: the favorite hook of AG-12 runs in the same transaction. A new favorite of a
            # listing queues the research job.
            row, _hook = await candidates_core.set_mark_with_hook(
                conn,
                user_id=user.user_id,
                entity_type=entity_type,
                entity_id=entity_id,
                change=change,
                route=f"PUT /api/marks/{entity_type}",
            )
        except marks_core.MarkTargetMissing as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
        except marks_core.MarkRefused as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return scrub({"mark": row})


# Saved searches ----------------------------------------------------------------------------------


def _search_error(exc: ss.SavedSearchError) -> HTTPException:
    if isinstance(exc, ss.SavedSearchNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


@router.get("/saved-searches")
async def get_saved_searches(
    request: Request,
    user: User,
    scope: Annotated[sharing.Scope, Query()] = "all",
) -> dict:
    """Return listing saved searches visible to the caller."""
    async with get_pools(request).app.connection() as conn:
        rows = await ss.list_searches(conn, user.user_id, scope=scope)
    return scrub({"saved_searches": rows})


@router.post("/saved-searches", status_code=status.HTTP_201_CREATED)
async def post_saved_search(body: ss.SavedSearchIn, request: Request, user: User) -> dict:
    """Create a listing saved search for the caller."""
    async with get_pools(request).app.connection() as conn:
        try:
            row = await ss.create_search(conn, user.user_id, body)
        except ss.SavedSearchError as exc:
            raise _search_error(exc) from None
    return scrub({"saved_search": row})


@router.put("/saved-searches/{search_id}")
async def put_saved_search(
    search_id: Annotated[int, Path(ge=1)], body: ss.SavedSearchIn, request: Request, user: User
) -> dict:
    """Replace one of the caller's own (or edit-shared) saved searches."""
    async with get_pools(request).app.connection() as conn:
        try:
            row = await ss.update_search(conn, user.user_id, search_id, body)
        except ss.SavedSearchError as exc:
            raise _search_error(exc) from None
    return scrub({"saved_search": row})


@router.delete("/saved-searches/{search_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_saved_search(
    search_id: Annotated[int, Path(ge=1)], request: Request, user: User
) -> Response:
    """Delete one of the caller's own saved searches."""
    async with get_pools(request).app.connection() as conn:
        try:
            await ss.delete_search(conn, user.user_id, search_id)
        except ss.SavedSearchError as exc:
            raise _search_error(exc) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/saved-searches/{search_id}/matches")
async def get_saved_search_matches(
    search_id: Annotated[int, Path(ge=1)], request: Request, user: User, days: Days = FEED_DAYS
) -> dict:
    """Return the listings of a saved search that are new in the last N days."""
    async with get_pools(request).app.connection() as conn:
        try:
            search = await ss.get_search(conn, user.user_id, search_id)
            filters = ss.parse_filters(search["filters"])
        except ss.SavedSearchError as exc:
            raise _search_error(exc) from None
        rows = await ss.new_matches(conn, filters, _since(days), viewer_user_id=user.user_id)
    return scrub({"saved_search": search, "days": days, "matches": rows})


# Feed > New ---------------------------------------------------------------------------------------

# The feed counts use the default map scope: visible, in the price band, no builder plan.
_SCOPE = """
    FROM core.listing l
   WHERE l.hidden_at IS NULL AND l.in_band AND NOT l.is_builder_plan
     AND (%(area)s::int IS NULL OR EXISTS (
          SELECT 1 FROM core.area a WHERE a.id = %(area)s::int AND ST_Covers(a.geom, l.geom)))
"""


@router.get("/feed/summary")
async def feed_summary(
    request: Request,
    area_id: Annotated[int | None, Query(ge=1)] = None,
    days: Days = FEED_DAYS,
) -> dict:
    """Return the new, active and removed listing counts for one area (or all areas) and N days.

    - new: a list date or a first sighting in the period, and not off the market.
    - active: status active or coming_soon now. pending and unknown are separate counts.
    - removed: status off_market or sold, with an off-market date or an off-market event in the period.
    """
    since = _since(days)
    params = {"area": area_id, "since": since}
    sql = f"""
        SELECT
          count(*) FILTER (WHERE l.status NOT IN ('off_market', 'sold') AND {ss.NEW_SINCE_SQL}) AS new,
          count(*) FILTER (WHERE l.status IN ('active', 'coming_soon')) AS active,
          count(*) FILTER (WHERE l.status = 'pending') AS pending,
          count(*) FILTER (WHERE l.status = 'unknown') AS unknown_status,
          count(*) FILTER (WHERE l.status IN ('off_market', 'sold') AND (
              l.off_market_date >= (%(since)s AT TIME ZONE 'America/Denver')::date
              OR EXISTS (SELECT 1 FROM core.listing_event e
                          WHERE e.listing_id = l.id AND e.kind IN ('off_market', 'sold')
                            AND e.at >= %(since)s))) AS removed
        {_SCOPE}
    """  # noqa: S608 - the text holds constants only. Values are bound.
    async with get_pools(request).app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        area = None
        if area_id is not None:
            await cur.execute("SELECT id, name, region FROM core.area WHERE id = %s", (area_id,))
            area = await cur.fetchone()
            if area is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "The area does not exist.")
        await cur.execute(sql, params)
        counts = await cur.fetchone()
    return scrub({"area": area, "days": days, "since": since.isoformat(), "counts": counts})


_LISTING_COLUMNS = """
    l.id, l.address_line, l.unit, l.city, l.state, l.status, l.list_price, l.beds, l.baths, l.sqft,
    ST_Y(l.geom::geometry) AS lat, ST_X(l.geom::geometry) AS lon
"""


@router.get("/feed/new")
async def feed_new(
    request: Request,
    user: User,
    days: Days = FEED_DAYS,
    scope: Annotated[sharing.Scope, Query()] = "all",
) -> dict:
    """Return the Feed > New lists: saved search matches (notify feed or push), price changes, favorites."""
    since = _since(days)
    norm_scope = sharing.normalize_scope(scope)
    async with get_pools(request).app.connection() as conn:
        searches = await ss.list_searches(conn, user.user_id, scope=norm_scope)
        groups = []
        for search in searches:
            if search["notify"] == "none":
                continue
            try:
                filters = ss.parse_filters(search["filters"])
            except ss.SavedSearchError:
                groups.append(
                    {"saved_search": search, "error": "The stored filters are not valid.", "matches": []}
                )
                continue
            rows = await ss.new_matches(conn, filters, since, limit=FEED_LIMIT, viewer_user_id=user.user_id)
            groups.append({"saved_search": search, "error": None, "matches": rows})

        acct_shares = await sharing.account_shares_incoming(conn, user.user_id)
        mark_shares = await sharing.listing_mark_shares_incoming(conn, user.user_id)

        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                SELECT {_LISTING_COLUMNS}, e.at, e.price AS new_price,
                       (SELECT p.price FROM core.listing_event p
                         WHERE p.listing_id = e.listing_id AND p.at < e.at AND p.price IS NOT NULL
                         ORDER BY p.at DESC LIMIT 1) AS old_price
                  FROM core.listing_event e
                  JOIN core.listing l ON l.id = e.listing_id
                 WHERE e.kind = 'price_change' AND e.at >= %s
                   AND l.hidden_at IS NULL AND l.in_band AND NOT l.is_builder_plan
                 ORDER BY e.at DESC
                 LIMIT %s
                """,  # noqa: S608 - _LISTING_COLUMNS is a module constant.
                (since, FEED_LIMIT),
            )
            price_changes = await cur.fetchall()
            await cur.execute(
                f"""
                SELECT {_LISTING_COLUMNS},
                       n.author_user_id,
                       u.display_name AS author_name,
                       n.updated_at AS marked_at
                  FROM core.note n
                  JOIN core.listing l ON l.id = n.entity_id
                  JOIN auth.app_user u ON u.id = n.author_user_id
                 WHERE n.entity_type = 'listing' AND n.is_favorite AND n.deleted_at IS NULL
                   AND l.hidden_at IS NULL
                 ORDER BY n.updated_at DESC
                 LIMIT 600
                """,  # noqa: S608 - _LISTING_COLUMNS is a module constant.
            )
            fav_rows = await cur.fetchall()

        by_listing: dict[int, dict] = {}
        for fr in fav_rows:
            author_id = int(fr["author_user_id"])
            lid = int(fr["id"])
            is_mine = author_id == user.user_id
            if not is_mine and author_id not in acct_shares and (lid, author_id) not in mark_shares:
                continue
            if not sharing.matches_scope(norm_scope, is_mine=is_mine):
                continue
            entry = by_listing.get(lid)
            if entry is None:
                entry = {k: v for k, v in fr.items() if k not in ("author_user_id", "author_name")}
                entry["favorite_of"] = [fr["author_name"]]
                by_listing[lid] = entry
            else:
                if fr["author_name"] not in entry["favorite_of"]:
                    entry["favorite_of"].append(fr["author_name"])
                    entry["favorite_of"].sort()
                if fr["marked_at"] > entry["marked_at"]:
                    entry["marked_at"] = fr["marked_at"]
        favorites = sorted(by_listing.values(), key=lambda x: x["marked_at"], reverse=True)[:200]
    return scrub(
        {
            "days": days,
            "since": since.isoformat(),
            "saved_searches": groups,
            "price_changes": price_changes,
            "favorites": favorites,
        }
    )


# Map area filter ---------------------------------------------------------------------------------


@router.get("/areas/{area_id}/listing-ids")
async def area_listing_ids(area_id: Annotated[int, Path(ge=1)], request: Request) -> dict:
    """Return the ids of the visible listings whose point is inside the area."""
    async with get_pools(request).app.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT 1 FROM core.area WHERE id = %s", (area_id,))
        if await cur.fetchone() is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The area does not exist.")
        await cur.execute(
            """
            SELECT coalesce(array_agg(l.id ORDER BY l.id), '{}')
              FROM core.listing l JOIN core.area a ON a.id = %s
             WHERE l.hidden_at IS NULL AND ST_Covers(a.geom, l.geom)
            """,
            (area_id,),
        )
        row = await cur.fetchone()
    return {"area_id": area_id, "ids": list(row[0]) if row else []}


# Provenance drawer -------------------------------------------------------------------------------


@router.get("/listings/{listing_id}/provenance")
async def listing_provenance(listing_id: Annotated[int, Path(ge=1)], request: Request) -> dict:
    """Return where the listing data came from: source, times, actors, locked fields, ids and raw records.

    The result has no payload, no source URL and no portal path.
    """
    async with get_pools(request).app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT l.id, s.slug AS source, s.name AS source_name, s.kind AS source_kind, s.trust_rank,
                   l.first_seen_at, l.last_seen_at, l.created_at, l.updated_at, l.created_by, l.updated_by,
                   l.field_source, l.locked_fields, l.last_run_id, l.detail_state, l.miss_count
              FROM core.listing l JOIN core.source s ON s.id = l.source_id
             WHERE l.id = %s AND l.hidden_at IS NULL
            """,
            (listing_id,),
        )
        listing = await cur.fetchone()
        if listing is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The listing does not exist.")
        source_ids = {int(v) for v in (listing["field_source"] or {}).values() if str(v).isdigit()}
        await cur.execute(
            "SELECT id, slug, name FROM core.source WHERE id = ANY(%s) ORDER BY id", (sorted(source_ids),)
        )
        sources = {str(r["id"]): r["slug"] for r in await cur.fetchall()}
        listing["field_source"] = {
            col: sources.get(str(sid), str(sid))
            for col, sid in sorted((listing["field_source"] or {}).items())
        }
        await cur.execute(
            """
            SELECT scheme, external_id FROM core.listing_external_id
             WHERE listing_id = %s ORDER BY scheme, external_id
            """,
            (listing_id,),
        )
        external_ids = await cur.fetchall()
        await cur.execute(
            """
            SELECT r.id, s.slug AS source, r.external_id, r.first_seen_at, r.last_seen_at, r.is_current,
                   r.parse_status, r.first_run_id, r.last_run_id
              FROM raw.record r JOIN core.source s ON s.id = r.source_id
             WHERE r.entity_type = 'listing' AND r.entity_id = %s
             ORDER BY r.last_seen_at DESC, r.id DESC
             LIMIT 20
            """,
            (listing_id,),
        )
        raw_records = await cur.fetchall()
        await cur.execute(
            """
            SELECT r.id, r.kind, r.started_at, r.finished_at, r.outcome, r.complete_pull
              FROM jobs.run r WHERE r.id = %s
            """,
            (listing["last_run_id"],),
        )
        last_run = await cur.fetchone()
        await cur.execute(
            "SELECT fetched_at, mls_source_name FROM core.listing_detail WHERE listing_id = %s", (listing_id,)
        )
        detail = await cur.fetchone()
    return scrub(
        {
            "listing": listing,
            "external_ids": external_ids,
            "raw_records": raw_records,
            "last_run": last_run,
            "detail": detail,
        }
    )
