"""The Zillow connectors (work package Z-01).

1. ZillowSweep (key realtyapi-zillow): the daily For Sale sweep of one collection area.
   - Owner, 2026-11-20: Redfin stays the main source. The sweep reads only the owner-and-other homes
     (listingType By_Owner_and_Other, client.py): FSBO, new construction, foreclosures and auctions.
     No full Zillow sweep. Redfin and Zillow share one RealtyAPI account, so this keeps the credits low.
   - Schedule kind listings.zillow_sweep, one jobs.schedule row for each collection area.
   - The slices of the last run are in jobs.search_part (provider realtyapi-zillow, kind location).
     The query of each slice holds the listingType of its search. The sweep uses only the slices of its
     own listingType. Slices of another search (for example the full search of the first pull) do not
     count, and the sweep starts from the full band (one slice).
   - Budget: GatedHttp -> BudgetedClient (L2, run credit limit) -> SharedBalanceGuard -> egress client (L3).
     A run has exactly one BudgetedClient. In the worker it is the client of the run in RunBudgetEgress.
   - A sweep that read each slice in full marks the run complete. Only a complete run counts a miss.
     The miss rule applies only to Zillow-only listings (reconcile.py). A listing with a Redfin id keeps
     its Redfin status when the owner-and-other search does not return its zpid.
2. ZillowFileImport (key realtyapi-zillow-import): the import of the raw files of the first pull
   (.realtyapi-samples/zillow-2026-11-14/). The connector has no provider. It sends 0 requests.

Both connectors write the source realtyapi-zillow and use the same normalize() and the same sink.
A later reprocess of the source (W-01) reads the stored raw records and sends 0 requests too.

Guard: both connectors refuse to run while no listing has a Redfin id. Without the Redfin listings, each
Zillow row would become a Zillow-only listing. Load the Redfin listings first (first load, L14).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scout.connectors.zillow.client import (
    LISTING_TYPE,
    PROVIDER_KEY,
    SharedBalanceGuard,
    ZillowClient,
    parse_page,
    read_key,
)
from scout.connectors.zillow.reconcile import reconcile_zillow_only
from scout.connectors.zillow.rows import normalize, raw_item
from scout.connectors.zillow.sink import SOURCE_SLUG, install_listing_sink
from scout.connectors.zillow.slices import (
    BAND,
    FIRST_PULL_BAND,
    Page,
    PriceSlice,
    SliceResult,
    covers_band,
    expected_requests,
    plan_slices,
    planned_rows,
    sweep,
)
from scout.egress.budget import BudgetedClient, search_run_credit_limit
from scout.ingest.connector import AreaRef, Candidate, Connector, RawItem, RejectRecord
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.ingest.runner import RunResult, execute_run
from scout.jobs.run_budget import RunBudgetEgress, set_run_credit_limit

log = logging.getLogger(__name__)

SWEEP_KEY = "realtyapi-zillow"
IMPORT_KEY = "realtyapi-zillow-import"
SCHEDULE_KIND = "listings.zillow_sweep"

# The search location of each collection area (first pull of 2026-11-14).
LOCATIONS: Mapping[str, str] = {
    "ut-salt-lake-county": "Salt Lake County, UT",
    "ut-lehi": "Lehi, UT",
}
# File name prefix of the first pull for each collection area.
FILE_AREAS: Mapping[str, str] = {"slco": "ut-salt-lake-county", "lehi": "ut-lehi"}
FILE_RE = re.compile(r"^(?P<area>[a-z]+)_(?P<low>[0-9]+)_(?P<high>[0-9]+)_p(?P<page>[0-9]+)\.json$")
# The listingType of the first pull of 2026-11-14 (a full search). The import stores its slices with it.
FIRST_PULL_LISTING_TYPE = "Any"
# Credit limit of a sweep that has a slice with no row count: a first sweep of the band (no stored slices,
# stored slices with a gap, or stored slices of another listingType) or a sweep with a new edge slice.
# Such a slice can split many times. The limit is a cap, not the cost. An owner-and-other sweep of the
# band with 1,000 rows or fewer costs 1 to 5 credits. A full search of the band (about 6,000 rows) would
# need about 40 to 50 credits. The limit is below MAX_REQUESTS_PER_AREA (slices.py).
FIRST_SWEEP_CREDITS = 90


def sweep_credit_limit(planned: Sequence[tuple[PriceSlice, int | None]]) -> int:
    """Return the credit limit of a sweep from its planned slices and their expected row counts.

    1. Each slice has a row count: the search run limit of the expected requests (L2).
    2. A slice has no row count (the full band or a new edge slice): at least FIRST_SWEEP_CREDITS.
       The split count of such a slice is not known. A limit that is too low stops each run with an error
       before the run stores its slices.
    """
    limit = search_run_credit_limit(expected_requests(planned))
    if any(rows is None for _, rows in planned):
        return max(limit, FIRST_SWEEP_CREDITS)
    return limit


class RedfinNotLoaded(RuntimeError):
    """No listing has a Redfin id. The Zillow run stops before the first row."""


def _pool(ctx: RunContext) -> AsyncConnectionPool:
    """Return the database pool of the run. The gate holds it (W-01 gives the run no other path)."""
    return ctx.http._pool  # noqa: SLF001 - W-01 RunContext has no public pool.


def install_budget(ctx: RunContext, credit_limit: int) -> None:
    """Give the run its credit limit (L2) and the shared balance guard. Call it before the first request.

    A run must have exactly one BudgetedClient. Two of them count each request 2 times, and the inner one
    reads the balance header of the shared account.
    1. Worker (the gate client is a RunBudgetEgress, L9b): the BudgetedClient of the run is in that client.
       This function sets the credit limit of the run and puts the guard between RunBudgetEgress and its
       egress client. The guard changes only the requests of the Zillow provider. It stays for later runs.
    2. A plain egress client (tests, CLI): this function puts BudgetedClient -> SharedBalanceGuard above it.
    """
    gate = ctx.http
    inner = gate._client  # noqa: SLF001 - see the function text.
    if inner is None or isinstance(inner, BudgetedClient):
        return
    if isinstance(inner, RunBudgetEgress):
        if ctx.run_id is not None:
            set_run_credit_limit(ctx.run_id, credit_limit)
        if not isinstance(inner._inner, SharedBalanceGuard):  # noqa: SLF001 - L9b has no public hook.
            inner._inner = SharedBalanceGuard(  # noqa: SLF001
                inner._inner,  # noqa: SLF001
                _pool(ctx),
                only_provider=PROVIDER_KEY,
            )
        return
    gate._client = BudgetedClient(  # noqa: SLF001
        _pool(ctx), SharedBalanceGuard(inner, _pool(ctx)), run_credit_limit=credit_limit
    )


async def redfin_loaded(conn: AsyncConnection) -> bool:
    cur = await conn.execute("SELECT EXISTS (SELECT 1 FROM core.listing_external_id WHERE scheme = 'redfin')")
    row = await cur.fetchone()
    return bool(row and row[0])


async def load_slices(
    conn: AsyncConnection, area_id: int, listing_type: str = LISTING_TYPE
) -> list[tuple[PriceSlice, int | None]]:
    """Return the stored slices of an area with their last row counts.

    Only the slices of a search with this listingType count. A slice with no listingType or with another
    listingType was sized for another search. The sweep then gets no stored slice and reads the full band.
    """
    cur = await conn.execute(
        """
        SELECT (query ->> 'priceMin')::int, (query ->> 'priceMax')::int, last_rows
          FROM jobs.search_part
         WHERE provider_key = %s AND area_id = %s AND enabled
           AND query ? 'priceMin' AND query ? 'priceMax'
           AND query ->> 'listingType' = %s
         ORDER BY 1
        """,
        (PROVIDER_KEY, area_id, listing_type),
    )
    out = []
    for low, high, rows in await cur.fetchall():
        try:
            out.append((PriceSlice(int(low), int(high)), rows))
        except ValueError:
            log.warning(
                "A Zillow search part of area %s has a bad price range. The sweep ignores it.", area_id
            )
    return out


async def save_slices(
    conn: AsyncConnection,
    *,
    area_id: int,
    area_slug: str,
    location: str,
    slices: Sequence[SliceResult],
    listing_type: str = LISTING_TYPE,
) -> None:
    """Replace the stored slices of an area. Call it inside a transaction.

    The query of each slice holds the listingType of the search that made it (see load_slices).
    """
    await conn.execute(
        "DELETE FROM jobs.search_part WHERE provider_key = %s AND area_id = %s", (PROVIDER_KEY, area_id)
    )
    for result in sorted(slices, key=lambda r: r.slice):
        await conn.execute(
            """
            INSERT INTO jobs.search_part (provider_key, area_id, kind, query, last_rows, enabled, label)
            VALUES (%s, %s, 'location', %s, %s, true, %s)
            """,
            (
                PROVIDER_KEY,
                area_id,
                Jsonb(
                    {
                        "locationName": location,
                        "listingType": listing_type,
                        "priceMin": result.slice.low,
                        "priceMax": result.slice.high,
                    }
                ),
                result.total,
                f"zillow-{area_slug}-{result.slice.label}"[:80],
            ),
        )


def _items(rows: Iterable[Mapping[str, Any]], ctx: RunContext | None = None) -> list[RawItem]:
    items: list[RawItem] = []
    for prop in rows:
        try:
            items.append(raw_item(prop))
        except RejectRecord as exc:
            if ctx is not None:
                ctx.counters.rejects += 1
            log.warning("A Zillow row has no valid zpid. The run skips it: %s", exc.reason)
    return items


@register_connector
class ZillowSweep(Connector):
    """The daily For Sale sweep of one collection area."""

    key: ClassVar[str] = SWEEP_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = PROVIDER_KEY
    run_kind: ClassVar[str] = "pull"
    max_duration_s: ClassVar[float] = 3600.0

    def __init__(self) -> None:
        install_listing_sink(SWEEP_KEY, IMPORT_KEY)
        self.last_sweep = None

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[Any]:
        if area is None:
            raise ValueError("A Zillow sweep needs an area. Give the area of a collection area.")
        location = params.get("location") or LOCATIONS.get(area.slug)
        if not location:
            raise ValueError(f"The area {area.slug} has no Zillow search location.")
        return [{"area_id": area.id, "area_slug": area.slug, "location": str(location)}]

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        pool = _pool(ctx)
        area_id = int(request["area_id"])
        async with pool.connection() as conn:
            if not await redfin_loaded(conn):
                raise RedfinNotLoaded(
                    "No listing has a Redfin id. Load the Redfin listings before the Zillow sweep. "
                    "No request left."
                )
            async with conn.transaction():
                await reconcile_zillow_only(conn, area_id=area_id, source_id=ctx.source_id)
            stored = await load_slices(conn, area_id)
        slices = plan_slices(stored)
        if not stored:
            log.info(
                "The Zillow sweep has no stored slices of the search %s. It reads the full band.",
                LISTING_TYPE,
            )
        elif slices != [s for s, _ in stored]:
            log.info("The Zillow sweep changed the stored slices: %s slices to %s.", len(stored), len(slices))
        credits = sweep_credit_limit(planned_rows(slices, stored))
        install_budget(ctx, credits)
        client = ZillowClient(ctx.http, key=read_key())
        location = request["location"]

        async def page(price: PriceSlice, number: int) -> Page:
            return await client.page(location, price, number)

        result = await sweep(slices, page)
        self.last_sweep = result
        async with pool.connection() as conn, conn.transaction():
            await save_slices(
                conn, area_id=area_id, area_slug=request["area_slug"], location=location, slices=result.slices
            )
        if result.complete:
            ctx.mark_complete()
        else:
            log.warning(
                "The Zillow sweep of %s is not complete: %s. The run counts no miss.",
                request["area_slug"],
                result.stopped or "a slice returned fewer rows than its total",
            )
        log.info(
            "The Zillow sweep of %s read %s slices with %s requests (%s splits).",
            request["area_slug"],
            len(result.slices),
            result.requests,
            result.probes,
        )
        return _items(result.rows(), ctx)

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return normalize(raw)


@dataclass
class FileSlice:
    """One slice of the first pull, from the file names and the page totals."""

    area_slug: str
    slice: PriceSlice
    total: int = 0
    pages: set[int] = field(default_factory=set)
    total_pages: int = 0


def list_import_files(folder: Path) -> list[Path]:
    """Return the page files of a first-pull folder in a stable order. Other files are ignored."""
    files = [
        p
        for p in folder.iterdir()
        if p.is_file() and FILE_RE.match(p.name) and FILE_RE.match(p.name).group("area") in FILE_AREAS
    ]  # type: ignore[union-attr]
    return sorted(files, key=lambda p: p.name)


@register_connector
class ZillowFileImport(Connector):
    """Import of the raw files of the first Zillow pull. The connector sends 0 requests."""

    key: ClassVar[str] = IMPORT_KEY
    source_slug: ClassVar[str] = SOURCE_SLUG
    provider_key: ClassVar[str | None] = None
    run_kind: ClassVar[str] = "import"
    max_duration_s: ClassVar[float] = 3600.0

    def __init__(self) -> None:
        install_listing_sink(SWEEP_KEY, IMPORT_KEY)
        self.slices: dict[tuple[str, PriceSlice], FileSlice] = {}

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[Any]:
        folder = Path(str(params.get("folder") or ""))
        if not folder.is_dir():
            raise ValueError("The Zillow import needs the parameter folder with the first-pull files.")
        return [{"file": str(p)} for p in list_import_files(folder)]

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        path = Path(request["file"])
        match = FILE_RE.match(path.name)
        assert match is not None
        page = parse_page(json.loads(path.read_text(encoding="utf-8")))
        price = PriceSlice(int(match.group("low")), int(match.group("high")))
        area_slug = FILE_AREAS[match.group("area")]
        entry = self.slices.setdefault((area_slug, price), FileSlice(area_slug, price))
        entry.total = page.total
        entry.total_pages = page.total_pages
        entry.pages.add(int(match.group("page")))
        return _items(page.rows, ctx)

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        return normalize(raw)


@dataclass(frozen=True)
class ImportResult:
    """Result of run_file_import()."""

    run: RunResult
    areas_with_slices: tuple[str, ...]


async def run_file_import(
    pool: AsyncConnectionPool, folder: Path, *, requested_by: str = "owner", allow_no_redfin: bool = False
) -> ImportResult:
    """Import the raw files of the first Zillow pull. Store the slices of each full area. Send 0 requests."""
    async with pool.connection() as conn:
        if not allow_no_redfin and not await redfin_loaded(conn):
            raise RedfinNotLoaded(
                "No listing has a Redfin id. Import the Redfin first load before the Zillow files."
            )
    connector = ZillowFileImport()
    result = await execute_run(
        pool, connector, requested_by=requested_by, params={"folder": str(folder)}, egress=None
    )
    saved: list[str] = []
    if result.outcome != "ok":
        return ImportResult(result, ())
    by_area: dict[str, list[FileSlice]] = {}
    for entry in connector.slices.values():
        by_area.setdefault(entry.area_slug, []).append(entry)
    async with pool.connection() as conn:
        for slug, entries in sorted(by_area.items()):
            full = all(e.pages == set(range(1, e.total_pages + 1)) for e in entries if e.total)
            cur = await conn.execute("SELECT id FROM core.area WHERE slug = %s", (slug,))
            area = await cur.fetchone()
            ordered = sorted(e.slice for e in entries)
            if area is None or not full or not covers_band(ordered, FIRST_PULL_BAND):
                log.warning(
                    "The Zillow files of %s do not cover the first-pull band. The import stores no slices.",
                    slug,
                )
                continue
            async with conn.transaction():
                await save_slices(
                    conn,
                    area_id=int(area[0]),
                    area_slug=slug,
                    location=LOCATIONS[slug],
                    slices=[SliceResult(e.slice, e.total, len(e.pages)) for e in entries],
                    # The first pull was a full search. The owner-and-other sweep does not use these slices.
                    listing_type=FIRST_PULL_LISTING_TYPE,
                )
            saved.append(slug)
    return ImportResult(result, tuple(saved))


__all__ = [
    "BAND",
    "IMPORT_KEY",
    "SCHEDULE_KIND",
    "SWEEP_KEY",
    "RedfinNotLoaded",
    "ZillowFileImport",
    "ZillowSweep",
    "run_file_import",
]
