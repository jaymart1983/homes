"""Import of stored RealtyAPI Redfin detail responses with 0 requests (work package L9).

Owner decision "First pull" (OWNER-DECISIONS.md, 2026-11-14): the lead stored a detail response for each
listing of the first pull in .realtyapi-samples/live-2026-11-14/detail/<propertyId>.json[.gz]. The pipeline
imports these files and sends 0 requests. Do not request the same data again for the first load.

Rules:
1. The import is one framework run of kind "import" with the source realtyapi-redfin-detail
   (scout.ingest.runner.execute_run). The connector has no provider, so the run has no network access.
2. Each file holds one full /detailsbyid response: {"status", "message", "details"}. The import stores only
   the sections of design section 4.5 (models_redfin.detail_subset), as the detail job does.
3. The file name gives the propertyId. A file with another name is skipped.
4. A propertyId that already has a current detail raw record is skipped. A second import thus changes nothing,
   and an import never replaces a newer detail of the detail job.
   Exception: a stored record with parse_error "listing_missing" whose listing exists now is written.
   Thus an import after the search page import (realtyapi_redfin_search_import) writes the details that an
   earlier import stored with no listing.
5. For a listing that exists (scheme redfin id), the import writes the detail (apply_detail()).
   For a propertyId with no listing, the import stores only the raw record. The detail job writes it with
   0 requests when the listing is queued later (realtyapi_redfin_detail.stored_details()).
6. Each file has its own savepoint. A bad file never stops the import.
7. An import run that ends "ok" with one record or more turns off the first-load guard of the detail job
   (realtyapi_redfin_detail.import_required()).
8. The import takes the provider lock. It does not start while a search run or a detail run is active.

Command (scout/ops/runbooks/listing-details.md):
    python -m scout.connectors.realtyapi_redfin_detail_import <folder>
No log line holds a listing value.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from scout.connectors import realtyapi_redfin_detail as d
from scout.connectors.models_redfin import RedfinSchemaError, detail_subset, parse_detail
from scout.ingest.connector import Candidate, Connector, RawItem, SkipRecord

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.ingest.connector import AreaRef
    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

CONNECTOR_KEY = "realtyapi-redfin-detail-import"
ACTOR = f"import:{d.DETAIL_SOURCE_SLUG}"
_FILE_RE = re.compile(r"^([0-9]{1,20})\.json(\.gz)?$")
#: Largest file and largest JSON text that the import reads. A full detail response is about 291 KB.
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_JSON_BYTES = 64 * 1024 * 1024


class DetailImportError(RuntimeError):
    """The import cannot start. The message holds no listing value."""


@dataclass
class ImportStats:
    """Counts of one import run. They hold no listing value."""

    files: int = 0
    skipped_present: int = 0
    #: Stored records with no listing at an earlier import whose listing exists now (module rule 4).
    listing_found: int = 0
    skipped_name: int = 0
    bad_files: int = 0
    stored: int = 0
    written: int = 0
    listing_missing: int = 0
    rejects: int = 0
    busy: int = 0
    errors: int = 0


def detail_files(folder: Path) -> list[tuple[str, Path]]:
    """Return (propertyId, path) for each detail file of the folder, sorted by propertyId."""
    out: list[tuple[str, Path]] = []
    for path in sorted(folder.iterdir()):
        match = _FILE_RE.match(path.name)
        if match and path.is_file():
            out.append((match.group(1), path))
    return out


def read_detail_file(path: Path) -> Any:
    """Return the JSON value of one stored response (.json or .json.gz). Raise ValueError for a bad file."""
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


def stored_payload(data: Any, property_id: str) -> Mapping[str, Any]:
    """Return the stored sections of one full response. Raise ValueError for a response that is not valid.

    The response must pass the schema check and must be for the propertyId of the file name.
    """
    if not isinstance(data, Mapping) or not isinstance(data.get("details"), Mapping):
        raise ValueError("The file has no details object.")
    try:
        details = parse_detail(data)
    except RedfinSchemaError:
        raise ValueError("The response fails the schema check.") from None
    if details.property_id is not None and details.property_id != property_id:
        raise ValueError("The response is for another propertyId.")
    return detail_subset(data["details"])


class DetailImportConnector(Connector):
    """Import of the stored detail responses (module rules 1 to 8). It sends no request.

    The class is not in the connector registry. Only the command of this module starts it.
    """

    key: ClassVar[str] = CONNECTOR_KEY
    source_slug: ClassVar[str] = d.DETAIL_SOURCE_SLUG
    provider_key: ClassVar[str | None] = None
    run_kind: ClassVar[str] = d.IMPORT_RUN_KIND
    max_duration_s: ClassVar[float] = 6 * 3600.0

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.files: list[tuple[str, Path]] = []
        self.stats = ImportStats()
        self.detail_stats = d.DetailStats()

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Check the folder and take the provider lock. Write no row."""
        if ctx.run_kind != d.IMPORT_RUN_KIND:
            raise DetailImportError("The import has no reprocess run. Start the import command again.")
        if not self.folder.is_dir():
            raise DetailImportError("The import folder does not exist.")
        self.files = detail_files(self.folder)
        if not self.files:
            raise DetailImportError(
                "The import folder has no file <propertyId>.json or <propertyId>.json.gz."
            )
        if not await d.take_provider_lock(conn, wait=False) or await d.listing_run_open(conn, ctx.run_id):
            raise DetailImportError(
                "Another run of the provider realtyapi-redfin is active. Start the import again later."
            )
        self.stats = ImportStats(files=len(self.files))
        self.detail_stats = d.DetailStats()

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[Any]:
        """Return no request. finish() reads the files."""
        return []

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        """Return nothing. The import sends no request."""
        return []

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        """The import gives no candidate to a sink. finish() writes each detail."""
        raise SkipRecord("detail_import")

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Store and write each file (module rules 2 to 6)."""
        await d.set_lock_timeout(conn)
        present = await self._present(conn, ctx.source_id)
        listings = await self._listings(conn)
        for property_id, path in self.files:
            if property_id in present:
                if not (present[property_id] and property_id in listings):
                    self.stats.skipped_present += 1
                    continue
                self.stats.listing_found += 1
            try:
                payload = stored_payload(read_detail_file(path), property_id)
            except ValueError as exc:
                self.stats.bad_files += 1
                log.warning("Run %s: a detail file is skipped: %s", ctx.run_id, exc)
                continue
            listing_id = listings.get(property_id)
            stored = await d.store_detail(
                conn,
                ctx,
                listing_id=listing_id,
                external_id=d.raw_external_id(property_id),
                payload=payload,
                stats=self.detail_stats,
            )
            if stored is None:
                self.stats.errors += 1
                continue
            self.stats.stored += 1
            raw_id, clean = stored
            fetched_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
            outcome = await d.write_stored_detail(
                conn,
                ctx,
                listing_id=listing_id,
                raw_id=raw_id,
                payload=clean,
                fetched_at=fetched_at,
                actor=ACTOR,
                stats=self.detail_stats,
            )
            if outcome == d.OUT_WRITTEN:
                self.stats.written += 1
            elif outcome == d.OUT_MISSING:
                self.stats.listing_missing += 1
            elif outcome == d.OUT_REJECT:
                self.stats.rejects += 1
            elif outcome == d.OUT_BUSY:
                self.stats.busy += 1
            else:
                self.stats.errors += 1
        log.info(
            "Run %s: detail import of %s files: %s stored, %s written to a listing, %s with no listing yet, "
            "%s present before, %s with a listing now, %s bad files, %s rejects, %s held by another run, "
            "%s write errors. 0 requests.",
            ctx.run_id,
            self.stats.files,
            self.stats.stored,
            self.stats.written,
            self.stats.listing_missing,
            self.stats.skipped_present,
            self.stats.listing_found,
            self.stats.bad_files,
            self.stats.rejects,
            self.stats.busy,
            self.stats.errors,
        )

    @staticmethod
    async def _present(conn: AsyncConnection, source_id: int) -> dict[str, bool]:
        """Return propertyId -> True when the current record had no listing at its import (module rule 4)."""
        cur = await conn.execute(
            """
            SELECT external_id, parse_status = 'skipped' AND parse_error IS NOT DISTINCT FROM %s
              FROM raw.record WHERE source_id = %s AND is_current
            """,
            (d.OUT_MISSING, source_id),
        )
        return {
            pid: bool(missing)
            for ext, missing in await cur.fetchall()
            if (pid := d.property_id_of(str(ext))) is not None
        }

    @staticmethod
    async def _listings(conn: AsyncConnection) -> dict[str, int]:
        cur = await conn.execute(
            "SELECT external_id, listing_id FROM core.listing_external_id WHERE scheme = %s", (d.ID_SCHEME,)
        )
        return {str(r[0]): int(r[1]) for r in await cur.fetchall()}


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
        settings.conninfo("scout-detail-import"),
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True},
        open=False,
    )
    await pool.open(wait=True, timeout=60)
    connector = DetailImportConnector(folder)
    try:
        result = await execute_run(pool, connector, requested_by=ACTOR)
    except RunError as exc:
        log.error("The detail import ended with outcome %s: %s", exc.result.outcome, exc.result.error)
        return 1
    finally:
        await pool.close()
    if result.outcome != "ok":
        log.error("The detail import ended with outcome %s: %s", result.outcome, result.error)
        return 1
    log.info("The detail import ended ok. Run %s. Requests: %s.", result.run_id, result.requests_made)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import stored RealtyAPI Redfin detail responses with 0 requests (work package L9)."
    )
    parser.add_argument(
        "folder", type=Path, help="Folder with <propertyId>.json or <propertyId>.json.gz files."
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_amain(args.folder))


if __name__ == "__main__":
    raise SystemExit(main())
