"""Database tests of the layer catalog seed and the metadata check (work package AI-2).

Acceptance check: "One metadata request for each row confirms each out_fields entry before the row
becomes active." These tests prove it with the real migrations, the real seed and the full egress chain
(GatedHttp, BudgetedClient, EgressHttpClient with the provider rows of migrations 0350 and 0360):
- After the seed, each layer is off. A layer cannot become active or stale with no confirmed check.
- The check sends exactly one metadata request (f=json) for each layer. Each layer that matches the
  metadata of the AI-2 research gets its planned state: 48 active, 3 stale.
- A second check sends 0 requests. A missing field keeps a layer off. A disabled provider sends nothing.
- A change of a field list sets the layer off again. A new seed load keeps a state that an admin set.
- A check of a layer that has a confirmed check keeps a state that an admin set (--recheck).

The tests run only when SCOUT_TEST_PG_URL is set. scout/ops/ci/records.sh starts an empty
postgis/postgis:16-3.6 server and sets the variable. The check connects as scout_worker.
No test sends a request to the network. Each request goes to an httpx.MockTransport.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from scout.egress.budget import BudgetedClient
from scout.egress.http import EgressHttpClient
from scout.records.gis_layer_check import FAILED, NOT_CHECKED, PASSED, CheckReport, check_layers
from scout.records.gis_layers_seed import SEED_FILE, load_catalog

# The session database with all migrations, from the worker tests.
from tests.jobs.conftest import database  # noqa: F401

METADATA = Path(__file__).parent / "fixtures" / "gis_layer_metadata_2026-11-14.json"
ACTOR = "test:ai-2"
CATALOG = load_catalog()
KEYS = [layer.key for layer in CATALOG.layers]
PROVIDERS = sorted({layer.provider for layer in CATALOG.layers})

Handler = Callable[[httpx.Request], httpx.Response]


def _sql(dsn: str, query: str, *args: object) -> list[tuple[Any, ...]]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        cur = conn.execute(query, args)  # type: ignore[arg-type]
        return cur.fetchall() if cur.description else []


@pytest.fixture
def db(database: dict[str, str]) -> Iterator[dict[str, str]]:  # noqa: F811
    """Load the seed and reset the AI-2 layers to "not checked". Enable the providers until the end."""
    dsn = database["dsn"]
    seed_sql = SEED_FILE.read_text(encoding="utf-8")
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(seed_sql)  # type: ignore[arg-type]
        params = {"a": ACTOR, "p": PROVIDERS, "k": KEYS}
        for statement in (
            "DELETE FROM jobs.request_log"
            " WHERE run_id IN (SELECT id FROM jobs.run WHERE requested_by = %(a)s)",
            "DELETE FROM jobs.run WHERE requested_by = %(a)s",
            "DELETE FROM jobs.egress_host",
            "DELETE FROM jobs.provider_usage WHERE provider_key = ANY (%(p)s)",
            """UPDATE core.gis_layer SET fields_checked_at = NULL, state = 'off',
                      fields_check_note = 'Waiting for the metadata check.'
                WHERE key = ANY (%(k)s)""",
            "UPDATE ops.setting SET value = 'false', updated_by = %(a)s WHERE key = 'egress.global_pause'",
            """UPDATE jobs.provider SET enabled = true, min_gap_ms = 0, paused_until = NULL,
                      pause_reason = NULL, block_count = 0
                WHERE key = ANY (%(p)s)""",
        ):
            conn.execute(statement, params)  # type: ignore[arg-type]
    try:
        yield database
    finally:
        _sql(dsn, "UPDATE jobs.provider SET enabled = false WHERE key = ANY (%s)", PROVIDERS)


def _metadata_handler(calls: list[httpx.Request], changes: dict[str, Any] | None = None) -> Handler:
    layers = json.loads(METADATA.read_text(encoding="utf-8"))["layers"]
    by_url = {unquote(url): doc for url, doc in layers.items()}
    for url, doc in (changes or {}).items():
        by_url[url] = doc

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        url = unquote(str(request.url.copy_with(query=None)))
        if url not in by_url:
            return httpx.Response(404, json={"error": {"code": 404, "message": "Not found"}})
        return httpx.Response(200, json=by_url[url])

    return handler


def _run(dsn_worker: str, handler: Handler, **kwargs: Any) -> CheckReport:
    async def go() -> CheckReport:
        pool = AsyncConnectionPool(
            dsn_worker, kwargs={"autocommit": True}, min_size=1, max_size=8, open=False
        )
        await pool.open(wait=True, timeout=30)
        egress = EgressHttpClient(pool, container="worker", transport=httpx.MockTransport(handler))
        try:
            return await check_layers(pool, BudgetedClient(pool, egress), actor=ACTOR, **kwargs)
        finally:
            await egress.aclose()
            await pool.close()

    return asyncio.run(go())


def _states(dsn: str) -> dict[str, tuple[str, bool]]:
    rows = _sql(
        dsn, "SELECT key, state, fields_checked_at IS NOT NULL FROM core.gis_layer WHERE key = ANY (%s)", KEYS
    )
    return {r[0]: (r[1], r[2]) for r in rows}


def test_seed_loads_each_layer_off_and_is_idempotent(db: dict[str, str]) -> None:
    dsn = db["dsn"]
    seed_sql = SEED_FILE.read_text(encoding="utf-8")
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(seed_sql)  # type: ignore[arg-type]
        conn.execute(seed_sql)  # type: ignore[arg-type]
    states = _states(dsn)
    assert len(states) == 51
    assert set(states.values()) == {("off", False)}
    rows = _sql(
        dsn,
        "SELECT count(*) FILTER (WHERE planned_state = 'stale'), count(DISTINCT provider_key),"
        " count(*) FILTER (WHERE source_slug IS NULL), count(*) FILTER (WHERE geometry_type IS NULL)"
        " FROM core.gis_layer WHERE key = ANY (%s)",
        KEYS,
    )
    assert rows == [(3, 11, 0, 0)]
    # Each provider of the catalog is off after install.
    assert _sql(dsn, "SELECT count(*) FROM jobs.provider WHERE key = ANY (%s)", PROVIDERS) == [(11,)]


def test_no_active_layer_without_a_check(db: dict[str, str]) -> None:
    with psycopg.connect(db["dsn"], autocommit=True) as conn:
        for state in ("active", "stale"):
            with pytest.raises(psycopg.errors.CheckViolation, match="gis_layer_checked_before_use"):
                conn.execute("UPDATE core.gis_layer SET state = %s WHERE key = 'udot_projects'", (state,))
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                """INSERT INTO core.gis_layer (key, provider_key, parts, item_table, item_kind, url,
                                               area_slugs, query_mode, out_fields, field_map, state)
                   VALUES ('ai2_test', 'arcgis-services', '{activity}', 'activity_item', 'closure',
                           'https://services.arcgis.com/pA2nEVnB6tquxgOW/x/FeatureServer/9', '{ut-lehi}',
                           'radius', '{A}', '{"title": "A"}', 'active')"""
            )


def test_check_sends_one_request_for_each_layer_and_sets_the_planned_state(db: dict[str, str]) -> None:
    dsn = db["dsn"]
    calls: list[httpx.Request] = []
    report = _run(db["worker"], _metadata_handler(calls))
    assert report.failed == [] and report.not_checked == [], [
        o for o in report.outcomes if o.result != PASSED
    ]
    assert sorted(report.passed) == sorted(KEYS)
    # Exactly one metadata request for each layer, with f=json and no other parameter.
    assert len(calls) == len(KEYS)
    assert {unquote(str(c.url.copy_with(query=None))) for c in calls} == {
        layer.url for layer in CATALOG.layers
    }
    assert all(dict(c.url.params) == {"f": "json"} and c.method == "GET" for c in calls)

    states = _states(dsn)
    stale = {k for k, (s, _) in states.items() if s == "stale"}
    assert stale == {"slc_petitions", "slc_bldg_permits", "mag_roadway"}
    assert all(checked for _, checked in states.values())
    assert {s for s, _ in states.values()} == {"active", "stale"}

    # The ledger has one "ok" row for each request. The run counts the requests.
    run_id = report.run_id
    assert _sql(
        dsn, "SELECT outcome, count(*) FROM jobs.request_log WHERE run_id = %s GROUP BY 1", run_id
    ) == [("ok", len(KEYS))]
    assert _sql(dsn, "SELECT kind, outcome, requests_made FROM jobs.run WHERE id = %s", run_id) == [
        ("enrich", "ok", len(KEYS))
    ]

    # A second check finds no layer to check and sends 0 requests.
    calls.clear()
    again = _run(db["worker"], _metadata_handler(calls))
    assert again.run_id is None and again.outcomes == [] and calls == []


def test_missing_field_keeps_the_layer_off(db: dict[str, str]) -> None:
    dsn = db["dsn"]
    layer = CATALOG.layer("udot_projects")
    doc = json.loads(METADATA.read_text(encoding="utf-8"))["layers"][layer.url]
    broken = copy.deepcopy(doc)
    broken["fields"] = [f for f in broken["fields"] if f["name"] != "pin_stat_nm"]
    wrong_id = copy.deepcopy(
        json.loads(METADATA.read_text(encoding="utf-8"))["layers"][CATALOG.layer("slc_closures").url]
    )
    wrong_id["id"] = 0
    calls: list[httpx.Request] = []
    report = _run(
        db["worker"],
        _metadata_handler(calls, {layer.url: broken, CATALOG.layer("slc_closures").url: wrong_id}),
        keys=["udot_projects", "slc_closures", "boise_flu"],
    )
    results = {o.key: o for o in report.outcomes}
    assert results["udot_projects"].result == FAILED and "pin_stat_nm" in results["udot_projects"].note
    assert results["slc_closures"].result == FAILED and "layer id 0" in results["slc_closures"].note
    assert results["boise_flu"].result == PASSED
    assert len(calls) == 3
    states = _states(dsn)
    assert states["udot_projects"] == ("off", False)
    assert states["slc_closures"] == ("off", False)
    assert states["boise_flu"] == ("active", True)
    note = _sql(dsn, "SELECT fields_check_note FROM core.gis_layer WHERE key = 'udot_projects'")[0][0]
    assert "pin_stat_nm" in note


def test_disabled_provider_sends_no_request(db: dict[str, str]) -> None:
    dsn = db["dsn"]
    _sql(dsn, "UPDATE jobs.provider SET enabled = false WHERE key = 'achd-gis'")
    achd = [layer.key for layer in CATALOG.layers if layer.provider == "achd-gis"]
    calls: list[httpx.Request] = []
    report = _run(db["worker"], _metadata_handler(calls), keys=[*achd, "compass_tip"])
    results = {o.key: o.result for o in report.outcomes}
    assert {k: results[k] for k in achd} == dict.fromkeys(achd, NOT_CHECKED)
    assert results["compass_tip"] == PASSED
    assert len(calls) == 1
    assert all(_states(dsn)[k] == ("off", False) for k in achd)
    assert _sql(dsn, "SELECT outcome FROM jobs.run WHERE id = %s", report.run_id) == [("error",)]


def test_http_errors(db: dict[str, str]) -> None:
    dsn = db["dsn"]

    def handler(request: httpx.Request) -> httpx.Response:
        if "Lehi_Zoning" in str(request.url):
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json={"error": {"code": 499, "message": "Token Required"}})

    report = _run(db["worker"], handler, keys=["lehi_zoning", "lehi_subdivisions"])
    results = {o.key: o for o in report.outcomes}
    assert results["lehi_zoning"].result == NOT_CHECKED
    assert results["lehi_subdivisions"].result == FAILED and "499" in results["lehi_subdivisions"].note
    assert _states(dsn)["lehi_zoning"] == ("off", False)


def test_field_change_and_seed_reload(db: dict[str, str]) -> None:
    dsn = db["dsn"]
    report = _run(db["worker"], _metadata_handler([]), keys=["udot_projects", "boise_flu", "slc_petitions"])
    assert sorted(report.passed) == ["boise_flu", "slc_petitions", "udot_projects"]

    # A change of a field list sets the layer off again (trigger of migration 0350).
    _sql(
        dsn,
        "UPDATE core.gis_layer SET out_fields = array_append(out_fields, 'route_name')"
        " WHERE key = 'udot_projects'",
    )
    # An admin sets a checked layer off. The next seed load keeps that state.
    _sql(
        dsn,
        "UPDATE core.gis_layer SET state = 'off', state_note = 'Admin: off for a test.'"
        " WHERE key = 'boise_flu'",
    )
    assert _states(dsn)["udot_projects"] == ("off", False)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(SEED_FILE.read_text(encoding="utf-8"))  # type: ignore[arg-type]
    states = _states(dsn)
    assert states["udot_projects"] == ("off", False)  # The seed restored the field list. A new check is due.
    assert states["boise_flu"] == ("off", True)
    assert _sql(dsn, "SELECT state_note FROM core.gis_layer WHERE key = 'boise_flu'") == [
        ("Admin: off for a test.",)
    ]
    assert states["slc_petitions"] == ("stale", True)
    assert _sql(
        dsn, "SELECT out_fields @> '{route_name}' FROM core.gis_layer WHERE key = 'udot_projects'"
    ) == [(False,)]


def test_recheck_keeps_a_state_that_an_admin_set(db: dict[str, str]) -> None:
    dsn = db["dsn"]
    keys = ["boise_flu", "udot_projects", "slc_petitions"]
    report = _run(db["worker"], _metadata_handler([]), keys=keys)
    assert sorted(report.passed) == sorted(keys)
    assert _states(dsn)["boise_flu"] == ("active", True)

    # An admin sets one checked layer off and one checked layer stale.
    _sql(
        dsn,
        "UPDATE core.gis_layer SET state = 'off', state_note = 'Admin: off for a test.'"
        " WHERE key = 'boise_flu'",
    )
    _sql(dsn, "UPDATE core.gis_layer SET state = 'stale' WHERE key = 'udot_projects'")
    before = _sql(dsn, "SELECT fields_checked_at FROM core.gis_layer WHERE key = 'boise_flu'")[0][0]

    # A check of all layers and a check of one layer keep the admin state.
    for kwargs in ({"keys": keys}, {"keys": ["boise_flu"]}):
        calls: list[httpx.Request] = []
        again = _run(db["worker"], _metadata_handler(calls), recheck=True, **kwargs)
        assert sorted(again.passed) == sorted(kwargs["keys"])
        assert len(calls) == len(kwargs["keys"])
        states = _states(dsn)
        assert states["boise_flu"] == ("off", True)
        assert states["udot_projects"] == ("stale", True)
        assert states["slc_petitions"] == ("stale", True)
    # The passed check stores the new check time.
    after = _sql(dsn, "SELECT fields_checked_at, state_note FROM core.gis_layer WHERE key = 'boise_flu'")[0]
    assert after[0] > before and after[1] == "Admin: off for a test."

    # A failed check removes the confirmed check. The next passed check sets the planned state again.
    layer = CATALOG.layer("boise_flu")
    broken = copy.deepcopy(json.loads(METADATA.read_text(encoding="utf-8"))["layers"][layer.url])
    broken["fields"] = []
    failed = _run(db["worker"], _metadata_handler([], {layer.url: broken}), recheck=True, keys=["boise_flu"])
    assert failed.failed == ["boise_flu"]
    assert _states(dsn)["boise_flu"] == ("off", False)
    _run(db["worker"], _metadata_handler([]), keys=["boise_flu"])
    assert _states(dsn)["boise_flu"] == ("active", True)
