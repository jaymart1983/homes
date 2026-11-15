"""Market number connectors (PLAN.md section 13.9 row CMP-01, proposal-data-first.md section 7.5).

Three connectors write core.market_stat:

1. realtor-research-files: the Realtor.com research CSV files (county and ZIP rows, one month in each row).
   Host econdata.s3-us-west-2.amazonaws.com, path /Reports/Core/. The provider is off after install.
2. redfin-data-center: the Redfin Data Center CSV files. The provider stays disabled until Redfin answers
   in writing (PLAN.md section 5). A run of a disabled provider ends "blocked" and sends 0 requests.
   The code is ready, so that the owner only enables the provider.
3. scout-app-stats: the Scout listing statistics of each month for each area. It reads core.listing and
   core.listing_event through the sink. It sends no request.

Zillow files are not loaded. files.zillowstatic.com is on the deny list in code (PLAN.md C30).
check_file_url() refuses each URL that is not a permitted file of this module before ctx.http sees it.

The area map scout/data/market/area_map.csv gives the area slug of each source region.
The loader keeps only the rows of mapped regions. It discards all other rows during the load
(research/boise-compare.md section 9.2). A row of an area that is not in core.area is skipped.
"""

from __future__ import annotations

import csv
import io
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from scout.core import compare
from scout.egress.deny import is_egress_denied_host
from scout.ingest.connector import Candidate, Connector, RawItem, RejectRecord
from scout.ingest.registry import register_connector
from scout.ingest.sinks import SinkResult, register_sink
from scout.jobs.kinds import register_schedule_kind

if TYPE_CHECKING:
    from scout.ingest.context import RunContext

log = logging.getLogger(__name__)

PROJECT_DIR = Path(__file__).resolve().parents[2]
AREA_MAP_FILE = PROJECT_DIR / "data" / "market" / "area_map.csv"

REALTOR_PROVIDER = "realtor-research-files"
REALTOR_SOURCE = compare.REALTOR_SOURCE
REALTOR_HOST = "econdata.s3-us-west-2.amazonaws.com"
REALTOR_BASE = f"https://{REALTOR_HOST}/Reports/Core/"

REDFIN_PROVIDER = "redfin-data-center"
REDFIN_SOURCE = compare.REDFIN_SOURCE
REDFIN_HOST = "redfin-public-data.s3.us-west-2.amazonaws.com"
REDFIN_BASE = f"https://{REDFIN_HOST}/redfin_data_center/housing_market/monthly/"

APP_CONNECTOR = "scout-app-stats"
APP_SOURCE = compare.APP_SOURCE

MB = 1024 * 1024


@dataclass(frozen=True)
class MarketFile:
    """One permitted file of a market source."""

    name: str
    path: str
    geo_kind: str
    max_bytes: int
    timeout_s: float
    range_bytes: int | None = None


# The ZIP history file (about 838 MB) is not permitted. The county history file loads one time.
REALTOR_FILES: Mapping[str, MarketFile] = {
    "county": MarketFile("county", "RDC_Inventory_Core_Metrics_County.csv", "county", 16 * MB, 120.0),
    "county_history": MarketFile(
        "county_history", "RDC_Inventory_Core_Metrics_County_History.csv", "county", 256 * MB, 1800.0
    ),
    "zip": MarketFile("zip", "RDC_Inventory_Core_Metrics_Zip.csv", "zip", 32 * MB, 300.0),
}

# The Redfin files are 0.2 to 2.4 GB. A run reads the first part only (HTTP Range).
# The newest periods are at the start of each file (research/boise-compare.md 4.1, not documented by Redfin).
REDFIN_FILES: Mapping[str, MarketFile] = {
    "neighborhood": MarketFile(
        "neighborhood", "all_neighborhoods.csv", "neighborhood", 48 * MB, 900.0, range_bytes=40 * MB
    ),
    "city": MarketFile("city", "all_cities.csv", "city", 48 * MB, 900.0, range_bytes=40 * MB),
}

ALLOWED_URL_PREFIXES = (REALTOR_BASE, REDFIN_BASE)


class MarketFileError(RuntimeError):
    """A market file request or a market file is not valid. The run ends with an error."""


def check_file_url(url: str) -> None:
    """Refuse each URL that is not a permitted market file. Zillow hosts are always refused.

    The egress client checks the deny list and the provider allowlist again. This check stops a wrong URL
    before the request reaches the gate.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if is_egress_denied_host(host):
        raise MarketFileError(f"The host {host!r} is on the deny list. The connector sends no request.")
    if parts.scheme != "https" or not url.startswith(ALLOWED_URL_PREFIXES) or parts.query or parts.fragment:
        raise MarketFileError("The URL is not a permitted market file. The connector sends no request.")


# -- area map ----------------------------------------------------------------------------------------


def geo_key(geo_kind: str, geo_id: str) -> tuple[str, str]:
    """Return the normalized key of a source region. County FIPS and ZIP codes get 5 digits."""
    text = str(geo_id).strip()
    if geo_kind in ("county", "zip") and text.isdigit():
        text = text.zfill(5)
    elif geo_kind == "city":
        text = text.lower()
    return geo_kind, text


@cache
def load_area_map(path: Path = AREA_MAP_FILE) -> Mapping[str, Mapping[tuple[str, str], str]]:
    """Return {source slug: {(geo kind, geo id): area slug}} from the area map file."""
    out: dict[str, dict[tuple[str, str], str]] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for n, row in enumerate(csv.DictReader(handle), start=2):
            source = (row.get("source") or "").strip()
            kind = (row.get("geo_kind") or "").strip()
            gid = (row.get("geo_id") or "").strip()
            slug = (row.get("area_slug") or "").strip()
            if not (source and kind and gid and compare.SLUG_RE.match(slug)):
                raise MarketFileError(f"{path.name} line {n}: a value is missing or not valid.")
            out.setdefault(source, {})[geo_key(kind, gid)] = slug
    return out


# -- value parsing -----------------------------------------------------------------------------------


def number(value: Any) -> float | None:
    """Return a float, or None for an empty value, NA, or text that is not a number."""
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if text in ("", "NA", "N/A", "NaN", "nan", "null", "-"):
        return None
    if text.endswith("%"):
        text = text[:-1]
    if text.startswith("$"):
        text = text[1:]
    try:
        out = float(text)
    except ValueError:
        return None
    return out if out == out and out not in (float("inf"), float("-inf")) else None


def whole(value: Any) -> int | None:
    n = number(value)
    return None if n is None else round(n)


def month_period(yyyymm: str) -> tuple[date, date]:
    """Return the first and the last day of the month 'YYYYMM'. Raise ValueError for a bad value."""
    text = str(yyyymm).strip()
    if len(text) != 6 or not text.isdigit():
        raise ValueError(f"The month {yyyymm!r} is not in the form YYYYMM.")
    start = date(int(text[:4]), int(text[4:]), 1)
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return start, end


def _csv_rows(text: str) -> Iterable[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    for row in reader:
        if None in row:  # a row with more fields than the header: a note line or a damaged line.
            continue
        yield row


def decode_body(response: Any) -> str:
    """Return the body text of an egress response (httpx response or a test double)."""
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content).decode("utf-8-sig", errors="replace")
    text = getattr(response, "text", None)
    if isinstance(text, str):
        return text
    body = getattr(response, "body", None)
    if isinstance(body, (bytes, bytearray)):
        return bytes(body).decode("utf-8-sig", errors="replace")
    if isinstance(body, str):
        return body
    raise MarketFileError("The response has no body text.")


# -- Realtor.com -------------------------------------------------------------------------------------

# Columns that the loader keeps in raw.record. The files have more columns (month-on-month and year-on-year).
REALTOR_KEEP = (
    "month_date_yyyymm",
    "county_fips",
    "county_name",
    "postal_code",
    "zip_name",
    "median_listing_price",
    "active_listing_count",
    "median_days_on_market",
    "new_listing_count",
    "price_reduced_count",
    "price_reduced_share",
    "pending_listing_count",
    "median_listing_price_per_square_foot",
    "median_square_feet",
    "average_listing_price",
    "total_listing_count",
    "quality_flag",
)


def realtor_rows(
    text: str, geo_kind: str, wanted: Mapping[tuple[str, str], str], *, source_url: str | None = None
) -> list[RawItem]:
    """Return one raw item for each row of a mapped region. Discard all other rows."""
    id_col = "county_fips" if geo_kind == "county" else "postal_code"
    items: list[RawItem] = []
    for row in _csv_rows(text):
        month = (row.get("month_date_yyyymm") or "").strip()
        gid = (row.get(id_col) or "").strip()
        if not month.isdigit() or len(month) != 6 or not gid:
            continue
        key = geo_key(geo_kind, gid)
        if key not in wanted:
            continue
        payload = {k: row[k] for k in REALTOR_KEEP if k in row}
        payload["geo_kind"] = geo_kind
        payload["geo_id"] = key[1]
        payload["area_slug"] = wanted[key]
        items.append(
            RawItem(external_id=f"{geo_kind}:{key[1]}:{month}", payload=payload, source_url=source_url)
        )
    return items


def realtor_stat(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return the market_stat candidate of one Realtor.com row. Raise RejectRecord for a bad row."""
    try:
        start, end = month_period(payload.get("month_date_yyyymm", ""))
    except ValueError as exc:
        raise RejectRecord(str(exc)) from None
    slug = payload.get("area_slug")
    if not isinstance(slug, str) or not compare.SLUG_RE.match(slug):
        raise RejectRecord("The row has no valid area slug.")
    share = number(payload.get("price_reduced_share"))
    if share is not None and not 0 <= share <= 1:
        share = None
    return {
        "kind": "file_row",
        "area_slug": slug,
        "period_kind": "month",
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "values": {
            "median_list_price": whole(payload.get("median_listing_price")),
            "active_listings": whole(payload.get("active_listing_count")),
            "new_listings": whole(payload.get("new_listing_count")),
            "median_days_on_market": number(payload.get("median_days_on_market")),
            "median_price_per_sqft": number(payload.get("median_listing_price_per_square_foot")),
            "price_drops_share": share,
        },
    }


# -- Redfin Data Center ------------------------------------------------------------------------------

# Column names of the Redfin files (research/boise-compare.md 4.1). Each measure has alternatives,
# because Redfin changed the files in 2026 and the full header was not recorded.
REDFIN_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "median_sale_price": ("MEDIAN SALE PRICE NSA ($)", "MEDIAN SALE PRICE ($)", "MEDIAN SALE PRICE"),
    "median_price_per_sqft": ("MEDIAN SALE PRICE PER SQ.FT. ($)", "MEDIAN SALE PPSF ($)", "MEDIAN PPSF"),
    "homes_sold": ("HOMES SOLD",),
    "new_listings": ("NEW LISTINGS",),
    "active_listings": ("ACTIVE LISTINGS", "INVENTORY"),
    "months_of_supply": ("MONTHS OF SUPPLY",),
    "median_days_on_market": ("MEDIAN DAYS ON MARKET (DAYS)", "MEDIAN DAYS ON MARKET", "MEDIAN DOM"),
    "sale_to_list_ratio": (
        "AVERAGE SALE TO LIST RATIO (%)",
        "AVERAGE SALE TO LIST RATIO",
        "AVG SALE TO LIST",
    ),
    "median_list_price": ("MEDIAN LIST PRICE ($)", "MEDIAN LIST PRICE"),
}
REDFIN_KEYS = ("REGION ID", "REGION TYPE", "REGION NAME", "PERIOD BEGIN", "PERIOD END")


def _first(row: Mapping[str, Any], names: Sequence[str]) -> Any:
    for name in names:
        if name in row and row[name] not in (None, ""):
            return row[name]
    return None


def _redfin_geo(row: Mapping[str, str], geo_kind: str) -> tuple[str, str]:
    if geo_kind == "city":
        return geo_key("city", row.get("REGION NAME", ""))
    return geo_key(geo_kind, row.get("REGION ID", ""))


def redfin_rows(
    text: str,
    geo_kind: str,
    wanted: Mapping[tuple[str, str], str],
    *,
    partial: bool,
    source_url: str | None = None,
) -> list[RawItem]:
    """Return one raw item for each row of a mapped region.

    partial is true for a Range response. The last line of a Range response can be cut. It is dropped.
    """
    if partial:
        cut = text.rfind("\n")
        text = text[: cut + 1] if cut >= 0 else ""
    items: list[RawItem] = []
    for row in _csv_rows(text):
        key = _redfin_geo(row, geo_kind)
        if key not in wanted:
            continue
        begin = (row.get("PERIOD BEGIN") or "").strip()
        end = (row.get("PERIOD END") or "").strip()
        if not begin or not end:
            continue
        payload: dict[str, Any] = {k: row.get(k) for k in REDFIN_KEYS}
        for names in REDFIN_COLUMNS.values():
            for name in names:
                if name in row:
                    payload[name] = row[name]
        payload["geo_kind"] = geo_kind
        payload["geo_id"] = key[1]
        payload["area_slug"] = wanted[key]
        items.append(
            RawItem(external_id=f"{geo_kind}:{key[1]}:{begin}:{end}", payload=payload, source_url=source_url)
        )
    return items


def redfin_stat(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return the market_stat candidate of one Redfin row. Raise RejectRecord for a bad row."""
    try:
        start = date.fromisoformat(str(payload.get("PERIOD BEGIN", "")).strip()[:10])
        end = date.fromisoformat(str(payload.get("PERIOD END", "")).strip()[:10])
    except ValueError:
        raise RejectRecord("The row has no valid period.") from None
    if end < start:
        raise RejectRecord("The period end is before the period start.")
    slug = payload.get("area_slug")
    if not isinstance(slug, str) or not compare.SLUG_RE.match(slug):
        raise RejectRecord("The row has no valid area slug.")
    days = (end - start).days
    kind = "week" if days <= 8 else "month" if days <= 31 else "quarter" if days <= 93 else "year"
    ratio = number(_first(payload, REDFIN_COLUMNS["sale_to_list_ratio"]))
    if ratio is not None and ratio > 3:
        ratio = ratio / 100
    values: dict[str, Any] = {
        "median_sale_price": whole(_first(payload, REDFIN_COLUMNS["median_sale_price"])),
        "median_list_price": whole(_first(payload, REDFIN_COLUMNS["median_list_price"])),
        "median_price_per_sqft": number(_first(payload, REDFIN_COLUMNS["median_price_per_sqft"])),
        "homes_sold": whole(_first(payload, REDFIN_COLUMNS["homes_sold"])),
        "new_listings": whole(_first(payload, REDFIN_COLUMNS["new_listings"])),
        "active_listings": whole(_first(payload, REDFIN_COLUMNS["active_listings"])),
        "months_of_supply": number(_first(payload, REDFIN_COLUMNS["months_of_supply"])),
        "median_days_on_market": number(_first(payload, REDFIN_COLUMNS["median_days_on_market"])),
        "sale_to_list_ratio": ratio,
    }
    return {
        "kind": "file_row",
        "area_slug": slug,
        "period_kind": kind,
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "values": values,
    }


# -- connectors --------------------------------------------------------------------------------------


def _file_plan(
    files: Mapping[str, MarketFile], params: Mapping[str, Any], default: Sequence[str]
) -> list[str]:
    names = params.get("files", list(default))
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list) or not names:
        raise MarketFileError("params.files must be a list of file names.")
    out: list[str] = []
    for name in names:
        if name not in files:
            raise MarketFileError(f"The file {name!r} is not a permitted market file.")
        if name not in out:
            out.append(name)
    return out


@register_connector
class RealtorFilesConnector(Connector):
    """Realtor.com research files: one request for each file, one raw record for each mapped row."""

    key = REALTOR_PROVIDER
    source_slug = REALTOR_SOURCE
    provider_key = REALTOR_PROVIDER
    run_kind = "pull"
    max_duration_s = 3600.0

    def plan(self, area: Any, params: Mapping[str, Any]) -> Sequence[Any]:
        return _file_plan(REALTOR_FILES, params, ["county"])

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        spec = REALTOR_FILES[request]
        url = REALTOR_BASE + spec.path
        check_file_url(url)
        wanted = load_area_map().get(REALTOR_SOURCE, {})
        wanted = {k: v for k, v in wanted.items() if k[0] == spec.geo_kind}
        if not wanted:
            log.info(
                "The area map has no %s region for Realtor.com. The run sends no request.", spec.geo_kind
            )
            return []
        response = await ctx.http.get(url, max_bytes=spec.max_bytes, timeout_s=spec.timeout_s)
        if response.status_code != 200:
            raise MarketFileError(f"The file {spec.name} returned HTTP {response.status_code}.")
        items = realtor_rows(decode_body(response), spec.geo_kind, wanted, source_url=url)
        log.info("The Realtor.com file %s gave %s rows of mapped regions.", spec.name, len(items))
        return items

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        if not isinstance(raw.payload, Mapping):
            raise RejectRecord("The raw record has no JSON payload.")
        return [Candidate("market_stat", realtor_stat(raw.payload))]


@register_connector
class RedfinDataCenterConnector(Connector):
    """Redfin Data Center files. The provider stays disabled until Redfin answers in writing."""

    key = REDFIN_PROVIDER
    source_slug = REDFIN_SOURCE
    provider_key = REDFIN_PROVIDER
    run_kind = "pull"
    max_duration_s = 3600.0

    def plan(self, area: Any, params: Mapping[str, Any]) -> Sequence[Any]:
        return _file_plan(REDFIN_FILES, params, list(REDFIN_FILES))

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        spec = REDFIN_FILES[request]
        url = REDFIN_BASE + spec.path
        check_file_url(url)
        wanted = load_area_map().get(REDFIN_SOURCE, {})
        wanted = {k: v for k, v in wanted.items() if k[0] == spec.geo_kind}
        if not wanted:
            return []
        headers = {"Range": f"bytes=0-{spec.range_bytes - 1}"} if spec.range_bytes else None
        response = await ctx.http.get(
            url, headers=headers, max_bytes=spec.max_bytes, timeout_s=spec.timeout_s
        )
        if response.status_code not in (200, 206):
            raise MarketFileError(f"The file {spec.name} returned HTTP {response.status_code}.")
        return redfin_rows(
            decode_body(response), spec.geo_kind, wanted, partial=response.status_code == 206, source_url=url
        )

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        if not isinstance(raw.payload, Mapping):
            raise RejectRecord("The raw record has no JSON payload.")
        return [Candidate("market_stat", redfin_stat(raw.payload))]


def month_periods(today: date, months: int) -> list[tuple[date, date]]:
    """Return the current month (to today) and the months before it, oldest first."""
    if not 1 <= months <= 120:
        raise MarketFileError("params.months must be 1 to 120.")
    out: list[tuple[date, date]] = []
    start = today.replace(day=1)
    end = today
    for _ in range(months):
        out.append((start, end))
        end = start - timedelta(days=1)
        start = end.replace(day=1)
    return list(reversed(out))


@register_connector
class AppStatsConnector(Connector):
    """Scout listing statistics of each month for each area. It sends no request.

    One raw record names one month. The sink calculates the values of all areas from the listing tables.
    """

    key = APP_CONNECTOR
    source_slug = APP_SOURCE
    provider_key = None
    run_kind = "enrich"
    max_duration_s = 1800.0

    def plan(self, area: Any, params: Mapping[str, Any]) -> Sequence[Any]:
        months = params.get("months", 2)
        if not isinstance(months, int) or isinstance(months, bool):
            raise MarketFileError("params.months must be a whole number.")
        today = params.get("today")
        day = date.fromisoformat(today) if isinstance(today, str) else compare.local_today()
        return month_periods(day, months)

    async def fetch(self, ctx: RunContext, request: Any) -> Iterable[RawItem]:
        start, end = request
        return [
            RawItem(
                external_id=f"app-stats:month:{start.isoformat()}",
                payload={
                    "period_kind": "month",
                    "period_start": start.isoformat(),
                    "period_end": end.isoformat(),
                },
            )
        ]

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        p = raw.payload if isinstance(raw.payload, Mapping) else {}
        try:
            start = date.fromisoformat(str(p.get("period_start")))
            end = date.fromisoformat(str(p.get("period_end")))
        except ValueError:
            raise RejectRecord("The raw record has no valid period.") from None
        return [
            Candidate(
                "market_stat",
                {
                    "kind": "app_stats",
                    "period_kind": "month",
                    "period_start": start.isoformat(),
                    "period_end": end.isoformat(),
                },
            )
        ]


# -- sink --------------------------------------------------------------------------------------------

_M_COLUMNS = ", ".join("m." + k for k in compare.MARKET_KEYS)

_UPSERT_SQL = f"""
INSERT INTO core.market_stat (area_id, source_id, period_kind, period_start, period_end,
                              {", ".join(compare.MARKET_KEYS)}, run_id)
VALUES (%(area_id)s, %(source_id)s, %(period_kind)s, %(period_start)s, %(period_end)s,
        {", ".join("%(" + k + ")s" for k in compare.MARKET_KEYS)}, %(run_id)s)
ON CONFLICT (area_id, source_id, period_kind, period_start) DO UPDATE
   SET period_end = EXCLUDED.period_end,
       {", ".join(k + " = EXCLUDED." + k for k in compare.MARKET_KEYS)},
       run_id = EXCLUDED.run_id, loaded_at = now()
 WHERE (core.market_stat.period_end, {", ".join("core.market_stat." + k for k in compare.MARKET_KEYS)})
       IS DISTINCT FROM
       (EXCLUDED.period_end, {", ".join("EXCLUDED." + k for k in compare.MARKET_KEYS)})
RETURNING id, (xmax = 0) AS created
"""  # noqa: S608 - the column lists are constants. Values are bound.


# Set the app statistics of one month to NULL. Only a row that has a value changes.
_CLEAR_SQL = f"""
UPDATE core.market_stat
   SET {", ".join(k + " = NULL" for k in compare.APP_STAT_COLUMNS)}, run_id = %(run_id)s, loaded_at = now()
 WHERE source_id = %(source_id)s AND period_kind = 'month' AND period_start = %(period_start)s
   AND num_nonnulls({", ".join(compare.APP_STAT_COLUMNS)}) > 0
"""  # noqa: S608 - the column lists are constants. Values are bound.


async def upsert_stat(
    conn: AsyncConnection,
    *,
    area_id: int,
    source_id: int,
    run_id: int | None,
    period_kind: str,
    period_start: date | str,
    period_end: date | str,
    values: Mapping[str, Any],
) -> SinkResult:
    """Insert or update one core.market_stat row. A row with the same values stays unchanged."""
    params: dict[str, Any] = {k: values.get(k) for k in compare.MARKET_KEYS}
    params.update(
        area_id=area_id,
        source_id=source_id,
        run_id=run_id,
        period_kind=period_kind,
        period_start=period_start,
        period_end=period_end,
    )
    cur = await conn.execute(_UPSERT_SQL, params)  # type: ignore[arg-type]
    row = await cur.fetchone()
    if row is not None:
        return SinkResult(entity_id=int(row[0]), created=bool(row[1]), updated=not bool(row[1]))
    cur = await conn.execute(
        """
        SELECT id FROM core.market_stat
         WHERE area_id = %s AND source_id = %s AND period_kind = %s AND period_start = %s
        """,
        (area_id, source_id, period_kind, period_start),
    )
    found = await cur.fetchone()
    return SinkResult(entity_id=int(found[0]) if found else None)


async def stat_area_ids(conn: AsyncConnection) -> list[int]:
    """Return the areas of the app statistics: each area that is not a rule area."""
    cur = await conn.execute("SELECT id FROM core.area WHERE NOT is_rule_area ORDER BY id")
    return [int(r[0]) for r in await cur.fetchall()]


class MarketStatSink:
    """Writes market_stat candidates (entity type market_stat) to core.market_stat."""

    async def apply(
        self, conn: AsyncConnection, ctx: RunContext, candidate: Candidate, raw_id: int
    ) -> SinkResult:
        data = candidate.data
        kind = data.get("kind")
        if kind == "file_row":
            return await self._file_row(conn, ctx, data)
        if kind == "app_stats":
            return await self._app_stats(conn, ctx, data)
        raise ValueError(f"The market_stat candidate has the unknown kind {kind!r}.")

    async def _file_row(self, conn: AsyncConnection, ctx: RunContext, data: Mapping[str, Any]) -> SinkResult:
        cur = await conn.execute("SELECT id FROM core.area WHERE slug = %s", (data["area_slug"],))
        row = await cur.fetchone()
        if row is None:
            log.warning("The area %s is not in core.area. The sink skips its market row.", data["area_slug"])
            return SinkResult(entity_id=None)
        return await upsert_stat(
            conn,
            area_id=int(row[0]),
            source_id=ctx.source_id,
            run_id=ctx.run_id,
            period_kind=data["period_kind"],
            period_start=data["period_start"],
            period_end=data["period_end"],
            values=data.get("values") or {},
        )

    async def _app_stats(self, conn: AsyncConnection, ctx: RunContext, data: Mapping[str, Any]) -> SinkResult:
        start = date.fromisoformat(data["period_start"])
        end = date.fromisoformat(data["period_end"])
        first_day = await compare.history_start(conn)
        if first_day is None or end < first_day:
            # Scout has no listing data for this month. A count of 0 would read as a real market value.
            # The sink writes no row. It sets the values of a row from an older run to NULL.
            cur = await conn.execute(
                _CLEAR_SQL, {"source_id": ctx.source_id, "period_start": start, "run_id": ctx.run_id}
            )
            ctx.counters.rows_updated += cur.rowcount
            log.info("The month %s is before the listing history. The sink writes no statistics.", start)
            return SinkResult(entity_id=None)
        ids = await stat_area_ids(conn)
        stats = await compare.app_stats(conn, ids, start, end)
        first: SinkResult | None = None
        for area_id, values in stats.items():
            result = await upsert_stat(
                conn,
                area_id=area_id,
                source_id=ctx.source_id,
                run_id=ctx.run_id,
                period_kind="month",
                period_start=start,
                period_end=end,
                values={k: values.get(k) for k in compare.APP_STAT_COLUMNS},
            )
            if first is None:
                # The runner counts the result of the first area row.
                first = result
                continue
            ctx.counters.rows_created += int(result.created)
            ctx.counters.rows_updated += int(result.updated)
        return first or SinkResult(entity_id=None)


SINK = MarketStatSink()
register_sink("market_stat", SINK)

register_schedule_kind("market.realtor_files", REALTOR_PROVIDER)
register_schedule_kind("market.redfin_files", REDFIN_PROVIDER)
register_schedule_kind("market.app_stats", APP_CONNECTOR)


async def stat_rows(conn: AsyncConnection, source_slug: str) -> list[dict[str, Any]]:
    """Return the core.market_stat rows of one source with the area slug. Tests and the runbook use it."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT a.slug, m.period_kind, m.period_start, m.period_end, {_M_COLUMNS}
              FROM core.market_stat m
              JOIN core.area a ON a.id = m.area_id
              JOIN core.source s ON s.id = m.source_id
             WHERE s.slug = %s ORDER BY a.slug, m.period_start
            """,  # noqa: S608 - the column list is a constant.
            (source_slug,),
        )
        return await cur.fetchall()
