"""OPT-SNAP tests of the /mcp tool get_map_snapshot against a real database (set SCOUT_TEST_PG_URL).

The module makes its own database with the MCP-02 test rows. Each test calls /mcp over HTTP with a
Bearer token, as an AI client does. The basemap is a small test archive in a temporary tiles folder.
No test sends a request.

Checks:
- The migration sets optional.map_snapshots to false.
- With the switch off, /mcp does not list the tool and refuses a call (403, status forbidden).
- Only the JSON value true turns the tool on.
- With the switch on, the result holds JSON text and one PNG image with a numbered marker for each record.
- A hidden record and an unknown record get no marker.
- The result names no portal host. The image comes from vector data only (a raster archive is refused).
- Each call writes one ops.mcp_call row.
"""

from __future__ import annotations

import base64
import io
import json
import os
import secrets
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.types.json import Jsonb

from scout.api.app import create_app
from scout.api.config import Settings, load_settings
from scout.core.snapshot import render
from scout.egress.deny import PORTAL_IMAGE_DOMAINS
from scout.mcp.tools import map_snapshot
from scout.web import tiles
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env
from tests.app.test_mcp00_oauth_db import CLAUDE_ID, CLAUDE_REDIRECT, auth_params, mcp_call, new_verifier
from tests.app.test_mcp02_tools_db import (
    CENTER,
    PHOTO,
    PORTAL_PAGE,
    SEED_SQL,
    audit_count,
    call_raw,
    last_audit,
    listing_id,
    token_for,
)
from tests.core import snap_fixture as fx

TOOL = map_snapshot.TOOL
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(scope="module")
def world() -> Iterator[dict]:
    """Make a new database with all migrations. The switch value is read before the test rows load."""
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "optsnap_" + secrets.token_hex(4)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    params = conninfo_to_dict(url)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    try:
        apply_migrations(dsn)
        with psycopg.connect(dsn, autocommit=True) as conn:
            installed = conn.execute(
                "SELECT value, updated_by FROM ops.setting WHERE key = %s", (map_snapshot.SETTING_KEY,)
            ).fetchone()
            for role in ("scout_app", "scout_explorer", "scout_readonly"):
                conn.execute(
                    sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(ROLE_PASSWORD)
                    )
                )
            with conn.transaction():
                psycopg.ClientCursor(conn).execute(
                    SEED_SQL,  # type: ignore[arg-type]
                    {"page": PORTAL_PAGE, "photo": PHOTO, "photo0": PHOTO.format(0)},
                )
        yield {
            "dsn": dsn,
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port"),
            "name": name,
            "installed": installed,
        }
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
        assert c.get("/authorize", params=auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())).status_code
        yield c


@pytest.fixture(scope="module")
def mia(client: TestClient, db, settings) -> str:
    return token_for(db, settings, "mia")


@pytest.fixture
def basemap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the sample archive in a temporary tiles folder."""
    monkeypatch.setenv(tiles.TILES_DIR_ENV, str(tmp_path))
    return fx.write_sample(tmp_path, map_snapshot.BASEMAP_FILE)


def set_switch(db: psycopg.Connection, value: object) -> None:
    db.execute(
        "UPDATE ops.setting SET value = %s, updated_by = 'test' WHERE key = %s",
        (Jsonb(value), map_snapshot.SETTING_KEY),
    )


@pytest.fixture
def switch_on(db: psycopg.Connection) -> Iterator[None]:
    set_switch(db, True)
    yield
    set_switch(db, False)


def tool_names(c: TestClient, token: str) -> dict[str, dict]:
    r = mcp_call(c, token, "tools/list")
    assert r.status_code == 200, r.text
    return {t["name"]: t for t in r.json()["result"]["tools"]}


def snapshot(c: TestClient, token: str, args: dict) -> tuple[dict, Image.Image, dict]:
    """Call the tool. Return the JSON part, the image and the raw result."""
    result = call_raw(c, token, TOOL, args)
    assert result.get("isError") is not True, result
    content = result["content"]
    assert [part["type"] for part in content] == ["text", "image"]
    assert content[1]["mimeType"] == "image/png"
    png = base64.b64decode(content[1]["data"], validate=True)
    assert png[:8] == PNG_MAGIC
    image = Image.open(io.BytesIO(png))
    assert image.format == "PNG"
    return json.loads(content[0]["text"]), image.convert("RGB"), result


def error_text(c: TestClient, token: str, args: dict) -> str:
    result = call_raw(c, token, TOOL, args)
    assert result.get("isError") is True, result
    assert all(part["type"] == "text" for part in result["content"])
    return result["content"][0]["text"]


def near(color: tuple, expected: tuple, tolerance: int = 40) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(color, expected, strict=True))


POINT = {"lat": CENTER[0], "lon": CENTER[1], "radius_m": 1500}


# Switch -----------------------------------------------------------------------------------------------


def test_migration_installs_the_switch_off(world: dict) -> None:
    assert world["installed"] == (False, "migration:opt-snap")


def test_tool_is_hidden_and_refused_when_the_switch_is_off(client, mia, db, basemap) -> None:
    assert TOOL not in tool_names(client, mia)
    # The other tools stay.
    assert "get_overview" in tool_names(client, mia)
    before = audit_count(db)
    r = mcp_call(client, mia, "tools/call", {"name": TOOL, "arguments": {"location": POINT}}, rid=9)
    assert r.status_code == 403
    assert "image" not in r.text
    assert audit_count(db) == before + 1
    assert last_audit(db)[:3] == (TOOL, "forbidden", "tool_hidden")


@pytest.mark.parametrize("value", ["true", 1, "on", {"enabled": True}, None, [True]])
def test_only_the_json_value_true_turns_the_tool_on(client, mia, db, basemap, value) -> None:
    set_switch(db, value)
    try:
        assert TOOL not in tool_names(client, mia)
        r = mcp_call(client, mia, "tools/call", {"name": TOOL, "arguments": {"location": POINT}}, rid=9)
        assert r.status_code == 403
    finally:
        set_switch(db, False)


def test_a_missing_setting_row_means_off(client, mia, db, basemap) -> None:
    db.execute("DELETE FROM ops.setting WHERE key = %s", (map_snapshot.SETTING_KEY,))
    try:
        assert TOOL not in tool_names(client, mia)
    finally:
        db.execute(
            "INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, 'false'::jsonb, 'test')",
            (map_snapshot.SETTING_KEY,),
        )


def test_tool_is_listed_when_the_switch_is_on(client, mia, switch_on) -> None:
    tool = tool_names(client, mia)[TOOL]
    assert tool["annotations"]["readOnlyHint"] is True
    assert tool["annotations"]["openWorldHint"] is False
    schema = json.dumps(tool["inputSchema"])
    # Some AI clients do not follow $ref in a tool schema.
    assert "$ref" not in schema and "$defs" not in schema
    assert set(tool["inputSchema"]["properties"]) == {"location", "records", "size"}


# Result -----------------------------------------------------------------------------------------------


def test_snapshot_with_records(client, mia, db, basemap, switch_on) -> None:
    a = listing_id(db, "1 Center St")
    b = listing_id(db, "2 North St")
    far = listing_id(db, "4 Away Rd")
    hidden = listing_id(db, "6 Hidden St")
    coffee = db.execute("SELECT id FROM core.place WHERE name = 'Center Coffee'").fetchone()[0]
    market = db.execute("SELECT id FROM core.event WHERE title = 'Future Market'").fetchone()[0]
    before = audit_count(db)
    data, image, raw = snapshot(
        client,
        mia,
        {
            "location": POINT,
            "records": [
                {"type": "listing", "id": a},
                {"type": "listing", "id": b},
                {"type": "listing", "id": hidden},
                {"type": "listing", "id": far},
                {"type": "listing", "id": 999_999_999},
                {"type": "place", "id": coffee},
                {"type": "event", "id": market},
                {"type": "listing", "id": a},
            ],
        },
    )
    assert image.size == (640, 480)
    snap = data["snapshot"]
    assert (snap["width"], snap["height"]) == (640, 480)
    assert snap["center"] == {"lat": CENTER[0], "lon": CENTER[1]}
    assert snap["bounds"]["west"] < CENTER[1] < snap["bounds"]["east"]
    assert snap["map_url"].startswith(f"{ORIGIN}/map?c=40.70000,-111.90000,")
    assert "OpenStreetMap" in snap["attribution"]
    markers = data["markers"]
    assert [(m["number"], m["type"], m["id"]) for m in markers] == [
        (1, "listing", a),
        (2, "listing", b),
        (3, "listing", far),
        (4, "place", coffee),
        (5, "event", market),
    ]
    assert markers[0]["label"] == "1 Center St"
    assert markers[0]["scout_url"] == f"{ORIGIN}/l/{a}"
    assert markers[3]["scout_url"] == f"{ORIGIN}/p/{coffee}"
    assert markers[4]["scout_url"] == f"{ORIGIN}/e/{market}"
    assert [m["in_view"] for m in markers] == [True, True, False, True, True]
    # A hidden record and an unknown record look the same to the AI client.
    assert data["not_found"] == [
        {"type": "listing", "id": hidden, "reason": "Scout has no such record."},
        {"type": "listing", "id": 999_999_999, "reason": "Scout has no such record."},
    ]
    # Listing A is at the center. Its marker has the listing color.
    ring = image.getpixel((320 - render.MARKER_RADIUS + 4, 240))
    assert near(ring, render.MARKER_COLORS["listing"]), ring
    # The result names no portal host and holds no photo.
    text = json.dumps(raw).lower()
    for host in (*PORTAL_IMAGE_DOMAINS, "redfin", "zillow", "photo"):
        assert host not in text, host
    assert audit_count(db) == before + 1
    assert last_audit(db)[:4] == (TOOL, "ok", None, 1)


def test_snapshot_draws_the_basemap(client, mia, basemap, switch_on) -> None:
    # The sample archive holds tiles around Salt Lake City (snap_fixture.CENTER).
    data, image, _ = snapshot(
        client,
        mia,
        {"location": {"lat": fx.CENTER[0], "lon": fx.CENTER[1], "radius_m": 800}, "size": "small"},
    )
    assert image.size == (480, 360)
    assert data["markers"] == [] and data["not_found"] == []
    colors = {image.getpixel((x, y)) for x in range(10, 470, 20) for y in range(10, 330, 20)}
    assert any(near(c, render.LAND, 12) for c in colors)
    # Boise is outside the sample archive. The image has no map data there.
    _, plain, _ = snapshot(client, mia, {"location": {"lat": 43.6, "lon": -116.2}, "size": "small"})
    assert near(plain.getpixel((20, 20)), render.NO_DATA, 12)


def test_snapshot_of_records_only_fits_the_records(client, mia, db, basemap, switch_on) -> None:
    a = listing_id(db, "1 Center St")
    c = listing_id(db, "3 Far North St")
    data, image, _ = snapshot(
        client,
        mia,
        {"records": [{"type": "listing", "id": a}, {"type": "listing", "id": c}], "size": "large"},
    )
    assert image.size == (800, 600)
    assert data["location"] is None
    assert [m["in_view"] for m in data["markers"]] == [True, True]
    box = data["snapshot"]["bounds"]
    assert box["south"] < 40.700 and box["north"] > 40.745


def test_snapshot_of_an_area(client, mia, basemap, switch_on) -> None:
    data, _, _ = snapshot(client, mia, {"location": {"area": "Testville"}})
    box = data["snapshot"]["bounds"]
    assert box["west"] <= -111.95 and box["east"] >= -111.85
    assert box["south"] <= 40.65 and box["north"] >= 40.76
    assert data["location"]["area_slug"] == "m2-town"


def test_an_unknown_argument_has_no_effect(client, mia, basemap, switch_on) -> None:
    # The MCP SDK ignores an argument that the tool does not have. The tool has no image argument.
    _, plain, _ = snapshot(client, mia, {"location": POINT, "size": "small"})
    _, other, _ = snapshot(
        client, mia, {"location": POINT, "size": "small", "image_url": "https://example.org/a.jpg"}
    )
    assert other.tobytes() == plain.tobytes()


# Refusals ---------------------------------------------------------------------------------------------


def test_call_with_no_location_and_no_record_is_refused(client, mia, db, basemap, switch_on) -> None:
    assert "location" in error_text(client, mia, {})
    assert last_audit(db)[:3] == (TOOL, "refused", "no_view")
    # Only records that Scout does not show: no view.
    hidden = listing_id(db, "6 Hidden St")
    error_text(client, mia, {"records": [{"type": "listing", "id": hidden}]})
    assert last_audit(db)[:3] == (TOOL, "refused", "no_view")


def test_bad_arguments_are_refused(client, mia, db, basemap, switch_on) -> None:
    for args in (
        {"records": [{"type": "listing", "id": i + 1} for i in range(31)]},
        {"records": [{"type": "area", "id": 1}]},
        {"records": [{"type": "listing", "id": 1, "photo": "https://example.org/a.jpg"}]},
        {"location": POINT, "size": "huge"},
    ):
        before = audit_count(db)
        result = call_raw(client, mia, TOOL, args)
        assert result.get("isError") is True, args
        assert audit_count(db) == before + 1
        assert last_audit(db)[:3] == (TOOL, "refused", "bad_arguments")


def test_missing_basemap_file_is_refused(client, mia, db, switch_on, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(tiles.TILES_DIR_ENV, str(tmp_path))
    text = error_text(client, mia, {"location": POINT})
    assert "basemap" in text and str(tmp_path) not in text
    assert last_audit(db)[:3] == (TOOL, "refused", "no_basemap")


def test_raster_archive_gives_no_image(client, mia, db, switch_on, tmp_path, monkeypatch) -> None:
    # A PMTiles file with PNG tiles. The reader refuses it, so no raster pixel reaches a snapshot.
    monkeypatch.setenv(tiles.TILES_DIR_ENV, str(tmp_path))
    fx.write_sample(tmp_path, map_snapshot.BASEMAP_FILE, tile_type=2)
    text = error_text(client, mia, {"location": POINT})
    assert str(tmp_path) not in text
    assert last_audit(db)[:3] == (TOOL, "error", "internal")


def test_busy_server_refuses_one_more_snapshot(client, mia, db, basemap, switch_on) -> None:
    held = [map_snapshot._slots.acquire(blocking=False) for _ in range(map_snapshot.MAX_PARALLEL)]
    try:
        assert all(held)
        assert "Try again" in error_text(client, mia, {"location": POINT})
        assert last_audit(db)[:3] == (TOOL, "refused", "busy")
    finally:
        for _ in held:
            map_snapshot._slots.release()
    # The slots are free again.
    snapshot(client, mia, {"location": POINT, "size": "small"})


def test_agent_endpoint_does_not_have_the_tool(switch_on) -> None:
    import asyncio

    from scout.mcp import agent_server

    names = {t.name for t in asyncio.run(agent_server.build_agent_server().list_tools())}
    assert TOOL not in names
