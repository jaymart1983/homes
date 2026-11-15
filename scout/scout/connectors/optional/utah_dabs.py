"""Import of a Utah DABS licence export file (work package OPT-LAYERS, research/poi.md section 7).

The Utah Department of Alcoholic Beverage Services publishes its licence list as a Looker Studio
report. It has no confirmed file URL. Thus the owner exports the report by hand as a CSV file and
starts this import (scout/ops/runbooks/optional-layers.md):

    python -m scout.connectors.optional.utah_dabs <file.csv>

The import writes the licence type of each matched place to core.place.alcohol_licence.

Rules:
1. The import sends no request. The connector has no provider, so the run has no network access.
2. The provider row utah-dabs is the switch of the import. It is off after install. With the switch
   off, the run ends "blocked" and reads no file.
3. The header row names the columns. The import finds each column by a list of known names
   (HEADER_NAMES). It needs a business name column and a licence type column. Else it stops.
4. The raw record keeps only the mapped columns. An owner name, a phone number or a mail address
   of the file never reaches storage.
5. A row with a status that is not active (expired, closed, revoked and others) is skipped.
   A row with a county that is not Salt Lake, and a city that is not Lehi, is skipped.
6. Match of a row to a Utah place (match_place()):
   a. Places in the same city or with the same ZIP code only.
   b. First: the same house number and the same street. One such place needs a name score of
      ADDRESS_NAME_SCORE or more. With two or more such places, the best name score must be
      SHARED_ADDRESS_SCORE or more and must be BEST_MARGIN higher than the second score.
   c. Else: one place in the city with a name score of NAME_ONLY_SCORE or more.
   d. Else the row has no match. The import never creates a place, because a row has no point.
7. A place with two or more licences gets the types in sorted order, joined with "; ".
   The import writes each place one time, after the last row.
8. A locked column alcohol_licence never changes.
9. After the last row, the import removes the licence of each place that had a licence from an
   earlier import and has no row in this file. Shrink guard: when this file matches fewer than half
   of the earlier places, the run stops and keeps the old values. The option --allow-shrink permits it.
10. A second import of the same file changes no row.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import io
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from scout.connectors.optional.place_fields import set_place_field
from scout.ingest.connector import AreaRef, Candidate, Connector, RawItem, RejectRecord, SkipRecord
from scout.ingest.context import RunContext
from scout.ingest.provider_state import ProviderDisabled
from scout.ingest.registry import register_connector
from scout.ingest.sinks import SinkResult, register_sink

log = logging.getLogger(__name__)

KEY = "utah-dabs"
SWITCH_PROVIDER = "utah-dabs"
ACTOR = f"import:{KEY}"
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_ROWS = 50_000
MAX_LICENCE_CHARS = 200
ADDRESS_NAME_SCORE = 0.3
SHARED_ADDRESS_SCORE = 0.5
BEST_MARGIN = 0.1
NAME_ONLY_SCORE = 0.9
TEXT_RATIO_MIN = 0.8
SHRINK_MIN_PLACES = 10
SHRINK_RATIO = 0.5
# The north border of Utah is 42 degrees north. A place with no state value south of it counts as Utah.
UTAH_NORTH_LAT = 42.0

#: Known header names of each column, in lower case with single spaces.
HEADER_NAMES: Mapping[str, tuple[str, ...]] = {
    "number": ("license number", "licence number", "license no", "license #", "lic number", "license num"),
    "name": ("business name", "dba", "dba name", "establishment name", "licensee name", "name", "licensee"),
    "type": ("license type", "licence type", "type"),
    "category": ("license category", "licence category", "category"),
    "address": ("address", "street address", "physical address", "address 1", "business address", "street"),
    "city": ("city", "business city"),
    "county": ("county",),
    "zip": ("zip", "zip code", "zipcode", "postal code"),
    "status": ("license status", "licence status", "status"),
}
REQUIRED_COLUMNS = ("name", "type")
INACTIVE_WORDS = frozenset(
    {
        "expired",
        "closed",
        "revoked",
        "surrendered",
        "suspended",
        "inactive",
        "cancelled",
        "canceled",
        "denied",
    }
)
_NAME_STOP = frozenset({"llc", "inc", "the", "co", "corp", "ltd", "dba", "company", "lc", "pllc"})
_DIRECTIONS = {"north": "n", "south": "s", "east": "e", "west": "w"}
_STREET_TYPES = {
    "street": "st", "avenue": "ave", "boulevard": "blvd", "drive": "dr", "road": "rd", "highway": "hwy",
    "lane": "ln", "court": "ct", "place": "pl", "parkway": "pkwy", "circle": "cir", "way": "way",
}  # fmt: skip
_UNIT_WORDS = frozenset({"suite", "ste", "unit", "apt", "bldg", "building", "floor", "fl", "space", "spc"})
_WORD_RE = re.compile(r"[a-z0-9]+")


class DabsFileError(ValueError):
    """The export file is not valid. The import read no row."""


class DabsShrinkError(RuntimeError):
    """The file matches far fewer places than the earlier import. The run keeps the old values."""


# -- text rules ---------------------------------------------------------------------------------------


def _words(text: Any) -> list[str]:
    return _WORD_RE.findall(str(text or "").lower().replace("&", " and ").replace("'", ""))


def norm_name(text: Any) -> str:
    """Return the name in lower case with no punctuation and no company word."""
    return " ".join(w for w in _words(text) if w not in _NAME_STOP)


def name_score(a: Any, b: Any) -> float:
    """Return the name agreement from 0 to 1: the word overlap, or a high text ratio.

    A name whose words are all in the other name gets 0.8 or more, for example "Red Iguana" and
    "Red Iguana 2 Restaurant". A name of one short word does not get this rule.
    """
    left, right = norm_name(a), norm_name(b)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    lw, rw = set(left.split()), set(right.split())
    overlap = len(lw & rw) / len(lw | rw)
    ratio = SequenceMatcher(None, left, right).ratio()
    # The text ratio counts only when it is high. It covers a small spelling difference.
    # A low ratio says nothing: two names with no shared word often get 0.3 or more.
    score = max(overlap, ratio) if ratio >= TEXT_RATIO_MIN else overlap
    small, large = (lw, rw) if len(lw) <= len(rw) else (rw, lw)
    if small <= large and len("".join(small)) >= 4:
        score = max(score, 0.8)
    return round(score, 4)


def address_key(text: Any) -> tuple[str, str] | None:
    """Return (house number, street) of an address line, or None when it has no house number.

    The street has short direction words and short street type words. A unit part is removed.
    Example: "123 South 400 West, Suite 5" gives ("123", "s 400 w").
    """
    words = _words(text)
    if not words or not words[0].isdigit():
        return None
    street: list[str] = []
    for word in words[1:]:
        if word in _UNIT_WORDS:
            break
        street.append(_DIRECTIONS.get(word, _STREET_TYPES.get(word, word)))
    if not street:
        return None
    return words[0], " ".join(street)


def same_street(a: tuple[str, str], b: tuple[str, str]) -> bool:
    """Return True for the same house number and the same street.

    One street text can have an extra street type word at the end, for example "main" and "main st".
    """
    if a[0] != b[0]:
        return False
    left, right = a[1].split(), b[1].split()
    if left == right:
        return True
    short, long_ = (left, right) if len(left) <= len(right) else (right, left)
    return (
        len(long_) == len(short) + 1 and long_[: len(short)] == short and long_[-1] in _STREET_TYPES.values()
    )


def zip5(text: Any) -> str | None:
    match = re.match(r"^\s*(\d{5})", str(text or ""))
    return match.group(1) if match else None


def norm_city(text: Any) -> str:
    return " ".join(_words(text))


# -- file -----------------------------------------------------------------------------------------------


def _header_key(text: Any) -> str:
    return " ".join(_words(text))


def map_header(header: Sequence[str]) -> dict[str, int]:
    """Return the column index of each known column. Raise DabsFileError when a required column is missing."""
    keys = [_header_key(h) for h in header]
    found: dict[str, int] = {}
    for column, names in HEADER_NAMES.items():
        for name in names:
            if name in keys:
                found[column] = keys.index(name)
                break
    missing = [c for c in REQUIRED_COLUMNS if c not in found]
    if missing:
        raise DabsFileError(
            f"The export file has no column for: {', '.join(missing)}. "
            "The header row must name the business name and the licence type."
        )
    return found


def parse_export(text: str) -> list[dict[str, str]]:
    """Return the rows of an export file with the mapped columns only. Raise DabsFileError for a bad file."""
    text = text.lstrip("﻿")
    first = text.split("\n", 1)[0]
    delimiter = max((",", "\t", ";"), key=first.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise DabsFileError("The export file is empty.") from None
    columns = map_header(header)
    rows: list[dict[str, str]] = []
    try:
        for line in reader:
            if not any(cell.strip() for cell in line):
                continue
            if len(rows) >= MAX_ROWS:
                raise DabsFileError(f"The export file has more than {MAX_ROWS} rows.")
            row = {
                column: " ".join(line[index].split())[:300]
                for column, index in columns.items()
                if index < len(line) and line[index].strip()
            }
            rows.append(row)
    except csv.Error as exc:
        raise DabsFileError("The export file is not a valid CSV file.") from exc
    if not rows:
        raise DabsFileError("The export file has no data row.")
    return rows


def read_export(path: Path) -> list[dict[str, str]]:
    """Read the export file. Raise DabsFileError for a missing, large or binary file."""
    try:
        size = path.stat().st_size
    except OSError:
        raise DabsFileError("The export file does not exist or cannot be read.") from None
    if size > MAX_FILE_BYTES:
        raise DabsFileError(f"The export file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.")
    try:
        data = path.read_bytes()
    except OSError:
        raise DabsFileError("The export file does not exist or cannot be read.") from None
    # A pipe has no size before the read. Check the size again.
    if len(data) > MAX_FILE_BYTES:
        raise DabsFileError(f"The export file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.")
    try:
        return parse_export(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise DabsFileError("The export file is not UTF-8 text. Export the report as CSV.") from None


def row_id(row: Mapping[str, str]) -> str:
    """Return the external id of a row: the licence number, else a hash of name, type and address."""
    number = "".join(ch for ch in row.get("number", "") if ch.isalnum() or ch in "-_")
    if number:
        return f"lic:{number[:60]}"
    basis = "|".join(row.get(k, "").lower() for k in ("name", "type", "address", "city"))
    return "row:" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


def in_scope(row: Mapping[str, str]) -> bool:
    """Return True for a row in Salt Lake County or in Lehi. A row with no county and no city stays."""
    county = norm_city(row.get("county")).removesuffix(" county")
    city = norm_city(row.get("city"))
    if not county and not city:
        return True
    return county == "salt lake" or city == "lehi" or (not county and bool(city))


def is_active(row: Mapping[str, str]) -> bool:
    return not (set(_words(row.get("status"))) & INACTIVE_WORDS)


# -- match ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class PlaceRef:
    """The match values of one Utah place."""

    id: int
    names: tuple[str, ...]
    address: tuple[str, str] | None
    city: str
    zip: str | None


def _best_name(row_name: str, place: PlaceRef) -> float:
    return max((name_score(row_name, n) for n in place.names), default=0.0)


def match_place(row: Mapping[str, str], places: Sequence[PlaceRef]) -> int | None:
    """Return the id of the place of a licence row, or None. See rule 6 of the module text."""
    name = row.get("name", "")
    city, code = norm_city(row.get("city")), zip5(row.get("zip"))
    if not norm_name(name) or (not city and not code):
        return None
    near = [p for p in places if (city and p.city == city) or (code and p.zip == code)]
    address = address_key(row.get("address"))
    if address is not None:
        scored = sorted(
            (
                (_best_name(name, p), p.id)
                for p in near
                if p.address is not None and same_street(address, p.address)
            ),
            reverse=True,
        )
        if len(scored) == 1 and scored[0][0] >= ADDRESS_NAME_SCORE:
            return scored[0][1]
        if (
            len(scored) > 1
            and scored[0][0] >= SHARED_ADDRESS_SCORE
            and scored[0][0] - scored[1][0] >= BEST_MARGIN
        ):
            return scored[0][1]
    by_name = [p.id for p in near if _best_name(name, p) >= NAME_ONLY_SCORE]
    return by_name[0] if len(by_name) == 1 else None


_PLACES_SQL = """
SELECT p.id, p.name, p.alt_names, p.address_line, p.city, p.postal_code
  FROM core.place p
 WHERE p.hidden_at IS NULL AND p.duplicate_of IS NULL
   AND (p.state = 'UT' OR (p.state IS NULL AND p.geom IS NOT NULL AND ST_Y(p.geom::geometry) < %s))
"""

_STALE_SQL = """
SELECT p.id FROM core.place p
 WHERE p.alcohol_licence IS NOT NULL
   AND p.field_source ->> 'alcohol_licence' = %s
   AND NOT 'alcohol_licence' = ANY (p.locked_fields)
"""


@register_connector
class UtahDabsImport(Connector):
    """One import run of one export file. It sends no request."""

    key = KEY
    source_slug = KEY
    provider_key = None
    run_kind = "import"
    max_duration_s = 1800.0

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._places: list[PlaceRef] = []

    async def prepare(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Check the switch and read the Utah places. A reprocess run reads the stored rows again."""
        cur = await conn.execute("SELECT enabled FROM jobs.provider WHERE key = %s", (SWITCH_PROVIDER,))
        row = await cur.fetchone()
        if row is None or row[0] is not True:
            raise ProviderDisabled(
                SWITCH_PROVIDER,
                f"The provider {SWITCH_PROVIDER} is disabled. Enable it to permit the DABS import. "
                "The import read no file.",
            )
        if ctx.run_kind != "reprocess" and self._path is None:
            raise DabsFileError("The import needs the path of an export file.")
        cur = await conn.execute(_PLACES_SQL, (UTAH_NORTH_LAT,))
        self._places = [
            PlaceRef(
                id=int(r[0]),
                names=tuple(n for n in (r[1], *(r[2] or ())) if n),
                address=address_key(r[3]),
                city=norm_city(r[4]),
                zip=zip5(r[5]),
            )
            for r in await cur.fetchall()
        ]
        SINK.start(ctx.run_id)

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[Any]:
        return [self._path]

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        rows = read_export(Path(request))
        items: dict[str, RawItem] = {}
        for row in rows:
            # A second row with the same licence number replaces the first row.
            items[row_id(row)] = RawItem(external_id=row_id(row), payload=dict(row))
        ctx.log.info("The DABS export file has %s rows and %s licences.", len(rows), len(items))
        ctx.mark_complete()
        return list(items.values())

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        row = raw.payload
        if not isinstance(row, Mapping) or not all(isinstance(v, str) for v in row.values()):
            raise RejectRecord("The raw record is not a licence row.")
        licence = " ".join(str(row.get("type", "")).split())
        if not norm_name(row.get("name")) or not licence:
            raise RejectRecord("The licence row has no business name or no licence type.")
        if not is_active(row):
            raise SkipRecord("not_active")
        if not in_scope(row):
            raise SkipRecord("outside_area")
        place_id = match_place(row, self._places)
        if place_id is None:
            raise SkipRecord("no_place_match")
        return [Candidate("place", {"place_id": place_id, "licence_type": licence[:80]})]

    async def finish(self, conn: AsyncConnection, ctx: RunContext) -> None:
        """Write the licence types of each matched place. Remove the licence of each place that had one
        from this source and has no row in this file.

        The write comes after the last row, so that a place with two licences changes one time only.
        """
        values = SINK.values(ctx.run_id)
        touched = set(values)
        cur = await conn.execute(_STALE_SQL, (str(ctx.source_id),))
        earlier = {int(r[0]) for r in await cur.fetchall()}
        kept = earlier & touched
        if (
            len(earlier) >= SHRINK_MIN_PLACES
            and len(kept) < len(earlier) * SHRINK_RATIO
            and ctx.params.get("allow_shrink") is not True
        ):
            raise DabsShrinkError(
                f"The file matches {len(kept)} of the {len(earlier)} places with a licence from the last "
                "import. The run keeps the old values. Use --allow-shrink to accept the change."
            )
        changed = removed = 0
        for place_id in sorted(values):
            changed += int(await set_place_field(conn, ctx, place_id, "alcohol_licence", values[place_id]))
        for place_id in sorted(earlier - touched):
            removed += int(await set_place_field(conn, ctx, place_id, "alcohol_licence", None))
        ctx.counters.rows_updated += changed + removed
        ctx.log.info("The DABS import set a licence on %s places and removed %s.", len(touched), removed)


class UtahDabsSink:
    """Collects the licence types of each matched place for one run.

    An import run writes the values in UtahDabsImport.finish(). A reprocess run has no finish step.
    Thus a reprocess run changes no place. The raw store can hold the row of a licence that left the
    file, so a reprocess run must not write. Import the newest file again to correct the values.
    """

    def __init__(self) -> None:
        self._runs: dict[int, dict[int, set[str]]] = {}

    def start(self, run_id: int) -> None:
        self._runs = {run_id: {}}

    def values(self, run_id: int) -> dict[int, str]:
        """Return place id -> licence text of the run: the types in sorted order, joined with "; "."""
        return {
            place_id: "; ".join(sorted(types))[:MAX_LICENCE_CHARS]
            for place_id, types in self._runs.get(run_id, {}).items()
        }

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        place_id = int(candidate.data["place_id"])
        types = self._runs.setdefault(ctx.run_id, {}).setdefault(place_id, set())
        types.add(str(candidate.data["licence_type"]))
        return SinkResult(entity_id=place_id)


SINK = UtahDabsSink()
register_sink("place", SINK, connector_key=KEY)


# -- command line -----------------------------------------------------------------------------------------


async def _amain(path: Path, allow_shrink: bool) -> int:
    from psycopg_pool import AsyncConnectionPool

    from scout.ingest.runner import RunError, execute_run
    from scout.jobs.config import WorkerConfigError, load_worker_settings

    try:
        settings = load_worker_settings()
    except WorkerConfigError as exc:
        log.error("%s", exc)
        return 2
    pool = AsyncConnectionPool(
        settings.conninfo("scout-dabs-import"),
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True},
        open=False,
    )
    await pool.open(wait=True, timeout=60)
    try:
        result = await execute_run(
            pool,
            UtahDabsImport(path),
            requested_by=ACTOR,
            params={"allow_shrink": True} if allow_shrink else {},
        )
    except RunError as exc:
        log.error("The DABS import ended with outcome %s: %s", exc.result.outcome, exc.result.error)
        return 1
    finally:
        await pool.close()
    if result.outcome != "ok":
        log.error("The DABS import ended with outcome %s: %s", result.outcome, result.error)
        return 1
    log.info(
        "The DABS import ended ok. Run %s. Licence rows %s, place changes %s, rejects %s. Requests: %s.",
        result.run_id,
        result.counters.records_seen,
        result.counters.rows_updated,
        result.counters.rejects,
        result.requests_made,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import a Utah DABS licence export file (CSV). No request.")
    parser.add_argument("file", type=Path, help="CSV export of the DABS licence report.")
    parser.add_argument(
        "--allow-shrink", action="store_true", help="Accept a file that matches far fewer places than before."
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    return asyncio.run(_amain(args.file, args.allow_shrink))


if __name__ == "__main__":
    raise SystemExit(main())
