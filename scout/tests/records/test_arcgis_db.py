"""Database tests of the ArcGIS query client (work package AI-3, subsystem-area-intel.md row AI-3).

Acceptance checks in this file:
- A request outside the provider path prefixes is refused. The test uses the real provider row
  arcgis-services1 of migration 0360. The request does not leave and no DNS query occurs.
- The full egress chain (GatedHttp, BudgetedClient, EgressHttpClient) pages a recorded UDOT response
  with resultOffset and stops after 3 pages with the outcome "truncated". The ledger has 3 rows.
- A distance query to apps.saltlakecounty.gov is refused by the client rule. The ledger has no row.
- A disabled provider gives the outcome "off". HTTP 403 gives "blocked" and pauses the provider.

The tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/records.sh starts an empty
postgis/postgis:16-3.6 server and sets the variable. Each test connects as scout_worker.
No test sends a request to the network. Allowed requests go to an httpx.MockTransport.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.connectors.arcgis import (
    ArcgisClient,
    ArcgisLayer,
    ArcgisQuery,
    ArcgisResult,
    EgressArcgisHttp,
    apn_query,
    radius_query,
)
from scout.egress.budget import BudgetedClient
from scout.egress.http import EgressHttpClient

# The session database with all migrations, from the worker tests.
from tests.jobs.conftest import database  # noqa: F401

FIXTURES = Path(__file__).parents[1] / "connectors" / "fixtures" / "arcgis"
PROVIDERS = ("arcgis-services", "arcgis-services1", "slco-gis")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
LON, LAT = -111.8931668, 40.7319291

UDOT = ArcgisLayer(
    key="udot_projects",
    provider_key="arcgis-services",
    url="https://services.arcgis.com/pA2nEVnB6tquxgOW/arcgis/rest/services/Projects_as_Lines/FeatureServer/0",
    out_fields=("pin", "pin_desc", "pin_stat_nm", "proj_typ_nm", "forecast_st_yr", "project_value"),
    geometry_type="line",
)
SLCO = ArcgisLayer(
    key="slco_parcels",
    provider_key="slco-gis",
    url="https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1",
    out_fields=("parcel_id", "tax_rate"),
    geometry_type="polygon",
    id_field="parcel_id",
)

CLEAN_SQL = """
DELETE FROM jobs.request_log;
DELETE FROM jobs.egress_host;
DELETE FROM jobs.provider_usage;
DELETE FROM jobs.run WHERE requested_by = 'test:ai-3';
UPDATE jobs.provider SET enabled = false, paused_until = NULL, pause_reason = NULL, block_count = 0
 WHERE key IN ('arcgis-services', 'arcgis-services1', 'slco-gis');
"""

ENABLE_SQL = """
UPDATE ops.setting SET value = 'false', updated_by = 'test:ai-3' WHERE key = 'egress.global_pause';
UPDATE jobs.provider SET enabled = true, min_gap_ms = 0
 WHERE key IN ('arcgis-services', 'arcgis-services1', 'slco-gis');
"""

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, Any]]:  # noqa: F811
    """Empty the ledger. Make one run. Restore the provider switches at the end."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        run_id = conn.execute(
            "INSERT INTO jobs.run (kind, requested_by) VALUES ('enrich', 'test:ai-3') RETURNING id"
        ).fetchone()[0]
    yield {**database, "run_id": run_id}
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute("UPDATE jobs.provider SET min_gap_ms = 2000 WHERE key = ANY(%s)", (list(PROVIDERS),))
        conn.execute(
            "UPDATE ops.setting SET value = 'true', updated_by = 'test:ai-3' "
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


def _run(db: dict[str, Any], handler: Handler, layer: ArcgisLayer, query: ArcgisQuery) -> ArcgisResult:
    async def body() -> ArcgisResult:
        pool = AsyncConnectionPool(
            db["worker"], kwargs={"autocommit": True}, min_size=1, max_size=4, open=False
        )
        await pool.open(wait=True, timeout=30)
        client = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(handler))
        try:
            http = EgressArcgisHttp(pool, BudgetedClient(pool, client), run_id=db["run_id"])
            return await ArcgisClient(http).query(layer, query)
        finally:
            await client.aclose()
            await pool.close()

    return asyncio.run(body())


def _ledger(db: dict[str, Any]) -> list[tuple[Any, ...]]:
    return _query(db["dsn"], "SELECT provider_key, host, outcome FROM jobs.request_log ORDER BY id")


def _udot_pages(calls: list[dict[str, str]]) -> Handler:
    pages = {"0": "udot_p0.json", "2": "udot_p2.json", "4": "udot_p4.json"}

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append(params)
        return httpx.Response(200, content=(FIXTURES / pages[params.get("resultOffset", "0")]).read_bytes())

    return handler


def test_request_outside_the_provider_path_prefixes_is_refused(
    enabled: dict[str, Any], dns_calls: list[str]
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"features": []})

    for url in (
        "https://services1.arcgis.com/OtherOrgId/arcgis/rest/services/X/FeatureServer/0",
        # The path prefix compare keeps the case of the organization id.
        "https://services1.arcgis.com/99lidphwczftie9k/ArcGIS/rest/services/X/FeatureServer/0",
    ):
        layer = ArcgisLayer(key="t_prefix", provider_key="arcgis-services1", url=url, out_fields=("NAME",))
        result = _run(enabled, handler, layer, radius_query(LON, LAT, 805))
        assert result.outcome == "denied"
        assert result.requests_made == 0
        assert "EgressDenied" in (result.error_text or "")
    assert calls == []
    assert dns_calls == []
    assert _ledger(enabled) == [
        ("arcgis-services1", "services1.arcgis.com", "denied"),
        ("arcgis-services1", "services1.arcgis.com", "denied"),
    ]


def test_full_chain_pages_and_truncates_after_3_pages(enabled: dict[str, Any], dns_calls: list[str]) -> None:
    calls: list[dict[str, str]] = []
    result = _run(enabled, _udot_pages(calls), UDOT, radius_query(LON, LAT, 1609))
    assert result.outcome == "truncated"
    assert result.item_count == 6 and result.pages == 3 and result.requests_made == 3
    assert [c.get("resultOffset") for c in calls] == [None, "2", "4"]
    assert all(c["maxAllowableOffset"] == "0.0001" for c in calls)
    assert all(c["distance"] == "1" and c["units"] == "esriSRUnit_StatuteMile" for c in calls)
    assert _ledger(enabled) == [("arcgis-services", "services.arcgis.com", "ok")] * 3
    assert _query(enabled["dsn"], "SELECT requests_made FROM jobs.run WHERE id = %s", enabled["run_id"]) == [
        (3,)
    ]
    assert dns_calls == []


def test_distance_query_to_apps_saltlakecounty_gov_sends_nothing(enabled: dict[str, Any]) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"features": []})

    result = _run(enabled, handler, SLCO, radius_query(LON, LAT, 400))
    assert result.outcome == "denied"
    assert calls == []
    assert _ledger(enabled) == []
    # The APN query on the same host passes.
    body = (FIXTURES / "slco_point.json").read_bytes()
    ok = _run(enabled, lambda _r: httpx.Response(200, content=body), SLCO, apn_query("15134280190000"))
    assert ok.outcome == "ok"
    assert ok.features[0].attributes == {"parcel_id": "15134280190000", "tax_rate": 0.009611}
    assert _ledger(enabled) == [("slco-gis", "apps.saltlakecounty.gov", "ok")]


def test_disabled_provider_gives_off(db: dict[str, Any]) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"features": []})

    # The provider rows stay disabled after install.
    result = _run(db, handler, UDOT, radius_query(LON, LAT, 1609))
    assert result.outcome == "off"
    assert calls == []


def test_http_403_gives_blocked_and_pauses_the_provider(enabled: dict[str, Any]) -> None:
    result = _run(
        enabled, lambda _r: httpx.Response(403, content=b"Forbidden"), UDOT, radius_query(LON, LAT, 805)
    )
    assert result.outcome == "blocked"
    assert result.requests_made == 1
    paused = _query(
        enabled["dsn"],
        "SELECT paused_until > now(), block_count FROM jobs.provider WHERE key = 'arcgis-services'",
    )
    assert paused == [(True, 1)]
    # The next query of the paused provider sends no request.
    again = _run(
        enabled, lambda _r: httpx.Response(200, json={"features": []}), UDOT, radius_query(LON, LAT, 805)
    )
    assert again.outcome == "blocked" and again.requests_made == 0
    assert [row[2] for row in _ledger(enabled)] == ["http_error"]


def test_error_object_with_http_200_through_the_chain(enabled: dict[str, Any]) -> None:
    body = (FIXTURES / "udot_error.json").read_bytes()
    result = _run(enabled, lambda _r: httpx.Response(200, content=body), UDOT, radius_query(LON, LAT, 805))
    assert result.outcome == "error" and result.http_status == 200
    assert json.loads(body)["error"]["code"] == 400
    assert (result.error_text or "").startswith("ArcGIS error 400")
