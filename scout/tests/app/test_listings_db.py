"""L11 tests against a real database (set SCOUT_TEST_PG_URL, see conftest.py).

The tests use their own database. Checks:
- E-8 (P7): no listing API response holds a portal image URL. A Redfin photo URL in the detail text becomes a
  signed proxy URL only for a listing that passes listings.detail_filter. Each other one is removed.
- E-8 sweep: each GET route of the API, with a full session, returns no portal image URL.
- E-9 (P8): the explorer shows url_medium, url_large and raw payloads as plain text in the explorer form.
  A portal page URL stays as it is. The SQL console uses the same form.
No test sends a request to a portal or to the photo Worker.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scout.api import output_filter, photos
from scout.api.app import create_app
from scout.api.config import load_settings
from scout.auth.deps import check_change, require_any_session, require_user
from scout.auth.sessions import SessionInfo
from scout.mcp import output_filter as mcp_filter
from tests.app.conftest import ORIGIN, ROLE_PASSWORD, apply_migrations, make_env
from tests.app.test_photos_unit import KEY

PHOTO = "https://ssl.cdn-redfin.com/photo/48/islphoto/{n:03d}/genIslnoResize.9{n:07d}_{seq}_1.jpg"
LARGE = "https://ssl.cdn-redfin.com/photo/48/bigphoto/{n:03d}/9{n:07d}_{seq}_1.jpg"
ZILLOW = "https://photos.zillowstatic.com/fp/abc123-p_e.jpg"
RDC = "https://ap.rdcpix.com/abc/def-m0xd-w1020_h770_q80.jpg"
PAGE_PATH = "/UT/Salt-Lake-City/{n}-Test-St-84101/home/9{n:07d}"
# The Zillow address link of a seed listing with no zpid (2026-11-20).
ZILLOW_ADDRESS = "https://www.zillow.com/homes/{n}-Test-St,-Salt-Lake-City,-UT-84101_rb/"
PORTAL_IMAGE_MARKERS = ("cdn-redfin.com", "zillowstatic.com", "rdcpix.com", "truliacdn.com")

SEED = """
INSERT INTO core.source (slug, name, kind) VALUES ('realtyapi-redfin', 'RealtyAPI Redfin (test)', 'api')
  ON CONFLICT (slug) DO NOTHING;
INSERT INTO core.listing (id, address_line, city, state, postal_code, county, address_key, geom, status,
                          list_price, in_band, beds, baths, sqft, property_type, is_builder_plan,
                          listing_kind, photo_count, source_id, created_by, updated_by)
OVERRIDING SYSTEM VALUE
SELECT v.id, v.id || ' Test St', 'Salt Lake City', 'UT', '84101', 'Salt Lake', v.id || ' test st 84101',
       ST_SetSRID(ST_MakePoint(-111.9 + v.id * 0.001, 40.7), 4326)::geography, 'active',
       v.price, v.in_band, 3, 2.0, v.sqft, 'single_family', v.plan,
       CASE WHEN v.plan THEN 'builder_plan' ELSE 'mls' END, 3, s.id, 'test', 'test'
  FROM (VALUES (1, 450000, true, 2000, false),   -- passes each filter
               (2, 400000, true, 1200, false),   -- below a square-feet minimum of 1500
               (3, 1300000, false, 2500, false), -- outside the price band
               (4, 500000, true, 2200, true)     -- builder plan
       ) AS v(id, price, in_band, sqft, plan),
       core.source s
 WHERE s.slug = 'realtyapi-redfin';
"""


def _session() -> SessionInfo:
    return SessionInfo(
        id=1,
        user_id=1,
        username="tester",
        display_name="Tester",
        role="member",
        mfa_passed=True,
        totp_enrolled=True,
        csrf_token_hash=None,
    )


def _description(n: int) -> str:
    return (
        f"Bright home. Cover photo {PHOTO.format(n=n, seq=0)}, also {ZILLOW} and {RDC}. "
        f"See https://www.redfin.com{PAGE_PATH.format(n=n)} for the page."
    )


@pytest.fixture(scope="module")
def l11_db() -> Iterator[str]:
    """Make a new database with all migrations and the L11 test rows. Yield its connection text."""
    url = os.environ.get("SCOUT_TEST_PG_URL")
    if not url:
        if os.environ.get("SCOUT_TEST_REQUIRE_DB") == "1":
            pytest.fail("SCOUT_TEST_REQUIRE_DB is 1, but SCOUT_TEST_PG_URL is not set.")
        pytest.skip("SCOUT_TEST_PG_URL is not set. The database tests do not run.")
    name = "l11_" + secrets.token_hex(4)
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
            with conn.transaction(), conn.cursor() as cur:
                cur.execute(SEED)  # type: ignore[arg-type]
                for n in (1, 2, 3, 4):
                    for seq in range(3):
                        cur.execute(
                            """
                            INSERT INTO core.listing_photo (listing_id, seq, url_medium, url_large,
                                                            source_id, created_by, updated_by)
                            SELECT %s, %s, %s, %s, id, 'test', 'test'
                              FROM core.source WHERE slug = 'realtyapi-redfin'
                            """,
                            (n, seq, PHOTO.format(n=n, seq=seq), LARGE.format(n=n, seq=seq)),
                        )
                    cur.execute(
                        """
                        INSERT INTO core.listing_external_id (scheme, external_id, listing_id, listing_ref,
                                                              portal_path)
                        VALUES ('redfin', %s, %s, %s, %s)
                        """,
                        (f"9{n:07d}", n, f"1{n:07d}", PAGE_PATH.format(n=n)),
                    )
                    cur.execute(
                        """
                        INSERT INTO raw.record (source_id, external_id, content_hash, payload, source_url,
                                                entity_type, entity_id)
                        SELECT id, %s, '\\x00'::bytea, %s::jsonb, %s, 'listing', %s
                          FROM core.source WHERE slug = 'realtyapi-redfin'
                        """,
                        (
                            f"redfin:9{n:07d}",
                            json.dumps(
                                {
                                    "photoUrls": {"mediumRes": [PHOTO.format(n=n, seq=0)]},
                                    "url": PAGE_PATH.format(n=n),
                                    "extra": ZILLOW,
                                }
                            ),
                            "https://www.redfin.com" + PAGE_PATH.format(n=n),
                            n,
                        ),
                    )
                    cur.execute(
                        """
                        INSERT INTO core.listing_detail (listing_id, description, schools, amenities,
                                                         mls_disclaimer, fetched_at, source_id,
                                                         created_by, updated_by)
                        SELECT %s, %s, %s::jsonb, %s::jsonb, 'Test MLS.', now(), id, 'test', 'test'
                          FROM core.source WHERE slug = 'realtyapi-redfin'
                        """,
                        (
                            n,
                            _description(n),
                            json.dumps([{"name": "Test Elementary", "logo": RDC}]),
                            json.dumps({"Interior": [f"Photo tour: {PHOTO.format(n=n, seq=1)}"]}),
                        ),
                    )
                cur.execute(
                    """
                    INSERT INTO core.listing_event (listing_id, at, kind, price, detail, source_id)
                    SELECT 1, now() - interval '2 days', 'listed', 450000, %s::jsonb, id
                      FROM core.source WHERE slug = 'realtyapi-redfin'
                    """,
                    (json.dumps({"photo": ZILLOW}),),
                )
                cur.execute(
                    """
                    INSERT INTO core.place (category, name, geom, city, state, website, source_id,
                                            created_by, updated_by)
                    SELECT 'campground', 'Photo Campground',
                           ST_SetSRID(ST_MakePoint(-111.8, 40.6), 4326)::geography, 'Brighton', 'UT',
                           %s, id, 'test', 'test'
                      FROM core.source WHERE slug = 'realtyapi-redfin'
                    """,
                    (ZILLOW,),
                )
        yield dsn
    finally:
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="module")
def client(l11_db: str) -> Iterator[TestClient]:
    params = conninfo_to_dict(l11_db)
    settings = load_settings(
        make_env(
            SCOUT_DB_HOST=str(params.get("host", "127.0.0.1")),
            SCOUT_DB_PORT=str(params.get("port", "5432")),
            SCOUT_DB_NAME=str(params["dbname"]),
        )
    )
    app = create_app(settings)
    # The session check and the CSRF check have their own P0-06 tests. These tests check the output rules.
    app.dependency_overrides[require_any_session] = _session
    app.dependency_overrides[require_user] = _session
    app.dependency_overrides[check_change] = lambda: None
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as c:
        app.state.img_proxy = photos.ProxyConfig(key=KEY, origin=photos.DEFAULT_PROXY_ORIGIN)
        yield c


@pytest.fixture
def setting(l11_db: str) -> Iterator[psycopg.Connection]:
    """Yield a superuser connection. Remove the filter setting after the test."""
    with psycopg.connect(l11_db, autocommit=True) as conn:
        yield conn
        conn.execute("DELETE FROM ops.setting WHERE key = %s", (photos.SETTING_KEY,))


def _assert_no_portal_image(text: str) -> None:
    low = text.lower()
    for marker in PORTAL_IMAGE_MARKERS:
        assert marker not in low, f"The response holds a portal image URL ({marker})."


def _proxy_urls(text: str) -> list[str]:
    return re.findall(r"https://img\.scoutguide\.net/r/[ml]/photo/[^\s\"',]+", text)


def _assert_signed(url: str) -> None:
    assert KEY is not None
    parts = urlsplit(url)
    size = parts.path.split("/")[2]
    path = parts.path[len(f"/r/{size}") :]
    query = parse_qs(parts.query)
    assert query["s"] == [photos.url_signature(KEY, "view", size, path, int(query["e"][0]))]


# Listing API (E-8, P7) ----------------------------------------------------------------------------


def test_geojson_has_phase_1_fields_and_no_url(client: TestClient) -> None:
    r = client.get("/api/listings.geojson")
    assert r.status_code == 200 and "etag" in r.headers
    features = {f["id"]: f["properties"] for f in r.json()["features"]}
    assert set(features) == {1, 2, 3, 4}
    assert features[4]["is_builder_plan"] is True and features[4]["listing_kind"] == "builder_plan"
    assert features[3]["in_band"] is False and features[1]["photo_count"] == 3
    assert features[1]["legacy"] is False and features[1]["data_note"] is None
    _assert_no_portal_image(r.text)
    assert "redfin.com" not in r.text and "img.scoutguide.net" not in r.text


def test_detail_of_a_listing_in_the_filter(client: TestClient) -> None:
    r = client.get("/api/listings/1")
    assert r.status_code == 200, r.text
    _assert_no_portal_image(r.text)
    body = r.json()
    summary = body["photos"]
    assert summary["count"] == 3 and summary["passes_filter"] is True and summary["proxy_ready"] is True
    assert summary["cover"]["seq"] == 0
    assert summary["cover"]["medium"].startswith("https://img.scoutguide.net/r/m/photo/48/")
    assert summary["cover"]["large"].startswith("https://img.scoutguide.net/r/l/photo/48/")
    for url in _proxy_urls(r.text):
        _assert_signed(url)
    # The Redfin photo URL in the text became a signed proxy URL. The other portal image URLs are removed.
    description = body["detail"]["description"]
    assert description.count(output_filter.REPLACEMENT) == 2
    assert len(_proxy_urls(description)) == 1
    assert len(_proxy_urls(json.dumps(body["detail"]["amenities"]))) == 1
    assert body["detail"]["schools"][0]["logo"] == output_filter.REPLACEMENT
    assert body["detail"]["mls_disclaimer"] == "Test MLS."
    # The portal page link is a plain URL. The web app shows it as text.
    # No zpid: the Zillow link is the address link (2026-11-20).
    assert body["portal_links"] == [
        {"scheme": "redfin", "label": "Redfin", "url": "https://www.redfin.com" + PAGE_PATH.format(n=1)},
        {"scheme": "zillow", "label": "Zillow", "url": ZILLOW_ADDRESS.format(n=1)},
    ]
    assert "https://www.redfin.com" + PAGE_PATH.format(n=1) in description
    assert body["events"][0]["kind"] == "listed" and "detail" not in body["events"][0]


def test_detail_of_a_listing_outside_the_filter_gets_no_proxy_url(client: TestClient, setting) -> None:
    setting.execute(
        "INSERT INTO ops.setting (key, value, updated_by) VALUES (%s, %s, 'test')",
        (photos.SETTING_KEY, json.dumps({"min_sqft": 1500})),
    )
    r = client.get("/api/listings/2")
    assert r.status_code == 200
    _assert_no_portal_image(r.text)
    assert "img.scoutguide.net" not in r.text
    summary = r.json()["photos"]
    assert summary["passes_filter"] is False and summary["reason"] == "below_min_sqft"
    assert summary["cover"] is None and summary["message"] == photos.FILTER_MESSAGE
    assert r.json()["detail"]["description"].count(output_filter.REPLACEMENT) == 3
    # The price band always applies.
    r3 = client.get("/api/listings/3")
    assert r3.json()["photos"]["reason"] == "outside_price_band"
    assert "img.scoutguide.net" not in r3.text
    _assert_no_portal_image(r3.text)


def test_detail_with_no_proxy_key_has_no_proxy_url(client: TestClient) -> None:
    app = client.app
    saved = app.state.img_proxy  # type: ignore[attr-defined]
    app.state.img_proxy = photos.ProxyConfig(key=None)  # type: ignore[attr-defined]
    try:
        r = client.get("/api/listings/1")
        assert r.status_code == 200
        assert r.json()["photos"]["cover"] is None and r.json()["photos"]["proxy_ready"] is False
        assert "img.scoutguide.net" not in r.text
        _assert_no_portal_image(r.text)
    finally:
        app.state.img_proxy = saved  # type: ignore[attr-defined]


def test_unknown_listing_gives_404(client: TestClient) -> None:
    assert client.get("/api/listings/999999").status_code == 404


def test_bad_portal_path_gives_no_link(l11_db: str, client: TestClient) -> None:
    with psycopg.connect(l11_db, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO core.listing_external_id (scheme, external_id, listing_id, portal_path)"
            " VALUES ('realtor', 'bad-1', 4, '//evil.example.org/x'), ('mls', 'WFR:1', 4, '/x')"
        )
    links = client.get("/api/listings/4").json()["portal_links"]
    # The Zillow link of a listing with no zpid is the address link.
    assert [link["scheme"] for link in links] == ["redfin", "zillow"]
    assert links[1]["url"] == ZILLOW_ADDRESS.format(n=4)


# E-8 sweep over each GET route ---------------------------------------------------------------------


def test_each_get_route_returns_no_portal_image_url(client: TestClient) -> None:
    paths = [
        "/api/listings.geojson",
        "/api/listings/1",
        "/api/listings/2",
        "/api/listings/3",
        "/api/listings/4",
        "/api/listings/1/photos",
        "/api/places.geojson",
        "/api/areas",
        "/api/explorer/catalog",
        "/api/explorer/tables/core/listing_photo",
        "/api/explorer/tables/core/listing_photo/rows",
        "/api/explorer/tables/core/listing_detail/rows",
        "/api/explorer/tables/core/listing_external_id/rows",
        "/api/explorer/tables/core/listing_event/rows",
        "/api/explorer/tables/core/place/rows",
        "/api/explorer/tables/raw/record/rows",
    ]
    for path in paths:
        r = client.get(path)
        assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:200]}"
        _assert_no_portal_image(r.text)
        assert output_filter.find_portal_image_urls(r.json()) == [], path


def test_place_with_a_portal_image_website_is_filtered(client: TestClient) -> None:
    r = client.get("/api/places.geojson", params={"category": "campground"})
    props = r.json()["features"][0]["properties"]
    assert props["name"] == "Photo Campground" and props["website"] == output_filter.REPLACEMENT


# Explorer (E-9, P8) ----------------------------------------------------------------------------------


def test_explorer_shows_photo_urls_as_text_in_the_explorer_form(client: TestClient) -> None:
    r = client.get("/api/explorer/tables/core/listing_photo/rows", params={"f": "listing_id:eq:1"})
    assert r.status_code == 200
    rows = r.json()["rows"]
    assert [row["seq"] for row in rows] == [0, 1, 2]
    medium = rows[0]["url_medium"]
    assert medium == PHOTO.format(n=1, seq=0).replace("https://", "hxxps://").replace(
        "cdn-redfin.com", "cdn-redfin[.]com"
    )
    assert rows[0]["url_large"].startswith("hxxps://ssl.cdn-redfin[.]com/photo/48/bigphoto/")
    _assert_no_portal_image(r.text)


def test_explorer_shows_raw_payloads_and_page_urls_as_text(client: TestClient) -> None:
    r = client.get("/api/explorer/tables/raw/record/rows")
    assert r.status_code == 200
    _assert_no_portal_image(r.text)
    row = next(x for x in r.json()["rows"] if x["entity_id"] == 1)
    payload = row["payload"]
    assert payload["url"] == PAGE_PATH.format(n=1)
    assert payload["photoUrls"]["mediumRes"][0].startswith("hxxps://ssl.cdn-redfin[.]com/photo/")
    assert payload["extra"] == "hxxps://photos.zillowstatic[.]com/fp/abc123-p_e.jpg"
    # A portal page URL stays as plain text.
    assert row["source_url"] == "https://www.redfin.com" + PAGE_PATH.format(n=1)


def test_sql_console_uses_the_explorer_form(client: TestClient) -> None:
    r = client.post(
        "/api/explorer/sql",
        json={
            "sql": "SELECT listing_id, description FROM core.listing_detail ORDER BY listing_id",
            "limit": 10,
        },
    )
    assert r.status_code == 200, r.text
    _assert_no_portal_image(r.text)
    assert "hxxps://ssl.cdn-redfin[.]com/photo/" in r.text
    assert "hxxps://photos.zillowstatic[.]com/" in r.text
    # scout_readonly cannot read core.listing_photo (E-8, readonly-tables.txt).
    r = client.post(
        "/api/explorer/sql", json={"sql": "SELECT url_medium FROM core.listing_photo", "limit": 1}
    )
    assert r.status_code == 403


def test_explorer_error_text_holds_no_portal_image_url(client: TestClient) -> None:
    r = client.post("/api/explorer/sql", json={"sql": f"SELECT '{ZILLOW}'::int", "limit": 1})
    assert r.status_code == 400
    _assert_no_portal_image(r.text)


# MCP photo links (E-8, PLAN.md 7.5) -------------------------------------------------------------------


def test_mcp_photo_links_obey_the_limit_and_the_filter(l11_db: str) -> None:
    async def run() -> tuple[dict | None, dict | None, dict | None]:
        async with await psycopg.AsyncConnection.connect(l11_db) as conn:
            config = photos.ProxyConfig(key=KEY)
            now = datetime.now(UTC)
            two = await mcp_filter.listing_photo_links(conn, 1, config, now, limit=2)
            many = await mcp_filter.listing_photo_links(conn, 1, config, now, limit=50)
            outside = await mcp_filter.listing_photo_links(conn, 3, config, now)
            return two, many, outside

    two, many, outside = asyncio.run(run())
    assert two is not None and len(two["photos"]) == 2
    assert many is not None and len(many["photos"]) == 3
    assert outside is not None and outside["photos"] == []
    assert outside["filter"]["reason"] == "outside_price_band"
    result = mcp_filter.filter_result({"listing": 1, "photos": many["photos"]}, include_photos=True)
    for photo in result["photos"]:
        _assert_signed(photo["medium"])
    assert "photos" not in mcp_filter.filter_result({"listing": 1, "photos": many["photos"]})


# Z-02: the Zillow link and the Zillow subtype of the listing view ------------------------------------


def _zillow_row(
    conn: psycopg.Connection, zpid: str, listing: int, subtype: str, marketing: str, age_days: int
) -> None:
    conn.execute(
        "INSERT INTO core.listing_zillow (zpid, listing_id, match_method, subtype, listing_status,"
        " marketing_status, last_seen_at)"
        " VALUES (%s, %s, 'address', %s, 'forSale', %s, now() - make_interval(days => %s))",
        (zpid, listing, subtype, marketing, age_days),
    )


def test_z02_zillow_link_and_subtype_of_the_listing_view(l11_db: str, client: TestClient) -> None:
    with psycopg.connect(l11_db, autocommit=True) as conn:
        # Listing 3: an old offMarket Zillow row and an active FSBO row. The active row wins.
        # The stored path of the active row is not the zpid form. The link comes from the zpid.
        conn.execute(
            "INSERT INTO core.listing_external_id (scheme, external_id, listing_id, portal_path)"
            " VALUES ('zillow', '7001', 3, '/homedetails/7001_zpid/'),"
            "        ('zillow', '7002', 3, '/homes/for_sale/'),"
            "        ('zillow', '7003', 2, NULL)"
        )
        _zillow_row(conn, "7001", 3, "auction", "offMarket", 0)
        _zillow_row(conn, "7002", 3, "fsbo", "active", 5)
        # Zillow row 7003 belongs to listing 4 now, but the external id is on listing 2:
        # listing 2 gets the link, but no subtype of a different listing.
        _zillow_row(conn, "7003", 4, "new_construction", "active", 0)
    try:
        body = client.get("/api/listings/3").json()
        assert body["portal_links"] == [
            {"scheme": "redfin", "label": "Redfin", "url": "https://www.redfin.com" + PAGE_PATH.format(n=3)},
            {"scheme": "zillow", "label": "Zillow", "url": "https://www.zillow.com/homedetails/7002_zpid/"},
        ]
        assert body["zillow_subtype"] == "fsbo"
        body = client.get("/api/listings/2").json()
        assert [link["url"] for link in body["portal_links"]][1:] == [
            "https://www.zillow.com/homedetails/7003_zpid/"
        ]
        assert body["zillow_subtype"] is None
        # A listing with no zpid: the Zillow address link (2026-11-20) and no subtype.
        body = client.get("/api/listings/1").json()
        assert [link["url"] for link in body["portal_links"]] == [
            "https://www.redfin.com" + PAGE_PATH.format(n=1),
            ZILLOW_ADDRESS.format(n=1),
        ]
        assert body["zillow_subtype"] is None
        # Two rows with the same marketing status: the row of the last sweep wins.
        with psycopg.connect(l11_db, autocommit=True) as conn:
            conn.execute("UPDATE core.listing_zillow SET marketing_status = 'active' WHERE zpid = '7001'")
        body = client.get("/api/listings/3").json()
        assert body["portal_links"][1]["url"] == "https://www.zillow.com/homedetails/7001_zpid/"
        assert body["zillow_subtype"] == "auction"
    finally:
        with psycopg.connect(l11_db, autocommit=True) as conn:
            conn.execute("DELETE FROM core.listing_zillow WHERE zpid IN ('7001', '7002', '7003')")
            conn.execute("DELETE FROM core.listing_external_id WHERE scheme = 'zillow'")


def test_listing_cards_have_a_signed_thumbnail_and_no_portal_url(client: TestClient) -> None:
    """Round 4: the cards of the File view and AiF. Listing 3 is outside the price band: no thumbnail."""
    r = client.get("/api/listings/cards", params={"ids": "3,1,999999,1"})
    assert r.status_code == 200, r.text
    _assert_no_portal_image(r.text)
    cards = r.json()["cards"]
    assert [c["id"] for c in cards] == [3, 1]
    assert cards[1]["thumb"].startswith("https://img.scoutguide.net/r/m/photo/48/")
    _assert_signed(cards[1]["thumb"])
    assert cards[0]["thumb"] is None
    assert {"address", "price", "beds", "baths", "sqft", "lat", "lon"} <= set(cards[1])
    assert client.get("/api/listings/cards", params={"ids": "1;DROP"}).status_code == 422
