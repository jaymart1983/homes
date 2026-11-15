"""Fixtures for the budget tests of work package L2.

The database tests run only when SCOUT_TEST_PG_URL is set (see tests/jobs/conftest.py).
scout/ops/ci/egress.sh starts an empty postgis/postgis:16-3.6 server and sets the variable.

This file uses the session database of the worker tests. Each test connects as scout_worker,
so the tests also prove the grants of the worker role.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Iterator

import psycopg
import pytest

from tests.jobs import fakes

# The worker fixtures: the session database, the superuser connection and the test sink.
from tests.jobs.conftest import CLEAN_SQL, database, superuser, test_sink  # noqa: F401

PROVIDER = "l2-test"
HOST = "api.l2.invalid"

#: A provider with the prefix realtyapi- uses paid credits. The budget module refuses billing mode free.
#: The tests thus give these rows credits mode at the price floor (0.005 USD) and the code ceiling.
L2_CLEAN_SQL = f"""
DELETE FROM jobs.provider_usage;
DELETE FROM jobs.provider_reservation;
INSERT INTO jobs.provider (key, name, hosts) VALUES ('{PROVIDER}', 'L2 test provider', '{{{HOST}}}')
  ON CONFLICT (key) DO NOTHING;
UPDATE jobs.provider
   SET billing_mode = 'free', credit_price_usd = NULL, credits_per_request = 1, plan_fee_usd = NULL,
       plan_included = NULL, overage_price_usd = NULL, monthly_cap_usd = NULL, cost_per_request_usd = 0,
       daily_request_budget = NULL, monthly_request_limit = NULL, daily_credit_limit = NULL,
       first_load_daily_credit_limit = NULL, budget_phase = 'steady', alert_target_credits = NULL,
       billing_cycle_day = NULL;
UPDATE jobs.provider SET billing_mode = 'credits', credit_price_usd = 0.005
 WHERE starts_with(key, 'realtyapi-');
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
    """Empty the test tables and reset the budget settings. Yield the DSNs."""
    with psycopg.connect(database["dsn"], autocommit=True) as conn:
        conn.execute(L2_CLEAN_SQL)  # type: ignore[arg-type]
        conn.execute(CLEAN_SQL)  # type: ignore[arg-type]
    fakes.reset()
    yield database
