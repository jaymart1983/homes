"""Listing filters and saved searches (work package UI-01, proposal-data-first.md section 3.5).

One Pydantic model, ListingFilters, validates the filters of the map filter sheet and the value of
core.saved_search.filters. The web app applies the same rules in scout/web/src/lib/listing/filters.ts.
Keep the two in step.

Filter rules:
- Hidden rows (hidden_at) never match.
- Out-of-band rows (in_band = false) and builder plans match only when the filter includes them.
- Listings that a person marked "not for us" match only when the filter includes them.
- A bound on price, beds, baths or size excludes a listing with no value for that field.
- "Listed within N days" excludes a listing with no list date.
- The home type filter (property_types) is off when it holds all types or no type. Else a listing with no
  type matches only when the filter holds "other".
- The open house filter (open_house) matches a listing with an open house that starts in the window.
  "weekend" is the coming Saturday and Sunday (the current ones on a weekend). "next_7_days" is the next
  7 days. Only a future open house matches. The start comes from open_house_at or an open_house event.
- An area filter matches a listing whose point is inside one of the areas.
- near_live_m (AI-11b) matches a listing within that distance of a stored cluster of a "Live near" rule.
  The value 0 means inside a cluster. not_near_avoid_m excludes a listing within that distance of a stored
  cluster of an "Avoid" rule. The stored clusters reach 800 m (core.listing_cluster).
- A listing is new by its list date. The first sighting counts only when the list date is missing
  (NEW_SINCE_SQL).

The notify value says how a person hears about new matches: none, feed or push.
The push job (MOB-01) and the feed read the saved searches with new_matches().
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

Status = Literal["active", "coming_soon", "pending", "off_market", "sold", "unknown"]
STATUSES: tuple[Status, ...] = ("active", "coming_soon", "pending", "off_market", "sold", "unknown")
# Legacy rows have the status unknown. The default keeps them on the map.
DEFAULT_STATUSES: tuple[Status, ...] = ("active", "coming_soon", "pending", "unknown")
# The values of core.listing.property_type.
PropertyType = Literal["single_family", "townhouse", "multi_family", "condo", "land", "manufactured", "other"]
PROPERTY_TYPES: tuple[PropertyType, ...] = (
    "single_family",
    "townhouse",
    "multi_family",
    "condo",
    "land",
    "manufactured",
    "other",
)
# The choices of the open house filter. "any": no filter.
OpenHouse = Literal["any", "weekend", "next_7_days"]
# The days of the open house filter are Mountain time days.
LOCAL_TZ = ZoneInfo("America/Denver")
NOTIFY_CHOICES = ("none", "feed", "push")
MAX_SEARCHES_PER_USER = 50
MAX_AREAS = 20
MAX_MATCHES = 200

Price = Annotated[int, Field(ge=0, le=100_000_000, strict=True)]
Size = Annotated[int, Field(ge=0, le=1_000_000, strict=True)]
# The stored clusters reach 800 m from a listing (core.listing_cluster, design value).
ClusterDistance = Annotated[int, Field(ge=0, le=800, strict=True)]


class SavedSearchError(ValueError):
    """A saved search request breaks a rule. The message is safe to show to the person."""


class SavedSearchNotFound(SavedSearchError):
    """The saved search does not exist or belongs to the other person."""


class ListingFilters(BaseModel):
    """Filters of the listing layer and of a listing saved search."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    price_min: Price | None = None
    price_max: Price | None = None
    beds_min: Annotated[int, Field(ge=0, le=20, strict=True)] | None = None
    baths_min: Annotated[float, Field(ge=0, le=20)] | None = None
    sqft_min: Size | None = None
    sqft_max: Size | None = None
    statuses: tuple[Status, ...] = Field(default=DEFAULT_STATUSES, min_length=1, max_length=len(STATUSES))
    # All types or no type: no type filter. An old stored value has no field and gets all types.
    property_types: tuple[PropertyType, ...] = Field(default=PROPERTY_TYPES, max_length=len(PROPERTY_TYPES))
    listed_within_days: Annotated[int, Field(ge=1, le=3650, strict=True)] | None = None
    # An old stored value has no field and gets "any".
    open_house: OpenHouse = "any"
    area_ids: tuple[Annotated[int, Field(ge=1, strict=True)], ...] = Field(default=(), max_length=MAX_AREAS)
    include_builder_plans: StrictBool = False
    include_out_of_band: StrictBool = False
    include_dismissed: StrictBool = False
    # AI-11b: distance in meters to a stored amenity cluster. 0: inside the cluster shape.
    near_live_m: ClusterDistance | None = None
    not_near_avoid_m: ClusterDistance | None = None

    @field_validator("statuses", "property_types", "area_ids")
    @classmethod
    def _unique(cls, value: tuple[Any, ...]) -> tuple[Any, ...]:
        if len(set(value)) != len(value):
            raise ValueError("Each value must occur one time only.")
        return value

    @model_validator(mode="after")
    def _ranges(self) -> ListingFilters:
        for low, high in (("price_min", "price_max"), ("sqft_min", "sqft_max")):
            lo, hi = getattr(self, low), getattr(self, high)
            if lo is not None and hi is not None and lo > hi:
                raise ValueError(f"{low} must not be more than {high}.")
        return self


def open_house_window(choice: str, now: datetime) -> tuple[datetime, datetime] | None:
    """Return the start and the end of an open house filter choice. None for "any".

    "weekend": Saturday 00:00 to Monday 00:00 Mountain time. On a Saturday or a Sunday it is the current
    weekend. The start is never before now.
    """
    if choice == "next_7_days":
        return now, now + timedelta(days=7)
    if choice != "weekend":
        return None
    day = now.astimezone(LOCAL_TZ).date()
    # weekday(): Monday is 0, Saturday is 5 and Sunday is 6.
    saturday = day - timedelta(days=1) if day.weekday() == 6 else day + timedelta(days=5 - day.weekday())
    start = datetime.combine(saturday, time(0), LOCAL_TZ)
    end = datetime.combine(saturday + timedelta(days=2), time(0), LOCAL_TZ)
    return max(now, start), end


def open_house_sql(alias: str, low: str, high: str | None) -> str:
    """Return a condition: the listing has an open house that starts at low or later and before high.

    low and high are names of bound parameters. high None: no end. The start comes from
    core.listing.open_house_at or from a core.listing_event row of kind open_house.
    """
    if not alias.isidentifier():
        raise ValueError("The alias must be an identifier.")

    def within(column: str) -> str:
        end = f" AND {column} < %({high})s" if high else ""
        return f"{column} >= %({low})s{end}"

    return (
        f"(({within(f'{alias}.open_house_at')}) OR EXISTS (SELECT 1 FROM core.listing_event ohe"  # noqa: S608
        f" WHERE ohe.listing_id = {alias}.id AND ohe.kind = 'open_house' AND {within('ohe.at')}))"
    )


def where_sql(
    filters: ListingFilters,
    alias: str = "l",
    now: datetime | None = None,
    *,
    viewer_user_id: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """Return a WHERE condition over core.listing with the given alias, and its bound values.

    The text holds only constant names. Each value is a named parameter with the prefix f_.
    now sets the time of the open house filter. Default: the current time.
    """
    if not alias.isidentifier():
        raise ValueError("The alias must be an identifier.")
    a = alias
    parts = [f"{a}.hidden_at IS NULL", f"{a}.status = ANY(%(f_statuses)s)"]
    params: dict[str, Any] = {"f_statuses": list(filters.statuses)}
    if not filters.include_out_of_band:
        parts.append(f"{a}.in_band")
    if not filters.include_builder_plans:
        parts.append(f"NOT {a}.is_builder_plan")
    bounds = (
        ("price_min", "list_price", ">="),
        ("price_max", "list_price", "<="),
        ("beds_min", "beds", ">="),
        ("baths_min", "baths", ">="),
        ("sqft_min", "sqft", ">="),
        ("sqft_max", "sqft", "<="),
    )
    for name, column, op in bounds:
        value = getattr(filters, name)
        if value is not None:
            parts.append(f"{a}.{column} {op} %(f_{name})s")
            params[f"f_{name}"] = value
    types = set(filters.property_types)
    if 0 < len(types) < len(PROPERTY_TYPES):
        no_type = f" OR {a}.property_type IS NULL" if "other" in types else ""
        parts.append(f"({a}.property_type = ANY(%(f_types)s){no_type})")
        params["f_types"] = [t for t in PROPERTY_TYPES if t in types]
    if filters.listed_within_days is not None:
        parts.append(f"{a}.list_date >= current_date - %(f_days)s::int")
        params["f_days"] = filters.listed_within_days
    window = open_house_window(filters.open_house, now or datetime.now(UTC))
    if window is not None:
        parts.append(open_house_sql(a, "f_oh_from", "f_oh_to"))
        params["f_oh_from"], params["f_oh_to"] = window
    if filters.area_ids:
        inside = f"ST_Covers(fa.geom, {a}.geom)"
        parts.append(f"EXISTS (SELECT 1 FROM core.area fa WHERE fa.id = ANY(%(f_area_ids)s) AND {inside})")  # noqa: S608
        params["f_area_ids"] = list(filters.area_ids)
    for name, intent, test in (
        ("near_live_m", "live_near", "EXISTS"),
        ("not_near_avoid_m", "avoid", "NOT EXISTS"),
    ):
        value = getattr(filters, name)
        if value is not None:
            near = f"ST_DWithin(ST_Transform({a}.geom::geometry, 5070), fc.geom_m, %(f_{name})s)"
            parts.append(
                f"{test} (SELECT 1 FROM core.amenity_cluster fc"  # noqa: S608
                f" JOIN core.cluster_rule fr ON fr.id = fc.rule_id AND fr.intent = '{intent}' WHERE {near})"
            )
            params[f"f_{name}"] = value
    if not filters.include_dismissed:
        author_clause = " AND fn.author_user_id = %(f_viewer_id)s" if viewer_user_id is not None else ""
        if viewer_user_id is not None:
            params["f_viewer_id"] = viewer_user_id
        mark = (
            f"fn.entity_type = 'listing' AND fn.entity_id = {a}.id"
            f" AND fn.dismissed AND fn.deleted_at IS NULL{author_clause}"
        )
        parts.append(f"NOT EXISTS (SELECT 1 FROM core.note fn WHERE {mark})")  # noqa: S608
    return " AND ".join(parts), params


class SavedSearchIn(BaseModel):
    """Body of a create or an update of a listing saved search."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, Field(min_length=1, max_length=80)]
    filters: ListingFilters = ListingFilters()
    notify: Literal["none", "feed", "push"] = "feed"

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("The name must not be empty.")
        return value


_COLUMNS = """
    s.id, s.user_id, u.display_name AS user_name, s.name, s.entity_type, s.filters, s.notify,
    s.created_via, s.created_at, s.updated_at
"""


def _row(row: dict[str, Any], user_id: int, *, access: str | None = None) -> dict[str, Any]:
    is_mine = row["user_id"] == user_id
    out = {**row, "mine": is_mine}
    if access is not None:
        out["access"] = access
    else:
        out["access"] = "owner" if is_mine else "view"
    return out


async def list_searches(
    conn: psycopg.AsyncConnection,
    user_id: int,
    *,
    scope: str = "all",
) -> list[dict[str, Any]]:
    """Return listing saved searches visible to user_id (own + account_share + item_share)."""
    from scout.core import sharing

    norm_scope = sharing.normalize_scope(scope)
    acct_shares = await sharing.account_shares_incoming(conn, user_id)
    item_shares = await sharing.item_shares_incoming(conn, user_id, "saved_search")

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT {_COLUMNS} FROM core.saved_search s JOIN auth.app_user u ON u.id = s.user_id
             WHERE s.entity_type = 'listing'
             ORDER BY (s.user_id = %s) DESC, lower(s.name), s.id
            """,  # noqa: S608 - _COLUMNS is a module constant.
            (user_id,),
        )
        rows = await cur.fetchall()

    visible: list[dict[str, Any]] = []
    for row in rows:
        access = sharing.resolve_access(
            user_id=user_id,
            owner_user_id=int(row["user_id"]),
            item_id=int(row["id"]),
            acct_shares=acct_shares,
            item_shares=item_shares,
        )
        if access is None:
            continue
        is_mine = access == "owner"
        if not sharing.matches_scope(norm_scope, is_mine=is_mine):
            continue
        visible.append(_row(row, user_id, access=access))
    return visible


async def get_search(conn: psycopg.AsyncConnection, user_id: int, search_id: int) -> dict[str, Any]:
    """Return one listing saved search if caller owns it or has sharing access."""
    from scout.core import sharing

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT {_COLUMNS} FROM core.saved_search s JOIN auth.app_user u ON u.id = s.user_id
             WHERE s.id = %s AND s.entity_type = 'listing'
            """,  # noqa: S608 - _COLUMNS is a module constant.
            (search_id,),
        )
        row = await cur.fetchone()
    if row is None:
        raise SavedSearchNotFound("The saved search does not exist.")
    access = await sharing.check_item_access(
        conn,
        user_id=user_id,
        item_type="saved_search",
        item_id=search_id,
        owner_user_id=int(row["user_id"]),
    )
    if access is None:
        raise SavedSearchNotFound("The saved search does not exist.")
    return _row(row, user_id, access=access)


async def create_search(
    conn: psycopg.AsyncConnection, user_id: int, data: SavedSearchIn, via: str = "ui"
) -> dict[str, Any]:
    """Create a listing saved search for the person. Return the new row."""
    try:
        async with conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "SELECT count(*) FROM core.saved_search WHERE user_id = %s AND entity_type = 'listing'",
                (user_id,),
            )
            count = await cur.fetchone()
            if count is not None and count[0] >= MAX_SEARCHES_PER_USER:
                raise SavedSearchError(f"A person can have {MAX_SEARCHES_PER_USER} saved searches at most.")
            await cur.execute(
                """
                INSERT INTO core.saved_search (user_id, name, entity_type, filters, notify, created_via)
                VALUES (%s, %s, 'listing', %s, %s, %s) RETURNING id
                """,
                (user_id, data.name, Jsonb(data.filters.model_dump(mode="json")), data.notify, via),
            )
            new = await cur.fetchone()
    except psycopg.errors.UniqueViolation:
        raise SavedSearchError("You have a saved search with this name. Use a different name.") from None
    assert new is not None
    return await get_search(conn, user_id, new[0])


async def update_search(
    conn: psycopg.AsyncConnection, user_id: int, search_id: int, data: SavedSearchIn
) -> dict[str, Any]:
    """Replace the name, filters, and notify value of a saved search (owner or edit collaborator)."""
    from scout.core import sharing

    cur_owner = await conn.execute(
        "SELECT user_id FROM core.saved_search WHERE id = %s AND entity_type = 'listing'",
        (search_id,),
    )
    owner_row = await cur_owner.fetchone()
    if owner_row is None:
        raise SavedSearchNotFound("The saved search does not exist or belongs to another person.")
    access = await sharing.check_item_access(
        conn,
        user_id=user_id,
        item_type="saved_search",
        item_id=search_id,
        owner_user_id=int(owner_row[0]),
        need_edit=True,
    )
    if access is None:
        raise SavedSearchNotFound("The saved search does not exist or belongs to another person.")
    try:
        async with conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE core.saved_search SET name = %s, filters = %s, notify = %s, updated_at = now()
                 WHERE id = %s AND entity_type = 'listing'
                RETURNING id
                """,
                (data.name, Jsonb(data.filters.model_dump(mode="json")), data.notify, search_id),
            )
            done = await cur.fetchone()
    except psycopg.errors.UniqueViolation:
        raise SavedSearchError("A saved search with this name already exists for this owner.") from None
    if done is None:
        raise SavedSearchNotFound("The saved search does not exist or belongs to another person.")
    return await get_search(conn, user_id, search_id)


async def delete_search(conn: psycopg.AsyncConnection, user_id: int, search_id: int) -> None:
    """Delete one of the person's own saved searches.

    The database refuses the delete while AI criteria, pool items or candidates refer to the search
    (0811_ag_1_saved_search_fk.sql). Scout keeps those rows. The person gets an error.
    """
    try:
        async with conn.transaction(), conn.cursor() as cur:
            await cur.execute(
                "DELETE FROM core.saved_search WHERE id = %s AND user_id = %s AND entity_type = 'listing'",
                (search_id, user_id),
            )
            if cur.rowcount != 1:
                raise SavedSearchNotFound("The saved search does not exist or belongs to the other person.")
    except psycopg.errors.ForeignKeyViolation:
        raise SavedSearchError(
            "This search has AI criteria or candidates. Scout keeps them, so you cannot delete the search."
        ) from None


# A listing is new when its list date is on or after the start date (Denver time).
# The first sighting counts only for a listing with no list date. The first pull of a new source or a
# new area sets first_seen_at = now on each old listing. Those listings are not new.
NEW_SINCE_SQL = (
    "(CASE WHEN l.list_date IS NOT NULL"
    " THEN l.list_date >= (%(since)s AT TIME ZONE 'America/Denver')::date"
    " ELSE l.first_seen_at >= %(since)s END)"
)


async def new_matches(
    conn: psycopg.AsyncConnection,
    filters: ListingFilters,
    since: datetime,
    limit: int = MAX_MATCHES,
    *,
    viewer_user_id: int | None = None,
) -> list[dict[str, Any]]:
    """Return the listings that match the filters and are new since the given time, newest first."""
    where, params = where_sql(filters, viewer_user_id=viewer_user_id)
    params.update({"since": since, "limit": max(1, min(limit, MAX_MATCHES))})
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT l.id, l.address_line, l.unit, l.city, l.state, l.postal_code, l.status, l.list_price,
                   l.beds, l.baths, l.sqft, l.list_date, l.first_seen_at,
                   ST_Y(l.geom::geometry) AS lat, ST_X(l.geom::geometry) AS lon
              FROM core.listing l
             WHERE {where} AND {NEW_SINCE_SQL}
             ORDER BY coalesce(l.list_date, l.first_seen_at::date) DESC, l.id DESC
             LIMIT %(limit)s
            """,  # noqa: S608 - the WHERE text holds constant names only. Values are bound.
            params,
        )
        return await cur.fetchall()


def parse_filters(value: Any) -> ListingFilters:
    """Validate a stored filters value. Raise SavedSearchError when it is not valid."""
    try:
        return ListingFilters.model_validate(value)
    except ValueError as exc:
        raise SavedSearchError("The stored filters are not valid.") from exc
