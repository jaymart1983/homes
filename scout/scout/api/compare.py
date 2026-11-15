"""Compare view API (PLAN.md section 13.9 row CMP-01, proposal-data-first.md section 9.6).

Each route calls one function of scout.core.compare. The MCP tools compare_areas and get_market_trend
call the same functions. Thus the view and the tools show the same numbers.

Rules:
- Each route needs a full session.
- Each route reads the database only. No route sends an outbound request.
- The output filter runs on each response (E-8).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from scout.api.output_filter import scrub
from scout.auth.deps import check_change, get_pools, require_user
from scout.core import compare

router = APIRouter(
    prefix="/api/compare", tags=["compare"], dependencies=[Depends(require_user), Depends(check_change)]
)

AreasParam = Annotated[str | None, Query(max_length=400, description="Comma list of 1 to 4 area slugs.")]


def _bad(exc: compare.CompareError) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


async def _call(request: Request, fn: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        async with get_pools(request).app.connection() as conn:
            return scrub(await fn(conn, *args, **kwargs))
    except compare.CompareError as exc:
        raise _bad(exc) from None


@router.get("/areas")
async def compare_area_list(request: Request) -> dict:
    """Return the areas that the compare view can select and the default selection."""
    return await _call(request, compare.list_compare_areas)


@router.get("")
async def compare_cards(
    request: Request,
    areas: AreasParam = None,
    measures: Annotated[str | None, Query(max_length=400)] = None,
) -> dict:
    """Return the area cards. Each cell has the value, the period and the source."""
    try:
        keys = compare.parse_slugs(areas)
        wanted = [m.strip() for m in (measures or "").split(",") if m.strip()]
    except compare.CompareError as exc:
        raise _bad(exc) from None
    return await _call(request, compare.compare_areas, keys, wanted or None)


@router.get("/trend")
async def compare_trend(
    request: Request,
    measure: Annotated[str, Query(pattern=r"^[a-z][a-z0-9_]{0,63}$")],
    areas: AreasParam = None,
    source: Annotated[str | None, Query(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] = None,
    months: Annotated[int, Query(ge=1, le=compare.MAX_TREND_MONTHS)] = 60,
) -> dict:
    """Return one market measure by period for the areas, from one source."""
    try:
        keys = compare.parse_slugs(areas)
    except compare.CompareError as exc:
        raise _bad(exc) from None
    return await _call(request, compare.market_trend, keys, measure, source, months=months)


@router.get("/listing-trend")
async def compare_listing_trend(
    request: Request,
    areas: AreasParam = None,
    days: Annotated[int, Query(ge=7, le=compare.MAX_TREND_DAYS)] = 90,
    bucket: Annotated[str, Query(pattern=r"^(day|week|month)$")] = "day",
) -> dict:
    """Return the new, active, average days on market and removed series from the listing history."""
    try:
        keys = compare.parse_slugs(areas)
    except compare.CompareError as exc:
        raise _bad(exc) from None
    return await _call(request, compare.listing_trend, keys, days=days, bucket=bucket)


@router.get("/budget")
async def compare_budget(
    request: Request,
    min_price: Annotated[int, Query(ge=0, le=100_000_000)],
    max_price: Annotated[int, Query(ge=0, le=100_000_000)],
    areas: AreasParam = None,
    beds: Annotated[int | None, Query(ge=0, le=20)] = None,
) -> dict:
    """Return the active listings in the price range for each area (same budget view)."""
    try:
        keys = compare.parse_slugs(areas)
    except compare.CompareError as exc:
        raise _bad(exc) from None
    return await _call(
        request, compare.same_budget, keys, min_price=min_price, max_price=max_price, beds=beds
    )
