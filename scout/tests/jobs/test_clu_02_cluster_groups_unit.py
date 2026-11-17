"""CLU-02: unit tests of the required category groups, the bar count and the migration file. No database."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from scout.core import clusters as cl

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"

COFFEE_DRINKS = cl.ClusterParams(
    categories=("coffee", "bar", "brewery", "wine_bar"),
    min_count=2,
    res_mode="off",
    require_groups=(("coffee",), ("bar", "brewery", "wine_bar")),
)


def _migration() -> str:
    files = sorted(MIGRATIONS.glob("*_clu_02_*.sql"))
    assert [f.name for f in files] == ["1130_clu_02_cluster_groups.sql"]
    return files[0].read_text(encoding="utf-8")


def test_default_has_no_required_group() -> None:
    assert cl.YOUR_RULE.require_groups == ()
    assert json.loads(cl.YOUR_RULE.sql_args()["require_groups"]) == []


def test_groups_are_tuples_and_go_to_sql_as_json() -> None:
    p = COFFEE_DRINKS.replace(require_groups=[["coffee"], ["bar", "brewery", "wine_bar"]])
    assert p == COFFEE_DRINKS
    assert p.require_groups == (("coffee",), ("bar", "brewery", "wine_bar"))
    assert json.loads(p.sql_args()["require_groups"]) == [["coffee"], ["bar", "brewery", "wine_bar"]]
    assert p.has_bar and not cl.YOUR_RULE.has_bar


@pytest.mark.parametrize(
    "groups",
    [
        [[]],
        [["museum"]],
        [["restaurant"]],
        [["coffee", "coffee"]],
        [["coffee"]] * (cl.MAX_REQUIRE_GROUPS + 1),
        "coffee",
        [["coffee", 1]],
    ],
)
def test_bad_groups_are_refused(groups: object) -> None:
    with pytest.raises(ValueError):
        COFFEE_DRINKS.replace(require_groups=groups)


def test_a_category_change_must_keep_the_group_keys() -> None:
    with pytest.raises(ValueError):
        COFFEE_DRINKS.replace(categories=("coffee", "brewery"))


def test_params_from_a_rule_row_read_the_groups() -> None:
    row = {
        "categories": ["restaurant", "coffee"],
        "min_count": 3,
        "eps_m": None,
        "res_mode": "off",
        "res_dist_m": None,
        "min_res_units": 1.0,
        "min_units_acre": 3.0,
        "include_unknown": False,
        "exclude_chains": False,
        "region": None,
        "require_groups": [["restaurant"], ["coffee"]],
    }
    assert cl.ClusterParams.from_rule(row).require_groups == (("restaurant",), ("coffee",))
    # A row of an old version has no column. A JSON text also works.
    old_row = {k: v for k, v in row.items() if k != "require_groups"}
    assert cl.ClusterParams.from_rule(old_row).require_groups == ()
    row["require_groups"] = '[["coffee"]]'
    assert cl.ClusterParams.from_rule(row).require_groups == (("coffee",),)


def test_counts_show_bars_when_the_rule_has_bars() -> None:
    assert cl.group_counts(3, 0, 0, 1, 0, 0, 2) == {
        "restaurant": 0,
        "fast_food": 0,
        "coffee": 1,
        "wine": 0,
        "brewery": 0,
        "bar": 2,
    }
    assert "bar" not in cl.group_counts(3, 3, 0, 0, 0, 0)
    assert cl.group_counts(4, 0, 0, 1, 0, 0, 2)["other"] == 1


def test_function_text_has_the_group_filter_and_the_bar_count() -> None:
    assert cl.FUNCTION_VERSION != "ai-11a-1"
    assert cl._FN.lstrip().startswith("(") and cl._FN.rstrip().endswith(")")  # noqa: SLF001
    assert "%(require_groups)s::jsonb" in cl._FN and "AS n_bar" in cl._FN  # noqa: SLF001


def test_migration_file_rules() -> None:
    text = _migration()
    up, down = text.split("-- migrate:down", 1)
    assert up.lstrip().startswith("-- migrate:up")
    assert "SET LOCAL ROLE scout_owner;" in up and "SET LOCAL ROLE scout_owner;" in down
    assert "ADD COLUMN require_groups jsonb NOT NULL DEFAULT '[]'" in up
    assert "COMMENT ON COLUMN core.cluster_rule.require_groups" in up
    assert not re.search(r"^CREATE TABLE", up, re.M)
    for name, color in (("Coffee + drinks", "#6A1B9A"), ("Food + coffee", "#EF6C00")):
        assert f"'{name}', '{color}'" in up
    assert "'migration:clu-02'" in up and "NOT EXISTS" in up
    assert "created_by = 'migration:clu-02'" in down and "DROP COLUMN IF EXISTS require_groups" in down
    assert ";" not in "".join(re.findall(r"^\s*--(.*)$", text, re.M)), "No semicolon in a comment."
    # The colors differ from the colors of the presets of migration 0500.
    assert "#2E7D32" not in up and "#00838F" not in up
