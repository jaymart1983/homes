"""Unit tests of the listing filters and the saved search body (work package UI-01). No database."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from scout.core.saved_search import DEFAULT_STATUSES, ListingFilters, SavedSearchIn, parse_filters, where_sql


def test_default_hides_builder_plans_out_of_band_and_not_for_us() -> None:
    f = ListingFilters()
    assert (
        f.include_builder_plans is False and f.include_out_of_band is False and f.include_dismissed is False
    )
    where, params = where_sql(f)
    assert "l.in_band" in where and "NOT l.is_builder_plan" in where and "fn.dismissed" in where
    assert "l.hidden_at IS NULL" in where
    assert params == {"f_statuses": list(DEFAULT_STATUSES)}
    # Legacy rows have the status unknown. The default keeps them.
    assert "unknown" in f.statuses and "off_market" not in f.statuses


def test_include_switches_remove_the_conditions() -> None:
    where, _ = where_sql(
        ListingFilters(include_builder_plans=True, include_out_of_band=True, include_dismissed=True)
    )
    assert "in_band" not in where and "is_builder_plan" not in where and "dismissed" not in where
    assert "hidden_at IS NULL" in where


def test_bounds_become_bound_parameters() -> None:
    f = ListingFilters(
        price_min=300_000,
        price_max=700_000,
        beds_min=3,
        baths_min=2.5,
        sqft_min=1800,
        sqft_max=4000,
        listed_within_days=14,
        area_ids=(4, 2),
        statuses=("active",),
    )
    where, params = where_sql(f, alias="x")
    assert "x.list_price >= %(f_price_min)s" in where and "x.list_price <= %(f_price_max)s" in where
    assert "x.beds >= %(f_beds_min)s" in where and "x.baths >= %(f_baths_min)s" in where
    assert "x.sqft >= %(f_sqft_min)s" in where and "x.sqft <= %(f_sqft_max)s" in where
    assert "ST_Covers(fa.geom, x.geom)" in where
    assert params["f_price_min"] == 300_000 and params["f_area_ids"] == [4, 2] and params["f_days"] == 14
    assert params["f_statuses"] == ["active"]
    # No value is in the SQL text.
    assert "300000" not in where and "700000" not in where


def test_a_bad_alias_is_refused() -> None:
    with pytest.raises(ValueError):
        where_sql(ListingFilters(), alias="l; DROP TABLE x")


@pytest.mark.parametrize(
    "value",
    [
        {"price_min": 800_000, "price_max": 500_000},
        {"sqft_min": 3000, "sqft_max": 2000},
        {"statuses": []},
        {"statuses": ["active", "active"]},
        {"statuses": ["for_rent"]},
        {"area_ids": [1, 1]},
        {"area_ids": list(range(1, 30))},
        {"price_min": -1},
        {"price_min": "500000"},
        {"beds_min": 2.5},
        {"listed_within_days": 0},
        {"include_builder_plans": "yes"},
        {"unknown_key": 1},
    ],
)
def test_bad_filters_are_refused(value: dict) -> None:
    with pytest.raises(ValidationError):
        ListingFilters.model_validate(value)


def test_filters_round_trip_through_json() -> None:
    f = ListingFilters(price_max=650_000, area_ids=(3,), statuses=("active", "pending"))
    again = parse_filters(f.model_dump(mode="json"))
    assert again == f


def test_saved_search_body() -> None:
    body = SavedSearchIn.model_validate(
        {"name": "  Boise   3 bed ", "notify": "push", "filters": {"beds_min": 3}}
    )
    assert body.name == "Boise 3 bed" and body.notify == "push" and body.filters.beds_min == 3
    assert SavedSearchIn(name="x").notify == "feed"
    for bad in (
        {"name": "   "},
        {"name": "x", "notify": "mail"},
        {"name": "x", "notify": "sms"},
        {"name": "x" * 81},
    ):
        with pytest.raises(ValidationError):
            SavedSearchIn.model_validate(bad)


def test_the_list_date_decides_when_the_listing_has_one() -> None:
    # Review finding: the first pull of a source sets first_seen_at = now on each old listing.
    # The first sighting counts only for a listing with no list date.
    from scout.core.saved_search import NEW_SINCE_SQL

    text = " ".join(NEW_SINCE_SQL.split())
    assert "CASE WHEN l.list_date IS NOT NULL" in text
    assert "ELSE l.first_seen_at >= %(since)s END" in text
    assert " OR " not in text
