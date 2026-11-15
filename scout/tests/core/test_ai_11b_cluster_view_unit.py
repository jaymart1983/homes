"""AI-11b unit tests: the cluster rule input model, the control data and the listing filter fields.

No test needs a database or sends a request.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from scout.core import cluster_view as cv
from scout.core import clusters as cl
from scout.core.saved_search import ListingFilters, where_sql


def test_params_default_is_your_rule() -> None:
    assert cv.ParamsIn().to_params() == cl.YOUR_RULE


def test_preset_views_have_the_values_of_design_section_7_6() -> None:
    presets = cv.preset_views()
    assert [p["name"] for p in presets] == ["Your rule", "Suggested"]
    yours, suggested = (p["params"] for p in presets)
    assert yours == {
        "categories": ["restaurant", "fast_food", "coffee", "wine_bar", "winery", "brewery"],
        "min_count": 3,
        "eps_m": None,
        "res_mode": "count",
        "res_dist_m": None,
        "min_res_units": 1,
        "min_units_acre": 3,
        "include_unknown": False,
        "exclude_chains": False,
        "region": None,
    }
    assert suggested["categories"] == ["restaurant", "coffee", "wine_bar", "winery", "brewery"]
    assert (suggested["min_count"], suggested["exclude_chains"], suggested["res_mode"]) == (
        4,
        True,
        "density",
    )
    assert suggested["eps_m"] is None


def test_category_groups_are_the_five_check_boxes() -> None:
    assert [g["label"] for g in cv.CATEGORY_GROUPS] == [
        "Restaurant",
        "Coffee shop",
        "Wine bar",
        "Brewery",
        "Fast food",
    ]
    keys = [k for g in cv.CATEGORY_GROUPS for k in g["categories"]]
    assert sorted(keys) == sorted(cv.ALLOWED_CATEGORIES) == sorted(cl.YOUR_RULE.categories)


@pytest.mark.parametrize(
    "bad",
    [
        {"categories": []},
        {"categories": ["bar"]},
        {"categories": ["coffee", "coffee"]},
        {"min_count": 1},
        {"min_count": 11},
        {"min_count": 3.5},
        {"eps_m": 49},
        {"eps_m": 401},
        {"res_mode": "sum"},
        {"res_dist_m": 0},
        {"res_dist_m": 1001},
        {"min_res_units": -1},
        {"min_units_acre": 101},
        {"include_unknown": "yes"},
        {"region": "idaho"},
        {"p_region": "utah"},
    ],
)
def test_params_refuse_a_bad_value(bad: dict) -> None:
    with pytest.raises(ValidationError):
        cv.ParamsIn(**bad)


def test_rule_input_checks_name_intent_and_color() -> None:
    rule = cv.RuleIn(name="  Night   out ", intent="avoid", color="#b91c1c")
    assert rule.name == "Night out"
    assert rule.color == "#B91C1C"
    for bad in (
        {"name": " ", "intent": "avoid", "color": "#B91C1C"},
        {"name": "x" * 81, "intent": "avoid", "color": "#B91C1C"},
        {"name": "ok", "intent": "like", "color": "#B91C1C"},
        {"name": "ok", "intent": "avoid", "color": "red"},
        {"name": "ok", "intent": "avoid", "color": "#B91C1C", "created_by": "user:9"},
    ):
        with pytest.raises(ValidationError):
            cv.RuleIn(**bad)


def test_cluster_id_round_trip() -> None:
    assert cv.cluster_id("a12", 0) == "a12:0"
    assert cv.cluster_id("utah", 31) == "utah:31"


def test_listing_filters_take_the_two_cluster_fields() -> None:
    f = ListingFilters(near_live_m=400, not_near_avoid_m=0)
    text, params = where_sql(f)
    assert params["f_near_live_m"] == 400 and params["f_not_near_avoid_m"] == 0
    assert "fr.intent = 'live_near'" in text and "NOT EXISTS" in text and "fr.intent = 'avoid'" in text
    # No cluster filter: the text does not read the cluster tables.
    plain, _ = where_sql(ListingFilters())
    assert "amenity_cluster" not in plain
    for bad in ({"near_live_m": 801}, {"near_live_m": -1}, {"not_near_avoid_m": 900}, {"near_live_m": 1.5}):
        with pytest.raises(ValidationError):
            ListingFilters(**bad)
