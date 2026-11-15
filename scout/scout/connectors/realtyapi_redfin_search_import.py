"""Import of stored RealtyAPI Redfin search pages with 0 requests (owner decision "First pull").

Owner decision "First pull" (OWNER-DECISIONS.md, 2026-11-14): the lead stored each search page of the first
pull in .realtyapi-samples/live-2026-11-14/ (<name>_p<N>.json, the full body of one /search/bylocation
response). The pipeline imports these files and sends 0 requests. Do not request the same data again.

Rules:
1. The import is one framework run of kind "import" with the source realtyapi-redfin
   (scout.ingest.runner.execute_run). The connector has no provider, so the run has no network access.
   The global pause and a disabled provider thus do not stop the import.
2. The connector is the search connector (RealtyApiRedfinConnector) with another plan() and fetch().
   plan() returns the page files. fetch() reads one file instead of a request. The page check, the
   duplicate rule, the hash basis, normalize(), the raw store and the listing sink (L6 merge) are the same as
   in a search run. The result thus equals a search run with the same rows.
3. A file name must be <name>_p<N>.json or <name>_p<N>.json.gz. Other files (ids_*.json, detail/) are not
   read. The files are read in name order, then in page order.
4. A page that fails the schema check of a search page stops the import. The run then keeps no canonical row.
5. The import does not reconcile (L7). The files are not a complete read of the search parts. Thus no
   listing gets a miss, no listing becomes off_market, and no jobs.run_area row is written.
   The run is never a complete pull (jobs.run.complete_pull is false).
6. A row is skipped when a search run of kind "pull" that ended "ok" saw the property after the page file
   was saved. That run has newer data. The import never replaces newer data with older data.
7. After the last page, finish() queues the new listings for a detail request (queue_details()), as the
   refresh job does. It does not make the detail job due.
8. A second import changes nothing: the raw store finds the same hash, and the sink finds the same Redfin id.
9. The import takes the provider lock. It does not start while another run of realtyapi-redfin is active.

Order of the first load (scout/ops/runbooks/listing-details.md):
    python -m scout.connectors.realtyapi_redfin_search_import <folder>
    python -m scout.connectors.realtyapi_redfin_detail_import <folder>/detail
No log line holds a listing value.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scout.connectors import realtyapi_redfin_detail as d
from scout.connectors.models_redfin import RowReject, SearchSchemaFailure, parse_search
from scout.connectors.realtyapi_redfin import RealtyApiRedfinConnector, _source_order
from scout.connectors.realtyapi_redfin_client import SOURCE_SLUG
from scout.ingest.connector import RawItem

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.ingest.connector import AreaRef
    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

CONNECTOR_KEY = "realtyapi-redfin-search-import"
IMPORT_RUN_KIND = "import"
ACTOR = f"import:{SOURCE_SLUG}"
_FILE_RE = re.compile(r"^([a-z0-9][a-z0-9-]*)_p([0-9]{1,4})\.json(\.gz)?$")
#: Largest file and largest JSON text that the import reads. A full page of 1,000 rows is about 10 MB.
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 256 * 1024 * 1024


class SearchImportError(RuntimeError):
    """The import cannot start or cannot read a page. The message holds no listing value."""


@dataclass(frozen=True)
class PageFile:
    """One stored search page. saved_at is the modification time of the file (the fetch time)."""

    path: Path
    name: str
    page: int
    saved_at: datetime


@dataclass
class ImportStats:
    """Counts of one import run. They hold no listing value."""

    files: int = 0
    pages_read: int = 0
    newer_skipped: int = 0


def page_files(folder: Path) -> list[PageFile]:
    """Return the search page files of the folder, sorted by name, then by page number (module rule 3)."""
    out: list[PageFile] = []
    for path in folder.iterdir():
        match = _FILE_RE.match(path.name)
        if match and path.is_file():
            saved = datetime.fromtimestamp(path.stat().st_mtime, UTC)
            out.append(PageFile(path, match.group(1), int(match.group(2)), saved))
    return sorted(out, key=lambda f: (f.name, f.page, f.path.name))


def read_page_file(path: Path) -> Any:
    """Return the JSON value of one stored page (.json or .json.gz). Raise ValueError for a bad file."""
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("The file is too large.")
    try:
        if path.name.endswith(".gz"):
            with gzip.open(path, "rb") as fh:
                text = fh.read(MAX_JSON_BYTES + 1)
        else:
            text = path.read_bytes()
    except (OSError, EOFError) as exc:
        raise ValueError(f"The file cannot be read ({type(exc).__name__}).") from None
    if len(text) > MAX_JSON_BYTES:
        raise ValueError("The file is too large.")
    try:
        return json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"The file is not valid JSON ({type(exc).__name__}).") from None


class SearchPageImportConnector(RealtyApiRedfinConnector):
    """Import of the stored search pages (module rules 1 to 9). It sends no request.

    The class is not in the connector registry. Only the command of this module starts it.
    """

    key = CONNECTOR_KEY
    source_slug = SOURCE_SLUG
    #: No provider: the gate refuses each request, and the run skips the pause and provider checks.
    provider_key = None
    run_kind = IMPORT_RUN_KIND
    max_duration_s = 6 * 3600.0

    def __init__(self, folder: Path, **kwargs: Any) -> None:
        """Give kwargs only in tests (see RealtyApiRedfinConnector). A run reads each value in prepare()."""
        super().__init__(**kwargs)
        self.folder = folder
        self.files: list[PageFile] = []
        self.import_stats = ImportStats()
        #: Redfin raw external_id -> sighting time of an "ok" pull run (module rule 6).
        self._pulled: dict[str, datetime] = {}
        #: The detail queue result of the last import. None before finish().
        self.detail_queue: d.QueueResult | None = None

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Check the folder, take the provider lock and read the state of the search connector."""
        if ctx.run_kind != IMPORT_RUN_KIND:
            raise SearchImportError("The import has no reprocess run. Start the import command again.")
        if not self.folder.is_dir():
            raise SearchImportError("The import folder does not exist.")
        self.files = page_files(self.folder)
        if not self.files:
            raise SearchImportError("The import folder has no file <name>_p<N>.json or <name>_p<N>.json.gz.")
        if not await d.take_provider_lock(conn, wait=False) or await d.listing_run_open(conn, ctx.run_id):
            raise SearchImportError(
                "Another run of the provider realtyapi-redfin is active. Start the import again later."
            )
        await super().prepare(conn, ctx)
        cur = await conn.execute(
            """
            SELECT r.external_id, r.last_seen_at
              FROM raw.record r JOIN jobs.run j ON j.id = r.last_run_id
             WHERE r.source_id = %s AND r.is_current AND j.kind = 'pull' AND j.outcome = 'ok'
            """,
            (ctx.source_id,),
        )
        self._pulled = {str(ext): seen for ext, seen in await cur.fetchall()}
        self.import_stats = ImportStats(files=len(self.files))
        self.detail_queue = None

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[PageFile]:
        """Return the page files. The import reads no search part."""
        return list(self.files)

    async def fetch(self, ctx: RunContext, request: PageFile) -> list[RawItem]:
        """Read one page file. Return one raw item for each new propertyId of the run. Send no request.

        The function never calls ctx.mark_complete() and writes no part read (module rule 5).
        """
        page = request
        try:
            data = read_page_file(page.path)
        except ValueError as exc:
            raise SearchImportError(f"The page file {page.path.name} is not valid: {exc}") from None
        try:
            result = parse_search(data)
        except SearchSchemaFailure as exc:
            raise SearchImportError(
                f"The page file {page.path.name} fails the schema check: {exc.row_count} rows, "
                f"{len(exc.rejects)} rejects. The import keeps no canonical row."
            ) from None
        self.stats.pages += 1
        self.import_stats.pages_read += 1
        self.stats.rejects_on_pages += len(result.rejects)
        for code, count in result.warnings.items():
            self.stats.warnings[f"page:{code}"] += count
        items: list[RawItem] = []
        for entry in _source_order(result.rows, result.rejects):
            item = self._reject_item(entry) if isinstance(entry, RowReject) else self._row_item(entry)
            if item is None:
                continue
            pulled = self._pulled.get(item.external_id)
            if pulled is not None and pulled > page.saved_at:
                self.import_stats.newer_skipped += 1
                continue
            items.append(item)
        return items

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Queue the new listings for a detail request. Do not reconcile (module rules 5 and 7)."""
        self.reconcile = None
        self.detail_queue = await d.queue_details(conn)
        log.info(
            "Run %s: search page import of %s files: %s rows, %s unique, %s duplicates, %s rejects, "
            "%s newer in a search run. Skipped by normalize: %s. %s listings queued for details. "
            "No reconcile. 0 requests.",
            ctx.run_id,
            self.import_stats.files,
            self.stats.rows + self.stats.reject_rows,
            self.stats.unique_rows,
            self.stats.duplicates,
            self.stats.reject_rows,
            self.import_stats.newer_skipped,
            dict(self.stats.skipped),
            self.detail_queue.queued,
        )


# ------------------------------------------------------------------------------------------ command


async def _amain(folder: Path) -> int:
    from psycopg_pool import AsyncConnectionPool

    from scout.ingest.runner import RunError, execute_run
    from scout.jobs.config import WorkerConfigError, load_worker_settings

    try:
        settings = load_worker_settings()
    except WorkerConfigError as exc:
        log.error("%s", exc)
        return 2
    pool = AsyncConnectionPool(
        settings.conninfo("scout-search-import"),
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True},
        open=False,
    )
    await pool.open(wait=True, timeout=60)
    connector = SearchPageImportConnector(folder)
    try:
        result = await execute_run(pool, connector, requested_by=ACTOR)
    except RunError as exc:
        log.error("The search page import ended with outcome %s: %s", exc.result.outcome, exc.result.error)
        return 1
    finally:
        await pool.close()
    if result.outcome != "ok":
        log.error("The search page import ended with outcome %s: %s", result.outcome, result.error)
        return 1
    log.info(
        "The search page import ended ok. Run %s. Records %s, listings created %s, updated %s. Requests: %s.",
        result.run_id,
        result.counters.records_seen,
        result.counters.rows_created,
        result.counters.rows_updated,
        result.requests_made,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import stored RealtyAPI Redfin search pages with 0 requests (owner decision First pull)."
    )
    parser.add_argument(
        "folder", type=Path, help="Folder with <name>_p<N>.json or <name>_p<N>.json.gz files."
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_amain(args.folder))


if __name__ == "__main__":
    raise SystemExit(main())
