"""Compare view service (PLAN.md section 13.9 row CMP-01, proposal-data-first.md section 9.6).

One module gives the numbers of the compare view. The API (scout/scout/api/compare.py) and the MCP tools
compare_areas and get_market_trend (scout/scout/mcp/compare_tools.py) call the same functions.
Thus the MCP tools return the same numbers as the view.

Parts:
1. compare_areas(): the area cards. Rows are measures in groups (market, cost, climate, air, hazards).
   Each cell has the value, the period and the source. A row has one measure and one source.
   The sources define some measures differently, so the service never mixes two sources in one row.
2. market_trend(): one measure of core.market_stat by period, for the selected areas, from one source.
3. listing_trend(): the trend chart of the old Dashboard (new, active, average days on market, removed).
   The service calculates it from the history in core.listing_event, not from the listings that are
   active today (code/meta-routing.md defect C2).
4. same_budget(): active listings in a price range and a bedroom count for each area.
5. app_stats(): the Scout listing statistics of one period for each area. The live area cards use it for
   the last 30 days. The connector scout-app-stats stores the monthly rows in core.market_stat.

Rules:
- The listing statistics use only the Scout rows: not hidden, no builder plan, no land, in the price band
  225,000 to 1,200,000 USD (OWNER-DECISIONS.md, Listings). The source text says so.
- A file source row (Realtor.com, Redfin) of a parent area fills a cell of a child area that has no row.
  The cell then names the parent area in from_area. The listing statistics never use a parent area.
- No function of this module sends a request. It reads the database only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection
from psycopg.rows import dict_row

LOCAL_TZ = ZoneInfo("America/Denver")
MIN_AREAS = 1
MAX_AREAS = 4
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
# Default areas when no area has core.area.compare_default (proposal-data-first.md 9.6, part 1).
DEFAULT_AREA_SLUGS = ("id-boise-southeast", "ut-salt-lake-county")
LIVE_DAYS = 30
BAND_TEXT = "Scout listings in the price band 225,000 to 1,200,000 USD"

APP_SOURCE = "scout-listings"
REALTOR_SOURCE = "realtor-research"
REDFIN_SOURCE = "redfin-data-center"
# Source order in the cards and the trend chart. A source that is not in this list comes last.
SOURCE_ORDER = (REALTOR_SOURCE, REDFIN_SOURCE, APP_SOURCE)
HISTORY_SOURCE = {
    "slug": APP_SOURCE,
    "name": "Scout listing history (core.listing_event)",
    "attribution": BAND_TEXT + ".",
}


class CompareError(ValueError):
    """A request value is not valid. The API returns 400 and the MCP tool returns the text."""


@dataclass(frozen=True)
class Measure:
    """One market measure: a column of core.market_stat."""

    key: str
    label: str
    unit: str
    labels: Mapping[str, str] | None = None

    def label_for(self, source_slug: str) -> str:
        return (self.labels or {}).get(source_slug, self.label)


# The keys are the columns of core.market_stat. Migration 1030 writes the same keys to core.metric_def.
MARKET_MEASURES: tuple[Measure, ...] = (
    Measure("median_list_price", "Median list price", "USD"),
    Measure("median_sale_price", "Median sale price", "USD"),
    Measure(
        "median_price_per_sqft",
        "Median price for each sq ft",
        "USD",
        {
            REALTOR_SOURCE: "Median list price for each sq ft",
            APP_SOURCE: "Median list price for each sq ft",
            REDFIN_SOURCE: "Median sale price for each sq ft",
        },
    ),
    Measure("active_listings", "Active listings", "listings"),
    Measure("new_listings", "New listings", "listings"),
    Measure("homes_sold", "Homes sold", "homes"),
    Measure("months_of_supply", "Months of supply", "months"),
    Measure(
        "median_days_on_market",
        "Median days on market",
        "days",
        {
            REALTOR_SOURCE: "Median days on market (active listings)",
            APP_SOURCE: "Median days on market (active listings)",
            REDFIN_SOURCE: "Median days on market (to contract)",
        },
    ),
    Measure("sale_to_list_ratio", "Sale-to-list ratio", "ratio"),
    Measure("price_drops_share", "Share with a price drop", "share"),
)
MARKET_KEYS: tuple[str, ...] = tuple(m.key for m in MARKET_MEASURES)
_MEASURE_BY_KEY = {m.key: m for m in MARKET_MEASURES}
_M_COLUMNS = ", ".join("m." + k for k in MARKET_KEYS)

# The four series of the old Dashboard trend chart. The keys are in core.metric_def (migration 1030).
LISTING_METRICS: tuple[Measure, ...] = (
    Measure("listing_new", "New listings", "listings"),
    Measure("listing_active", "Active listings", "listings"),
    Measure("listing_avg_dom", "Average days on market", "days"),
    Measure("listing_removed", "Removed listings", "listings"),
)
LISTING_METRIC_KEYS = tuple(m.key for m in LISTING_METRICS)
# Short names of the old Dashboard API (code/meta-routing.md 4.2).
LISTING_METRIC_ALIASES = {
    "new": "listing_new",
    "active": "listing_active",
    "avg_dom": "listing_avg_dom",
    "removed": "listing_removed",
}

# Groups of the area cards. The first five are the groups of proposal-data-first.md 9.6.
GROUPS: tuple[tuple[str, str], ...] = (
    ("market", "Market"),
    ("cost", "Cost"),
    ("climate", "Climate"),
    ("air", "Air"),
    ("hazards", "Hazards"),
    ("people", "People"),
    ("other", "Other"),
)
_COST_KEYS = frozenset(
    {
        "acs_median_real_estate_tax",
        "acs_median_household_income",
        "acs_median_home_value",
        "acs_median_gross_rent",
    }
)
BUCKETS = {"day": "1 day", "week": "7 days", "month": "1 month"}
MAX_TREND_DAYS = 3 * 366
MAX_TREND_MONTHS = 240


def metric_group(key: str) -> str:
    """Return the card group of a core.area_metric measure."""
    if key in _COST_KEYS or key.startswith("tax_"):
        return "cost"
    if key.startswith("climate_"):
        return "climate"
    if key.startswith(("aqi_", "air_")):
        return "air"
    if key.startswith(("nri_", "hazard_", "flood_", "wildfire_")):
        return "hazards"
    if key.startswith("acs_"):
        return "people"
    return "other"


def local_today() -> date:
    return datetime.now(LOCAL_TZ).date()


def _num(value: Any) -> Any:
    """Return a JSON number. Decimal becomes int when it has no fraction, else float."""
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, float):
        return round(value, 4)
    return value


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, (date, datetime)) else value


def _source_rank(slug: str) -> int:
    return SOURCE_ORDER.index(slug) if slug in SOURCE_ORDER else len(SOURCE_ORDER)


def period_label(kind: str | None, start: date | None, end: date | None) -> str:
    """Return a short period text, for example "October 2026" or "2026-08-01 to 2026-10-31"."""
    if start is None:
        return ""
    if end is None:
        return start.isoformat()
    if kind == "month" and start.day == 1:
        last = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        text = start.strftime("%B %Y")
        return text if end == last else f"{text} to {end.isoformat()}"
    if kind == "year" and start.month == 1 and start.day == 1 and end == date(start.year, 12, 31):
        return str(start.year)
    if start.year != end.year and start.month == 1 and start.day == 1 and end.month == 12 and end.day == 31:
        return f"{start.year} to {end.year}"
    return f"{start.isoformat()} to {end.isoformat()}"


# -- area selection ---------------------------------------------------------------------------------


def parse_slugs(value: str | Sequence[str] | None) -> list[str]:
    """Return the area keys of a comma list or a sequence. Raise CompareError for a bad key."""
    if value is None:
        return []
    items = value.split(",") if isinstance(value, str) else list(value)
    out: list[str] = []
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        if len(text) > 80:
            raise CompareError("An area key is too long.")
        if text not in out:
            out.append(text)
    if len(out) > MAX_AREAS:
        raise CompareError(f"Select {MAX_AREAS} areas or fewer.")
    return out


async def list_compare_areas(conn: AsyncConnection) -> dict[str, Any]:
    """Return the areas that the compare view can select, and the default selection."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT a.slug, a.name, a.kind, a.region, p.slug AS parent, a.compare_default
              FROM core.area a LEFT JOIN core.area p ON p.id = a.parent_id
             WHERE NOT a.is_rule_area
             ORDER BY a.region, CASE a.kind WHEN 'region' THEN 0 WHEN 'county' THEN 1 WHEN 'city' THEN 2
                                            WHEN 'township' THEN 3 ELSE 4 END, a.name
            """
        )
        rows = await cur.fetchall()
    defaults = [r["slug"] for r in rows if r["compare_default"]][:MAX_AREAS]
    if len(defaults) < 2:
        known = {r["slug"] for r in rows}
        defaults = [s for s in DEFAULT_AREA_SLUGS if s in known]
    return {
        "areas": [{k: r[k] for k in ("slug", "name", "kind", "region", "parent")} for r in rows],
        "default": defaults,
    }


async def resolve_areas(
    conn: AsyncConnection, keys: Sequence[str] | None, *, min_count: int = MIN_AREAS
) -> list[dict[str, Any]]:
    """Return the area rows of the keys in the given order. A key is a slug or an area name.

    No keys give the default selection. Raise CompareError for an unknown key.
    """
    wanted = list(keys or [])
    if not wanted:
        wanted = (await list_compare_areas(conn))["default"]
        if not wanted:
            raise CompareError("No area is available. Load the area seed first.")
    if len(wanted) > MAX_AREAS:
        raise CompareError(f"Select {MAX_AREAS} areas or fewer.")
    out: list[dict[str, Any]] = []
    async with conn.cursor(row_factory=dict_row) as cur:
        for key in wanted:
            await cur.execute(
                """
                SELECT a.id, a.slug, a.name, a.kind, a.region, a.tz, a.parent_id, p.slug AS parent,
                       p.name AS parent_name
                  FROM core.area a LEFT JOIN core.area p ON p.id = a.parent_id
                 WHERE NOT a.is_rule_area AND (a.slug = %(k)s OR lower(a.name) = lower(%(k)s))
                 ORDER BY (a.slug = %(k)s) DESC, a.id
                 LIMIT 1
                """,
                {"k": key},
            )
            row = await cur.fetchone()
            if row is None:
                raise CompareError(f"The area {key!r} is not known.")
            if all(r["id"] != row["id"] for r in out):
                out.append(row)
    if len(out) < min_count:
        raise CompareError(f"Select {min_count} areas or more.")
    return out


def _area_out(a: Mapping[str, Any]) -> dict[str, Any]:
    return {k: a[k] for k in ("slug", "name", "kind", "region", "parent")}


# -- listing statistics (SQL) ------------------------------------------------------------------------

# Listings of the selected areas. A listing can be in more than one area (county, city, district).
_LISTINGS_CTE = """
areas AS (
  SELECT id, tz, geom FROM core.area WHERE id = ANY(%(area_ids)s)
),
lst AS (
  SELECT a.id AS area_id, a.tz, l.id AS listing_id, l.list_date, l.sqft, l.list_price, l.status,
         l.first_seen_at, l.last_seen_at, l.off_market_date
    FROM areas a
    JOIN core.listing l ON ST_Covers(a.geom, l.geom)
   WHERE l.hidden_at IS NULL AND NOT l.is_builder_plan AND l.in_band
     AND l.property_type IS DISTINCT FROM 'land'
)"""

# Active spells of each listing from core.listing_event.
# State events: listed, relisted and status_change set the state from the event status (active and
# coming_soon are active). A listed or relisted event with no status is active. off_market and sold end
# a spell. The merge writes 'listed' with the sighting status, also for a listing that Scout sees first
# as pending or sold. Such an event starts no spell. price_change and the other kinds do not change
# the state. Only a change of state starts or ends a spell. A listing with no state event gets
# one spell from its own columns (list_date, status, off_market_date).
_SPANS_CTE = """
ev AS (
  SELECT e.listing_id, e.id, e.at, e.kind,
         CASE WHEN e.kind IN ('listed', 'relisted')
                THEN coalesce(e.status IN ('active', 'coming_soon'), true)
              WHEN e.kind IN ('off_market', 'sold') THEN false
              WHEN e.kind = 'status_change' AND e.status IS NOT NULL
                THEN e.status IN ('active', 'coming_soon')
         END AS act
    FROM core.listing_event e
   WHERE e.listing_id IN (SELECT listing_id FROM lst)
),
tr AS (
  SELECT listing_id, id, at, kind, act,
         lag(act) OVER (PARTITION BY listing_id ORDER BY at, id) AS prev
    FROM ev
   WHERE act IS NOT NULL
),
runs AS (
  SELECT listing_id, at, kind, act,
         lead(at) OVER (PARTITION BY listing_id ORDER BY at, id) AS end_at
    FROM tr
   WHERE prev IS DISTINCT FROM act
),
spans AS (
  SELECT listing_id, at AS start_at, kind AS start_kind, end_at FROM runs WHERE act
  UNION ALL
  SELECT f.* FROM (
    SELECT DISTINCT ON (l.listing_id) l.listing_id,
           coalesce(l.list_date::timestamp AT TIME ZONE l.tz, l.first_seen_at) AS start_at,
           'listed'::text AS start_kind,
           CASE WHEN l.status IN ('active', 'coming_soon') THEN NULL
                ELSE coalesce(l.off_market_date::timestamp AT TIME ZONE l.tz, l.last_seen_at) END AS end_at
      FROM lst l
     WHERE NOT EXISTS (SELECT 1 FROM tr WHERE tr.listing_id = l.listing_id)
       AND (l.list_date IS NOT NULL OR l.status IN ('active', 'coming_soon'))
     ORDER BY l.listing_id
  ) f
),
sp AS (
  SELECT x.area_id, x.tz, x.listing_id, x.sqft, x.list_price, s.start_at, s.start_kind, s.end_at,
         CASE WHEN s.start_kind = 'listed' AND x.list_date IS NOT NULL
                   AND x.list_date <= (s.start_at AT TIME ZONE x.tz)::date
              THEN x.list_date ELSE (s.start_at AT TIME ZONE x.tz)::date END AS dom_start
    FROM spans s JOIN lst x ON x.listing_id = s.listing_id
)"""

APP_STATS_SQL = f"""
WITH {_LISTINGS_CTE},
{_SPANS_CTE},
bounds AS (
  SELECT a.id AS area_id, a.tz,
         (%(d0)s::date)::timestamp AT TIME ZONE a.tz AS t0,
         least(now(), (%(d1)s::date + 1)::timestamp AT TIME ZONE a.tz) AS t1
    FROM areas a
),
act AS (
  SELECT sp.area_id, sp.listing_id, sp.sqft, sp.list_price, sp.dom_start, b.t0, b.t1, b.tz
    FROM sp JOIN bounds b ON b.area_id = sp.area_id
   WHERE sp.start_at < b.t1 AND (sp.end_at IS NULL OR sp.end_at >= b.t1)
),
priced AS (
  SELECT a.area_id, a.listing_id, a.sqft, coalesce(p.price, a.list_price) AS price,
         (a.t1 AT TIME ZONE a.tz)::date - a.dom_start AS dom,
         coalesce(d.dropped, false) AS dropped
    FROM act a
    LEFT JOIN LATERAL (
      SELECT e.price FROM core.listing_event e
       WHERE e.listing_id = a.listing_id AND e.price IS NOT NULL AND e.at < a.t1
       ORDER BY e.at DESC, e.id DESC LIMIT 1
    ) p ON true
    LEFT JOIN LATERAL (
      SELECT true AS dropped
        FROM (SELECT e.at, e.kind, e.price,
                     lag(e.price) OVER (ORDER BY e.at, e.id) AS prev_price
                FROM core.listing_event e
               WHERE e.listing_id = a.listing_id AND e.price IS NOT NULL AND e.at < a.t1) q
       WHERE q.kind = 'price_change' AND q.at >= a.t0 AND q.prev_price IS NOT NULL
         AND q.price < q.prev_price
       LIMIT 1
    ) d ON true
),
moves AS (
  SELECT sp.area_id,
         count(DISTINCT sp.listing_id) FILTER (
           WHERE sp.start_kind IN ('listed', 'relisted') AND sp.start_at >= b.t0 AND sp.start_at < b.t1
         ) AS new_listings,
         count(DISTINCT sp.listing_id) FILTER (
           WHERE sp.end_at >= b.t0 AND sp.end_at < b.t1
         ) AS removed_listings
    FROM sp JOIN bounds b ON b.area_id = sp.area_id
   GROUP BY sp.area_id
),
agg AS (
  SELECT area_id,
         count(*) AS active_listings,
         percentile_cont(0.5) WITHIN GROUP (ORDER BY price) FILTER (WHERE price > 0) AS median_list_price,
         percentile_cont(0.5) WITHIN GROUP (ORDER BY price::numeric / sqft)
           FILTER (WHERE price > 0 AND sqft > 0) AS median_price_per_sqft,
         percentile_cont(0.5) WITHIN GROUP (ORDER BY dom) AS median_days_on_market,
         avg(CASE WHEN dropped THEN 1.0 ELSE 0.0 END) AS price_drops_share
    FROM priced
   GROUP BY area_id
)
SELECT a.id AS area_id,
       coalesce(g.active_listings, 0) AS active_listings,
       coalesce(m.new_listings, 0) AS new_listings,
       coalesce(m.removed_listings, 0) AS removed_listings,
       round(g.median_list_price)::int AS median_list_price,
       round(g.median_price_per_sqft::numeric, 2) AS median_price_per_sqft,
       round(g.median_days_on_market::numeric, 1) AS median_days_on_market,
       round(g.price_drops_share, 4) AS price_drops_share
  FROM areas a
  LEFT JOIN agg g ON g.area_id = a.id
  LEFT JOIN moves m ON m.area_id = a.id
 ORDER BY a.id
"""  # noqa: S608 - the text is built from constants. Values are bound.

LISTING_TREND_SQL = f"""
WITH {_LISTINGS_CTE},
{_SPANS_CTE},
bk AS (
  SELECT a.id AS area_id, a.tz, b::date AS b0,
         least((b + %(step)s::interval)::date, %(d1)s::date + 1) AS b1
    FROM areas a, generate_series(%(d0)s::date, %(d1)s::date, %(step)s::interval) b
),
bt AS (
  SELECT area_id, tz, b0, b1, b0::timestamp AT TIME ZONE tz AS t0,
         least(now(), b1::timestamp AT TIME ZONE tz) AS t1
    FROM bk
)
SELECT bt.area_id, bt.b0 AS start, bt.b1 - 1 AS "end",
       count(DISTINCT sp.listing_id) FILTER (
         WHERE sp.start_kind IN ('listed', 'relisted') AND sp.start_at >= bt.t0 AND sp.start_at < bt.t1
       ) AS listing_new,
       count(DISTINCT sp.listing_id) FILTER (
         WHERE sp.start_at < bt.t1 AND (sp.end_at IS NULL OR sp.end_at >= bt.t1)
       ) AS listing_active,
       round(avg((bt.t1 AT TIME ZONE bt.tz)::date - sp.dom_start) FILTER (
         WHERE sp.start_at < bt.t1 AND (sp.end_at IS NULL OR sp.end_at >= bt.t1)
       ), 1) AS listing_avg_dom,
       count(DISTINCT sp.listing_id) FILTER (
         WHERE sp.end_at >= bt.t0 AND sp.end_at < bt.t1
       ) AS listing_removed
  FROM bt LEFT JOIN sp ON sp.area_id = bt.area_id
 GROUP BY bt.area_id, bt.b0, bt.b1
 ORDER BY bt.area_id, bt.b0
"""  # noqa: S608 - the text is built from constants. Values are bound.

APP_STAT_COLUMNS = (
    "active_listings",
    "new_listings",
    "median_list_price",
    "median_price_per_sqft",
    "median_days_on_market",
    "price_drops_share",
)


async def history_start(conn: AsyncConnection) -> date | None:
    """Return the local date of the first event in core.listing_event. Return None with no event.

    Scout has no listing data before this date. A count for an earlier period is not known. It is not 0.
    """
    cur = await conn.execute("SELECT min(at) FROM core.listing_event")
    row = await cur.fetchone()
    first = row[0] if row else None
    return first.astimezone(LOCAL_TZ).date() if first else None


async def app_stats(
    conn: AsyncConnection, area_ids: Sequence[int], start: date, end: date
) -> dict[int, dict[str, Any]]:
    """Return the Scout listing statistics of the period [start, end] for each area id.

    The active count, the prices and the days on market are at the end of the period. A period that
    ends today ends now. The new and removed counts are for the full period.
    """
    if end < start:
        raise CompareError("The period end is before the period start.")
    if not area_ids:
        return {}
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(APP_STATS_SQL, {"area_ids": list(area_ids), "d0": start, "d1": end})
        rows = await cur.fetchall()
    return {int(r["area_id"]): {k: _num(v) for k, v in r.items() if k != "area_id"} for r in rows}


# -- area cards --------------------------------------------------------------------------------------


def _cell(area: str, value: Any, source: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    cell = {"area": area, "value": _num(value), "source": source["name"]}
    cell.update(extra)
    return cell


def _source_out(slug: str, name: str, attribution: str | None) -> dict[str, Any]:
    return {"slug": slug, "name": name, "attribution": attribution}


async def _file_market_rows(conn: AsyncConnection, ids: Sequence[int]) -> list[dict[str, Any]]:
    """Return the newest core.market_stat row of each area and file source (not scout-listings)."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT DISTINCT ON (m.area_id, m.source_id)
                   m.area_id, s.slug AS source_slug, s.name AS source_name, s.attribution,
                   m.period_kind, m.period_start, m.period_end, m.loaded_at, {_M_COLUMNS}
              FROM core.market_stat m JOIN core.source s ON s.id = m.source_id
             WHERE m.area_id = ANY(%(ids)s) AND s.slug <> %(app)s
             ORDER BY m.area_id, m.source_id, m.period_end DESC, m.period_start DESC
            """,  # noqa: S608 - the column list is a constant.
            {"ids": list(ids), "app": APP_SOURCE},
        )
        return await cur.fetchall()


async def _area_metric_rows(conn: AsyncConnection, ids: Sequence[int]) -> list[dict[str, Any]]:
    """Return the newest core.area_metric value of each area, measure and source."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT DISTINCT ON (m.area_id, m.metric_key, m.source_id)
                   m.area_id, m.metric_key, m.period_start, m.value, m.loaded_at,
                   s.slug AS source_slug, s.name AS source_name, s.attribution,
                   d.label, d.unit, d.higher_is_better
              FROM core.area_metric m
              JOIN core.source s ON s.id = m.source_id
              JOIN core.metric_def d ON d.key = m.metric_key
             WHERE m.area_id = ANY(%(ids)s)
             ORDER BY m.area_id, m.metric_key, m.source_id, m.period_start DESC
            """,
            {"ids": list(ids)},
        )
        return await cur.fetchall()


def _metric_period(source_slug: str, start: date) -> tuple[date, date]:
    """Return the period of a core.area_metric value. Values are annual, except the climate normals."""
    if source_slug == "noaa-normals":
        return start, date(start.year + 29, 12, 31)
    return start, date(start.year, 12, 31)


async def compare_areas(
    conn: AsyncConnection,
    keys: Sequence[str] | None = None,
    measures: Sequence[str] | None = None,
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """Return the area cards for 1 to 4 areas (default: Southeast Boise and one Utah area).

    measures limits the rows to these measure keys. Each cell has the value, the period and the source.
    """
    areas = await resolve_areas(conn, keys)
    wanted = set(measures or [])
    day = today or local_today()
    ids = [a["id"] for a in areas]
    parent_ids = [a["parent_id"] for a in areas if a["parent_id"] is not None]
    lookup_ids = sorted(set(ids) | set(parent_ids))
    by_id = {a["id"]: a for a in areas}
    parent_name: dict[int, tuple[str, str]] = {}
    if parent_ids:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT id, slug, name FROM core.area WHERE id = ANY(%(ids)s)", {"ids": parent_ids}
            )
            parent_name = {r["id"]: (r["slug"], r["name"]) for r in await cur.fetchall()}

    # rows[(group, measure, source)] -> {"label", "unit", "source", "cells": {area_id: cell}}
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}

    def row_for(group: str, key: str, label: str, unit: str, source: dict[str, Any]) -> dict[str, Any]:
        rk = (group, key, source["slug"])
        if rk not in rows:
            rows[rk] = {
                "measure": key,
                "label": label,
                "unit": unit,
                "source": source,
                "cells": {},
            }
        return rows[rk]

    def place(
        group: str,
        key: str,
        label: str,
        unit: str,
        source: dict[str, Any],
        row_area_id: int,
        value: Any,
        *,
        inherit: bool = True,
        **extra: Any,
    ) -> None:
        if value is None or (wanted and key not in wanted):
            return
        targets = [row_area_id] if row_area_id in by_id else []
        if inherit:
            targets += [a["id"] for a in areas if a["parent_id"] == row_area_id]
        for target in targets:
            r = row_for(group, key, label, unit, source)
            inherited = target != row_area_id
            old = r["cells"].get(target)
            if old is not None and not old.get("from_area"):
                continue
            if old is not None and inherited:
                continue
            r["cells"][target] = _cell(
                by_id[target]["slug"],
                value,
                source,
                from_area=parent_name.get(row_area_id, (None, None))[1] if inherited else None,
                **extra,
            )

    # 1. File sources (Realtor.com, Redfin when enabled) from core.market_stat.
    for m in await _file_market_rows(conn, lookup_ids):
        source = _source_out(m["source_slug"], m["source_name"], m["attribution"])
        extra = {
            "period_start": _iso(m["period_start"]),
            "period_end": _iso(m["period_end"]),
            "period": period_label(m["period_kind"], m["period_start"], m["period_end"]),
        }
        for measure in MARKET_MEASURES:
            place(
                "market",
                measure.key,
                measure.label_for(m["source_slug"]),
                measure.unit,
                source,
                m["area_id"],
                m[measure.key],
                **extra,
            )

    # 2. Scout listing statistics of the last 30 days, live. Only for the area itself.
    start = day - timedelta(days=LIVE_DAYS - 1)
    app_source = _source_out(APP_SOURCE, "Scout listings (live)", BAND_TEXT + ".")
    stats = await app_stats(conn, ids, start, day)
    app_extra = {
        "period_start": start.isoformat(),
        "period_end": day.isoformat(),
        "period": f"Last {LIVE_DAYS} days to {day.isoformat()}",
    }
    for area_id, values in stats.items():
        for measure in MARKET_MEASURES:
            if measure.key in values:
                place(
                    "market",
                    measure.key,
                    measure.label_for(APP_SOURCE),
                    measure.unit,
                    app_source,
                    area_id,
                    values[measure.key],
                    inherit=False,
                    **app_extra,
                )

    # 3. Annual and static measures from core.area_metric (cost, climate, air, hazards, people).
    for m in await _area_metric_rows(conn, lookup_ids):
        source = _source_out(m["source_slug"], m["source_name"], m["attribution"])
        p0, p1 = _metric_period(m["source_slug"], m["period_start"])
        place(
            metric_group(m["metric_key"]),
            m["metric_key"],
            m["label"],
            m["unit"],
            source,
            m["area_id"],
            m["value"],
            period_start=p0.isoformat(),
            period_end=p1.isoformat(),
            period=period_label("year", p0, p1),
        )

    order = {k: i for i, k in enumerate(MARKET_KEYS)}
    groups_out = []
    for gkey, glabel in GROUPS:
        group_rows = [r for (g, _, _), r in rows.items() if g == gkey]
        if not group_rows and gkey in ("people", "other"):
            continue
        group_rows.sort(
            key=lambda r: (order.get(r["measure"], 999), r["measure"], _source_rank(r["source"]["slug"]))
        )
        out_rows = []
        for r in group_rows:
            cells = [r["cells"].get(a["id"]) or {"area": a["slug"], "value": None} for a in areas]
            out_rows.append({k: r[k] for k in ("measure", "label", "unit", "source")} | {"cells": cells})
        groups_out.append({"key": gkey, "label": glabel, "rows": out_rows})

    return {
        "areas": [_area_out(a) for a in areas],
        "as_of": day.isoformat(),
        "groups": groups_out,
        "notes": [
            "A row holds one measure from one source. Sources define some measures in different ways.",
            "Scout listing values use only " + BAND_TEXT + ". They are not the full market.",
            "A value from a parent area names that area in from_area.",
            "Redfin Data Center files are disabled until Redfin answers in writing. "
            "Zillow files are not used.",
        ],
    }


# -- trends ------------------------------------------------------------------------------------------


async def market_trend(
    conn: AsyncConnection,
    keys: Sequence[str] | None,
    measure: str,
    source: str | None = None,
    *,
    months: int = 60,
    today: date | None = None,
) -> dict[str, Any]:
    """Return one market measure by period for the areas, from one source (proposal 9.6, part 2).

    With no source, the function selects the first source (SOURCE_ORDER) that has values.
    """
    if measure not in _MEASURE_BY_KEY:
        raise CompareError(f"The measure {measure!r} is not a market measure.")
    if not 1 <= months <= MAX_TREND_MONTHS:
        raise CompareError(f"months must be 1 to {MAX_TREND_MONTHS}.")
    if source is not None and not SLUG_RE.match(source):
        raise CompareError("The source key is not valid.")
    areas = await resolve_areas(conn, keys)
    ids = [a["id"] for a in areas]
    since = (today or local_today()) - timedelta(days=31 * months)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT s.slug, s.name, s.attribution, count(*) AS n
              FROM core.market_stat m JOIN core.source s ON s.id = m.source_id
             WHERE m.area_id = ANY(%(ids)s) AND m.{measure} IS NOT NULL AND m.period_end >= %(since)s
             GROUP BY s.slug, s.name, s.attribution
            """,  # noqa: S608 - measure is a checked column name.
            {"ids": ids, "since": since},
        )
        available = sorted(await cur.fetchall(), key=lambda r: _source_rank(r["slug"]))
        chosen = None
        if source is not None:
            chosen = next((r for r in available if r["slug"] == source), None)
            if chosen is None:
                await cur.execute(
                    "SELECT slug, name, attribution FROM core.source WHERE slug = %s", (source,)
                )
                chosen = await cur.fetchone()
                if chosen is None:
                    raise CompareError(f"The source {source!r} is not known.")
        elif available:
            chosen = available[0]
        series = []
        if chosen is not None:
            await cur.execute(
                f"""
                SELECT m.area_id, m.period_kind, m.period_start, m.period_end, m.{measure} AS value
                  FROM core.market_stat m JOIN core.source s ON s.id = m.source_id
                 WHERE m.area_id = ANY(%(ids)s) AND s.slug = %(src)s AND m.{measure} IS NOT NULL
                   AND m.period_end >= %(since)s
                 ORDER BY m.area_id, m.period_start, m.period_kind
                """,  # noqa: S608 - measure is a checked column name.
                {"ids": ids, "src": chosen["slug"], "since": since},
            )
            points: dict[int, list[dict[str, Any]]] = {i: [] for i in ids}
            for r in await cur.fetchall():
                points[r["area_id"]].append(
                    {
                        "period_start": _iso(r["period_start"]),
                        "period_end": _iso(r["period_end"]),
                        "period": period_label(r["period_kind"], r["period_start"], r["period_end"]),
                        "value": _num(r["value"]),
                    }
                )
            series = [{"area": a["slug"], "name": a["name"], "points": points[a["id"]]} for a in areas]
    m = _MEASURE_BY_KEY[measure]
    src_slug = chosen["slug"] if chosen else None
    return {
        "measure": measure,
        "label": m.label_for(src_slug or ""),
        "unit": m.unit,
        "source": _source_out(chosen["slug"], chosen["name"], chosen["attribution"]) if chosen else None,
        "sources_available": [r["slug"] for r in available],
        "areas": [_area_out(a) for a in areas],
        "series": series,
    }


def listing_metric_key(name: str) -> str | None:
    """Return the listing history key of a name (listing_new or new). Return None for another name."""
    key = LISTING_METRIC_ALIASES.get(name, name)
    return key if key in LISTING_METRIC_KEYS else None


async def listing_trend(
    conn: AsyncConnection,
    keys: Sequence[str] | None,
    *,
    days: int = 90,
    bucket: str = "day",
    today: date | None = None,
) -> dict[str, Any]:
    """Return the four series of the old Dashboard trend chart from core.listing_event history.

    Each point is one bucket. new and removed count the bucket. active and avg_dom are at the bucket end.
    A bucket that ends before the history start has null values, because Scout has no data for it.
    """
    if bucket not in BUCKETS:
        raise CompareError("bucket must be day, week or month.")
    if not 7 <= days <= MAX_TREND_DAYS:
        raise CompareError(f"days must be 7 to {MAX_TREND_DAYS}.")
    areas = await resolve_areas(conn, keys)
    end = today or local_today()
    start = end - timedelta(days=days - 1)
    if bucket == "week":
        start -= timedelta(days=start.weekday())
    elif bucket == "month":
        start = start.replace(day=1)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            LISTING_TREND_SQL,
            {"area_ids": [a["id"] for a in areas], "d0": start, "d1": end, "step": BUCKETS[bucket]},
        )
        rows = await cur.fetchall()
    first_day = await history_start(conn)
    points: dict[int, list[dict[str, Any]]] = {a["id"]: [] for a in areas}
    for r in rows:
        known = first_day is not None and r["end"] >= first_day
        points[r["area_id"]].append(
            {
                "start": _iso(r["start"]),
                "end": _iso(r["end"]),
                **{k: _num(r[k]) if known else None for k in LISTING_METRIC_KEYS},
            }
        )
    return {
        "metrics": [{"key": m.key, "label": m.label, "unit": m.unit} for m in LISTING_METRICS],
        "bucket": bucket,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "history_start": first_day.isoformat() if first_day else None,
        "source": HISTORY_SOURCE,
        "areas": [_area_out(a) for a in areas],
        "series": [{"area": a["slug"], "name": a["name"], "points": points[a["id"]]} for a in areas],
        "notes": [
            "The history starts with the first listing event in Scout. "
            "Values before that date are not known. They are null.",
            "Removed means that the active spell ended: off market, pending or sold.",
        ],
    }


# -- same budget -------------------------------------------------------------------------------------

SAME_BUDGET_SQL = """
WITH areas AS (SELECT id, geom FROM core.area WHERE id = ANY(%(area_ids)s)),
hits AS (
  SELECT a.id AS area_id, l.id, l.address_line, l.city, l.state, l.list_price, l.beds, l.baths, l.sqft,
         l.list_date, l.year_built
    FROM areas a
    JOIN core.listing l ON ST_Covers(a.geom, l.geom)
   WHERE l.hidden_at IS NULL AND NOT l.is_builder_plan AND l.status IN ('active', 'coming_soon')
     AND l.property_type IS DISTINCT FROM 'land'
     AND l.list_price BETWEEN %(lo)s AND %(hi)s
     AND (%(beds)s::int IS NULL OR l.beds >= %(beds)s::int)
)
SELECT a.id AS area_id,
       (SELECT count(*) FROM hits h WHERE h.area_id = a.id) AS active_count,
       (SELECT round(percentile_cont(0.5) WITHIN GROUP (ORDER BY sqft))::int
          FROM hits h WHERE h.area_id = a.id AND sqft > 0) AS median_sqft,
       (SELECT round(percentile_cont(0.5) WITHIN GROUP (ORDER BY list_price))::int
          FROM hits h WHERE h.area_id = a.id) AS median_price,
       (SELECT coalesce(json_agg(s ORDER BY s.list_date DESC NULLS LAST, s.id), '[]'::json)
          FROM (SELECT h.id, h.address_line, h.city, h.state, h.list_price, h.beds, h.baths, h.sqft,
                       h.list_date, h.year_built
                  FROM hits h WHERE h.area_id = a.id
                 ORDER BY h.list_date DESC NULLS LAST, h.id LIMIT %(samples)s) s) AS samples
  FROM areas a
"""


async def same_budget(
    conn: AsyncConnection,
    keys: Sequence[str] | None,
    *,
    min_price: int,
    max_price: int,
    beds: int | None = None,
    samples: int = 5,
) -> dict[str, Any]:
    """Return the active listings in a price range for each area (proposal 9.6, part 3)."""
    if min_price < 0 or max_price < min_price or max_price > 100_000_000:
        raise CompareError("The price range is not valid.")
    if beds is not None and not 0 <= beds <= 20:
        raise CompareError("beds must be 0 to 20.")
    if not 0 <= samples <= 10:
        raise CompareError("samples must be 0 to 10.")
    areas = await resolve_areas(conn, keys)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            SAME_BUDGET_SQL,
            {
                "area_ids": [a["id"] for a in areas],
                "lo": min_price,
                "hi": max_price,
                "beds": beds,
                "samples": samples,
            },
        )
        rows = {r["area_id"]: r for r in await cur.fetchall()}
    out = []
    for a in areas:
        r = rows.get(a["id"]) or {}
        out.append(
            {
                "area": a["slug"],
                "name": a["name"],
                "active_count": r.get("active_count", 0),
                "median_sqft": r.get("median_sqft"),
                "median_price": r.get("median_price"),
                "samples": [dict(s) for s in (r.get("samples") or [])],
            }
        )
    return {
        "min_price": min_price,
        "max_price": max_price,
        "beds": beds,
        "source": _source_out(APP_SOURCE, "Scout listings (live)", BAND_TEXT + "."),
        "areas": out,
    }
