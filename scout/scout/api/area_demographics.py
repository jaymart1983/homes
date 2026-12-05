"""Census demographics of an area (work package OPT-HEAT, PLAN.md section 12.4 table).

The values come from core.area_metric rows of the source census-acs (connector scout.connectors.census_acs).
The route reads the database only. It sends no outbound request.

Rules:
- Each route needs a full session.
- Each value has its period and its source (PLAN.md section 13.9, row CMP-01 uses the same rule).
- Only the latest period of each measure is in the result.
- provider_enabled tells the web app if new values can come. Old values stay visible when the
  provider is off.
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request, status
from psycopg.rows import dict_row

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user

router = APIRouter(
    prefix="/api", tags=["demographics"], dependencies=[Depends(require_user), Depends(check_change)]
)

SOURCE_SLUG = "census-acs"
PROVIDER_KEY = "census-acs"
# Display order. The same keys as scout.connectors.census_acs.MEASURES. A test compares the two lists.
METRIC_ORDER = (
    "acs_population",
    "acs_households",
    "acs_median_age",
    "acs_median_household_income",
    "acs_median_home_value",
    "acs_median_gross_rent",
    "acs_median_real_estate_tax",
    "acs_median_year_built",
    "acs_owner_occupied_share",
    "acs_bachelors_share",
    "acs_households_with_children_share",
    "acs_mean_commute_minutes",
)


def period_label(start: date) -> str:
    """Return the text of an ACS 5-year period, for example "ACS 5-year 2020 to 2024"."""
    return f"ACS 5-year {start.year} to {start.year + 4}"


@router.get("/areas/{area_id}/demographics")
async def area_demographics(request: Request, area_id: int) -> dict:
    """Return the Census measures of one area with period and source."""
    async with get_pools(request).app.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, slug, name, kind, region FROM core.area WHERE id = %s AND NOT is_rule_area",
            (area_id,),
        )
        area = await cur.fetchone()
        if area is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "The area does not exist.")
        await cur.execute(
            "SELECT name, attribution, licence, terms_url FROM core.source WHERE slug = %s", (SOURCE_SLUG,)
        )
        source = await cur.fetchone()
        await cur.execute("SELECT enabled FROM jobs.provider WHERE key = %s", (PROVIDER_KEY,))
        provider = await cur.fetchone()
        await cur.execute(
            """
            SELECT DISTINCT ON (m.metric_key)
                   m.metric_key AS key, d.label, d.unit, d.definition, d.higher_is_better,
                   m.value, m.period_start, m.loaded_at
              FROM core.area_metric m
              JOIN core.metric_def d ON d.key = m.metric_key
              JOIN core.source s ON s.id = m.source_id
             WHERE m.area_id = %s AND s.slug = %s
             ORDER BY m.metric_key, m.period_start DESC
            """,
            (area_id, SOURCE_SLUG),
        )
        rows = await cur.fetchall()
    rank = {k: i for i, k in enumerate(METRIC_ORDER)}
    rows.sort(key=lambda r: (rank.get(r["key"], len(rank)), r["key"]))
    metrics = [
        {
            "key": r["key"],
            "label": r["label"],
            "unit": r["unit"],
            "definition": r["definition"],
            "higher_is_better": r["higher_is_better"],
            "value": float(r["value"]),
            "period_start": r["period_start"].isoformat(),
            "period": period_label(r["period_start"]),
            "loaded_at": r["loaded_at"].isoformat(),
        }
        for r in rows
    ]
    return scrub(
        {
            "area": area,
            "provider_enabled": bool(provider and provider["enabled"]),
            "source": source,
            "metrics": metrics,
        }
    )
