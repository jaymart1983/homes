"""Price slices of the daily Zillow sweep (work package Z-01).

Zillow returns 200 rows on each page and 1,000 rows at most for one search. The sweep splits the price
band of an area into slices until each slice has 1,000 rows or fewer (owner decision).

Rules:
1. The band is 225,000 to 1,200,000 USD. Both ends are in the band.
2. A slice [low, high] splits at mid = (low + high) // 2 into [low, mid] and [mid + 1, high].
   The first pull of 2026-11-14 used the same rule.
3. Page 1 of a slice gives the total. A total above 1,000 splits the slice. The rows of that page are dropped,
   because the two halves return them again.
4. A slice of one price with a total above 1,000 cannot split. The sweep reads 5 pages and marks the
   area as not complete.
5. The sweep starts from the slices of the last run (jobs.search_part). Two neighbor slices with
   MERGE_ROWS rows or fewer together become one slice. This keeps the credits low.
6. A slice is complete when it returned its total, less a small tolerance for rows that move between pages.

This module is pure. The page function is a parameter.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

BAND_LOW = 225_000
BAND_HIGH = 1_200_000
PAGE_SIZE = 200
MAX_ROWS = 1_000
MAX_PAGES = MAX_ROWS // PAGE_SIZE
MERGE_ROWS = 600
# A sweep stops after this many requests for one area. The budget also limits each run.
MAX_REQUESTS_PER_AREA = 120


@dataclass(frozen=True, order=True)
class PriceSlice:
    """One price range of a search. Both ends are in the range."""

    low: int
    high: int

    def __post_init__(self) -> None:
        if self.low < 0 or self.high < self.low:
            raise ValueError(f"The price slice {self.low} to {self.high} is not valid.")

    @property
    def can_split(self) -> bool:
        return self.high > self.low

    def split(self) -> tuple[PriceSlice, PriceSlice]:
        if not self.can_split:
            raise ValueError("A slice of one price cannot split.")
        mid = (self.low + self.high) // 2
        return PriceSlice(self.low, mid), PriceSlice(mid + 1, self.high)

    @property
    def label(self) -> str:
        return f"{self.low}-{self.high}"


BAND = PriceSlice(BAND_LOW, BAND_HIGH)


@dataclass(frozen=True)
class Page:
    """One page of a Zillow search response."""

    total: int
    total_pages: int
    current_page: int
    rows: Sequence[Mapping[str, Any]]


@dataclass
class SliceResult:
    """The result of one final slice."""

    slice: PriceSlice
    total: int
    pages: int
    rows: list[Mapping[str, Any]] = field(default_factory=list)
    truncated: bool = False

    @property
    def complete(self) -> bool:
        return not self.truncated and len(self.rows) >= self.total - tolerance(self.total)


@dataclass
class SweepResult:
    """The result of the sweep of one area."""

    slices: list[SliceResult] = field(default_factory=list)
    requests: int = 0
    probes: int = 0
    stopped: str | None = None

    @property
    def complete(self) -> bool:
        return self.stopped is None and bool(self.slices) and all(s.complete for s in self.slices)

    def rows(self) -> list[Mapping[str, Any]]:
        """Return each row one time. A zpid in two slices (a price change during the sweep) counts once."""
        seen: set[str] = set()
        out: list[Mapping[str, Any]] = []
        for result in self.slices:
            for row in result.rows:
                key = str(row.get("zpid")) if isinstance(row, Mapping) else ""
                if key and key in seen:
                    continue
                seen.add(key)
                out.append(row)
        return out


def tolerance(total: int) -> int:
    """Return the count of rows that a complete slice can miss: 0.5 percent, at least 2."""
    return max(2, math.ceil(total * 0.005))


def pages_for(rows: int | None) -> int:
    """Return the page count of a slice with this many rows: 1 to MAX_PAGES."""
    if not rows:
        return 1
    return max(1, min(MAX_PAGES, math.ceil(rows / PAGE_SIZE)))


def covers_band(slices: Sequence[PriceSlice], band: PriceSlice = BAND) -> bool:
    """Return True if the slices cover the band with no gap and no overlap."""
    ordered = sorted(slices)
    if not ordered or ordered[0].low != band.low or ordered[-1].high != band.high:
        return False
    return all(b.low == a.high + 1 for a, b in zip(ordered, ordered[1:], strict=False))


def plan_slices(
    stored: Iterable[tuple[PriceSlice, int | None]], band: PriceSlice = BAND, merge_rows: int = MERGE_ROWS
) -> list[PriceSlice]:
    """Return the slices of the next sweep from the stored slices and their row counts.

    Stored slices that do not cover the band give the full band. Neighbor slices with merge_rows
    rows or fewer together become one slice.
    """
    items = sorted(stored, key=lambda item: item[0])
    if not covers_band([s for s, _ in items], band):
        return [band]
    merged: list[tuple[PriceSlice, int | None]] = []
    for s, rows in items:
        if merged:
            last, last_rows = merged[-1]
            if last_rows is not None and rows is not None and last_rows + rows <= merge_rows:
                merged[-1] = (PriceSlice(last.low, s.high), last_rows + rows)
                continue
        merged.append((s, rows))
    return [s for s, _ in merged]


def expected_requests(slices: Sequence[tuple[PriceSlice, int | None]]) -> int:
    """Return the expected request count of a sweep: the pages of each slice."""
    return sum(pages_for(rows) for _, rows in slices) or 1


PageFetch = Callable[[PriceSlice, int], Awaitable[Page]]


async def sweep(
    slices: Sequence[PriceSlice], fetch: PageFetch, *, max_requests: int = MAX_REQUESTS_PER_AREA
) -> SweepResult:
    """Read each slice. Split a slice with more than MAX_ROWS rows. Return the final slices and their rows.

    The function stops at max_requests and sets stopped. A stopped sweep is not complete.
    """
    result = SweepResult()
    queue: deque[PriceSlice] = deque(sorted(slices))
    while queue:
        current = queue.popleft()
        if result.requests >= max_requests:
            result.stopped = f"The sweep reached its limit of {max_requests} requests."
            break
        first = await fetch(current, 1)
        result.requests += 1
        if first.total > MAX_ROWS and current.can_split:
            low, high = current.split()
            queue.appendleft(high)
            queue.appendleft(low)
            result.probes += 1
            continue
        found = SliceResult(slice=current, total=first.total, pages=1, rows=list(first.rows))
        found.truncated = first.total > MAX_ROWS
        last_page = min(first.total_pages, MAX_PAGES, pages_for(first.total) if first.total else 1)
        for number in range(2, last_page + 1):
            if result.requests >= max_requests:
                result.stopped = f"The sweep reached its limit of {max_requests} requests."
                break
            page = await fetch(current, number)
            result.requests += 1
            found.pages += 1
            if page.current_page != number:
                found.truncated = True
            found.rows.extend(page.rows)
            if not page.rows:
                break
        result.slices.append(found)
        if result.stopped:
            break
    return result
