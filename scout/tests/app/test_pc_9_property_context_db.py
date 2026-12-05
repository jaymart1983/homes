"""PC-9 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The module makes its own database with all migrations, the area seed, the city link seed and the PC-1 seed.

Covered checks (subsystem-property-context.md section 10, row PC-9, and PLAN.md section 13.5):
- The panel route gives the label "Insurance estimate (not a quote)", the range text of 6.6, the status,
  and separate flood and earthquake lines.
- A listing with no detail gives "Redfin estimate: not available".
- The MCP tool get_property_context returns the same values as the panel route.
- A tap sends 0 outbound requests (ledger test). It also writes no row and queues no job.
- The route needs a session. A hidden listing is not visible.

Each listing, quote and tax value is a test value.
"""

from __future__ import annotations

import asyncio
import json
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
from scout.mcp.tools import read_tools
from scout.records import insurance as ins
from scout.records import property_context as pcx
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env
from tests.app.test_aud01_db import Person, _person, _skip_without_db
from tests.app.test_mcp00_oauth_db import CLAUDE_ID, CLAUDE_REDIRECT, auth_params, mcp_call, new_verifier
from tests.app.test_mcp02_tools_db import audit_count, call, call_raw, last_audit, token_for

SEEDS = Path(__file__).resolve().parents[2] / "db" / "seeds"

SEED_SQL = """
INSERT INTO auth.app_user (username, display_name, role, pw_hash) VALUES ('mia', 'Mia', 'member', 'x');
INSERT INTO core.source (slug, name, kind) VALUES ('pc-9-test', 'PC-9 test listings', 'api');
-- Listing 1: Salt Lake City, with a detail, a parcel, hazards and tax history.
-- Listing 2: Boise, with no detail and no context. Listing 3: hidden. Listing 4: no estimate row.
INSERT INTO core.listing (address_line, city, state, postal_code, county, address_key, geom, status,
                          list_price, beds, baths, sqft, year_built, property_type, source_id,
                          created_by, updated_by, hidden_at, hidden_by)
SELECT g || ' Context St',
       CASE WHEN g = 2 THEN 'Boise' ELSE 'Salt Lake City' END,
       CASE WHEN g = 2 THEN 'ID' ELSE 'UT' END, '84111',
       CASE WHEN g = 2 THEN 'Ada' ELSE 'Salt Lake' END, g || ' context st',
       CASE WHEN g = 2 THEN ST_SetSRID(ST_MakePoint(-116.2023, 43.6150), 4326)::geography
            ELSE ST_SetSRID(ST_MakePoint(-111.8910 + g * 0.0001, 40.7608), 4326)::geography END,
       'active', 600000, 3, 2.0, 2558, 2000, 'single_family',
       (SELECT id FROM core.source WHERE slug = 'pc-9-test'), 'connector:pc-9-test', 'connector:pc-9-test',
       CASE WHEN g = 3 THEN now() END, CASE WHEN g = 3 THEN 'user:1' END
  FROM generate_series(1, 4) g;
INSERT INTO core.listing_detail
       (listing_id, insurance_estimate, parcel_apn, fetched_at, source_id, created_by, updated_by)
SELECT l.id, 1039, '15-13-428-019-0000', now(), l.source_id, 'connector:pc-9-test', 'connector:pc-9-test'
  FROM core.listing l WHERE l.address_key = '1 context st';
INSERT INTO core.parcel (county_fips, apn_raw, apn_norm, tax_year, market_value, taxable_value, tax_district,
                         tax_rate, year_built, building_sqft, fetched_at, source_id, created_by, updated_by)
SELECT '49035', '15-13-428-019-0000', '15134280190000', 2025, 351800, 193490, '13', 0.009611, 1925, 1432,
       now(), id, 'test:pc-9', 'test:pc-9'
  FROM core.source WHERE slug = 'pc-9-test';
INSERT INTO core.listing_context (listing_id, parcel_id, parcel_match, flood_zone, flood_sfha, wui_flag,
                                  liquefaction_class, fault_rupture_zone, fault_distance_m, trax_station_m,
                                  hazards_at)
SELECT l.id, (SELECT max(id) FROM core.parcel), 'apn', 'AE', true, false, 'H', false, 812.4, 430.2, now()
  FROM core.listing l WHERE l.address_key = '1 context st';
INSERT INTO core.tax_history (listing_id, roll_year, taxes_due, source_id, created_by, updated_by)
SELECT l.id, 2025, 1804.11, l.source_id, 'test:pc-9', 'test:pc-9'
  FROM core.listing l WHERE l.address_key = '1 context st';
"""


def _arun(dsn: str, fn: Any) -> Any:
    async def main() -> Any:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            return await fn(conn)

    return asyncio.run(main())


@pytest.fixture(scope="module")
def world() -> Iterator[dict[str, Any]]:
    url = _skip_without_db()
    name = "pc9_" + secrets.token_hex(4)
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
            for seed in ("areas.sql", "city_links.sql", "property_context.sql"):
                conn.execute((SEEDS / seed).read_text(encoding="utf-8"))  # type: ignore[arg-type]
            conn.execute(SEED_SQL)  # type: ignore[arg-type]
            ids = dict(conn.execute("SELECT address_key, id FROM core.listing").fetchall())
        listing = {n: int(ids[f"{n} context st"]) for n in range(1, 5)}
        # The daily job insurance.estimate writes the rows. Listing 4 has no row.
        _arun(dsn, lambda conn: ins.compute_estimates(conn, [listing[1], listing[2], listing[3]]))
        yield {
            "dsn": dsn,
            "host": params.get("host", "127.0.0.1"),
            "port": params.get("port", "5432"),
            "name": name,
            "listing": listing,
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
def su(world: dict) -> Iterator[psycopg.Connection]:
    with psycopg.connect(world["dsn"], autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="module")
def wife(settings: Settings, world: dict) -> Iterator[Person]:
    yield from _person(settings, world["dsn"], "member")


@pytest.fixture(scope="module")
def client(settings: Settings, su: psycopg.Connection) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=ORIGIN) as c:
        # The Claude CIMD client row comes from the first /authorize request.
        assert c.get("/authorize", params=auth_params(CLAUDE_ID, CLAUDE_REDIRECT, new_verifier())).status_code
        yield c


@pytest.fixture(scope="module")
def mia(client: TestClient, su: psycopg.Connection, settings: Settings) -> str:
    return token_for(su, settings, "mia")


@pytest.fixture
def clean(su: psycopg.Connection) -> Iterator[None]:
    """Remove the quotes and the calibration after a test that adds them."""
    yield
    su.execute("DELETE FROM core.insurance_quote")
    su.execute("DELETE FROM ops.setting WHERE key = 'insurance.calibration'")
    su.execute("UPDATE core.insurance_estimate SET calibrated = false, k_area = NULL")


def path(listing_id: int) -> str:
    return f"/api/listings/{listing_id}/property-context"


def one(su: psycopg.Connection, query: str) -> Any:
    row = su.execute(query).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return row[0]


COUNTS = (
    "SELECT count(*) FROM jobs.request_log",
    "SELECT count(*) FROM jobs.procrastinate_jobs",
    "SELECT count(*) FROM jobs.run",
    "SELECT count(*) FROM raw.record",
    "SELECT count(*) FROM core.insurance_estimate",
    "SELECT count(*) FROM core.listing_context",
)


def counts(su: psycopg.Connection) -> list[int]:
    return [int(one(su, q)) for q in COUNTS]


# Panel route -------------------------------------------------------------------------------------------


def test_panel_has_the_label_the_range_text_the_status_and_separate_lines(
    world: dict, wife: Person, su: psycopg.Connection
) -> None:
    lid = world["listing"][1]
    r = wife.get(path(lid))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["listing_id"] == lid and data["has_detail"] is True
    insurance = data["insurance"]
    assert insurance["title"] == "Insurance estimate (not a quote)"
    low, mid, high = su.execute(
        "SELECT ho3_low, ho3_mid, ho3_high FROM core.insurance_estimate WHERE listing_id = %s", (lid,)
    ).fetchone()  # type: ignore[misc]
    model = insurance["model"]
    assert (model["low"], model["mid"], model["high"]) == (low, mid, high)
    # 2,558 sq ft x 175.92 USD = 450,003 USD: the Utah frame row of the check table, roof age unknown.
    assert abs(low - 956) <= 1 and abs(mid - 1410) <= 1 and abs(high - 3050) <= 1
    assert model["range_text"] == (
        "About 960 to 3,050 USD each year (estimate). "
        "Half of the carriers in a 2025 Utah state sample priced a similar house in this range. "
        "Accuracy for this house is not known until calibration."
    )
    assert model["mid_text"] == (
        f"Median carrier price, 2025 Taylorsville sample, scaled: {mid:,} USD (estimate)."
    )
    assert insurance["status"] == "Not calibrated"
    assert insurance["redfin"]["text"] == "Redfin estimate: 1,039 USD (method not published)"
    flood, quake = insurance["flood"], insurance["earthquake"]
    assert flood["text"] == "Flood: not included in home insurance"
    assert flood["required_text"] == "Required by lender (zone AE)"
    assert (flood["low"], flood["mid"], flood["high"], flood["source"]) == (540, 723, 957, "openfema")
    assert quake["text"] == (
        "Earthquake: not included. Quote required. Liquefaction class: H. Fault rupture zone: no."
    )
    detail = insurance["detail"]
    assert [f["key"] for f in detail["factors"]] == ["roof_unknown"]
    urls = [s["url"] for s in detail["sources"] if s["key"] != "hazards"]
    assert len(urls) == 4 and all(u and u.startswith("https://") for u in urls)
    assert len(detail["assumptions"]) == 5


def test_panel_has_the_tax_lines_the_hazards_the_parcel_and_the_permit_link(
    world: dict, wife: Person
) -> None:
    data = wife.get(path(world["listing"][1])).json()
    tax = data["tax"]
    assert tax["current_owner"]["text"] == "Tax paid by the current owner, 2025: 1,804 USD"
    # Design section 5.4: 351,800 x 0.55 x 0.009611 = 1,860 USD.
    assert tax["new_owner"]["text"] == "Estimated tax for you (estimate): 1,860 USD"
    assert tax["new_owner"]["rate_source"] == "parcel_layer"
    assert tax["treasurer"]["name"] == "Salt Lake County Treasurer"
    assert data["hazards"]["flood_zone"] == "AE" and data["hazards"]["liquefaction_class"] == "H"
    assert data["hazards"]["wildfire_boundary"] is False and data["hazards"]["fault_distance_m"] == 812
    assert data["transit"] == {"trax_station_m": 430, "frontrunner_station_m": None}
    assert data["parcel"]["apn"] == "15-13-428-019-0000" and data["parcel"]["match"] == "apn"
    assert data["parcel"]["market_value"] == 351800
    portals = [p for p in data["permit_links"] if p["kind"] == "permit_portal"]
    assert portals and portals[0]["area_name"] == "Salt Lake City"
    assert portals[0]["url"].startswith("https://")


def test_listing_with_no_detail_shows_redfin_not_available(world: dict, wife: Person) -> None:
    data = wife.get(path(world["listing"][2])).json()
    assert data["has_detail"] is False
    insurance = data["insurance"]
    assert insurance["title"] == "Insurance estimate (not a quote)"
    assert insurance["redfin"] == {"amount": None, "text": "Redfin estimate: not available", "role": "second"}
    assert insurance["state"] == "ok"
    assert insurance["model"]["mid_text"].startswith("State average (2023, trend-adjusted): ")
    assert insurance["earthquake"]["text"].startswith("Earthquake: not included. Quote required.")
    assert insurance["flood"]["text"] == "Flood: not included in home insurance"
    assert "Idaho: T = 1.15 is an unsourced estimate." in insurance["detail"]["notes"]
    assert data["tax"]["current_owner"]["text"] == "Tax history: not available"
    assert data["tax"]["new_owner"]["text"] == "Estimated tax for you (estimate): not available"
    assert data["hazards"] is None and data["parcel"]["apn"] is None


def test_listing_with_no_estimate_row(world: dict, wife: Person) -> None:
    insurance = wife.get(path(world["listing"][4])).json()["insurance"]
    assert insurance["state"] == "not_calculated" and insurance["model"] is None
    assert insurance["headline"] == "Insurance: no estimate available"
    assert insurance["redfin"]["text"] == "Redfin estimate: not available"
    assert insurance["flood"]["text"] == "Flood: not included in home insurance"
    assert insurance["earthquake"]["text"] == "Earthquake: not included. Quote required."


def test_route_needs_a_session_and_hides_a_hidden_listing(
    world: dict, wife: Person, settings: Settings
) -> None:
    with TestClient(create_app(settings), base_url=ORIGIN) as anonymous:
        assert anonymous.get(path(world["listing"][1])).status_code == 401
    assert wife.get(path(world["listing"][3])).status_code == 404
    assert wife.get(path(987654321)).status_code == 404
    assert wife.get("/api/listings/0/property-context").status_code == 422


def test_stored_rule_and_quotes_change_the_view(
    world: dict, wife: Person, su: psycopg.Connection, clean: None
) -> None:
    lid = world["listing"][1]
    area = {"state": "calibrated", "quotes": 3, "last_quote_on": "2026-12-04", "rule": 2, "k_area": 1.08}
    areas = {"49035": area}
    su.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES ('insurance.calibration', %s, 'test:pc-9')",
        (json.dumps({"areas": areas}),),
    )
    su.execute(
        """INSERT INTO core.insurance_quote (listing_id, carrier, quoted_on, line, dwelling_limit, deductible,
                                             premium, note, created_by, updated_by)
           VALUES (%s, 'Test Mutual', DATE '2026-12-04', 'ho3', 480000, 1000, 1512.50, 'private note',
                   'user:1', 'user:1')""",
        (lid,),
    )
    # The job insurance.estimate did not run after the calibration. Thus no rule applies.
    pending = wife.get(path(lid)).json()["insurance"]
    assert pending["status"] == "Calibrated with 3 quotes, 2026-12. Recalculation pending"
    assert pending["recalculation_pending"] is True and pending["primary"] == "model"
    # The job writes the factor of the area to each row.
    su.execute("UPDATE core.insurance_estimate SET calibrated = true, k_area = 1.08")
    insurance = wife.get(path(lid)).json()["insurance"]
    assert insurance["status"] == "Calibrated with 3 quotes, 2026-12"
    assert insurance["recalculation_pending"] is False
    # Rule 2 of section 6.5: the Redfin value is the primary value. The model range is the second value.
    assert insurance["primary"] == "redfin" and insurance["redfin"]["role"] == "primary"
    assert insurance["model"]["role"] == "second"
    assert insurance["headline"] == "Redfin estimate: 1,039 USD (method not published)"
    quote = insurance["quotes"][0]
    assert quote["carrier"] == "Test Mutual" and quote["premium"] == 1512.5
    assert quote["dwelling_limit"] == 480000
    assert insurance["quote_count"] == 1
    # The note of a quote stays in the explorer.
    assert "note" not in quote and "private note" not in json.dumps(insurance)
    # A listing of the same area with no detail shows the model as the second value.
    other = wife.get(path(world["listing"][4])).json()["insurance"]
    assert other["status"] == "Calibrated with 3 quotes, 2026-12"


# Ledger test -------------------------------------------------------------------------------------------


def test_a_tap_sends_0_outbound_requests_and_writes_no_row(
    world: dict, wife: Person, su: psycopg.Connection
) -> None:
    before = counts(su)
    for n in (1, 2, 4):
        assert wife.get(path(world["listing"][n])).status_code == 200
    # Ledger test: jobs.request_log has no new row. No job, run, raw record or estimate row is new.
    assert counts(su) == before


# MCP tool ----------------------------------------------------------------------------------------------


def test_tool_list_has_get_property_context_as_a_read_tool(client: TestClient, mia: str) -> None:
    assert "get_property_context" in read_tools.READ_TOOL_NAMES
    r = mcp_call(client, mia, "tools/list", {}, rid=3)
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    t = tools["get_property_context"]
    assert t["annotations"]["readOnlyHint"] is True and t["annotations"]["openWorldHint"] is False
    assert t["description"].startswith("Use when:") and len(t["description"]) < 1500
    assert "not a quote" in t["description"]
    assert set(t["inputSchema"]["properties"]) == {"listing_id", "location"}
    assert "$ref" not in str(t["inputSchema"])


@pytest.mark.parametrize("n", [1, 2, 4])
def test_mcp_tool_returns_the_same_values_as_the_panel(
    n: int, world: dict, wife: Person, client: TestClient, mia: str
) -> None:
    lid = world["listing"][n]
    panel = wife.get(path(lid)).json()
    out = call(client, mia, "get_property_context", {"listing_id": lid})
    # The tool gives the number of quotes only. Each other value is the value of the panel.
    assert "quotes" not in out["property_context"]["insurance"]
    panel["insurance"].pop("quotes")
    assert out["property_context"] == panel
    assert out["property_context"]["insurance"]["title"] == pcx.TITLE
    assert out["listing"]["scout_url"].startswith(ORIGIN) and out["listing"]["listing_id"] == lid
    assert "not a quote" in out["how_to_use"]


def test_mcp_tool_does_not_return_the_quotes_of_the_couple(
    world: dict, wife: Person, client: TestClient, mia: str, su: psycopg.Connection, clean: None
) -> None:
    lid = world["listing"][1]
    su.execute(
        """INSERT INTO core.insurance_quote (listing_id, carrier, quoted_on, line, dwelling_limit, deductible,
                                             premium, note, created_by, updated_by)
           VALUES (%s, 'Test Mutual', DATE '2026-12-04', 'ho3', 481234, 1000, 1512.50, 'private note',
                   'user:1', 'user:1')""",
        (lid,),
    )
    assert wife.get(path(lid)).json()["insurance"]["quotes"][0]["carrier"] == "Test Mutual"
    out = call(client, mia, "get_property_context", {"listing_id": lid})
    insurance = out["property_context"]["insurance"]
    assert insurance["quote_count"] == 1 and "quotes" not in insurance
    text = json.dumps(out)
    for secret in ("Test Mutual", "481234", "1512", "2026-12-04", "private note"):
        assert secret not in text


def test_mcp_tool_sends_0_requests_writes_one_audit_row_and_no_job(
    world: dict, client: TestClient, mia: str, su: psycopg.Connection
) -> None:
    before, audits = counts(su), audit_count(su)
    call(client, mia, "get_property_context", {"listing_id": world["listing"][1]})
    assert counts(su) == before
    assert audit_count(su) == audits + 1
    assert last_audit(su)[:2] == ("get_property_context", "ok")


def test_mcp_tool_refuses_a_hidden_or_unknown_listing(
    world: dict, client: TestClient, mia: str, su: psycopg.Connection
) -> None:
    for lid in (world["listing"][3], 987654321):
        bad = call_raw(client, mia, "get_property_context", {"listing_id": lid})
        assert bad["isError"] is True and "no visible listing" in bad["content"][0]["text"]
        assert last_audit(su)[:3] == ("get_property_context", "refused", "not_found")
