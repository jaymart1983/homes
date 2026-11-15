"""Tax-rate loader and district-code format map (work package PC-11).

Source: subsystem-property-context.md sections 5.2, 5.3 and 5.4, and the PC-11 row of section 10.

The loader reads one rate file each year into ref.tax_rate:

- Utah: the Utah State Tax Commission "Tax Rates by Area" file (tax area rate of each county).
- Idaho: the levy rate of each tax code area (TCA) of Ada County.

The state publishes these files as PDF or spreadsheet files. A person converts the rows of the counties of
the rebuild to one CSV file (runbook docs/rebuild/runbooks/pc-11-tax-rates.md). The CSV file has a header
row with these columns:

- county_fips or county: the 5-digit FIPS code, or the county name of the state (for example "Utah").
- district_code: the tax area or TCA code as the state file gives it.
- rate: the total rate of the area. The unit is a fraction (0.009611) or a percent (0.9611).
- district_name: optional. The loader ignores it.

A row with a first cell that starts with "#" is a comment.

Format map. One function, normalize_district, gives the join key for the state file and for the parcel
column core.parcel.tax_district. The same function on both sides makes the join:

1. Trim spaces. Ada CODEAREA has trailing spaces, for example "01-6  " (critic live check).
2. Utah: remove a name after " - ". Utah County writes the tax area as "010 - LEHI CITY".
3. Remove the other spaces. Change letters to uppercase.
4. Keep only codes with letters, digits and dashes.
5. Remove the leading zeros of each digit group at the start of a dash part.
   Lehi LIR gives "10" and Utah County gives "010". Ada gives "01-6". Both become "10" and "1-6".

The Lehi join is not verified (test T3). tax_estimate.py shows "rate not available" for Lehi until T3 passes.
The Ada format of the state levy file is not verified. The load report counts the parcel codes with no rate.

The loader replaces the rows of each county and year in the file in one transaction. It never sends a
network request. The worker role scout_worker writes ref.tax_rate.

Usage:
    python -m scout.records.tax_rates load FILE --state UT --year 2025 --source-url URL [--rate-unit percent]
    python -m scout.records.tax_rates load FILE ... --dry-run     Check the file. Do not write.
    python -m scout.records.tax_rates report --state ID --year 2026   Count the parcel codes with no rate.

This module opens no network connection.
"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ACTOR = "connector:tax_rates"

# Counties of the rebuild and their states. Salt Lake County rows are optional: the county layer gives a rate.
COUNTY_STATE = {"49035": "UT", "49049": "UT", "16001": "ID"}
STATE_FIPS = {"UT": "49", "ID": "16"}

# County names of each state (state nomenclature lists). A name outside the rebuild gives a skipped row.
# An unknown name is an error, because a typing error must not hide a row.
COUNTY_NAMES: dict[str, dict[str, str | None]] = {
    "UT": {
        **dict.fromkeys(
            [
                "BEAVER",
                "BOX ELDER",
                "CACHE",
                "CARBON",
                "DAGGETT",
                "DAVIS",
                "DUCHESNE",
                "EMERY",
                "GARFIELD",
                "GRAND",
                "IRON",
                "JUAB",
                "KANE",
                "MILLARD",
                "MORGAN",
                "PIUTE",
                "RICH",
                "SAN JUAN",
                "SANPETE",
                "SEVIER",
                "SUMMIT",
                "TOOELE",
                "UINTAH",
                "WASATCH",
                "WASHINGTON",
                "WAYNE",
                "WEBER",
            ]
        ),
        "SALT LAKE": "49035",
        "UTAH": "49049",
    },
    "ID": {
        **dict.fromkeys(
            [
                "ADAMS",
                "BANNOCK",
                "BEAR LAKE",
                "BENEWAH",
                "BINGHAM",
                "BLAINE",
                "BOISE",
                "BONNER",
                "BONNEVILLE",
                "BOUNDARY",
                "BUTTE",
                "CAMAS",
                "CANYON",
                "CARIBOU",
                "CASSIA",
                "CLARK",
                "CLEARWATER",
                "CUSTER",
                "ELMORE",
                "FRANKLIN",
                "FREMONT",
                "GEM",
                "GOODING",
                "IDAHO",
                "JEFFERSON",
                "JEROME",
                "KOOTENAI",
                "LATAH",
                "LEMHI",
                "LEWIS",
                "LINCOLN",
                "MADISON",
                "MINIDOKA",
                "NEZ PERCE",
                "ONEIDA",
                "OWYHEE",
                "PAYETTE",
                "POWER",
                "SHOSHONE",
                "TETON",
                "TWIN FALLS",
                "VALLEY",
                "WASHINGTON",
            ]
        ),
        "ADA": "16001",
    },
}

RATE_UNITS = {"fraction": Decimal(1), "percent": Decimal(100)}
RATE_PLACES = Decimal("0.0000000001")  # ref.tax_rate.rate is numeric(12,10).
RATE_LIMIT = Decimal("0.1")  # The database check: rate < 0.1.
# A total rate of a tax area is 0.001 or more. A smaller value shows a fraction file with the unit percent.
RATE_FLOOR = Decimal("0.001")
CODE_RE = re.compile(r"^[A-Z0-9-]{1,32}$")
NUMBER_RE = re.compile(r"^[0-9]*\.?[0-9]+$|^[0-9]+\.$")
LEADING_ZEROS_RE = re.compile(r"^0+(?=[0-9])")
UTAH_NAME_RE = re.compile(r"^(\S+)\s+-\s+\S.*$")
YEAR_LOW, YEAR_HIGH = 2000, 2100
MAX_ERRORS_SHOWN = 50


class TaxRateError(ValueError):
    """The rate file or a load setting is not valid."""


@dataclass(frozen=True)
class RateRow:
    """One row for ref.tax_rate."""

    state: str
    county_fips: str
    year: int
    district_code: str
    district_code_raw: str
    rate: Decimal
    source_url: str
    line: int


@dataclass(frozen=True)
class SkippedRow:
    line: int
    reason: str  # county_not_in_scope or no_rate
    text: str


@dataclass
class RateTable:
    """The checked content of one rate file."""

    state: str
    year: int
    source_url: str
    rows: list[RateRow] = field(default_factory=list)
    skipped: list[SkippedRow] = field(default_factory=list)
    duplicates: int = 0

    def counties(self) -> list[str]:
        return sorted({r.county_fips for r in self.rows})


# Format map ----------------------------------------------------------------------------------------------


def normalize_district(county_fips: str, raw: object) -> str | None:
    """Return the join key of a tax area or TCA code. Return None for an empty or unusable code.

    Raise TaxRateError when the county is not a county of the rebuild.
    """
    state = COUNTY_STATE.get(county_fips)
    if state is None:
        raise TaxRateError(f"The county FIPS code {county_fips!r} is not 49035, 49049 or 16001.")
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        raw = str(raw)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if state == "UT":
        named = UTAH_NAME_RE.match(text)
        if named:
            text = named.group(1)
    text = re.sub(r"\s+", "", text).upper()
    if not text or not CODE_RE.match(text):
        return None
    parts = [LEADING_ZEROS_RE.sub("", part) for part in text.split("-")]
    if any(not part for part in parts):
        return None
    return "-".join(parts)


# Rate parser ----------------------------------------------------------------------------------------------


def parse_rate(raw: str, unit: str = "fraction") -> Decimal:
    """Return the rate as a fraction with 10 decimal places at most. Raise TaxRateError for a bad value."""
    divisor = RATE_UNITS.get(unit)
    if divisor is None:
        raise TaxRateError(f"The rate unit {unit!r} is not known. Use fraction or percent.")
    text = raw.strip()
    if not NUMBER_RE.match(text):
        if text.startswith("-") and NUMBER_RE.match(text[1:]):
            raise TaxRateError(f"The rate {raw!r} is not more than 0.")
        raise TaxRateError(f"The rate {raw!r} is not a number.")
    try:
        value = Decimal(text) / divisor
    except InvalidOperation:
        raise TaxRateError(f"The rate {raw!r} is not a number.") from None
    if value <= 0:
        raise TaxRateError(f"The rate {raw!r} is not more than 0.")
    value = value.quantize(RATE_PLACES, rounding=ROUND_HALF_EVEN)
    if value >= RATE_LIMIT:
        raise TaxRateError(
            f"The rate {raw!r} gives {value} as a fraction. A tax rate is less than 0.1. Check the rate unit."
        )
    if value < RATE_FLOOR:
        raise TaxRateError(
            f"The rate {raw!r} gives {format(value, 'f')} as a fraction. "
            "A total tax rate is 0.001 or more. Check the rate unit."
        )
    # Remove the trailing zeros. The value is less than 0.1, so the text always keeps "0.".
    return Decimal(format(value, "f").rstrip("0"))


# File reader ---------------------------------------------------------------------------------------------


def _check_settings(state: str, year: int, source_url: str) -> None:
    if state not in STATE_FIPS:
        raise TaxRateError(f"The state {state!r} is not UT or ID.")
    if isinstance(year, bool) or not isinstance(year, int) or not YEAR_LOW <= year <= YEAR_HIGH:
        raise TaxRateError(f"The year {year!r} is not from {YEAR_LOW} to {YEAR_HIGH}.")
    if not isinstance(source_url, str) or not re.match(r"^https://[^\s/]+\S*$", source_url):
        raise TaxRateError("The source URL must start with https:// and name a host.")


def _county(state: str, row: dict[str, str]) -> str | None:
    """Return the county FIPS code, or None for a county outside the rebuild. Raise for a bad value."""
    fips = (row.get("county_fips") or "").strip()
    name = (row.get("county") or "").strip()
    if not fips and re.fullmatch(r"[0-9]{5}", name):
        # The column county can also hold a FIPS code.
        fips, name = name, ""
    if fips:
        if not re.fullmatch(r"[0-9]{5}", fips):
            raise TaxRateError(f"The county FIPS code {fips!r} does not have 5 digits.")
        if not fips.startswith(STATE_FIPS[state]):
            raise TaxRateError(f"The county {fips} is not a county of the state {state}.")
        return fips if fips in COUNTY_STATE else None
    if name:
        key = re.sub(r"\s+", " ", name.upper().strip()).removesuffix(" COUNTY")
        names = COUNTY_NAMES[state]
        if key not in names:
            raise TaxRateError(f"The county name {name!r} is not a county of the state {state}.")
        return names[key]
    raise TaxRateError("The row has no county.")


def read_rate_file(
    path: Path, *, state: str, year: int, source_url: str, rate_unit: str = "fraction"
) -> RateTable:
    """Read and check a rate file. Raise TaxRateError with each error of the file."""
    _check_settings(state, year, source_url)
    if rate_unit not in RATE_UNITS:
        raise TaxRateError(f"The rate unit {rate_unit!r} is not known. Use fraction or percent.")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise TaxRateError(f"Cannot read the rate file {path}: {exc.strerror}.") from None
    reader = csv.DictReader(text.splitlines())
    columns = {c.strip().lower() for c in (reader.fieldnames or []) if c}
    if not ({"county_fips", "county"} & columns):
        raise TaxRateError("The rate file needs the column county_fips or the column county.")
    for need in ("district_code", "rate"):
        if need not in columns:
            raise TaxRateError(f"The rate file needs the column {need}.")
    table = RateTable(state=state, year=year, source_url=source_url)
    errors: list[str] = []
    seen: dict[tuple[str, str], RateRow] = {}
    for index, raw_row in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "") for k, v in raw_row.items() if k is not None}
        first = next(iter(raw_row.values()), "") or ""
        if first.lstrip().startswith("#") or not any(v.strip() for v in row.values()):
            continue
        line_text = ",".join(v.strip() for v in row.values())
        if None in raw_row or any(v is None for v in raw_row.values()):
            # csv gives None for a missing field and the key None for an extra field.
            errors.append(f"line {index}: the row does not have the same number of fields as the header.")
            continue
        try:
            fips = _county(state, row)
            if fips is None:
                table.skipped.append(SkippedRow(index, "county_not_in_scope", line_text))
                continue
            raw_code = row.get("district_code", "")
            code = normalize_district(fips, raw_code)
            if code is None:
                raise TaxRateError(
                    f"The district code {raw_code!r} is empty or has a character that is not valid."
                )
            raw_rate = row.get("rate", "").strip()
            if not raw_rate:
                table.skipped.append(SkippedRow(index, "no_rate", line_text))
                continue
            rate = parse_rate(raw_rate, rate_unit)
        except TaxRateError as exc:
            errors.append(f"line {index}: {exc}")
            continue
        new = RateRow(state, fips, year, code, raw_code.strip(), rate, source_url, index)
        old = seen.get((fips, code))
        if old is None:
            seen[(fips, code)] = new
            table.rows.append(new)
        elif old.rate == rate:
            table.duplicates += 1
        else:
            errors.append(
                f"line {index}: the code {raw_code.strip()!r} and the code {old.district_code_raw!r} "
                f"of line {old.line} give the key {code} with two rates ({old.rate} and {rate}). "
                "Check the format map."
            )
    if errors:
        shown = errors[:MAX_ERRORS_SHOWN]
        more = len(errors) - len(shown)
        tail = f"\n... and {more} more errors." if more else ""
        raise TaxRateError(f"The rate file {path.name} has {len(errors)} errors:\n" + "\n".join(shown) + tail)
    if not table.rows:
        raise TaxRateError(f"The rate file {path.name} has no rate row for a county of the rebuild.")
    return table


# Database --------------------------------------------------------------------------------------------------

_DELETE = "DELETE FROM ref.tax_rate WHERE state = %s AND county_fips = %s AND year = %s"
_INSERT = """INSERT INTO ref.tax_rate (state, county_fips, year, district_code, district_code_raw, rate,
                                   source_url, loaded_by)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"""


@dataclass(frozen=True)
class LoadResult:
    state: str
    year: int
    inserted: dict[str, int]
    deleted: dict[str, int]


def load_rate_table(conn: Any, table: RateTable, *, actor: str = ACTOR) -> LoadResult:
    """Replace the rows of each county and year of the table in ref.tax_rate. Use one transaction.

    conn is a psycopg Connection (sync). The function commits only through conn.transaction().
    """
    if not actor or not actor.strip():
        raise TaxRateError("The actor text is empty.")
    inserted: dict[str, int] = {}
    deleted: dict[str, int] = {}
    with conn.transaction():
        for fips in table.counties():
            cur = conn.execute(_DELETE, (table.state, fips, table.year))
            deleted[fips] = cur.rowcount
            rows = [r for r in table.rows if r.county_fips == fips]
            with conn.cursor() as cur2:
                cur2.executemany(
                    _INSERT,
                    [
                        (
                            r.state,
                            r.county_fips,
                            r.year,
                            r.district_code,
                            r.district_code_raw,
                            r.rate,
                            r.source_url,
                            actor,
                        )
                        for r in rows
                    ],
                )
            inserted[fips] = len(rows)
    for fips in sorted(inserted):
        log.info(
            "Tax rates %s %s county %s: %d rows loaded, %d old rows replaced.",
            table.state,
            table.year,
            fips,
            inserted[fips],
            deleted[fips],
        )
    return LoadResult(table.state, table.year, inserted, deleted)


@dataclass(frozen=True)
class JoinReport:
    """Parcel tax districts of one county and the share that finds a rate of one year."""

    county_fips: str
    year: int
    codes: int
    codes_matched: int
    parcels: int
    parcels_matched: int
    unmatched_codes: tuple[str, ...]


def join_report(conn: Any, state: str, year: int, counties: Iterable[str] | None = None) -> list[JoinReport]:
    """Count the parcel tax districts that find a rate in ref.tax_rate for the year. Send no request."""
    wanted = sorted(c for c in (counties or COUNTY_STATE) if COUNTY_STATE.get(c) == state)
    out: list[JoinReport] = []
    for fips in wanted:
        codes = {
            row[0]
            for row in conn.execute(
                "SELECT district_code FROM ref.tax_rate WHERE state = %s AND county_fips = %s AND year = %s",
                (state, fips, year),
            ).fetchall()
        }
        found = conn.execute(
            """SELECT tax_district, count(*) FROM core.parcel
               WHERE county_fips = %s AND tax_district IS NOT NULL GROUP BY tax_district""",
            (fips,),
        ).fetchall()
        by_key: dict[str, int] = {}
        for raw, n in found:
            key = normalize_district(fips, raw) or f"(unusable) {raw!r}"
            by_key[key] = by_key.get(key, 0) + int(n)
        matched = {k for k in by_key if k in codes}
        out.append(
            JoinReport(
                county_fips=fips,
                year=year,
                codes=len(by_key),
                codes_matched=len(matched),
                parcels=sum(by_key.values()),
                parcels_matched=sum(by_key[k] for k in matched),
                unmatched_codes=tuple(sorted(set(by_key) - matched)),
            )
        )
    return out


# Command line ----------------------------------------------------------------------------------------------


def _connect() -> Any:
    """Open a sync connection as scout_worker with the worker settings of the environment."""
    import psycopg

    from scout.jobs.config import load_worker_settings

    return psycopg.connect(load_worker_settings().conninfo("scout-tax-rates"))


def _print_report(reports: Sequence[JoinReport]) -> None:
    for r in reports:
        print(
            f"County {r.county_fips}, rate year {r.year}: {r.codes_matched} of {r.codes} "
            f"parcel district codes find a rate ({r.parcels_matched} of {r.parcels} parcels)."
        )
        if r.unmatched_codes:
            shown = ", ".join(r.unmatched_codes[:20])
            more = len(r.unmatched_codes) - 20
            print(f"  Codes with no rate: {shown}" + (f" and {more} more." if more > 0 else "."))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load the yearly tax-rate file into ref.tax_rate.")
    sub = parser.add_subparsers(dest="command", required=True)
    load = sub.add_parser("load", help="Check a rate file and load it.")
    load.add_argument("file", type=Path)
    load.add_argument("--state", required=True, choices=sorted(STATE_FIPS))
    load.add_argument("--year", required=True, type=int)
    load.add_argument("--source-url", required=True)
    load.add_argument("--rate-unit", default="fraction", choices=sorted(RATE_UNITS))
    load.add_argument("--dry-run", action="store_true", help="Check the file. Do not open the database.")
    report = sub.add_parser("report", help="Count the parcel district codes that find a rate.")
    report.add_argument("--state", required=True, choices=sorted(STATE_FIPS))
    report.add_argument("--year", required=True, type=int)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if args.command == "load":
        try:
            table = read_rate_file(
                args.file,
                state=args.state,
                year=args.year,
                source_url=args.source_url,
                rate_unit=args.rate_unit,
            )
        except TaxRateError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(
            f"The file has {len(table.rows)} rate rows for the counties {', '.join(table.counties())}. "
            f"{len(table.skipped)} rows skipped. {table.duplicates} duplicate rows with the same rate."
        )
        for s in table.skipped:
            print(f"  Skipped line {s.line} ({s.reason}): {s.text}")
        if args.dry_run:
            print("This is a dry run. The database did not change.")
            return 0
        with _connect() as conn:
            load_rate_table(conn, table)
            _print_report(join_report(conn, table.state, table.year, table.counties()))
        return 0

    with _connect() as conn:
        _print_report(join_report(conn, args.state, args.year))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
