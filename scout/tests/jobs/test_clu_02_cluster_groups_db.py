"""CLU-02: the required category groups of a cluster rule, the bar count and the two owner rules.

The tests run only when SCOUT_TEST_PG_URL is set (see tests/jobs/conftest.py).
scout/ops/ci/clusters.sh starts an empty postgis/postgis:16-3.6 server and sets the variable.

Owner rules (owner, 2026-11-16), each within 1 block:
- "Coffee + drinks": 2 or more places with a coffee shop and a bar, a brewery or a wine bar.
- "Food + coffee": 3 or more places with a restaurant and a coffee shop.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from scout.core import cluster_view as cv
from scout.core import clusters as cl
from tests.app.conftest import make_user
from tests.jobs.conftest import apply_migrations, database  # noqa: F401
from tests.jobs.test_ai_11a_clusters_db import (  # noqa: F401
    SLC,
    UNION,
    add_place,
    add_rule,
    app_dsn,
    db,
    state,
    stored,
    su,
    with_conn,
)

MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "1130_clu_02_cluster_groups.sql"

#: The values of the two owner rules of migration 1130.
COFFEE_DRINKS = cl.ClusterParams(
    categories=("coffee", "bar", "brewery", "wine_bar"),
    min_count=2,
    res_mode="off",
    require_groups=(("coffee",), ("bar", "brewery", "wine_bar")),
)
FOOD_COFFEE = cl.ClusterParams(
    categories=("restaurant", "coffee"),
    min_count=3,
    res_mode="off",
    require_groups=(("restaurant",), ("coffee",)),
)


def find(params: cl.ClusterParams, dsn: str) -> list[cl.Cluster]:
    return with_conn(dsn, lambda c: cl.find_clusters(c, params))


# ------------------------------------------------------------------------------------- group filter


def test_coffee_and_bar_one_block_apart_form_a_cluster(db: dict[str, str], su: psycopg.Connection) -> None:  # noqa: F811
    # The block distance of the Salt Lake City rule area is 240 m. The two places are 200 m apart.
    coffee = add_place(su, SLC, 0, 0, category="coffee")
    bar = add_place(su, SLC, 200, 0, category="bar")
    # Two bars 100 m apart in another area: the rule needs a coffee shop, so they give no cluster.
    add_place(su, UNION, 0, 0, category="bar")
    add_place(su, UNION, 100, 0, category="bar")
    rows = find(COFFEE_DRINKS, app_dsn(db))
    assert [r.place_ids for r in rows] == [tuple(sorted([coffee, bar]))]
    assert rows[0].counts == {"restaurant": 0, "fast_food": 0, "coffee": 1, "wine": 0, "brewery": 0, "bar": 1}
    # With no required group, the two bars form a cluster too.
    plain = find(COFFEE_DRINKS.replace(require_groups=()), app_dsn(db))
    assert len(plain) == 2
    assert sorted(r.counts["bar"] for r in plain) == [1, 2]


def test_two_coffee_shops_do_not_pass_coffee_and_drinks(db: dict[str, str], su: psycopg.Connection) -> None:  # noqa: F811
    add_place(su, SLC, 0, 0, category="coffee")
    add_place(su, SLC, 100, 0, category="coffee")
    assert find(COFFEE_DRINKS, app_dsn(db)) == []
    # A brewery in the cluster gives the second group.
    add_place(su, SLC, 50, 50, category="brewery")
    rows = find(COFFEE_DRINKS, app_dsn(db))
    assert len(rows) == 1 and rows[0].n_places == 3


def test_food_and_coffee_needs_both_groups(db: dict[str, str], su: psycopg.Connection) -> None:  # noqa: F811
    for i in range(3):
        add_place(su, SLC, 60.0 * i, 0, category="restaurant")
    assert find(FOOD_COFFEE, app_dsn(db)) == []
    add_place(su, SLC, 30, 30, category="coffee")
    rows = find(FOOD_COFFEE, app_dsn(db))
    assert len(rows) == 1 and rows[0].n_places == 4
    assert rows[0].counts["restaurant"] == 3 and rows[0].counts["coffee"] == 1
    assert "bar" not in rows[0].counts


def test_live_query_and_measure_apply_the_groups(db: dict[str, str], su: psycopg.Connection) -> None:  # noqa: F811
    add_place(su, SLC, 0, 0, category="coffee")
    add_place(su, SLC, 200, 0, category="wine_bar")
    add_place(su, UNION, 0, 0, category="bar")
    add_place(su, UNION, 100, 0, category="bar")
    rows = with_conn(app_dsn(db), lambda c: cv.cluster_rows(c, COFFEE_DRINKS))
    assert len(rows) == 1 and rows[0]["counts"]["wine"] == 1 and rows[0]["counts"]["bar"] == 0
    near = with_conn(app_dsn(db), lambda c: cv.cluster_rows(c, COFFEE_DRINKS, point=(SLC[1], SLC[0], 1000)))
    assert len(near) == 1 and near[0]["distance_m"] == 0
    result = with_conn(db["dsn"], lambda c: cl.measure(c, COFFEE_DRINKS, runs=1))
    assert (result.n_clusters, result.n_places) == (1, 2)


def test_stored_clusters_of_a_rule_with_groups(db: dict[str, str], su: psycopg.Connection) -> None:  # noqa: F811
    pair = sorted([add_place(su, SLC, 0, 0, category="coffee"), add_place(su, SLC, 200, 0, category="bar")])
    add_place(su, UNION, 0, 0, category="bar")
    add_place(su, UNION, 100, 0, category="bar")
    values = cv.params_view(COFFEE_DRINKS)
    rule = add_rule(
        su,
        "Drinks test",
        categories=values["categories"],
        min_count=2,
        res_mode="off",
        require_groups=Jsonb(values["require_groups"]),
    )
    result = with_conn(db["dsn"], lambda c: cl.recompute_rule(c, rule))
    assert result is not None and (result.n_clusters, result.n_places) == (1, 2)
    rows = stored(su, rule)
    assert [r["place_ids"] for r in rows] == [pair]
    assert rows[0]["counts"] == {
        "restaurant": 0,
        "fast_food": 0,
        "coffee": 1,
        "wine": 0,
        "brewery": 0,
        "bar": 1,
    }
    # A change of the groups changes the input hash.
    before = state(su, rule)["input_hash"]  # type: ignore[index]
    su.execute("UPDATE core.cluster_rule SET require_groups = '[]' WHERE id = %s", (rule,))
    result = with_conn(db["dsn"], lambda c: cl.recompute_rule(c, rule))
    assert result is not None and result.n_clusters == 2 and result.input_hash != before


def test_a_rule_edit_keeps_the_groups(db: dict[str, str], su: psycopg.Connection) -> None:  # noqa: F811
    body = {
        **cv.params_view(COFFEE_DRINKS),
        "name": "Edit test",
        "intent": "live_near",
        "color": "#6A1B9A",
    }
    username = make_user(su, "member")
    user = su.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()
    assert user is not None

    async def edit(conn: psycopg.AsyncConnection) -> tuple[dict[str, Any], dict[str, Any]]:
        made = await cv.create_rule(conn, cv.RuleIn(**body), user_id=user[0], role="member")
        changed = await cv.update_rule(
            conn, made["id"], cv.RuleIn(**{**body, "min_count": 3}), user_id=user[0], role="member"
        )
        return made, changed

    made, changed = with_conn(db["dsn"], edit)
    assert made["params"]["require_groups"] == [["coffee"], ["bar", "brewery", "wine_bar"]]
    assert changed["params"]["require_groups"] == made["params"]["require_groups"]
    assert changed["params"]["min_count"] == 3


# ---------------------------------------------------------------------------------------- migration


@pytest.fixture
def fresh(database: dict[str, str]) -> Iterator[str]:  # noqa: F811
    """A new database with each migration. The other tests delete the owner rules, so they need their own."""
    params = conninfo_to_dict(database["dsn"])
    admin = make_conninfo(**{**params, "dbname": "postgres"})
    name = "clu02_" + secrets.token_hex(4)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    try:
        dsn = make_conninfo(**{**params, "dbname": name})
        apply_migrations(dsn)
        yield dsn
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _part(text: str, up: bool) -> str:
    head, down = text.split("-- migrate:down", 1)
    return head if up else down


def test_migration_seeds_the_owner_rules_and_goes_down(fresh: str) -> None:
    text = MIGRATION.read_text(encoding="utf-8")
    with psycopg.connect(fresh) as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT * FROM core.cluster_rule WHERE created_by = 'migration:clu-02' ORDER BY id")
            rows = cur.fetchall()
        assert [(r["name"], r["color"], r["intent"]) for r in rows] == [
            ("Coffee + drinks", "#6A1B9A", "live_near"),
            ("Food + coffee", "#EF6C00", "live_near"),
        ]
        assert [cl.ClusterParams.from_rule(r) for r in rows] == [COFFEE_DRINKS, FOOD_COFFEE]
        other = conn.execute("SELECT color FROM core.cluster_rule WHERE created_by <> 'migration:clu-02'")
        assert {r[0] for r in other}.isdisjoint({"#6A1B9A", "#EF6C00"})
        # The seeded rules of migration 0500 get the empty default.
        assert conn.execute(
            "SELECT count(*) FROM core.cluster_rule WHERE require_groups <> '[]'::jsonb"
        ).fetchone() == (2,)
        # Not an array: refused.
        with pytest.raises(psycopg.errors.CheckViolation):
            with conn.transaction():
                conn.execute(
                    "UPDATE core.cluster_rule SET require_groups = '{}' WHERE id = %s", (rows[0]["id"],)
                )
        conn.execute(_part(text, up=False))  # type: ignore[arg-type]
        assert conn.execute(
            "SELECT count(*) FROM core.cluster_rule WHERE created_by = 'migration:clu-02'"
        ).fetchone() == (0,)
        assert conn.execute(
            "SELECT count(*) FROM information_schema.columns"
            " WHERE table_schema = 'core' AND table_name = 'cluster_rule' AND column_name = 'require_groups'"
        ).fetchone() == (0,)
        conn.rollback()
