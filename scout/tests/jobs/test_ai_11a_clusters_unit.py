"""AI-11a: unit tests of the cluster parameters, the presets and the migration file. No database."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scout.core import clusters as cl
from scout.jobs import cluster_recompute as job
from scout.jobs import runtime

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
READONLY = Path(__file__).resolve().parents[2] / "db" / "readonly-tables.txt"


def _migration() -> str:
    files = sorted(MIGRATIONS.glob("05*_ai_11a_*.sql"))
    assert len(files) == 1, "AI-11a has exactly one migration file."
    assert re.fullmatch(r"050\d_ai_11a_[a-z_]+\.sql", files[0].name)
    return files[0].read_text(encoding="utf-8")


def test_presets_have_the_values_of_design_section_7_6() -> None:
    y = cl.YOUR_RULE
    assert y.categories == ("restaurant", "fast_food", "coffee", "wine_bar", "winery", "brewery")
    assert (y.min_count, y.eps_m, y.res_mode, y.res_dist_m, y.min_res_units) == (3, None, "count", None, 1)
    assert not y.include_unknown and not y.exclude_chains and y.region is None
    s = cl.SUGGESTED
    assert s.categories == ("restaurant", "coffee", "wine_bar", "winery", "brewery")
    assert (s.min_count, s.eps_m, s.res_mode, s.min_units_acre) == (4, None, "density", 3)
    assert s.exclude_chains and not s.include_unknown
    assert [p.name for p in cl.PRESETS] == ["Your rule", "Suggested"]
    assert [p.params for p in cl.PRESETS] == [y, s]


def test_default_parameters_are_your_rule() -> None:
    assert cl.ClusterParams() == cl.YOUR_RULE


@pytest.mark.parametrize(
    "change",
    [
        {"categories": ()},
        {"categories": ("restaurant", "")},
        {"min_count": 1},
        {"min_count": 11},
        {"eps_m": 49.0},
        {"eps_m": 401.0},
        {"eps_m": float("nan")},
        {"res_mode": "maybe"},
        {"res_dist_m": 0.0},
        {"res_dist_m": 1001.0},
        {"min_res_units": -1.0},
        {"min_units_acre": -0.5},
        {"min_units_acre": float("inf")},
        {"region": "idaho"},
    ],
)
def test_bad_parameters_are_refused(change: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        cl.YOUR_RULE.replace(**change)


def test_good_parameter_limits_are_accepted() -> None:
    p = cl.YOUR_RULE.replace(min_count=2, eps_m=50, res_dist_m=1000, region="boise", res_mode="off")
    assert (p.min_count, p.eps_m, p.res_dist_m, p.region) == (2, 50, 1000, "boise")
    assert cl.YOUR_RULE.replace(min_count=10, eps_m=400).eps_m == 400


def test_params_from_a_rule_row() -> None:
    row = {
        "id": 7,
        "name": "x",
        "categories": ["coffee", "brewery"],
        "min_count": 4,
        "eps_m": 150.0,
        "res_mode": "density",
        "res_dist_m": None,
        "min_res_units": 1.0,
        "min_units_acre": 5.5,
        "include_unknown": True,
        "exclude_chains": True,
        "region": "utah",
    }
    p = cl.ClusterParams.from_rule(row)
    assert p.categories == ("coffee", "brewery") and p.eps_m == 150.0 and p.min_units_acre == 5.5
    assert p.include_unknown and p.exclude_chains and p.region == "utah"


def test_counts_have_the_five_rule_groups_and_other() -> None:
    assert cl.group_counts(5, 2, 1, 1, 0, 1) == {
        "restaurant": 2,
        "fast_food": 1,
        "coffee": 1,
        "wine": 0,
        "brewery": 1,
    }
    # A rule with another category: the rest shows as "other".
    assert cl.group_counts(6, 2, 0, 0, 0, 1)["other"] == 3


def test_t_c1_areas() -> None:
    assert [a.name for a in cl.T_C1_AREAS] == [
        "9th and 9th",
        "Sugar House",
        "Downtown Salt Lake City",
        "Fort Union",
        "Lehi Main Street",
        "Hyde Park, Boise",
    ]
    for area in cl.T_C1_AREAS:
        assert 40.0 < area.lat < 44.0 and -117.0 < area.lon < -111.0


def test_worker_loads_the_job_module() -> None:
    assert "scout.jobs.cluster_recompute" in runtime.CONNECTOR_MODULES
    assert job.CONNECTOR_KEY == "cluster-recompute" and job.SCHEDULE_KIND == "clusters.recompute"


def test_migration_file_rules() -> None:
    text = _migration()
    up, down = text.split("-- migrate:down", 1)
    assert up.lstrip().startswith("-- migrate:up")
    # AI-11a owns one table and one view. AI-1 owns the other cluster tables.
    assert re.findall(r"^CREATE TABLE (\S+)", up, re.M) == ["core.cluster_rule_state"]
    assert re.findall(r"^CREATE VIEW (\S+)", up, re.M) == ["core.listing_cluster"]
    assert "CREATE FUNCTION core.amenity_clusters(" in up
    # The function reads only accepted rows that are not hidden (PLAN.md section 7.4).
    assert "p.hidden_at IS NULL" in up and "p.review_state = 'accepted'" in up
    assert "REVOKE ALL ON FUNCTION core.amenity_clusters" in up
    for role in ("scout_owner", "scout_app", "scout_worker", "scout_explorer", "scout_readonly"):
        assert role in up
    assert "auth." not in up
    for obj in ("core.listing_cluster", "core.cluster_rule_state", "core.amenity_clusters"):
        assert obj in down
    assert ";" not in "".join(re.findall(r"^\s*--(.*)$", text, re.M)), "No semicolon in a comment."


def test_readonly_list_has_the_new_relations() -> None:
    names = {ln.split("#")[0].strip() for ln in READONLY.read_text(encoding="utf-8").splitlines()}
    assert {"core.listing_cluster", "core.cluster_rule_state"} <= names


def test_cli_has_the_three_commands() -> None:
    parser = job.build_parser()
    assert parser.parse_args(["measure"]).command == "measure"
    assert parser.parse_args(["density-report"]).command == "density-report"
    args = parser.parse_args(["recompute", "--force"])
    assert args.command == "recompute" and args.force
