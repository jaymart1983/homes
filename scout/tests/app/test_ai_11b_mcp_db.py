"""AI-11b: the MCP read tool get_clusters against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The tests need the MCP server of phase 2 (work package MCP-02). They do not run on a branch without it.
After the merge with phase 2, scout/mcp/tools/read_tools.py must add clusters.TOOLS to its tool list.
Each test calls /mcp over HTTP with a Bearer token, as an AI client does.

Checks (PLAN.md section 13.5 row AI-11b and section 7.2):
- get_clusters is a read tool with readOnlyHint true, openWorldHint false, a title and a "Use when" text.
- It takes both location forms, a saved rule, a preset and single values.
- /mcp has no save_cluster_rule tool. A call writes no rule and no stored cluster.
- Each call writes one ops.mcp_call row.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

pytest.importorskip("scout.mcp.tools.base", reason="The MCP server of phase 2 is not on this branch.")

from fastapi.testclient import TestClient  # noqa: E402

from scout.api.app import create_app  # noqa: E402
from scout.api.config import Settings, load_settings  # noqa: E402
from scout.mcp.tools import clusters as tool  # noqa: E402
from scout.mcp.tools import read_tools  # noqa: E402
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env  # noqa: E402
from tests.app.test_mcp00_oauth_db import (  # noqa: E402
    CLAUDE_ID,
    CLAUDE_REDIRECT,
    auth_params,
    mcp_call,
    new_verifier,
)
from tests.app.test_mcp02_tools_db import audit_count, call, call_raw, last_audit, token_for  # noqa: E402

SEEDS = Path(__file__).resolve().parents[2] / "db" / "seeds"
LEHI = (-111.8493, 40.3877)

# 4 open places at the corners of an 80 m square in Lehi (block distance 150 m), and 3 homes.
SEED_SQL = """
INSERT INTO auth.app_user (username, display_name, role, pw_hash)
VALUES ('mia', 'Mia', 'member', 'x'), ('otto', 'Otto', 'admin', 'x');
INSERT INTO core.place (category, name, geom, source_id, created_by, updated_by, status_overture)
SELECT v.cat, v.name,
       ST_Transform(ST_Translate(ST_Transform(ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326), 5070),
                                 v.dx, v.dy), 4326)::geography,
       (SELECT id FROM core.source WHERE slug = 'overture'), 'test:ai-11b', 'test:ai-11b', 'open'
  FROM (VALUES ('restaurant', 'Lehi Grill', -40, -40), ('restaurant', 'Lehi Diner', 40, -40),
               ('coffee', 'Lehi Coffee', 40, 40), ('brewery', 'Lehi Brewing', -40, 40))
       AS v(cat, name, dx, dy);
INSERT INTO core.parcel_point (county_fips, apn_norm, is_res, units, geom_m, as_of, source_id)
SELECT '49035', 'T' || g, true, 1,
       ST_Translate(ST_Transform(ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326), 5070), g * 10, 0),
       DATE '2026-11-01', (SELECT id FROM core.source WHERE slug = 'slco-res-units')
  FROM generate_series(1, 3) g;
"""


@pytest.fixture(scope="module")
def world() -> Iterator[dict]:
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "ai11b_mcp_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            for role in ("scout_app", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            conn.execute((SEEDS / "areas.sql").read_text(encoding="utf-8"))  # type: ignore[arg-type]
            psycopg.ClientCursor(conn).execute(SEED_SQL, {"lon": LEHI[0], "lat": LEHI[1]})  # type: ignore[arg-type]
        yield {"dsn": dsn, "host": params.get("host", "127.0.0.1"), "port": params.get("port"), "name": name}
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def settings(world: dict) -> Settings:
    return load_settings(
        make_env(SCOUT_DB_HOST=world["host"], SCOUT_DB_PORT=str(world["port"]), SCOUT_DB_NAME=world["name"])
    )


@pytest.fixture(scope="module")
def db(world: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(world["dsn"], autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="module")
def client(settings: Settings, db: psycopg.Connection) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=ORIGIN) as c:
        # The Claude CIMD client row comes from the first /authorize request.
        assert c.get("/authorize", params=auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())).status_code
        yield c


@pytest.fixture(scope="module")
def mia(client: TestClient, db: psycopg.Connection, settings: Settings) -> str:
    return token_for(db, settings, "mia")


def test_get_clusters_works_for_member_and_admin(
    client: TestClient, mia: str, db: psycopg.Connection, settings: Settings
) -> None:
    # Acceptance check of AI-11b: get_clusters works for member and admin.
    otto = token_for(db, settings, "otto")
    for token in (mia, otto):
        out = call(client, token, "get_clusters")
        assert out["total"] == 1 and out["clusters"][0]["place_count"] == 4
        assert last_audit(db)[:2] == ("get_clusters", "ok")


def test_tool_list_has_get_clusters_and_no_rule_write_tool(client: TestClient, mia: str) -> None:
    assert "get_clusters" in read_tools.READ_TOOL_NAMES
    assert "save_cluster_rule" in read_tools.FORBIDDEN_TOOLS
    r = mcp_call(client, mia, "tools/list", {}, rid=3)
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    assert "save_cluster_rule" not in tools
    t = tools["get_clusters"]
    assert t["title"] == "Scout amenity clusters"
    assert t["annotations"]["readOnlyHint"] is True and t["annotations"]["openWorldHint"] is False
    assert t["description"].startswith("Use when:") and len(t["description"]) < 1500
    props = t["inputSchema"]["properties"]
    assert "location" in props and "rule_id" in props and "question" not in props
    # No $ref: some AI clients do not follow $ref in a tool schema.
    assert "$ref" not in str(t["inputSchema"])


def test_get_clusters_with_your_rule(client: TestClient, mia: str, db: psycopg.Connection) -> None:
    before = audit_count(db)
    out = call(client, mia, "get_clusters", {"include_places": True})
    assert audit_count(db) == before + 1
    assert last_audit(db)[:4] == ("get_clusters", "ok", None, 1)
    assert out["rule"]["preset"] == "your_rule" and out["rule"]["values"]["min_count"] == 3
    assert [r["name"] for r in out["saved_rules"][:2]] == ["Your rule", "Suggested"]
    assert out["total"] == 1 and out["count"] == 1 and out["next_cursor"] is None
    c = out["clusters"][0]
    assert c["place_count"] == 4 and c["rule_area"] == "Lehi" and c["block_distance_m"] == 150
    assert c["counts"] == {"restaurant": 2, "fast_food": 0, "coffee": 1, "wine": 0, "brewery": 1}
    assert c["homes_nearby"] == 3 and 0.05 < c["homes_per_acre"] < 0.2
    assert c["map_url"].startswith(ORIGIN + "/map?c=40.38")
    assert sorted(p["name"] for p in c["places"]) == [
        "Lehi Brewing",
        "Lehi Coffee",
        "Lehi Diner",
        "Lehi Grill",
    ]
    assert all(p["status"] == "open" and p["scout_url"].startswith(ORIGIN) for p in c["places"])
    assert c["places_more"] == 0
    # Without include_places the result has no place list.
    assert "places" not in call(client, mia, "get_clusters")["clusters"][0]


def test_get_clusters_location_rule_and_values(client: TestClient, mia: str, db: psycopg.Connection) -> None:
    near = call(client, mia, "get_clusters", {"location": {"lat": LEHI[1], "lon": LEHI[0], "radius_m": 500}})
    assert near["count"] == 1 and near["clusters"][0]["distance_m"] == 0
    far = call(
        client, mia, "get_clusters", {"location": {"lat": LEHI[1] + 0.02, "lon": LEHI[0], "radius_m": 500}}
    )
    assert far["count"] == 0
    assert call(client, mia, "get_clusters", {"location": {"area": "ut-rule-lehi"}})["count"] == 1
    assert call(client, mia, "get_clusters", {"location": {"area": "id-rule-ada-county"}})["count"] == 0
    assert call(client, mia, "get_clusters", {"region": "boise"})["count"] == 0
    # A single value replaces the value of the rule for this call only.
    small = call(client, mia, "get_clusters", {"distance_m": 60})
    assert small["count"] == 0 and small["rule"]["changed_for_this_call"] == ["eps_m"]
    # "Suggested" needs 3 homes for each acre. The fixture has about 0.1.
    suggested = call(client, mia, "get_clusters", {"preset": "suggested"})
    assert suggested["count"] == 0 and suggested["rule"]["values"]["res_mode"] == "density"
    assert call(client, mia, "get_clusters", {"preset": "suggested", "homes_mode": "off"})["count"] == 1
    rule_id = db.execute("SELECT id FROM core.cluster_rule WHERE name = 'Your rule'").fetchone()[0]
    saved = call(client, mia, "get_clusters", {"rule_id": rule_id})
    assert saved["count"] == 1 and saved["rule"]["rule_id"] == rule_id
    # An unknown rule id is refused. The message lists the saved rules.
    bad = call_raw(client, mia, "get_clusters", {"rule_id": 987654})
    assert bad["isError"] is True and "Your rule" in bad["content"][0]["text"]
    assert last_audit(db)[:3] == ("get_clusters", "refused", "unknown_rule")
    # A call writes no rule and no stored cluster.
    assert db.execute("SELECT count(*) FROM core.cluster_rule").fetchone() == (2,)
    assert db.execute("SELECT count(*) FROM core.amenity_cluster").fetchone() == (0,)


def test_get_clusters_refuses_bad_arguments(client: TestClient, mia: str) -> None:
    for args in ({"min_count": 11}, {"categories": ["bar"]}, {"distance_m": 20}, {"preset": "mine"}):
        assert call_raw(client, mia, "get_clusters", args)["isError"] is True
    assert tool.MAX_PLACES_PER_CLUSTER == 10
