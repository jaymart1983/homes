"""Pool builder and code signals of the candidate agent (work package AG-3).

Sources: subsystem-ai-agents.md sections 3.3, 5.1, 6.2 and 6.6, PLAN.md section 13.7 row AG-3.

The worker job agents.build_pool runs stage 1 of the candidate agent in code. It uses no AI and it sends
no outbound request. It reads the database and writes core.screen_item rows. One build does these steps:

1. Expire each pool item whose listing left active or coming-soon status.
2. Read the setting listings.detail_filter. A bad value stops the build (fail closed). Each agent photo URL
   needs a listing that passes this filter.
3. For each AI-screened saved search, select the listings that pass the SQL filter:
   - status active or coming_soon, not hidden, in_band = true, not a builder plan,
   - the detail filter (optional minimum of square feet, beds and baths),
   - the structured filters of the search and its area polygons,
   - no favorite and no "not for us" mark of a person, no decided candidate of the search.
4. Give each listing one decision (decide()): skip it, add an item with a reason, reopen a screened item
   (price change back into the filter) or revive an expired item.
5. Calculate the code signals of each criterion: keyword hits in the description, photo keys with a
   matching Redfin room tag and the stored facts that the criterion names.
6. If the pool has one or more items, write one candidate_screen job. An open job takes the new items.
   The build then adds no job and logs candidate_job_open (scout.jobs.agents_fire.queue_agent_job).
7. Write one jobs.agent_pool_build row with the counts.

The listing description is untrusted text. The builder only counts keywords in it. No log line holds it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from scout.ingest.photo_keys import PHOTO_KEY_RE, parse_photo_key, photo_set_hash, photo_set_member
from scout.jobs.agents_fire import KIND_CANDIDATES, queue_agent_job, utcnow

log = logging.getLogger(__name__)

LOCAL_TZ = ZoneInfo("America/Denver")

# Owner price band (OWNER-DECISIONS.md, Listings). The normalize step writes core.listing.in_band.
PRICE_BAND_USD = (225_000, 1_200_000)
DETAIL_FILTER_KEY = "listings.detail_filter"

# Design values (subsystem-ai-agents.md sections 5.1 and 6.2).
BACKLOG_DAYS = 30
FIRST_BUILD_WINDOW = timedelta(days=1)
MAX_SEARCHES = 3
MAX_CRITERIA = 8
# Limits of the agent contract (contracts/agent/manifest.schema.json, $defs.criterion_signals).
MAX_KEYWORD_HITS = 20
MAX_TAG_PHOTO_KEYS = 200
MAX_WORD_CHARS = 60
# A listing with more photos than this limit gets a hash of the first photos only. 200 is the photo API limit.
MAX_PHOTOS = 200
ACTIVE_STATUSES = ("active", "coming_soon")

# Order of the main queue (section 4.4, claim_screen_batch), then the backlog.
REASON_ORDER: tuple[str, ...] = (
    "new",
    "price_band",
    "new_photos",
    "new_text",
    "criteria_change",
    "manual",
    "backlog",
)
REVIEWED_STATES = frozenset({"screened", "verified"})

# Stored code facts and the words that name them in a criterion (key, label, definition, keywords).
# The design gives "the lot size and other stored code facts that the criterion names" (section 6.2).
FACT_WORDS: Mapping[str, tuple[str, ...]] = {
    "lot.sqft": ("lot", "lot size", "yard", "backyard", "acre", "acres", "acreage", "garden"),
    "detail.stories": (
        "story",
        "stories",
        "single level",
        "one level",
        "rambler",
        "split level",
        "multi level",
        "main floor",
    ),
    "hoa.monthly": ("hoa",),
    "listing.year_built": ("year built", "new construction", "newer home", "older home", "historic"),
    "detail.year_renovated": ("renovated", "renovation", "remodel", "remodeled", "updated"),
}


# ---------------------------------------------------------------- filters


class PoolFilter(BaseModel):
    """Structured filters of an AI-screened saved search (core.saved_search.filters).

    The price band of the owner always applies and is not a field. A minimum with no listing value fails.
    An unknown key makes the filter not valid. The build then skips the search (fail closed).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    price_min: Annotated[int, Field(ge=0, le=50_000_000)] | None = None
    price_max: Annotated[int, Field(ge=0, le=50_000_000)] | None = None
    beds_min: Annotated[int, Field(ge=0, le=20)] | None = None
    baths_min: Annotated[float, Field(ge=0, le=20)] | None = None
    sqft_min: Annotated[int, Field(ge=0, le=50_000)] | None = None
    sqft_max: Annotated[int, Field(ge=0, le=50_000)] | None = None
    lot_sqft_min: Annotated[int, Field(ge=0, le=50_000_000)] | None = None
    year_built_min: Annotated[int, Field(ge=1800, le=2100)] | None = None
    hoa_max: Annotated[int, Field(ge=0, le=100_000)] | None = None
    property_types: (
        tuple[
            Literal["single_family", "condo", "townhouse", "multi_family", "manufactured", "land", "other"],
            ...,
        ]
        | None
    ) = None
    area_ids: (
        Annotated[tuple[Annotated[int, Field(ge=1)], ...], Field(min_length=1, max_length=50)] | None
    ) = None

    @model_validator(mode="after")
    def _ranges(self) -> PoolFilter:
        if self.price_min is not None and self.price_max is not None and self.price_min > self.price_max:
            raise ValueError("price_min is larger than price_max.")
        if self.sqft_min is not None and self.sqft_max is not None and self.sqft_min > self.sqft_max:
            raise ValueError("sqft_min is larger than sqft_max.")
        return self


class DetailFilterValue(BaseModel):
    """Value of the setting listings.detail_filter. The price band always applies and is not a field.

    This model has the same fields and limits as scout.api.photos.DetailFilter, which signs the photo URLs.
    A unit test compares the two models. The worker does not import the API package.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    min_sqft: Annotated[int, Field(ge=0, le=50_000, strict=True)] | None = None
    min_beds: Annotated[int, Field(ge=0, le=20, strict=True)] | None = None
    min_baths: Annotated[float, Field(ge=0, le=20)] | None = None


def parse_detail_filter(value: object) -> DetailFilterValue | None:
    """Return the detail filter of a setting value. Return None when the value is not valid (fail closed)."""
    try:
        return DetailFilterValue.model_validate(value)
    except ValidationError:
        return None


def price_ok(price: int | None, flt: PoolFilter) -> bool:
    """Return True if a known price is in the owner band and in the price range of the search."""
    if price is None:
        return False
    if not PRICE_BAND_USD[0] <= price <= PRICE_BAND_USD[1]:
        return False
    if flt.price_min is not None and price < flt.price_min:
        return False
    return not (flt.price_max is not None and price > flt.price_max)


@dataclass(frozen=True)
class PriceEvent:
    at: datetime
    kind: str
    price: int


def price_entered(
    events: Sequence[PriceEvent], current_price: int | None, since: datetime, flt: PoolFilter
) -> bool:
    """Return True if a price change after `since` moved the listing into the price filter.

    events holds the priced events (listed, price_change, relisted) of one listing in time order.
    The prior price is the price before the first price change after `since`.
    """
    if not price_ok(current_price, flt):
        return False
    for index, event in enumerate(events):
        if event.kind == "price_change" and event.at >= since:
            if index == 0:
                return False
            return not price_ok(events[index - 1].price, flt)
    return False


# ---------------------------------------------------------------- code signals


@dataclass(frozen=True)
class Criterion:
    id: int
    key: str
    label: str
    definition: str
    keywords: tuple[str, ...] = ()
    photo_tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class PhotoInfo:
    photo_key: str | None
    room_tag: str | None


def _phrase_re(phrase: str) -> re.Pattern[str] | None:
    words = [w for w in re.split(r"[\s\-]+", phrase.strip().lower()) if w]
    if not words:
        return None
    body = r"[\s\-]+".join(re.escape(w) for w in words)
    return re.compile(r"(?<![a-z0-9])" + body + r"(?![a-z0-9])")


def keyword_hits(text: str | None, keywords: Iterable[str]) -> list[dict[str, Any]]:
    """Return the keywords that occur in the text, with the count of each. Case does not matter.

    A hyphen and a space match each other, so "floor-to-ceiling" matches "floor to ceiling".
    """
    if not text:
        return []
    low = text.lower()
    hits: list[dict[str, Any]] = []
    seen: set[str] = set()
    for word in keywords:
        if not isinstance(word, str) or not word.strip() or len(word.strip()) > MAX_WORD_CHARS:
            continue
        word = word.strip()
        if word.lower() in seen:
            continue
        seen.add(word.lower())
        pattern = _phrase_re(word)
        if pattern is None:
            continue
        count = len(pattern.findall(low))
        if count:
            hits.append({"word": word, "count": count})
            if len(hits) >= MAX_KEYWORD_HITS:
                break
    return hits


def _criterion_text(c: Criterion) -> str:
    return " ".join([c.key.replace("_", " "), c.label, c.definition, *c.keywords]).lower()


def named_facts(c: Criterion, facts: Mapping[str, Any]) -> dict[str, Any]:
    """Return the stored facts that the words of a criterion name. A fact with no value stays out."""
    text = _criterion_text(c)
    out: dict[str, Any] = {}
    for key, words in FACT_WORDS.items():
        value = facts.get(key)
        if value is None:
            continue
        for word in words:
            pattern = _phrase_re(word)
            if pattern is not None and pattern.search(text):
                out[key] = value
                break
    return out


def code_signals(
    criteria: Sequence[Criterion],
    description: str | None,
    photos: Sequence[PhotoInfo],
    facts: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Return the code signals of each criterion by criterion key (agent contract criterion_signals)."""
    out: dict[str, dict[str, Any]] = {}
    for c in criteria:
        tags = {t.strip().lower() for t in c.photo_tags if isinstance(t, str) and t.strip()}
        tagged: list[str] = []
        for photo in photos:
            if len(tagged) >= MAX_TAG_PHOTO_KEYS:
                break
            key = photo.photo_key
            if not key or not PHOTO_KEY_RE.fullmatch(key) or key in tagged:
                continue
            if photo.room_tag and photo.room_tag.strip().lower() in tags:
                tagged.append(key)
        entry: dict[str, Any] = {
            "keyword_hits": keyword_hits(description, c.keywords),
            "tag_photo_keys": tagged,
        }
        found = named_facts(c, facts)
        if found:
            entry["facts"] = found
        out[c.key] = entry
    return out


# ---------------------------------------------------------------- the decision for one listing


@dataclass(frozen=True)
class ItemRow:
    """One core.screen_item row of a listing and a search."""

    id: int
    criteria_version: int
    photo_set: str
    had_text: bool
    state: str
    reason: str
    queued_at: datetime


@dataclass(frozen=True)
class ListingState:
    """The current state of one listing for one search."""

    photo_set: str
    had_text: bool
    first_seen_at: datetime
    list_date: date | None
    price_entered: bool
    candidate_new: bool


@dataclass(frozen=True)
class SearchContext:
    criteria_version: int
    since: datetime
    backlog_cutoff: datetime


@dataclass(frozen=True)
class Decision:
    """action: skip, insert, reopen (a screened item goes back to the pool) or revive (an expired item)."""

    action: Literal["skip", "insert", "reopen", "revive"]
    reason: str | None = None
    cause: str | None = None
    item_id: int | None = None
    expire_ids: tuple[int, ...] = ()


def best_reason(reasons: Iterable[str]) -> str:
    """Return the reason that comes first in the queue order."""
    return min(reasons, key=REASON_ORDER.index)


def _added_at(s: ListingState) -> datetime:
    """Return the time when the listing came on the market: the list date or the first sighting."""
    if s.list_date is None:
        return s.first_seen_at
    listed = datetime.combine(s.list_date, datetime.min.time(), tzinfo=LOCAL_TZ)
    return min(listed, s.first_seen_at)


def _is_new(s: ListingState, ctx: SearchContext) -> bool:
    """A source first saw the listing after the last build, and its list date is not older than that."""
    if s.first_seen_at < ctx.since:
        return False
    if s.list_date is None:
        return True
    return s.list_date >= ctx.since.astimezone(LOCAL_TZ).date() - timedelta(days=1)


def decide(items: Sequence[ItemRow], s: ListingState, ctx: SearchContext) -> Decision:
    """Return the decision for one listing and one search (section 6.2 steps 4 and 5, section 6.6)."""
    key = (ctx.criteria_version, s.photo_set, s.had_text)
    live = [i for i in items if i.state != "expired"]
    if any(i.state == "claimed" for i in live):
        # A run has the listing now. The next build looks at it again.
        return Decision("skip", cause="claimed")

    def covers(i: ItemRow) -> bool:
        # An item covers the state if it has the same version and photo set, and text if text exists now.
        return (
            i.criteria_version == ctx.criteria_version
            and i.photo_set == s.photo_set
            and (i.had_text or not s.had_text)
        )

    pending = [i for i in live if i.state == "pool"]
    reviewed = sorted((i for i in live if i.state in REVIEWED_STATES), key=lambda i: (i.queued_at, i.id))

    covering_pool = [i for i in pending if covers(i)]
    if covering_pool:
        keep = covering_pool[-1]
        others = tuple(i.id for i in pending if i.id != keep.id)
        return Decision("skip", cause="in_pool", item_id=keep.id, expire_ids=others)

    covering_reviewed = [i for i in reviewed if covers(i)]
    if covering_reviewed and not pending:
        if not s.price_entered:
            return Decision("skip", cause="reviewed")
        exact = [i for i in covering_reviewed if (i.criteria_version, i.photo_set, i.had_text) == key]
        if exact:
            return Decision("reopen", reason="price_band", item_id=exact[-1].id)
        return _with_revive(items, key, Decision("insert", reason="price_band"))

    reasons: set[str] = set()
    if s.price_entered:
        reasons.add("price_band")
    if pending:
        # The pool items were never screened. The new item keeps their place in the queue.
        reasons |= {i.reason for i in pending}
        decision = Decision("insert", reason=best_reason(reasons), expire_ids=tuple(i.id for i in pending))
        return _with_revive(items, key, decision)

    if reviewed:
        last = reviewed[-1]
        if last.photo_set != s.photo_set:
            reasons.add("new_photos")
        if s.had_text and not any(i.had_text and i.photo_set == s.photo_set for i in reviewed):
            reasons.add("new_text")
        if last.criteria_version < ctx.criteria_version:
            # A version change screens again only the undecided candidates (section 5.1 rule 7).
            if s.candidate_new:
                reasons.add("criteria_change")
            elif not reasons:
                return Decision("skip", cause="criteria_change_not_candidate")
        if not reasons:
            return Decision("skip", cause="reviewed")
        return _with_revive(items, key, Decision("insert", reason=best_reason(reasons)))

    if _is_new(s, ctx):
        reasons.add("new")
    elif not s.price_entered:
        if _added_at(s) < ctx.backlog_cutoff:
            # Older listings get no pool item. The "Screen this listing" button adds one as manual.
            return Decision("skip", cause="older_than_backlog")
        reasons.add("backlog")
    return _with_revive(items, key, Decision("insert", reason=best_reason(reasons)))


def _with_revive(items: Sequence[ItemRow], key: tuple[int, str, bool], decision: Decision) -> Decision:
    """Use an expired item with the same key instead of an insert. The unique key allows one row."""
    for i in items:
        if i.state == "expired" and (i.criteria_version, i.photo_set, i.had_text) == key:
            return Decision("revive", reason=decision.reason, item_id=i.id, expire_ids=decision.expire_ids)
    return decision


# ---------------------------------------------------------------- searches


@dataclass(frozen=True)
class PoolSearch:
    """One AI-screened saved search. filters is the raw JSON value of core.saved_search.filters."""

    id: int
    name: str
    criteria_version: int
    filters: Mapping[str, Any]


_warned: set[str] = set()


def _warn_once(key: str, message: str, *args: object) -> None:
    if key not in _warned:
        _warned.add(key)
        log.warning(message, *args)


def reset_warnings() -> None:
    """Forget the warnings that the module logged. Tests use this function."""
    _warned.clear()


async def load_ai_searches(conn: AsyncConnection) -> list[PoolSearch]:
    """Read the AI-screened saved searches.

    A search is AI-screened when it has one or more live photo criteria (active and not hidden).
    The criteria version comes from core.criteria_version (work package AG-2). A search with no row has
    version 1. The name and the structured filters come from core.saved_search (work package UI-01).
    Until the worker can read core.saved_search, each search has no structured filter. The build then logs
    the warning saved_search_missing one time.
    """
    cur = await conn.execute(
        """
        SELECT to_regclass('core.criteria_version') IS NOT NULL,
               to_regclass('core.saved_search') IS NOT NULL
               AND has_table_privilege(current_user, 'core.saved_search', 'SELECT'),
               (SELECT array_agg(column_name::text) FROM information_schema.columns
                 WHERE table_schema = 'core' AND table_name = 'saved_search')
        """
    )
    row = await cur.fetchone()
    has_versions, readable, columns = row or (False, False, None)
    version_sql = (
        "(SELECT v.version FROM core.criteria_version v WHERE v.saved_search_id = c.saved_search_id)"
        if has_versions
        else "NULL::int"
    )
    cur = await conn.execute(
        f"""
        SELECT c.saved_search_id, coalesce({version_sql}, 1)
          FROM (SELECT DISTINCT saved_search_id FROM core.photo_criterion
                 WHERE active AND hidden_at IS NULL) c
         ORDER BY c.saved_search_id
        """  # noqa: S608 - version_sql is a fixed text, not an input.
    )
    versions = {int(r[0]): int(r[1]) for r in await cur.fetchall()}
    if not versions:
        return []

    names: dict[int, str] = {}
    filters: dict[int, Mapping[str, Any]] = {}
    cols = set(columns or ())
    if readable and {"id", "name", "filters"} <= cols:
        clauses = ["id = ANY(%s)"]
        if "ai_screen" in cols:
            clauses.append("ai_screen")
        if "entity_type" in cols:
            clauses.append("entity_type = 'listing'")
        async with conn.cursor(row_factory=dict_row) as cur2:
            await cur2.execute(
                "SELECT id, name, filters FROM core.saved_search WHERE " + " AND ".join(clauses),  # noqa: S608
                (list(versions),),
            )
            for r in await cur2.fetchall():
                names[int(r["id"])] = str(r["name"])
                filters[int(r["id"])] = r["filters"] or {}
        # A criterion of a search that is gone or not AI-screened gives no pool item.
        versions = {k: v for k, v in versions.items() if k in names}
    else:
        _warn_once(
            "saved_search_missing",
            "saved_search_missing: the worker cannot read core.saved_search. "
            "The pool builder uses each search with photo criteria and no structured filter.",
        )
    ids = sorted(versions)
    if len(ids) > MAX_SEARCHES:
        log.warning(
            "More than %s searches are AI-screened. The build uses the first %s.", MAX_SEARCHES, MAX_SEARCHES
        )
    return [
        PoolSearch(sid, names.get(sid, f"Search {sid}"), versions[sid], filters.get(sid, {}))
        for sid in ids[:MAX_SEARCHES]
    ]


async def load_criteria(conn: AsyncConnection, search_id: int) -> list[Criterion]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, key, label, definition, keywords, photo_tags FROM core.photo_criterion
             WHERE saved_search_id = %s AND active AND hidden_at IS NULL
             ORDER BY sort, id
             LIMIT %s
            """,
            (search_id, MAX_CRITERIA),
        )
        rows = await cur.fetchall()
    return [
        Criterion(
            id=int(r["id"]),
            key=r["key"],
            label=r["label"],
            definition=r["definition"],
            keywords=tuple(r["keywords"] or ()),
            photo_tags=tuple(r["photo_tags"] or ()),
        )
        for r in rows
    ]


# ---------------------------------------------------------------- the build


@dataclass
class SearchReport:
    added: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    reopened: int = 0
    replaced: int = 0
    error: str | None = None

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"added": self.added, "skipped": self.skipped, "reopened": self.reopened}
        if self.replaced:
            out["replaced"] = self.replaced
        if self.error:
            out["error"] = self.error
        return out


@dataclass
class PoolBuildReport:
    outcome: str = "ok"
    searches: dict[int, SearchReport] = field(default_factory=dict)
    items_added: int = 0
    items_reopened: int = 0
    items_expired: int = 0
    keys_filled: int = 0
    pool_size: int = 0
    job_id: int | None = None
    job_created: bool = False
    build_id: int | None = None
    # Pool items of each built search after the build (CH-7: the chat scan reads its search).
    pool_by_search: dict[int, int] = field(default_factory=dict)


_LISTING_SQL = """
SELECT l.id, l.list_price, l.lot_sqft, l.year_built, l.hoa_fee_monthly, l.first_seen_at, l.list_date,
       d.description, d.stories, d.year_renovated
  FROM core.listing l
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id AND d.hidden_at IS NULL
 WHERE l.status IN ('active', 'coming_soon')
   AND l.hidden_at IS NULL
   AND l.in_band
   AND NOT l.is_builder_plan
   -- Detail filter (listings.detail_filter). A null listing value fails a set minimum.
   AND (%(df_sqft)s::int IS NULL OR l.sqft >= %(df_sqft)s::int)
   AND (%(df_beds)s::int IS NULL OR l.beds >= %(df_beds)s::int)
   AND (%(df_baths)s::numeric IS NULL OR l.baths >= %(df_baths)s::numeric)
   -- Structured filters of the search.
   AND (%(price_min)s::int IS NULL OR l.list_price >= %(price_min)s::int)
   AND (%(price_max)s::int IS NULL OR l.list_price <= %(price_max)s::int)
   AND (%(beds_min)s::int IS NULL OR l.beds >= %(beds_min)s::int)
   AND (%(baths_min)s::numeric IS NULL OR l.baths >= %(baths_min)s::numeric)
   AND (%(sqft_min)s::int IS NULL OR l.sqft >= %(sqft_min)s::int)
   AND (%(sqft_max)s::int IS NULL OR l.sqft <= %(sqft_max)s::int)
   AND (%(lot_min)s::int IS NULL OR l.lot_sqft >= %(lot_min)s::int)
   AND (%(year_min)s::int IS NULL OR l.year_built >= %(year_min)s::int)
   AND (%(hoa_max)s::int IS NULL OR l.hoa_fee_monthly IS NULL OR l.hoa_fee_monthly <= %(hoa_max)s::int)
   AND (%(types)s::text[] IS NULL OR l.property_type = ANY(%(types)s::text[]))
   AND (%(areas)s::int[] IS NULL OR EXISTS (
         SELECT 1 FROM core.area a
          WHERE a.id = ANY(%(areas)s::int[]) AND a.hidden_at IS NULL
            AND public.ST_Covers(a.geom, l.geom)))
   -- Marks of a person: favorite or "not for us" (core.note.dismissed).
   AND NOT EXISTS (
         SELECT 1 FROM core.note n
          WHERE n.entity_type = 'listing' AND n.entity_id = l.id AND n.deleted_at IS NULL
            AND (n.is_favorite OR n.dismissed))
   AND NOT EXISTS (
         SELECT 1 FROM core.candidate c
          WHERE c.listing_id = l.id AND c.saved_search_id = %(search_id)s
            AND c.state IN ('favorite', 'not_for_us'))
 ORDER BY l.id
"""


async def _expire_off_market(conn: AsyncConnection, now: datetime) -> int:
    cur = await conn.execute(
        """
        UPDATE core.screen_item s SET state = 'expired', expired_at = %s
          FROM core.listing l
         WHERE l.id = s.listing_id AND s.state = 'pool' AND l.status NOT IN ('active', 'coming_soon')
        """,
        (now,),
    )
    return cur.rowcount or 0


async def _last_good_build(conn: AsyncConnection) -> datetime | None:
    cur = await conn.execute("SELECT max(started_at) FROM jobs.agent_pool_build WHERE outcome = 'ok'")
    row = await cur.fetchone()
    return row[0] if row else None


async def _read_detail_filter(conn: AsyncConnection) -> DetailFilterValue | None:
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (DETAIL_FILTER_KEY,))
    row = await cur.fetchone()
    if row is None:
        return DetailFilterValue()
    return parse_detail_filter(row[0])


async def _photos(conn: AsyncConnection, ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {}
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT listing_id, seq, url_medium, url_large, photo_key, room_tag FROM core.listing_photo
             WHERE listing_id = ANY(%s) AND gone_at IS NULL AND hidden_at IS NULL
             ORDER BY listing_id, seq
            """,
            (ids,),
        )
        for r in await cur.fetchall():
            out.setdefault(int(r["listing_id"]), []).append(r)
    return out


async def _fill_photo_keys(conn: AsyncConnection, photos: Mapping[int, list[dict[str, Any]]]) -> int:
    """Write the parsed photo_key of each photo that has none. Return the count of changed rows."""
    lids: list[int] = []
    seqs: list[int] = []
    keys: list[str] = []
    for lid, rows in photos.items():
        for r in rows:
            if r["photo_key"]:
                continue
            key = parse_photo_key(r["url_medium"]) or parse_photo_key(r["url_large"])
            if key is None:
                continue
            r["photo_key"] = key
            lids.append(lid)
            seqs.append(int(r["seq"]))
            keys.append(key)
    if not keys:
        return 0
    cur = await conn.execute(
        """
        UPDATE core.listing_photo p SET photo_key = u.k
          FROM unnest(%s::bigint[], %s::smallint[], %s::text[]) AS u(lid, seq, k)
         WHERE p.listing_id = u.lid AND p.seq = u.seq AND p.photo_key IS NULL
        """,
        (lids, seqs, keys),
    )
    return cur.rowcount or 0


async def _price_events(conn: AsyncConnection, ids: list[int]) -> dict[int, list[PriceEvent]]:
    out: dict[int, list[PriceEvent]] = {}
    cur = await conn.execute(
        """
        SELECT listing_id, at, kind, price FROM core.listing_event
         WHERE listing_id = ANY(%s) AND price IS NOT NULL AND kind IN ('listed', 'price_change', 'relisted')
         ORDER BY listing_id, at, id
        """,
        (ids,),
    )
    for lid, at, kind, price in await cur.fetchall():
        out.setdefault(int(lid), []).append(PriceEvent(at, kind, int(price)))
    return out


async def _items(conn: AsyncConnection, search_id: int, ids: list[int]) -> dict[int, list[ItemRow]]:
    out: dict[int, list[ItemRow]] = {}
    cur = await conn.execute(
        """
        SELECT listing_id, id, criteria_version, photo_set, had_text, state, reason, queued_at
          FROM core.screen_item
         WHERE saved_search_id = %s AND listing_id = ANY(%s)
         ORDER BY listing_id, queued_at, id
        """,
        (search_id, ids),
    )
    for lid, *rest in await cur.fetchall():
        out.setdefault(int(lid), []).append(ItemRow(*rest))
    return out


async def _undecided_candidates(conn: AsyncConnection, search_id: int, ids: list[int]) -> set[int]:
    cur = await conn.execute(
        """
        SELECT listing_id FROM core.candidate
         WHERE saved_search_id = %s AND state = 'new' AND listing_id = ANY(%s)
        """,
        (search_id, ids),
    )
    return {int(r[0]) for r in await cur.fetchall()}


def _sql_params(search: PoolSearch, flt: PoolFilter, df: DetailFilterValue) -> dict[str, Any]:
    return {
        "search_id": search.id,
        "df_sqft": df.min_sqft,
        "df_beds": df.min_beds,
        "df_baths": df.min_baths,
        "price_min": flt.price_min,
        "price_max": flt.price_max,
        "beds_min": flt.beds_min,
        "baths_min": flt.baths_min,
        "sqft_min": flt.sqft_min,
        "sqft_max": flt.sqft_max,
        "lot_min": flt.lot_sqft_min,
        "year_min": flt.year_built_min,
        "hoa_max": flt.hoa_max,
        "types": list(flt.property_types) if flt.property_types is not None else None,
        "areas": list(flt.area_ids) if flt.area_ids is not None else None,
    }


async def _build_search(
    conn: AsyncConnection,
    search: PoolSearch,
    df: DetailFilterValue,
    since: datetime,
    now: datetime,
    report: PoolBuildReport,
) -> SearchReport:
    sr = SearchReport()
    try:
        flt = PoolFilter.model_validate(dict(search.filters))
    except (ValidationError, TypeError, ValueError):
        log.error("The filters of the saved search %s are not valid. The build skips the search.", search.id)
        sr.error = "filter_not_valid"
        return sr
    criteria = await load_criteria(conn, search.id)
    if not criteria:
        log.info("The saved search %s has no active photo criterion. The build skips it.", search.id)
        sr.error = "no_criteria"
        return sr

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_LISTING_SQL, _sql_params(search, flt, df))  # type: ignore[arg-type]
        listings = await cur.fetchall()
    if not listings:
        return sr
    ids = [int(r["id"]) for r in listings]
    photos = await _photos(conn, ids)
    report.keys_filled += await _fill_photo_keys(conn, photos)
    events = await _price_events(conn, ids)
    items = await _items(conn, search.id, ids)
    undecided = await _undecided_candidates(conn, search.id, ids)
    ctx = SearchContext(search.criteria_version, since, now - timedelta(days=BACKLOG_DAYS))

    for row in listings:
        lid = int(row["id"])
        prows = photos.get(lid, [])[:MAX_PHOTOS]
        members = [m for m in (photo_set_member(p["photo_key"], p["url_medium"]) for p in prows) if m]
        description = row["description"] if isinstance(row["description"], str) else None
        has_text = bool(description and description.strip())
        state = ListingState(
            photo_set=photo_set_hash(members),
            had_text=has_text,
            first_seen_at=row["first_seen_at"],
            list_date=row["list_date"],
            price_entered=price_entered(events.get(lid, []), row["list_price"], since, flt),
            candidate_new=lid in undecided,
        )
        decision = decide(items.get(lid, []), state, ctx)
        if decision.expire_ids:
            await conn.execute(
                """
                UPDATE core.screen_item SET state = 'expired', expired_at = %s
                 WHERE id = ANY(%s) AND state = 'pool'
                """,
                (now, list(decision.expire_ids)),
            )
            sr.replaced += len(decision.expire_ids)
            report.items_expired += len(decision.expire_ids)
        if decision.action == "skip" and decision.cause != "in_pool":
            sr.skipped[decision.cause or "skip"] = sr.skipped.get(decision.cause or "skip", 0) + 1
            continue
        facts = {
            "lot.sqft": row["lot_sqft"],
            "detail.stories": row["stories"],
            "hoa.monthly": row["hoa_fee_monthly"],
            "listing.year_built": row["year_built"],
            "detail.year_renovated": row["year_renovated"],
        }
        photo_info = [PhotoInfo(p["photo_key"], p["room_tag"]) for p in prows]
        signals = Jsonb(code_signals(criteria, description if has_text else None, photo_info, facts))
        if decision.action == "skip":
            # The item waits in the pool. Room tags or keywords can change. Refresh its signals.
            await conn.execute(
                """
                UPDATE core.screen_item SET code_signals = %s
                 WHERE id = %s AND state = 'pool' AND code_signals <> %s
                """,
                (signals, decision.item_id, signals),
            )
            sr.skipped["in_pool"] = sr.skipped.get("in_pool", 0) + 1
            continue
        if decision.action == "insert":
            cur3 = await conn.execute(
                """
                INSERT INTO core.screen_item (listing_id, saved_search_id, criteria_version, photo_set,
                                              had_text, reason, code_signals, queued_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT ON CONSTRAINT screen_item_once DO NOTHING
                RETURNING id
                """,
                (
                    lid,
                    search.id,
                    search.criteria_version,
                    state.photo_set,
                    has_text,
                    decision.reason,
                    signals,
                    now,
                ),
            )
            if await cur3.fetchone() is None:
                sr.skipped["conflict"] = sr.skipped.get("conflict", 0) + 1
                continue
        else:
            # reopen: a screened item goes back to the pool. revive: an expired item comes back.
            from_states = ("screened", "verified") if decision.action == "reopen" else ("expired",)
            cur3 = await conn.execute(
                """
                UPDATE core.screen_item
                   SET state = 'pool', result = NULL, run_id = NULL, expired_at = NULL,
                       reason = %s, code_signals = %s, queued_at = %s
                 WHERE id = %s AND state = ANY(%s)
                """,
                (decision.reason, signals, now, decision.item_id, list(from_states)),
            )
            if not cur3.rowcount:
                sr.skipped["conflict"] = sr.skipped.get("conflict", 0) + 1
                continue
            if decision.action == "reopen":
                sr.reopened += 1
                report.items_reopened += 1
                continue
        reason = decision.reason or "new"
        sr.added[reason] = sr.added.get(reason, 0) + 1
        report.items_added += 1
    return sr


async def build_pool(
    conn: AsyncConnection,
    *,
    now: datetime | None = None,
    searches: Sequence[PoolSearch] | None = None,
    requested_by: str = "schedule",
    origin: str = "schedule",
    search_id: int | None = None,
    queue_job: bool = True,
    record: bool = True,
) -> PoolBuildReport:
    """Run one pool build in one transaction. searches replaces the saved searches (tests only).

    The build reads and writes the database only. It sends no outbound request.

    Arguments for the chat scan (work package CH-7, subsystem-shared-chat.md section 5b.2):
    - search_id: build only this AI-screened search. A search that is not AI-screened gives no_search.
    - queue_job: False writes no candidate_screen job. The caller then writes its own job.
    - record: False writes no jobs.agent_pool_build row. The app role cannot write that table. A build
      without a row also does not move the start time of the next scheduled build, so that build still
      finds each new listing of the other searches.
    """
    now = now or utcnow()
    report = PoolBuildReport()
    async with conn.transaction():
        # Two builds at the same time would decide on the same rows. The lock lets one build run.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('scout:agents.build_pool'))")
        report.items_expired += await _expire_off_market(conn, now)
        last = await _last_good_build(conn)
        since = last if last is not None else now - FIRST_BUILD_WINDOW
        since = max(since, now - timedelta(days=BACKLOG_DAYS))

        df = await _read_detail_filter(conn)
        if df is None:
            log.error(
                "The setting %s is not valid. The pool builder adds no item until the owner corrects it.",
                DETAIL_FILTER_KEY,
            )
            report.outcome = "detail_filter_not_valid"
        else:
            found = list(searches) if searches is not None else await load_ai_searches(conn)
            if search_id is not None:
                found = [s for s in found if s.id == search_id]
            if not found:
                report.outcome = "no_search"
            for search in found[:MAX_SEARCHES]:
                report.searches[search.id] = await _build_search(conn, search, df, since, now, report)

        cur = await conn.execute("SELECT count(*) FROM core.screen_item WHERE state = 'pool'")
        row = await cur.fetchone()
        report.pool_size = int(row[0]) if row else 0
        if report.searches:
            cur = await conn.execute(
                """
                SELECT saved_search_id, count(*) FROM core.screen_item
                 WHERE state = 'pool' AND saved_search_id = ANY(%s)
                 GROUP BY saved_search_id
                """,
                (list(report.searches),),
            )
            counts = {int(r[0]): int(r[1]) for r in await cur.fetchall()}
            report.pool_by_search = {sid: counts.get(sid, 0) for sid in report.searches}
        if not record:
            return report
        if queue_job and report.pool_size > 0 and report.outcome != "detail_filter_not_valid":
            queued = await queue_agent_job(
                conn, KIND_CANDIDATES, requested_by=requested_by, origin=origin, now=now
            )
            report.job_id, report.job_created = queued.job_id, queued.created

        cur = await conn.execute(
            """
            INSERT INTO jobs.agent_pool_build (started_at, finished_at, requested_by, outcome, searches,
                                               items_added, items_reopened, items_expired, pool_size,
                                               keys_filled, job_id, job_created)
            VALUES (%s, greatest(%s, clock_timestamp()), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                now,
                now,
                requested_by,
                report.outcome,
                Jsonb({str(k): v.as_json() for k, v in report.searches.items()}),
                report.items_added,
                report.items_reopened,
                report.items_expired,
                report.pool_size,
                report.keys_filled,
                report.job_id,
                report.job_created,
            ),
        )
        row = await cur.fetchone()
        report.build_id = int(row[0]) if row else None
    log.info(
        "Pool build %s: outcome %s, %s added, %s reopened, %s expired, pool size %s, job %s (new: %s).",
        report.build_id,
        report.outcome,
        report.items_added,
        report.items_reopened,
        report.items_expired,
        report.pool_size,
        report.job_id,
        report.job_created,
    )
    return report


async def run_build_pool(pool: AsyncConnectionPool, *, now: datetime | None = None) -> PoolBuildReport:
    """Entry point for the worker: run one build on a connection of the pool."""
    async with pool.connection() as conn:
        return await build_pool(conn, now=now)
