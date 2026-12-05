"""Unit tests of the import of stored search pages (scout.connectors.realtyapi_redfin_search_import).

The tests use small synthetic pages. No test reads a real listing file and no test opens a connection.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scout.connectors import realtyapi_redfin as r
from scout.connectors import realtyapi_redfin_detail as d
from scout.connectors import realtyapi_redfin_search_import as si
from scout.ingest import reconcile, registry
from scout.ingest.connector import SkipRecord
from scout.ingest.context import RunContext
from tests.connectors.test_realtyapi_redfin import (
    FIXTURES,
    LEHI,
    MIDVALE,
    NOW,
    SARATOGA_SPRINGS,
    make_home,
    page,
)


class NoNetwork:
    """ctx.http of the tests. Each use fails the test."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"The import used ctx.http.{name}. It must send no request.")


def ctx() -> RunContext:
    return RunContext(
        run_id=1,
        run_kind=si.IMPORT_RUN_KIND,
        source_id=1,
        connector_key=si.CONNECTOR_KEY,
        provider_key=None,
        area=None,
        params={},
        http=NoNetwork(),  # type: ignore[arg-type]
    )


def write(folder: Path, name: str, body: dict[str, Any], *, gz: bool = False) -> Path:
    path = folder / name
    data = json.dumps(body).encode()
    path.write_bytes(gzip.compress(data) if gz else data)
    return path


@pytest.fixture(scope="module")
def areas() -> r.AreaIndex:
    return r.AreaIndex.from_seed()


@pytest.fixture
def no_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make each socket connect fail. The import must open no connection."""

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The import opened a socket connection.")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def importer(folder: Path, areas: r.AreaIndex) -> si.SearchPageImportConnector:
    return si.SearchPageImportConnector(folder, areas=areas, stored_property_ids=set(), now=NOW)


def test_the_import_has_no_provider_and_is_not_registered() -> None:
    assert si.SearchPageImportConnector.provider_key is None
    assert si.SearchPageImportConnector.run_kind == "import"
    assert si.SearchPageImportConnector.source_slug == "realtyapi-redfin"
    with pytest.raises(registry.UnknownConnectorError):
        registry.get_connector(si.CONNECTOR_KEY)
    # The search connector keeps its provider.
    assert r.RealtyApiRedfinConnector.provider_key == "realtyapi-redfin"


def test_page_files_reads_only_search_pages_in_page_order(tmp_path: Path) -> None:
    for name in ("slco_p10.json", "slco_p2.json", "ada_p1.json.gz", "lehi_p1.json", "ids_band225.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    (tmp_path / "Slco_p3.json").write_text("{}", encoding="utf-8")
    (tmp_path / "detail").mkdir()
    (tmp_path / "detail" / "x_p1.json").write_text("{}", encoding="utf-8")
    (tmp_path / "notes_p1.txt").write_text("x", encoding="utf-8")
    files = si.page_files(tmp_path)
    assert [f.path.name for f in files] == ["ada_p1.json.gz", "lehi_p1.json", "slco_p2.json", "slco_p10.json"]
    assert [(f.name, f.page) for f in files] == [("ada", 1), ("lehi", 1), ("slco", 2), ("slco", 10)]


def test_read_page_file_reads_gzip_and_refuses_bad_json(tmp_path: Path) -> None:
    body = page(make_home("990950001"))
    assert si.read_page_file(write(tmp_path, "a_p1.json.gz", body, gz=True)) == body
    bad = tmp_path / "a_p2.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        si.read_page_file(bad)


async def _fetch_all(conn: si.SearchPageImportConnector, run: RunContext) -> list[Any]:
    items = []
    for request in conn.plan(None, {}):
        items.extend(await conn.fetch(run, request))
    return items


def test_fetch_reads_the_files_with_the_search_rules_and_sends_nothing(
    tmp_path: Path, areas: r.AreaIndex, no_socket: None
) -> None:
    write(tmp_path, "slco_p1.json", page(make_home("990950001"), make_home("990950002", at=SARATOGA_SPRINGS)))
    # The same property on a later page of another area is a duplicate of the run.
    write(tmp_path, "zlehi_p1.json", page(make_home("990950001"), make_home("990950003", at=LEHI)))
    conn = importer(tmp_path, areas)
    conn.files = si.page_files(tmp_path)
    run = ctx()
    items = asyncio.run(_fetch_all(conn, run))
    assert [i.external_id for i in items] == ["redfin:990950001", "redfin:990950002", "redfin:990950003"]
    assert all(i.hash_basis is not None for i in items)
    assert conn.stats.duplicates == 1 and conn.stats.unique_rows == 3 and conn.stats.pages == 2
    # Module rule 5: no part read and no complete pull.
    assert conn.stats.part_reads == {} and run.complete_pull is False

    # normalize() is the one of the search connector: area filter (no price band since 2026-11-20).
    assert conn.normalize(items[0])[0].data["collect_area_slug"] == "ut-salt-lake-county"
    with pytest.raises(SkipRecord, match="outside_area"):
        conn.normalize(items[1])


def test_a_row_that_an_ok_pull_run_saw_later_is_skipped(tmp_path: Path, areas: r.AreaIndex) -> None:
    path = write(tmp_path, "slco_p1.json", page(make_home("990950011"), make_home("990950012")))
    saved = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    os.utime(path, (saved.timestamp(), saved.timestamp()))
    conn = importer(tmp_path, areas)
    conn.files = si.page_files(tmp_path)
    conn._pulled = {
        "redfin:990950011": saved + timedelta(days=1),  # Newer: skip.
        "redfin:990950012": saved - timedelta(days=1),  # Older: import.
    }
    items = asyncio.run(_fetch_all(conn, ctx()))
    assert [i.external_id for i in items] == ["redfin:990950012"]
    assert conn.import_stats.newer_skipped == 1


def test_a_page_that_fails_the_schema_check_stops_the_import(tmp_path: Path, areas: r.AreaIndex) -> None:
    bad = json.loads((FIXTURES / "search_page_3pct_bad.json").read_text(encoding="utf-8"))
    write(tmp_path, "slco_p1.json", bad)
    conn = importer(tmp_path, areas)
    conn.files = si.page_files(tmp_path)
    with pytest.raises(si.SearchImportError, match="slco_p1.json fails the schema check"):
        asyncio.run(_fetch_all(conn, ctx()))


def test_finish_queues_details_and_does_not_reconcile(
    tmp_path: Path, areas: r.AreaIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_reconcile(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The import must not reconcile.")

    calls: list[Any] = []

    async def fake_queue(conn: Any) -> d.QueueResult:
        calls.append(conn)
        return d.QueueResult(queued=2)

    monkeypatch.setattr(reconcile, "reconcile_run", no_reconcile)
    monkeypatch.setattr(d, "queue_details", fake_queue)
    conn = importer(tmp_path, areas)
    run = ctx()
    asyncio.run(conn.finish("db", run))  # type: ignore[arg-type]
    assert calls == ["db"] and conn.detail_queue == d.QueueResult(queued=2)
    assert conn.reconcile is None and run.complete_pull is False


def test_a_midvale_row_gives_a_listing_candidate(tmp_path: Path, areas: r.AreaIndex) -> None:
    write(tmp_path, "slco_p1.json", page(make_home("990950021", at=MIDVALE)))
    conn = importer(tmp_path, areas)
    conn.files = si.page_files(tmp_path)
    (item,) = asyncio.run(_fetch_all(conn, ctx()))
    (candidate,) = conn.normalize(item)
    assert candidate.entity_type == "listing"
    assert candidate.data["redfin_property_id"] == "990950021"
