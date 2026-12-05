"""Runs of the Census ACS connector against a real database (work package OPT-HEAT).

The tests need SCOUT_TEST_PG_URL (see conftest.py). The egress client is a fake. It sends no request.
The fixtures hold synthetic values in the form of Census Data API responses.

Checks (tests/app/test_opt_heat_db.py checks the install defaults):
- A run with the provider off ends "blocked" and sends 0 requests.
- A run with the provider on writes core.area_metric rows with source and period. A second run with the
  same data changes no row.
- The key is in no stored row: raw.record, jobs.run, jobs.request_log.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from scout.connectors import census_acs as acs
from scout.ingest.provider_state import GLOBAL_PAUSE_KEY
from scout.ingest.runner import RunError, execute_run
from tests.jobs import fakes

FIXTURES = Path(__file__).resolve().parents[1] / "connectors" / "fixtures"
TEST_KEY = "censusrunkey" + "1" * 28  # Not a real key. Low entropy for the secret scan.
AREAS = ("ut-salt-lake-county", "ut-lehi", "id-boise")


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class RecordingEgress(fakes.FakeEgress):
    """FakeEgress that also keeps the keyword arguments of each request."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.kwargs: list[dict[str, Any]] = []

    async def request(self, method: str, url: str, *, provider_key: str, run_id: int | None, **kwargs: Any):
        self.kwargs.append(kwargs)
        return await super().request(method, url, provider_key=provider_key, run_id=run_id)


def one(conn: psycopg.Connection, query: str, *args: object) -> Any:
    row = conn.execute(query, args).fetchone()  # type: ignore[arg-type]
    assert row is not None
    return row[0]


@pytest.fixture
def areas(superuser: psycopg.Connection) -> Iterator[dict[str, int]]:
    """Insert three test areas. Remove the measures and the areas after the test."""

    def clean() -> None:
        # The runs refer to the areas. The db fixture empties these tables before each test too.
        superuser.execute("DELETE FROM core.area_metric")
        superuser.execute("DELETE FROM jobs.request_log")
        superuser.execute("DELETE FROM raw.record")
        superuser.execute("DELETE FROM jobs.run")
        superuser.execute("DELETE FROM core.area WHERE slug = ANY(%s)", (list(AREAS),))

    clean()
    ids = {}
    for n, slug in enumerate(AREAS):
        ids[slug] = one(
            superuser,
            """
            INSERT INTO core.area (slug, name, kind, region, geom, source_id, created_by, updated_by)
            SELECT %s, %s, 'city', %s,
                   ST_Multi(ST_MakeEnvelope(%s, 40, %s, 41, 4326))::geography, s.id, 'test', 'test'
              FROM core.source s WHERE s.slug = 'census-acs'
            RETURNING id
            """,
            slug,
            slug.upper(),
            "boise" if slug.startswith("id-") else "utah",
            -112.0 + n,
            -111.5 + n,
        )
    yield ids
    clean()


@pytest.fixture
def live(superuser: psycopg.Connection) -> psycopg.Connection:
    superuser.execute("UPDATE jobs.provider SET enabled = true WHERE key = 'census-acs'")
    superuser.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    return superuser


def connector() -> acs.CensusAcsConnector:
    full = acs.load_geographies()
    config = acs.GeographyConfig(
        full.dataset, full.year, tuple(g for g in full.areas if g.area_slug in AREAS)
    )
    return acs.CensusAcsConnector(config=config, env={acs.KEY_ENV: TEST_KEY})


# Plan order: (16, place), (49, county), (49, place).
RESPONSES = [
    fakes.FakeResponse(200, body=fixture("census_acs_id_place.json")),
    fakes.FakeResponse(200, body=fixture("census_acs_ut_county.json")),
    fakes.FakeResponse(200, body=fixture("census_acs_ut_place.json")),
]


def run(dsn: str, responses: list[fakes.FakeResponse], *, area_id: int | None = None):
    async def go():  # type: ignore[no-untyped-def]
        pool = fakes.worker_pool(dsn)
        await pool.open(wait=True)
        try:
            egress = RecordingEgress(pool, responses)
            result = await execute_run(pool, connector(), area_id=area_id, egress=egress)
            return result, egress
        finally:
            await pool.close()

    return asyncio.run(go())


def test_disabled_provider_sends_no_request(db: dict[str, str], superuser: psycopg.Connection, areas) -> None:
    superuser.execute("UPDATE ops.setting SET value = 'false' WHERE key = %s", (GLOBAL_PAUSE_KEY,))
    result, egress = run(db["worker"], RESPONSES)
    assert result.outcome == "blocked"
    assert egress.calls == []
    assert one(superuser, "SELECT count(*) FROM jobs.request_log") == 0
    assert one(superuser, "SELECT count(*) FROM core.area_metric") == 0


def test_global_pause_sends_no_request(db: dict[str, str], superuser: psycopg.Connection, areas) -> None:
    superuser.execute("UPDATE jobs.provider SET enabled = true WHERE key = 'census-acs'")
    result, egress = run(db["worker"], RESPONSES)
    assert result.outcome == "blocked"
    assert egress.calls == []


def test_run_writes_area_metrics(db: dict[str, str], live: psycopg.Connection, areas: dict[str, int]) -> None:
    result, egress = run(db["worker"], RESPONSES)
    assert result.outcome == "ok", result.error
    assert result.requests_made == 3
    assert [u for _, u in egress.calls] == ["https://api.census.gov/data/2024/acs/acs5"] * 3
    assert all(k["params"]["key"] == TEST_KEY for k in egress.kwargs)
    assert result.counters.records_seen == 3
    rows = live.execute(
        """
        SELECT a.slug, m.metric_key, m.value, m.period_start::text, s.slug, m.run_id
          FROM core.area_metric m
          JOIN core.area a ON a.id = m.area_id
          JOIN core.source s ON s.id = m.source_id
        """
    ).fetchall()
    by = {(r[0], r[1]): r for r in rows}
    assert {r[4] for r in rows} == {"census-acs"}
    assert {r[3] for r in rows} == {"2020-01-01"}
    assert {r[5] for r in rows} == {result.run_id}
    assert float(by[("ut-lehi", "acs_population")][2]) == 95000
    assert float(by[("ut-salt-lake-county", "acs_population")][2]) == 1200000
    assert float(by[("id-boise", "acs_median_household_income")][2]) == 81000
    assert len([r for r in rows if r[0] == "ut-lehi"]) == len(acs.MEASURES)
    # The key is in no stored row.
    for query in (
        "SELECT coalesce(string_agg(payload::text || coalesce(source_url, ''), ' '), '') FROM raw.record",
        "SELECT coalesce(string_agg(row_to_json(r)::text, ' '), '') FROM jobs.run r",
        "SELECT coalesce(string_agg(row_to_json(l)::text, ' '), '') FROM jobs.request_log l",
    ):
        assert TEST_KEY not in one(live, query)
    assert one(live, "SELECT array_agg(DISTINCT host) FROM jobs.request_log") == ["api.census.gov"]
    assert (
        one(live, "SELECT count(*) FROM raw.record WHERE entity_type = 'area' AND parse_status = 'ok'") == 3
    )

    # A second run with the same data changes no measure.
    again, _ = run(db["worker"], RESPONSES)
    assert again.outcome == "ok"
    assert again.counters.rows_created == 0 and again.counters.rows_updated == 0
    assert one(live, "SELECT count(DISTINCT run_id) FROM core.area_metric") == 1


def test_run_for_one_area_sends_one_request(
    db: dict[str, str], live: psycopg.Connection, areas: dict[str, int]
) -> None:
    result, egress = run(db["worker"], [RESPONSES[2]], area_id=areas["ut-lehi"])
    assert result.outcome == "ok", result.error
    assert len(egress.calls) == 1
    assert one(live, "SELECT count(DISTINCT area_id) FROM core.area_metric") == 1


def test_redirect_ends_the_run_with_no_data(db: dict[str, str], live: psycopg.Connection, areas) -> None:
    with pytest.raises(RunError) as info:
        run(db["worker"], [fakes.FakeResponse(302, body=None)])
    assert info.value.result.outcome == "error"
    assert "redirect" in (info.value.result.error or "")
    assert one(live, "SELECT count(*) FROM core.area_metric") == 0


def test_block_status_pauses_the_provider(db: dict[str, str], live: psycopg.Connection, areas) -> None:
    result, _ = run(db["worker"], [fakes.FakeResponse(429, body=None)])
    assert result.outcome == "blocked"
    assert one(live, "SELECT paused_until > now() FROM jobs.provider WHERE key = 'census-acs'") is True
