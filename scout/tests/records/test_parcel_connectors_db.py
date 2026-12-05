"""Database tests of the parcel connectors (work package PC-4, subsystem-property-context.md row PC-4).

Acceptance checks in this file:
- A request to services1.arcgis.com outside the path prefixes is refused (egress test). The test uses the
  real provider row of migration 0360. The request does not leave and no DNS query occurs.
- An HTTP 200 body with an error object gives a stored error (raw.record with parse_status reject),
  not a parcel.
- The fixture of parcel 15134280190000 goes through the full egress chain (GatedHttp, BudgetedClient,
  EgressHttpClient) and gives the county values in core.parcel. The city value 82,700 is not stored.
- Each parcel provider is disabled after install. A disabled provider sends no request.

The tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/records.sh starts an empty
postgis/postgis:16-3.6 server and sets the variable. Each test connects as scout_worker.
No test sends a request to the network. Allowed requests go to an httpx.MockTransport.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors.parcels.layers import LEHI_LIR
from scout.connectors.parcels.run import ParcelOutcome, fetch_listing_parcel
from scout.connectors.parcels.source import EgressParcelHttp
from scout.egress.allowlist import EgressDenied
from scout.egress.budget import BudgetedClient
from scout.egress.http import EgressHttpClient
from scout.records.match import ListingInput
from tests.connectors.parcels import fixtures as fx

# The session database with all migrations, from the worker tests.
from tests.jobs.conftest import database  # noqa: F401

PROVIDERS = ("slco-gis", "slc-gis", "arcgis-services1", "arcgis-services2")
ACTOR = "connector:parcels"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

CLEAN_SQL = """
DELETE FROM core.listing_context;
DELETE FROM core.parcel;
DELETE FROM core.listing WHERE created_by = 'test:pc-4';
DELETE FROM jobs.request_log;
DELETE FROM raw.record;
DELETE FROM jobs.run WHERE requested_by = 'test:pc-4';
DELETE FROM jobs.egress_host;
DELETE FROM jobs.provider_usage;
UPDATE jobs.provider SET enabled = false, paused_until = NULL, pause_reason = NULL, block_count = 0
 WHERE key IN ('slco-gis', 'slc-gis', 'arcgis-services1', 'arcgis-services2');
"""

ENABLE_SQL = """
UPDATE ops.setting SET value = 'false', updated_by = 'test:pc-4' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0
 WHERE key IN ('slco-gis', 'slc-gis', 'arcgis-services1', 'arcgis-services2');
"""

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, Any]]:  # noqa: F811
    """Empty the PC-4 tables. Make one listing and one run. Restore the provider switches at the end."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        source_id = conn.execute("SELECT id FROM core.source WHERE slug = 'slco-gis'").fetchone()[0]
        listing_id = conn.execute(
            """INSERT INTO core.listing (address_line, address_key, geom, status, source_id,
                                         created_by, updated_by)
               VALUES ('1 Test St', '1teststreet||84105', %s::geography, 'active', %s,
                       'test:pc-4', 'test:pc-4')
               RETURNING id""",
            (f"SRID=4326;POINT({fx.TEST_LON} {fx.TEST_LAT})", source_id),
        ).fetchone()[0]
        run_id = conn.execute(
            "INSERT INTO jobs.run (kind, requested_by) VALUES ('enrich', 'test:pc-4') RETURNING id"
        ).fetchone()[0]
    yield {**database, "listing_id": listing_id, "run_id": run_id}
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute("UPDATE jobs.provider SET min_gap_ms = 2000 WHERE key = ANY(%s)", (list(PROVIDERS),))
        conn.execute(
            "UPDATE ops.setting SET value = 'true', updated_by = 'test:pc-4' "
            "WHERE key = 'egress.global_pause'"
        )


@pytest.fixture
def enabled(db: dict[str, Any]) -> dict[str, Any]:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(ENABLE_SQL)  # type: ignore[arg-type]
    return db


@pytest.fixture
def dns_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each DNS query of Python code. A query for a host other than the local database fails."""
    calls: list[str] = []
    real = socket.getaddrinfo

    def guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else str(host)
        if name in LOCAL_HOSTS:
            return real(host, *args, **kwargs)
        calls.append(name)
        raise OSError(f"The test refuses the DNS query for {name}.")

    monkeypatch.setattr(socket, "getaddrinfo", guarded)
    return calls


def _query(dsn: str, sql: str, *args: Any) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn) as conn:
        return conn.execute(sql, args).fetchall()  # type: ignore[arg-type]


async def _with_client(
    dsn: str, handler: Handler, body: Callable[[AsyncConnectionPool, EgressHttpClient], Any]
):  # noqa: ANN202
    pool = AsyncConnectionPool(dsn, kwargs={"autocommit": True}, min_size=1, max_size=4, open=False)
    await pool.open(wait=True, timeout=30)
    client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(handler))
    try:
        return await body(pool, client)
    finally:
        await client.aclose()
        await pool.close()


def _fetch(
    db: dict[str, Any], handler: Handler, listing: ListingInput, *, in_slc: bool = False
) -> ParcelOutcome:
    async def body(pool: AsyncConnectionPool, client: EgressHttpClient) -> ParcelOutcome:
        http = EgressParcelHttp(pool, BudgetedClient(pool, client), run_id=db["run_id"])
        async with await psycopg.AsyncConnection.connect(db["worker"]) as conn:
            outcome = await fetch_listing_parcel(
                conn, http, listing, actor=ACTOR, in_slc=in_slc, run_id=db["run_id"]
            )
            await conn.commit()
        return outcome

    return asyncio.run(_with_client(db["worker"], handler, body))


def _listing(db: dict[str, Any], county: str, apn: str | None) -> ListingInput:
    return ListingInput(
        listing_id=db["listing_id"], county_fips=county, lon=fx.TEST_LON, lat=fx.TEST_LAT, apn=apn
    )


# Provider rows ---------------------------------------------------------------------------------------------


def test_parcel_provider_rows_and_sources(database: dict[str, str]) -> None:  # noqa: F811
    found = {
        r[0]: r[1:]
        for r in _query(
            database["dsn"],
            "SELECT key, enabled, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget "
            "FROM jobs.provider WHERE key = ANY(%s)",
            list(PROVIDERS),
        )
    }
    assert set(found) == set(PROVIDERS)
    assert found["slco-gis"][1:] == (
        "open_data",
        ["apps.saltlakecounty.gov"],
        ["/slcogis/rest/services/"],
        2000,
        3000,
    )
    assert found["slc-gis"][1:] == ("open_data", ["maps.slc.gov"], ["/server/rest/services/"], 2000, 2000)
    services1 = found["arcgis-services1"]
    assert services1[1:3] == ("open_data", ["services1.arcgis.com"])
    assert {"/99lidPhWCzftIe9K/", "/WHM6qC35aMtyAAlN/"} <= set(services1[3])
    assert found["arcgis-services2"][2] == ["services2.arcgis.com"]
    assert "/dgGjZc6xAH5m5JyP/" in found["arcgis-services2"][3]
    # Each parcel provider is disabled after install. The test fixtures restore this state.
    assert all(row[0] is False for row in found.values())
    sources = dict(
        _query(
            database["dsn"],
            "SELECT slug, provider_key FROM core.source "
            "WHERE slug IN ('slco-gis', 'slc-gis', 'ugrc', 'ada-gis')",
        )
    )
    assert sources == {
        "slco-gis": "slco-gis",
        "slc-gis": "slc-gis",
        "ugrc": "arcgis-services1",
        "ada-gis": "arcgis-services2",
    }


# Path prefixes ---------------------------------------------------------------------------------------------


def test_services1_path_outside_the_prefixes_is_refused(
    enabled: dict[str, Any], dns_calls: list[str]
) -> None:
    # Acceptance check: a request to services1.arcgis.com outside the path prefixes is refused.
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host + request.url.path)
        return httpx.Response(200, json={"features": []})

    async def body(pool: AsyncConnectionPool, client: EgressHttpClient) -> None:
        good = await client.get(LEHI_LIR.query_url, provider_key="arcgis-services1", params={"f": "json"})
        assert good.status_code == 200
        for url in (
            "https://services1.arcgis.com/OtherOrgId/arcgis/rest/services/x/FeatureServer/0/query",
            "https://services1.arcgis.com/99lidphwczftie9k/ArcGIS/rest/services/x/FeatureServer/0/query",
            "https://services1.arcgis.com/99lidPhWCzftIe9K/%2e%2e/OtherOrgId/x/FeatureServer/0/query",
            "https://services1.arcgis.com/arcgis/rest/services/x/FeatureServer/0/query",
            # The Ada prefix of services2 is not a prefix of services1.
            "https://services1.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5/query",
        ):
            with pytest.raises(EgressDenied, match="path-prefix"):
                await client.get(url, provider_key="arcgis-services1")
        # A services2 path with a services1 prefix is refused too.
        with pytest.raises(EgressDenied, match="path-prefix"):
            await client.get(
                "https://services2.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/x/FeatureServer/0/query",
                provider_key="arcgis-services2",
            )

    asyncio.run(_with_client(enabled["worker"], handler, body))
    assert calls == [
        "services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah_LIR/FeatureServer/0/query"
    ]
    outcomes = _query(enabled["dsn"], "SELECT host, outcome FROM jobs.request_log ORDER BY id")
    assert outcomes[0] == ("services1.arcgis.com", "ok")
    assert [o for _, o in outcomes[1:]] == ["denied"] * 6
    assert dns_calls == []


# Full chain ------------------------------------------------------------------------------------------------


def _slc_handler(calls: list[httpx.Request]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.host == "apps.saltlakecounty.gov":
            return httpx.Response(200, content=fx.features(fx.SLCO_ATTRS))
        if request.url.host == "maps.slc.gov":
            return httpx.Response(200, content=fx.features(fx.SLC_ATTRS))
        return httpx.Response(404)

    return handler


def test_slco_fixture_is_stored_with_the_county_values(enabled: dict[str, Any]) -> None:
    calls: list[httpx.Request] = []
    outcome = _fetch(
        enabled, _slc_handler(calls), _listing(enabled, "49035", "15-13-428-019-0000"), in_slc=True
    )
    assert outcome.status == "ok" and outcome.method == "apn" and outcome.errors == ()
    assert outcome.queries == 2 and outcome.raw_records == 2
    # The attribute query went first, with the normalized APN in the where clause.
    assert calls[0].url.params["where"] == f"parcel_id='{fx.TEST_APN}'"
    assert calls[1].url.params["outFields"] == "*"
    parcel = _query(
        enabled["dsn"],
        "SELECT id, apn_norm, tax_year, market_value, taxable_value, tax_rate::text, tax_district, zoning, "
        "flags, created_by FROM core.parcel",
    )
    assert len(parcel) == 1
    pid, apn, tax_year, market, taxable, rate, district, zoning, flags, created_by = parcel[0]
    assert (apn, tax_year, market, taxable, rate, district) == (
        fx.TEST_APN,
        2026,
        351_800,
        193_490,
        "0.0096110000",
        "01V",
    )
    assert zoning == "R-2" and created_by == ACTOR and pid == outcome.parcel_id
    assert market != 82_700
    assert not [k for k in flags if k.upper().startswith(("OWN", "OWNER"))]
    ctx = _query(
        enabled["dsn"],
        "SELECT parcel_id, parcel_match FROM core.listing_context WHERE listing_id = %s",
        enabled["listing_id"],
    )
    assert ctx == [(pid, "apn")]
    raws = _query(
        enabled["dsn"],
        "SELECT s.slug, r.external_id, r.parse_status, r.entity_type, r.entity_id, r.payload "
        "FROM raw.record r JOIN core.source s ON s.id = r.source_id ORDER BY s.slug",
    )
    assert [(r[0], r[1], r[2], r[3]) for r in raws] == [
        ("slc-gis", f"slc_parcels:{fx.TEST_APN}", "ok", "parcel"),
        ("slco-gis", f"slco_parcels:{fx.TEST_APN}", "ok", "parcel"),
    ]
    assert raws[1][4] == pid
    payloads = json.dumps([r[5] for r in raws])
    assert "SYNTHETIC" not in payloads and "OWN_" not in payloads and "FULL_MKT_PRCL_TOTAL" not in payloads
    ledger = _query(
        enabled["dsn"], "SELECT host, outcome, status_code, run_id FROM jobs.request_log ORDER BY id"
    )
    assert ledger == [
        ("apps.saltlakecounty.gov", "ok", 200, enabled["run_id"]),
        ("maps.slc.gov", "ok", 200, enabled["run_id"]),
    ]
    assert _query(enabled["dsn"], "SELECT requests_made FROM jobs.run WHERE id = %s", enabled["run_id"]) == [
        (2,)
    ]


def test_error_object_with_http_200_is_stored_as_an_error(enabled: dict[str, Any]) -> None:
    # Acceptance check: an HTTP 200 body with an error object gives a stored error, not a parcel.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(fx.ARCGIS_ERROR).encode())

    outcome = _fetch(enabled, handler, _listing(enabled, "16001", "R9437750042"))
    assert outcome.status == "error" and outcome.parcel_id is None and outcome.stored_errors == 1
    assert [e.kind for e in outcome.errors] == ["arcgis_error"]
    assert _query(enabled["dsn"], "SELECT count(*) FROM core.parcel") == [(0,)]
    assert _query(enabled["dsn"], "SELECT count(*) FROM core.listing_context") == [(0,)]
    raws = _query(
        enabled["dsn"],
        "SELECT s.slug, r.external_id, r.parse_status, r.entity_type, r.payload->>'kind', r.parse_error "
        "FROM raw.record r JOIN core.source s ON s.id = r.source_id",
    )
    assert len(raws) == 1
    slug, external_id, status, entity_type, err_kind, parse_error = raws[0]
    assert (slug, status, entity_type, err_kind) == ("ada-gis", "reject", "parcel", "arcgis_error")
    assert external_id == f"ada_parcels:error:listing:{enabled['listing_id']}"
    assert "Invalid query" in parse_error
    assert _query(enabled["dsn"], "SELECT host, outcome, status_code FROM jobs.request_log") == [
        ("services2.arcgis.com", "ok", 200)
    ]


def test_a_disabled_provider_sends_no_request(db: dict[str, Any]) -> None:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE ops.setting SET value = 'false', updated_by = 'test:pc-4' "
            "WHERE key = 'egress.global_pause'"
        )
    calls: list[httpx.Request] = []
    outcome = _fetch(db, _slc_handler(calls), _listing(db, "49049", "656210123"))
    assert calls == []
    assert outcome.status == "error" and [e.kind for e in outcome.errors] == ["refused"]
    assert outcome.stored_errors == 0
    assert _query(db["dsn"], "SELECT count(*) FROM raw.record") == [(0,)]
    assert _query(db["dsn"], "SELECT count(*) FROM core.listing_context") == [(0,)]


def test_a_disabled_county_provider_gives_no_city_value(db: dict[str, Any]) -> None:
    # Precedence rule 3: the city values apply only when the county layer fails.
    # Here slc-gis is enabled and slco-gis is disabled. This is a local switch, not a layer failure.
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        conn.execute(
            "UPDATE ops.setting SET value = 'false', updated_by = 'test:pc-4' "
            "WHERE key = 'egress.global_pause'"
        )
        conn.execute("UPDATE jobs.provider SET enabled = true, min_gap_ms = 0 WHERE key = 'slc-gis'")
    calls: list[httpx.Request] = []
    outcome = _fetch(db, _slc_handler(calls), _listing(db, "49035", "15-13-428-019-0000"), in_slc=True)
    assert calls == []
    assert outcome.status == "error" and outcome.parcel_id is None
    assert [(e.layer_key, e.kind) for e in outcome.errors] == [("slco_parcels", "refused")]
    assert outcome.stored_errors == 0
    assert _query(db["dsn"], "SELECT count(*) FROM core.parcel") == [(0,)]
    assert _query(db["dsn"], "SELECT count(*) FROM raw.record") == [(0,)]
    assert _query(db["dsn"], "SELECT count(*) FROM core.listing_context") == [(0,)]
