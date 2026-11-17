"""AI-11b: the cluster API (controls, live query, place list, rule edits), the listing card lines and the
listing filter by cluster.

Set SCOUT_TEST_PG_URL to run the tests (see conftest.py). This module makes its own database with the
area seeds, so that its rows do not change the counts of other tests. The app connects as scout_app.

Acceptance checks of subsystem-area-intel.md row AI-11b (with the delta of PLAN.md section 13.5):
- The preset buttons show "Your rule" first, with the values of section 7.6.
- The popup data has the counts, the home count, the units per acre and the place statuses.
- The listing card data has "inside" or the distance for each saved rule.
- The listing filter filters by cluster.
- A member and an admin can save, change and delete a rule in the UI. The MCP server has no rule write tool.
"""

from __future__ import annotations

import asyncio
import math
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.core import cluster_view as cv
from scout.core import clusters as cl
from scout.core.saved_search import ListingFilters, where_sql
from tests.app.conftest import ORIGIN, apply_migrations, make_env, make_user
from tests.app.test_ai_10_place_status_db import _csrf, _login
from tests.jobs.test_ai_11a_clusters_db import LEHI, SLC, add_home, add_listing, add_place, add_rule

SEEDS = Path(__file__).resolve().parents[2] / "db" / "seeds"
SQUARE = (
    (-40.0, -40.0, "restaurant"),
    (40.0, -40.0, "restaurant"),
    (40.0, 40.0, "coffee"),
    (-40.0, 40.0, "brewery"),
)
#: Lehi: the block distance is 150 m. The map shape is the hull plus 75 m.
EPS = 150.0
EDGE = 40.0 + EPS / 2


@pytest.fixture(scope="module")
def world(database: dict) -> Iterator[dict[str, Any]]:
    """Make a new database with the migrations, the area seeds and one cluster of 4 places in Lehi."""
    params = conninfo_to_dict(database["dsn"])
    admin = make_conninfo(**{**params, "dbname": "postgres"})
    name = "ai11b_" + secrets.token_hex(4)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    dsn = make_conninfo(**{**params, "dbname": name})
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute((SEEDS / "areas.sql").read_text(encoding="utf-8"))  # type: ignore[arg-type]
            conn.execute(
                "INSERT INTO core.source (slug, name, kind) VALUES ('user', 'Scout users', 'user')"
                " ON CONFLICT (slug) DO NOTHING"
            )
            places = [
                add_place(conn, LEHI, dx, dy, category=cat, name=f"Lehi {cat} {i}")
                for i, (dx, dy, cat) in enumerate(SQUARE)
            ]
            for i in range(3):
                add_home(conn, LEHI, 10.0 * i, 0.0)
            listings = {
                "inside": add_listing(conn, LEHI, 0.0, 0.0),
                "near": add_listing(conn, LEHI, EDGE + 320.0, 0.0),
                "far": add_listing(conn, LEHI, EDGE + 900.0, 0.0),
            }
        settings = load_settings(
            make_env(SCOUT_DB_HOST=database["host"], SCOUT_DB_PORT=str(database["port"]), SCOUT_DB_NAME=name)
        )
        yield {"dsn": dsn, "settings": settings, "places": places, "listings": listings}
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def su(world: dict[str, Any]) -> Iterator[psycopg.Connection]:
    with psycopg.connect(world["dsn"], autocommit=True) as conn:
        yield conn


def _client(world: dict[str, Any], role: str) -> tuple[TestClient, int]:
    with psycopg.connect(world["dsn"], autocommit=True) as conn:
        username = make_user(conn, role)
        row = conn.execute("SELECT id FROM auth.app_user WHERE username = %s", (username,)).fetchone()
    assert row is not None
    settings: Settings = world["settings"]
    c = TestClient(create_app(settings), base_url=ORIGIN, headers={"Origin": ORIGIN})
    c.__enter__()
    _login(c, username)
    return c, int(row[0])


@pytest.fixture(scope="module")
def member(world: dict[str, Any]) -> Iterator[tuple[TestClient, int]]:
    pair = _client(world, "member")
    yield pair
    pair[0].__exit__(None, None, None)


@pytest.fixture(scope="module")
def admin(world: dict[str, Any]) -> Iterator[tuple[TestClient, int]]:
    pair = _client(world, "admin")
    yield pair
    pair[0].__exit__(None, None, None)


def recompute(world: dict[str, Any], rule_id: int) -> None:
    """Write the stored clusters of one rule, as the recompute job does."""

    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(world["dsn"], autocommit=True) as conn:
            assert await cl.recompute_rule(conn, rule_id) is not None

    asyncio.run(run())


def query(c: TestClient, **body: Any) -> list[dict[str, Any]]:
    r = c.post("/api/clusters/query", json=body, headers=_csrf(c))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["type"] == "FeatureCollection"
    return data["features"]


RULE = {"name": "Night out", "intent": "avoid", "color": "#b91c1c", "min_count": 4, "res_mode": "off"}


# ----------------------------------------------------------------------------------------- session


def test_each_route_needs_a_session(world: dict[str, Any]) -> None:
    with TestClient(create_app(world["settings"]), base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        assert c.get("/api/clusters/controls").status_code == 401
        assert c.post("/api/clusters/query", json={}).status_code == 401
        assert c.post("/api/clusters/places", json={"place_ids": [1]}).status_code == 401
        assert c.post("/api/clusters/rules", json=RULE).status_code == 401
        assert c.get("/api/clusters/listing-distances").status_code == 401
        assert c.get("/api/listings/1/clusters").status_code == 401


def test_a_change_needs_the_csrf_token(member: tuple[TestClient, int], su: psycopg.Connection) -> None:
    c, _ = member
    assert c.post("/api/clusters/rules", json=RULE).status_code == 403
    assert su.execute("SELECT count(*) FROM core.cluster_rule WHERE name = 'Night out'").fetchone() == (0,)


# ---------------------------------------------------------------------------------------- controls


def test_controls_show_your_rule_first_with_the_design_values(member: tuple[TestClient, int]) -> None:
    c, _ = member
    r = c.get("/api/clusters/controls")
    assert r.status_code == 200, r.text
    data = r.json()
    assert [p["name"] for p in data["presets"]] == ["Your rule", "Suggested"]
    yours = data["presets"][0]["params"]
    assert yours["categories"] == ["restaurant", "fast_food", "coffee", "wine_bar", "winery", "brewery"]
    assert (yours["min_count"], yours["eps_m"], yours["res_mode"], yours["min_res_units"]) == (
        3,
        None,
        "count",
        1,
    )
    assert (yours["include_unknown"], yours["exclude_chains"], yours["res_dist_m"]) == (False, False, None)
    # The two seeded rules are the first saved rules. They are presets.
    assert [(x["name"], x["preset"]) for x in data["rules"][:2]] == [("Your rule", True), ("Suggested", True)]
    assert data["rules"][0]["params"] == yours and data["rules"][0]["intent"] == "live_near"
    assert [g["label"] for g in data["groups"]] == [
        "Restaurant",
        "Coffee shop",
        "Wine bar",
        "Brewery",
        "Fast food",
        "Bar",
    ]
    blocks = sorted((a["region"], a["block_m"]) for a in data["areas"])
    assert blocks == [("boise", 120), ("utah", 150), ("utah", 150), ("utah", 240)]
    assert data["limits"]["eps_m"] == [50, 400] and data["limits"]["min_count"] == [2, 10]


# -------------------------------------------------------------------------------------- live query


def test_live_query_gives_the_popup_values(member: tuple[TestClient, int], world: dict[str, Any]) -> None:
    c, _ = member
    features = query(c)
    assert len(features) == 1
    f = features[0]
    p = f["properties"]
    assert f["geometry"]["type"] == "Polygon" and f["id"] == p["id"]
    assert p["n_places"] == 4
    assert p["counts"] == {"restaurant": 2, "fast_food": 0, "coffee": 1, "wine": 0, "brewery": 1}
    assert p["homes"] == 3
    assert p["acres"] == pytest.approx(30.9, rel=0.02)
    assert p["units_per_acre"] == pytest.approx(3 / p["acres"], rel=0.01)
    assert p["length_m"] == pytest.approx(80 * math.sqrt(2) + EPS, rel=0.02)
    assert p["eps_m"] == 150 and p["area"] == "Lehi"
    assert sorted(p["place_ids"]) == sorted(world["places"])
    assert abs(p["lat"] - LEHI[1]) < 0.002 and abs(p["lon"] - LEHI[0]) < 0.002


def test_live_query_follows_the_values(
    member: tuple[TestClient, int], su: psycopg.Connection, world: dict[str, Any]
) -> None:
    c, _ = member
    # The corners are 80 m apart. A distance of 60 m gives no cluster.
    assert query(c, eps_m=60) == []
    assert len(query(c, eps_m=100)) == 1
    assert query(c, eps_m=100)[0]["properties"]["eps_m"] == 100
    assert query(c, region="boise") == [] and len(query(c, region="utah")) == 1
    # Without the brewery, 3 places stay. A minimum of 4 then gives no cluster.
    no_brewery = ["restaurant", "coffee"]
    assert query(c, categories=no_brewery, min_count=4) == []
    assert query(c, categories=no_brewery)[0]["properties"]["n_places"] == 3
    # 3 homes for about 31 acres fail the density test of 3 homes for each acre.
    assert query(c, res_mode="density", min_units_acre=3) == []
    assert len(query(c, res_mode="density", min_units_acre=0.05)) == 1
    # A closed place does not count. "Open and unknown" counts a place with no vote.
    pid = world["places"][0]
    su.execute("UPDATE core.place SET status_overture = NULL WHERE id = %s", (pid,))
    try:
        assert query(c, min_count=4) == []
        assert len(query(c, min_count=4, include_unknown=True)) == 1
    finally:
        su.execute("UPDATE core.place SET status_overture = 'open' WHERE id = %s", (pid,))
    assert su.execute("SELECT count(*) FROM core.amenity_cluster").fetchone() == (0,)


@pytest.mark.parametrize(
    "body", [{"min_count": 11}, {"categories": ["museum"]}, {"eps_m": 20}, {"name": "x"}, {"res_mode": "sum"}]
)
def test_live_query_refuses_a_bad_value(member: tuple[TestClient, int], body: dict[str, Any]) -> None:
    c, _ = member
    assert c.post("/api/clusters/query", json=body, headers=_csrf(c)).status_code == 422


def test_place_list_has_each_status_and_its_reason(
    member: tuple[TestClient, int], su: psycopg.Connection, world: dict[str, Any]
) -> None:
    c, uid = member
    ids = world["places"]
    su.execute(
        "UPDATE core.place SET status_user = 'closed', status_user_by = %s, status_user_at = now()"
        " WHERE id = %s",
        (f"user:{uid}", ids[1]),
    )
    hidden = add_place(
        su, SLC, 0, 0, name="Hidden place", hidden_at="2026-11-01T00:00:00Z", hidden_by="user:1"
    )
    try:
        r = c.post("/api/clusters/places", json={"place_ids": [*ids, hidden, 987654321]}, headers=_csrf(c))
        assert r.status_code == 200, r.text
        rows = {p["id"]: p for p in r.json()["places"]}
        assert sorted(rows) == sorted(ids)
        assert rows[ids[0]]["name"] == "Lehi restaurant 0" and rows[ids[0]]["category"] == "restaurant"
        assert (rows[ids[0]]["status"], rows[ids[0]]["reason"]) == ("open", "overture_open")
        assert (rows[ids[1]]["status"], rows[ids[1]]["reason"]) == ("closed", "person")
        assert all(isinstance(p["reason_text"], str) and "lat" in p and "lon" in p for p in rows.values())
    finally:
        su.execute(
            "UPDATE core.place SET status_user = NULL, status_user_by = NULL, status_user_at = NULL"
            " WHERE id = %s",
            (ids[1],),
        )
        su.execute("DELETE FROM core.place WHERE id = %s", (hidden,))
    too_many = {"place_ids": list(range(1, cv.MAX_PLACE_IDS + 2))}
    assert c.post("/api/clusters/places", json=too_many, headers=_csrf(c)).status_code == 422


# -------------------------------------------------------------------------------------- rule edits


def test_member_and_admin_save_change_and_delete_a_rule(
    member: tuple[TestClient, int],
    admin: tuple[TestClient, int],
    su: psycopg.Connection,
    world: dict[str, Any],
) -> None:
    c, uid = member
    r = c.post("/api/clusters/rules", json=RULE, headers=_csrf(c))
    assert r.status_code == 201, r.text
    rule = r.json()
    rid = rule["id"]
    assert (rule["name"], rule["intent"], rule["color"], rule["preset"]) == (
        "Night out",
        "avoid",
        "#B91C1C",
        False,
    )
    assert rule["params"]["min_count"] == 4 and rule["params"]["res_mode"] == "off"
    assert rule["stored"] is None
    row = su.execute(
        "SELECT created_by, min_count, intent FROM core.cluster_rule WHERE id = %s", (rid,)
    ).fetchone()
    assert row == (f"user:{uid}", 4, "avoid")
    audit = su.execute(
        "SELECT a.actor, a.channel, a.action, a.change_set_id IS NOT NULL FROM ops.audit_log a"
        " WHERE a.table_name = 'core.cluster_rule' AND a.row_id = %s",
        (str(rid),),
    ).fetchall()
    assert audit == [(f"user:{uid}", "ui", "insert", True)]
    # The name is unique. The case does not matter.
    dup = c.post("/api/clusters/rules", json={**RULE, "name": "night OUT"}, headers=_csrf(c))
    assert dup.status_code == 409
    assert (
        c.post("/api/clusters/rules", json={**RULE, "name": "Your rule"}, headers=_csrf(c)).status_code == 409
    )

    # The stored clusters show after the recompute job.
    recompute(world, rid)
    listed = {x["id"]: x for x in c.get("/api/clusters/controls").json()["rules"]}
    assert listed[rid]["stored"]["n_clusters"] == 1 and listed[rid]["stored"]["stale"] is False

    # The admin changes the rule of the member.
    a, aid = admin
    changed = {**RULE, "name": "Night out 2", "min_count": 3, "eps_m": 200}
    r = a.put(f"/api/clusters/rules/{rid}", json=changed, headers=_csrf(a))
    assert r.status_code == 200, r.text
    assert r.json()["params"]["eps_m"] == 200 and r.json()["name"] == "Night out 2"
    assert r.json()["stored"]["stale"] is True
    fields = su.execute(
        "SELECT field FROM ops.audit_log WHERE table_name = 'core.cluster_rule' AND row_id = %s"
        " AND action = 'update' AND actor = %s ORDER BY field",
        (str(rid), f"user:{aid}"),
    ).fetchall()
    assert [f[0] for f in fields] == ["eps_m", "min_count", "name"]
    # The same values again write no audit row.
    assert a.put(f"/api/clusters/rules/{rid}", json=changed, headers=_csrf(a)).status_code == 200
    n = su.execute(
        "SELECT count(*) FROM ops.audit_log WHERE table_name = 'core.cluster_rule' AND row_id = %s",
        (str(rid),),
    ).fetchone()
    assert n == (4,)
    assert a.put("/api/clusters/rules/987654", json=changed, headers=_csrf(a)).status_code == 404

    # A delete removes the rule and its stored clusters.
    assert su.execute("SELECT count(*) FROM core.amenity_cluster WHERE rule_id = %s", (rid,)).fetchone() == (
        1,
    )
    assert c.delete(f"/api/clusters/rules/{rid}", headers=_csrf(c)).status_code == 204
    assert su.execute("SELECT count(*) FROM core.cluster_rule WHERE id = %s", (rid,)).fetchone() == (0,)
    assert su.execute("SELECT count(*) FROM core.amenity_cluster WHERE rule_id = %s", (rid,)).fetchone() == (
        0,
    )
    assert c.delete(f"/api/clusters/rules/{rid}", headers=_csrf(c)).status_code == 404


def test_preset_rule_keeps_its_name_and_cannot_be_deleted(
    member: tuple[TestClient, int], su: psycopg.Connection
) -> None:
    c, _ = member
    rules = c.get("/api/clusters/controls").json()["rules"]
    suggested = rules[1]
    body = {**suggested["params"], "name": "Suggested", "intent": "live_near", "color": suggested["color"]}
    assert c.delete(f"/api/clusters/rules/{suggested['id']}", headers=_csrf(c)).status_code == 409
    assert (
        c.put(
            f"/api/clusters/rules/{suggested['id']}", json={**body, "name": "Mine"}, headers=_csrf(c)
        ).status_code
        == 409
    )
    # Test T-C1 sets the homes-per-acre value of "Suggested". A person can change the value.
    r = c.put(f"/api/clusters/rules/{suggested['id']}", json={**body, "min_units_acre": 5}, headers=_csrf(c))
    assert r.status_code == 200 and r.json()["params"]["min_units_acre"] == 5 and r.json()["preset"] is True
    su.execute("UPDATE core.cluster_rule SET min_units_acre = 3 WHERE id = %s", (suggested["id"],))


def test_agent_role_cannot_change_a_rule(world: dict[str, Any], su: psycopg.Connection) -> None:
    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(world["dsn"], autocommit=True) as conn:
            with pytest.raises(cv.RuleForbidden):
                await cv.create_rule(conn, cv.RuleIn(**RULE), user_id=1, role="agent")

    asyncio.run(run())
    assert su.execute("SELECT count(*) FROM core.cluster_rule WHERE name = 'Night out'").fetchone() == (0,)


def test_rule_count_has_a_limit(member: tuple[TestClient, int], su: psycopg.Connection) -> None:
    c, _ = member
    have = su.execute("SELECT count(*) FROM core.cluster_rule").fetchone()
    assert have is not None
    ids = [add_rule(su, f"Fill {i}", created_by="test:ai-11b") for i in range(cv.MAX_RULES - have[0])]
    try:
        r = c.post("/api/clusters/rules", json=RULE, headers=_csrf(c))
        assert r.status_code == 409 and str(cv.MAX_RULES) in r.json()["detail"]
    finally:
        su.execute("DELETE FROM core.cluster_rule WHERE id = ANY(%s)", (ids,))


# ---------------------------------------------------------------------- listing card and the filter


@pytest.fixture
def stored_rules(world: dict[str, Any], su: psycopg.Connection) -> Iterator[dict[str, int]]:
    """Store the clusters of "Your rule" and of one avoid rule."""
    row = su.execute("SELECT id FROM core.cluster_rule WHERE name = 'Your rule'").fetchone()
    assert row is not None
    avoid = add_rule(su, "Loud", intent="avoid", color="#B91C1C", res_mode="off", created_by="test:ai-11b")
    recompute(world, row[0])
    recompute(world, avoid)
    try:
        yield {"yours": row[0], "avoid": avoid}
    finally:
        su.execute("DELETE FROM core.cluster_rule WHERE id = %s", (avoid,))
        su.execute("DELETE FROM core.amenity_cluster")
        su.execute("DELETE FROM core.cluster_rule_state")


def test_listing_card_lines(
    member: tuple[TestClient, int], world: dict[str, Any], stored_rules: dict[str, int]
) -> None:
    c, _ = member
    ids = world["listings"]
    lines = c.get(f"/api/listings/{ids['inside']}/clusters").json()["clusters"]
    assert [(x["rule_name"], x["intent"], x["inside"], x["distance_m"]) for x in lines] == [
        ("Your rule", "live_near", True, 0),
        ("Loud", "avoid", True, 0),
    ]
    assert lines[0]["n_places"] == 4 and lines[0]["color"] == "#2E7D32" and lines[0]["cluster_id"]
    near = c.get(f"/api/listings/{ids['near']}/clusters").json()["clusters"]
    assert [(x["rule_name"], x["inside"]) for x in near] == [("Your rule", False), ("Loud", False)]
    assert all(abs(x["distance_m"] - 320) <= 2 for x in near)
    # More than 800 m: no line. "Suggested" has no stored cluster: no line.
    assert c.get(f"/api/listings/{ids['far']}/clusters").json()["clusters"] == []
    assert c.get("/api/listings/987654321/clusters").status_code == 404


def test_listing_distances_for_the_filter(
    member: tuple[TestClient, int], world: dict[str, Any], stored_rules: dict[str, int]
) -> None:
    c, _ = member
    ids = world["listings"]
    r = c.get("/api/clusters/listing-distances")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["max_m"] == 800
    for intent in ("live_near", "avoid"):
        got = data[intent]
        assert got[str(ids["inside"])] == 0
        assert abs(got[str(ids["near"])] - 320) <= 2
        assert str(ids["far"]) not in got


def test_saved_search_filter_by_cluster(
    su: psycopg.Connection, world: dict[str, Any], stored_rules: dict[str, int]
) -> None:
    ids = world["listings"]

    def match(**fields: Any) -> set[int]:
        text, params = where_sql(ListingFilters(include_out_of_band=True, **fields))
        rows = su.execute(f"SELECT l.id FROM core.listing l WHERE {text}", params).fetchall()  # type: ignore[arg-type]
        return {r[0] for r in rows}

    everything = set(ids.values())
    assert match() == everything
    assert match(near_live_m=0) == {ids["inside"]}
    assert match(near_live_m=400) == {ids["inside"], ids["near"]}
    assert match(near_live_m=200) == {ids["inside"]}
    assert match(not_near_avoid_m=0) == {ids["near"], ids["far"]}
    assert match(not_near_avoid_m=400) == {ids["far"]}
    assert match(near_live_m=400, not_near_avoid_m=0) == {ids["near"]}


# --------------------------------------------------------------------------- location (MCP read tool)


def test_cluster_rows_with_a_location(world: dict[str, Any]) -> None:
    async def run() -> None:
        async with await psycopg.AsyncConnection.connect(world["dsn"], autocommit=True) as conn:
            near = await cv.cluster_rows(conn, cl.YOUR_RULE, point=(LEHI[1], LEHI[0], 500))
            assert len(near) == 1 and near[0]["distance_m"] == 0
            off = await cv.cluster_rows(conn, cl.YOUR_RULE, point=(LEHI[1] + 0.02, LEHI[0], 5000))
            assert len(off) == 1 and 1900 < off[0]["distance_m"] < 2300
            assert await cv.cluster_rows(conn, cl.YOUR_RULE, point=(LEHI[1] + 0.02, LEHI[0], 500)) == []
            cur = await conn.execute("SELECT id FROM core.area WHERE slug = 'ut-rule-lehi'")
            lehi = await cur.fetchone()
            cur = await conn.execute("SELECT id FROM core.area WHERE slug = 'id-rule-ada-county'")
            ada = await cur.fetchone()
            assert lehi and ada
            assert len(await cv.cluster_rows(conn, cl.YOUR_RULE, area_id=lehi[0])) == 1
            assert await cv.cluster_rows(conn, cl.YOUR_RULE, area_id=ada[0]) == []

    asyncio.run(run())
