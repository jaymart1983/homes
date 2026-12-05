"""Fixtures of the Zillow database tests (work package Z-01).

The database tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/zillow.sh starts an empty
postgis/postgis:16-3.6 server and sets the variable. Each test connects as scout_worker, so the tests
also prove the grants of the worker role. No test sends a request to the network.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Iterator

import psycopg
import pytest

from tests.jobs import fakes

# The worker fixtures: the session database and the superuser connection.
from tests.jobs.conftest import CLEAN_SQL, database, superuser, test_sink  # noqa: F401

# A square around downtown Salt Lake City. The test uses the real slug of the collection area.
AREA_WKT = "SRID=4326;MULTIPOLYGON(((-111.95 40.70,-111.83 40.70,-111.83 40.82,-111.95 40.82,-111.95 40.70)))"
CITY_WKT = "SRID=4326;MULTIPOLYGON(((-111.93 40.72,-111.85 40.72,-111.85 40.80,-111.93 40.80,-111.93 40.72)))"

Z01_CLEAN_SQL = f"""
DELETE FROM core.listing_zillow;
DELETE FROM core.listing_source_price;
DELETE FROM core.listing_event WHERE listing_id IN (
  SELECT id FROM core.listing WHERE created_by IN ('connector:realtyapi-zillow', 'test:z01'));
DELETE FROM core.listing_external_id WHERE listing_id IN (
  SELECT id FROM core.listing WHERE created_by IN ('connector:realtyapi-zillow', 'test:z01'));
DELETE FROM core.listing WHERE created_by IN ('connector:realtyapi-zillow', 'test:z01');
DELETE FROM jobs.search_part WHERE provider_key = 'realtyapi-zillow';
DELETE FROM jobs.provider_usage WHERE provider_key IN ('realtyapi-zillow', 'realtyapi-redfin');
DELETE FROM jobs.egress_host;
INSERT INTO core.source (slug, name, kind, trust_rank)
  VALUES ('realtyapi-redfin', 'Redfin test source', 'api', 50)
  ON CONFLICT (slug) DO NOTHING;
INSERT INTO core.area (slug, name, kind, region, geom, collect, source_id, created_by, updated_by)
  SELECT 'ut-salt-lake-county', 'Salt Lake County', 'county', 'utah', '{AREA_WKT}'::geography, true,
         id, 'test:z01', 'test:z01' FROM core.source WHERE slug = 'realtyapi-redfin'
  ON CONFLICT (slug) DO NOTHING;
INSERT INTO core.area (slug, name, kind, region, geom, collect, source_id, created_by, updated_by)
  SELECT 'ut-z01-test-city', 'Test City', 'city', 'utah', '{CITY_WKT}'::geography, false,
         id, 'test:z01', 'test:z01' FROM core.source WHERE slug = 'realtyapi-redfin'
  ON CONFLICT (slug) DO NOTHING;
-- Billing mode credits with the price floor of L2. Phase 1 refuses billing mode free for a paid provider.
UPDATE jobs.provider
   SET enabled = false, min_gap_ms = 0, daily_credit_limit = 120, monthly_request_limit = 2500,
       paused_until = NULL, block_count = 0, billing_mode = 'credits', credit_price_usd = 0.005
 WHERE key = 'realtyapi-zillow';
"""


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> bool | None:
    """Run each "async def" test of this folder in a new event loop. The project has no asyncio plugin."""
    if not inspect.iscoroutinefunction(pyfuncitem.obj):
        return None
    args = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}
    asyncio.run(pyfuncitem.obj(**args))
    return True


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, str]]:  # noqa: F811
    """Empty the Z-01 rows and the worker tables. Yield the DSNs."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(Z01_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
    fakes.reset()
    yield database
