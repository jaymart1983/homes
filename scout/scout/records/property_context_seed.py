"""Property context seed builder (subsystem-property-context.md sections 5.2, 5.4 and 6, work package PC-1).

The seed files in scout/data/ hold the reference values:

- insurance_params_2026.yaml: NAIC HO-3 bands, model constants and OpenFEMA flood quartiles.
- tax_rules_2026.yaml: the primary-residence tax rule of each state.
- permit_portals.csv: one row for each city with its permit portal link.

This module reads and checks the files. It writes the SQL seed scout/db/seeds/property_context.sql
for the tables ref.insurance_band, ref.insurance_param, ref.flood_policy_cost and ref.tax_rule.
The CSV has no table in PC-1. AI-1 replaces core.permit_portal by core.city_link, and AI-13 loads the links.
This module only checks the CSV.

The seed needs no network. It is idempotent. It does not delete a row. It does not replace a verified
ref.tax_rule row with an unverified row. Load it with psql:

    psql -X -v ON_ERROR_STOP=1 -d scoutguide -f scout/db/seeds/property_context.sql

Usage:
    python -m scout.records.property_context_seed            Write scout/db/seeds/property_context.sql.
    python -m scout.records.property_context_seed --check    Exit with 1 if the seed file is not up to date.

This module opens no network connection.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

PROJECT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_DIR / "data"
INSURANCE_FILE = DATA_DIR / "insurance_params_2026.yaml"
TAX_RULES_FILE = DATA_DIR / "tax_rules_2026.yaml"
PERMIT_PORTALS_FILE = DATA_DIR / "permit_portals.csv"
SEED_FILE = PROJECT_DIR / "db" / "seeds" / "property_context.sql"

ACTOR = "seed:property_context"
VERSION_RE = re.compile(r"^[0-9]{4}\.[0-9]+$")
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
STATES = ("UT", "ID")
BASES = frozenset({"source", "estimate", "design_value"})
ZONE_GROUPS = frozenset({"A", "XBC"})
COUNTY_FIPS = {"49035": "UT", "49049": "UT", "16001": "ID"}
PORTAL_COLUMNS = ("city", "state", "county_fips", "portal_url", "software", "verified", "status", "note")
STATUS_RE = re.compile(r"^[a-z][a-z_]{1,31}$")
# Columns that hold a URL. A person opens these links. The server never fetches them.
URL_COLUMNS = ("portal_url", "search_url", "issued_report_url", "source_url")


class SeedError(ValueError):
    """A seed file has a value that is not valid."""


@dataclass(frozen=True)
class Band:
    """One NAIC HO-3 coverage band of one state (NAIC homeowners report, Table 4)."""

    state: str
    band_low: int
    band_high: int | None
    anchor: int | None
    avg_premium: int
    exposure: Decimal
    in_research: bool
    page_printed: int
    page_pdf: int


@dataclass(frozen=True)
class Param:
    """One model constant."""

    key: str
    value: Decimal
    unit: str
    basis: str
    source_url: str | None
    note: str | None


@dataclass(frozen=True)
class FloodCost:
    """OpenFEMA policy cost quartiles for one county and zone group."""

    county_fips: str
    zone_group: str
    policies: int
    p25: int
    median: int
    p75: int
    median_building_coverage: int | None
    note: str | None


@dataclass(frozen=True)
class InsuranceParams:
    """All values of insurance_params_2026.yaml after the checks."""

    version: str
    source_url: str
    source_table: str
    policy_form: str
    data_year: int
    all_policies_avg: dict[str, int]
    bands: tuple[Band, ...]
    params: tuple[Param, ...]
    flood_source_url: str
    flood_period_start: dt.date
    flood_period_end: dt.date
    flood_costs: tuple[FloodCost, ...]

    def param(self, key: str) -> Decimal:
        """Return the value of the constant with this key."""
        for p in self.params:
            if p.key == key:
                return p.value
        raise KeyError(key)

    def bands_of(self, state: str) -> tuple[Band, ...]:
        """Return the bands of one state, ordered by the low bound."""
        return tuple(sorted((b for b in self.bands if b.state == state), key=lambda b: b.band_low))


@dataclass(frozen=True)
class TaxRule:
    """Primary-residence tax rule of one state and year."""

    state: str
    year: int
    residential_taxable_share: Decimal | None
    exemption_percent: Decimal | None
    exemption_cap: int | None
    exemption_land_acres: Decimal | None
    verified: bool
    verified_on: dt.date | None
    source_url: str
    note: str | None


# Readers --------------------------------------------------------------------------------------------------


def _need(mapping: dict[str, Any], key: str, where: str) -> Any:
    if not isinstance(mapping, dict) or key not in mapping or mapping[key] is None:
        raise SeedError(f"{where}: the value '{key}' is missing.")
    return mapping[key]


def _int(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SeedError(f"{where}: the value {value!r} is not an integer.")
    return value


def _dec(value: Any, where: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SeedError(f"{where}: the value {value!r} is not a number.")
    # str() keeps the decimal text of the file, for example 175.92, not a binary float value.
    return Decimal(str(value))


def _url(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.startswith("https://"):
        raise SeedError(f"{where}: the URL {value!r} does not start with https://.")
    return value


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return " ".join(str(value).split())


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise SeedError(f"{path.name}: the file does not hold a mapping.")
    return data


def _bands(naic: dict[str, Any], top_anchor: int) -> tuple[Band, ...]:
    states = _need(naic, "states", "naic")
    if sorted(states) != sorted(STATES):
        raise SeedError(f"naic.states: give exactly the states {STATES}, not {sorted(states)}.")
    out: list[Band] = []
    for state in STATES:
        block = states[state]
        where = f"naic.states.{state}"
        printed = _int(_need(block, "source_page_printed", where), where)
        pdf = _int(_need(block, "source_page_pdf", where), where)
        rows = _need(block, "bands", where)
        expect_low = 0
        for i, row in enumerate(rows):
            w = f"{where}.bands[{i}]"
            low = _int(_need(row, "band_low", w), w)
            high = row.get("band_high")
            if low != expect_low:
                raise SeedError(
                    f"{w}: band_low is {low}, but the bands must be contiguous from 0 ({expect_low})."
                )
            last = i == len(rows) - 1
            if high is None:
                if not last:
                    raise SeedError(f"{w}: only the last band can be open (band_high null).")
                anchor: int | None = top_anchor
            else:
                high = _int(high, w)
                if high <= low:
                    raise SeedError(f"{w}: band_high must be greater than band_low.")
                if last:
                    raise SeedError(f"{w}: the last band must be open (band_high null).")
                expect_low = high + 1
                # The open bottom band (low 0) gives no anchor. A closed band gives its midpoint.
                anchor = None if low == 0 else (low + high + 1) // 2
            avg = _int(_need(row, "avg_premium", w), w)
            exposure = _dec(_need(row, "exposure", w), w)
            in_research = _need(row, "in_research", w)
            if avg <= 0 or exposure <= 0 or not isinstance(in_research, bool):
                raise SeedError(f"{w}: avg_premium and exposure must be positive and in_research a boolean.")
            out.append(Band(state, low, high, anchor, avg, exposure, in_research, printed, pdf))
    return tuple(out)


def _params(rows: list[dict[str, Any]]) -> tuple[Param, ...]:
    out: list[Param] = []
    seen: set[str] = set()
    for i, row in enumerate(rows):
        w = f"params[{i}]"
        key = _need(row, "param", w)
        if not isinstance(key, str) or not KEY_RE.match(key) or key in seen:
            raise SeedError(f"{w}: the key {key!r} is not valid or not unique.")
        seen.add(key)
        basis = _need(row, "basis", w)
        if basis not in BASES:
            raise SeedError(f"{w}: the basis {basis!r} is not one of {sorted(BASES)}.")
        url = row.get("source_url")
        if url is not None:
            url = _url(url, w)
        elif basis == "source":
            raise SeedError(f"{w}: a value with the basis source needs a source_url.")
        out.append(
            Param(
                key,
                _dec(_need(row, "value", w), w),
                str(_need(row, "unit", w)),
                basis,
                url,
                _text(row.get("note")),
            )
        )
    return tuple(out)


def _flood(block: dict[str, Any]) -> tuple[str, dt.date, dt.date, tuple[FloodCost, ...]]:
    w = "flood_policy_cost"
    url = _url(_need(block, "source_url", w), w)
    start = _need(block, "period_start", w)
    end = _need(block, "period_end", w)
    if not isinstance(start, dt.date) or not isinstance(end, dt.date) or end < start:
        raise SeedError(f"{w}: period_start and period_end must be dates in order.")
    out: list[FloodCost] = []
    seen: set[tuple[str, str]] = set()
    for i, row in enumerate(_need(block, "rows", w)):
        rw = f"{w}.rows[{i}]"
        fips = str(_need(row, "county_fips", rw))
        zone = _need(row, "zone_group", rw)
        if fips not in COUNTY_FIPS or zone not in ZONE_GROUPS or (fips, zone) in seen:
            raise SeedError(
                f"{rw}: the county {fips!r} or the zone group {zone!r} is not valid or not unique."
            )
        seen.add((fips, zone))
        p25, med, p75 = (_int(_need(row, k, rw), rw) for k in ("p25", "median", "p75"))
        if not 0 < p25 <= med <= p75:
            raise SeedError(f"{rw}: the quartiles must be positive and in order.")
        cov = row.get("median_building_coverage")
        out.append(
            FloodCost(
                fips,
                zone,
                _int(_need(row, "policies", rw), rw),
                p25,
                med,
                p75,
                None if cov is None else _int(cov, rw),
                _text(row.get("note")),
            )
        )
    return url, start, end, tuple(out)


def load_insurance_params(path: Path = INSURANCE_FILE) -> InsuranceParams:
    """Read and check the insurance constants file."""
    data = _read_yaml(path)
    version = str(_need(data, "version", "root"))
    if not VERSION_RE.match(version):
        raise SeedError(f"version: {version!r} does not have the form YYYY.N.")
    naic = _need(data, "naic", "root")
    top_anchor = _int(_need(naic, "top_band_anchor_usd", "naic"), "naic")
    bands = _bands(naic, top_anchor)
    for b in bands:
        if b.band_high is None and b.band_low >= top_anchor:
            raise SeedError(
                "naic.top_band_anchor_usd: the anchor must be above the low bound of the top band."
            )
    avg_all = {s: _int(_need(naic["states"][s], "all_policies_avg_premium", s), s) for s in STATES}
    flood_url, start, end, floods = _flood(_need(data, "flood_policy_cost", "root"))
    return InsuranceParams(
        version=version,
        source_url=_url(_need(naic, "source_url", "naic"), "naic"),
        source_table=str(_need(naic, "source_table", "naic")),
        policy_form=str(_need(naic, "policy_form", "naic")),
        data_year=_int(_need(naic, "data_year", "naic"), "naic"),
        all_policies_avg=avg_all,
        bands=bands,
        params=_params(_need(data, "params", "root")),
        flood_source_url=flood_url,
        flood_period_start=start,
        flood_period_end=end,
        flood_costs=floods,
    )


def load_tax_rules(path: Path = TAX_RULES_FILE) -> tuple[TaxRule, ...]:
    """Read and check the tax rules file."""
    data = _read_yaml(path)
    year = _int(_need(data, "year", "root"), "year")
    out: list[TaxRule] = []
    for i, row in enumerate(_need(data, "rules", "root")):
        w = f"rules[{i}]"
        state = _need(row, "state", w)
        if state not in STATES or any(r.state == state for r in out):
            raise SeedError(f"{w}: the state {state!r} is not valid or not unique.")

        def opt_dec(key: str, row: dict[str, Any] = row, w: str = w) -> Decimal | None:
            return None if row.get(key) is None else _dec(row[key], w)

        share = opt_dec("residential_taxable_share")
        pct = opt_dec("exemption_percent")
        cap = None if row.get("exemption_cap") is None else _int(row["exemption_cap"], w)
        if state == "UT" and share is None:
            raise SeedError(f"{w}: Utah needs residential_taxable_share.")
        if state == "ID" and (pct is None or cap is None):
            raise SeedError(f"{w}: Idaho needs exemption_percent and exemption_cap.")
        for v in (share, pct):
            if v is not None and not 0 < v <= 1:
                raise SeedError(f"{w}: a share or a percent must be a fraction from 0 to 1.")
        verified = _need(row, "verified", w)
        verified_on = row.get("verified_on")
        if not isinstance(verified, bool) or (verified and not isinstance(verified_on, dt.date)):
            raise SeedError(f"{w}: a verified rule needs the date verified_on.")
        out.append(
            TaxRule(
                state,
                year,
                share,
                pct,
                cap,
                opt_dec("exemption_land_acres"),
                verified,
                verified_on if verified else None,
                _url(_need(row, "source_url", w), w),
                _text(row.get("note")),
            )
        )
    return tuple(out)


def load_permit_portals(path: Path = PERMIT_PORTALS_FILE) -> list[dict[str, str]]:
    """Read and check the permit portal list. Return one dict for each row."""
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        # PC-6a owns the content and can add columns. The base columns must exist.
        missing = [c for c in PORTAL_COLUMNS if c not in (reader.fieldnames or ())]
        if missing:
            raise SeedError(f"{path.name}: the header has no column {', '.join(missing)}.")
        rows = list(reader)
    seen: set[tuple[str, str]] = set()
    for i, row in enumerate(rows, start=2):
        w = f"{path.name} line {i}"
        city, state, fips = row["city"].strip(), row["state"], row["county_fips"]
        if not city or (city, state) in seen:
            raise SeedError(f"{w}: the city is empty or not unique.")
        seen.add((city, state))
        if COUNTY_FIPS.get(fips) != state:
            raise SeedError(f"{w}: the county {fips!r} is not a county of the state {state!r}.")
        if row["verified"] not in ("true", "false") or not STATUS_RE.match(row["status"] or ""):
            raise SeedError(f"{w}: verified must be true or false and status a lowercase word.")
        url = row["portal_url"]
        for col in URL_COLUMNS:
            value = row.get(col) or ""
            if value and not value.startswith("https://"):
                raise SeedError(f"{w}: the URL in the column {col} must start with https://.")
        if row["verified"] == "true" and not url and row["status"] != "not_found":
            raise SeedError(f"{w}: a verified row needs a URL.")
    return rows


# SQL writer -----------------------------------------------------------------------------------------------


def _lit(value: Any) -> str:
    """Return a SQL literal for a Python value."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | Decimal):
        return str(value)
    if isinstance(value, dt.date):
        return f"DATE '{value.isoformat()}'"
    return "'" + str(value).replace("'", "''") + "'"


def _upsert(
    table: str, cols: list[str], rows: list[list[Any]], key: list[str], where: str | None = None
) -> str:
    """Return one INSERT statement that updates a row only when a value changes.

    A changed row gets a new loaded_at. The stale query of the insurance estimates compares with loaded_at.
    The change test does not include loaded_at. Thus a load with no change writes nothing.
    """
    upd = [c for c in cols if c not in key]
    values = ",\n".join("  (" + ", ".join(_lit(v) for v in r) + ")" for r in rows)
    alias = "t"
    change = (
        f"({', '.join(f'{alias}.{c}' for c in upd)})\n"
        f"  IS DISTINCT FROM ({', '.join(f'EXCLUDED.{c}' for c in upd)})"
    )
    if where:
        change = f"{change}\n  AND ({where})"
    return (
        f"INSERT INTO {table} AS {alias} ({', '.join(cols)}) VALUES\n{values}\n"
        f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET\n"
        + ",\n".join([*(f"  {c} = EXCLUDED.{c}" for c in upd), "  loaded_at = now()"])
        + f"\nWHERE {change};\n"
    )


def build_seed_sql(ins: InsuranceParams, rules: tuple[TaxRule, ...]) -> str:
    """Return the text of scout/db/seeds/property_context.sql."""
    parts = [
        "-- Property context seed (subsystem-property-context.md sections 5.4 and 6, work package PC-1).\n"
        "-- Generated by scout/scout/records/property_context_seed.py from\n"
        "-- scout/data/insurance_params_2026.yaml and scout/data/tax_rules_2026.yaml. Do not edit.\n"
        "-- Regenerate: cd scout && uv run python -m scout.records.property_context_seed\n"
        "-- Load: psql -X -v ON_ERROR_STOP=1 -d <database> -f scout/db/seeds/property_context.sql\n"
        "-- The seed needs no network. It is idempotent. It does not delete a row.\n"
        "-- It does not replace a verified ref.tax_rule row with an unverified row.\n"
        "BEGIN;\nSET LOCAL ROLE scout_owner;\n",
        f"-- NAIC {ins.data_year} {ins.policy_form} average premium by coverage band ({ins.source_table}).",
        _upsert(
            "ref.insurance_band",
            [
                "version",
                "state",
                "policy_form",
                "data_year",
                "band_low_usd",
                "band_high_usd",
                "anchor_usd",
                "avg_premium_usd",
                "exposure",
                "in_research",
                "source_table",
                "source_page_printed",
                "source_page_pdf",
                "source_url",
            ],
            [
                [
                    ins.version,
                    b.state,
                    ins.policy_form,
                    ins.data_year,
                    b.band_low,
                    b.band_high,
                    b.anchor,
                    b.avg_premium,
                    b.exposure,
                    b.in_research,
                    ins.source_table,
                    b.page_printed,
                    b.page_pdf,
                    ins.source_url,
                ]
                for b in ins.bands
            ],
            ["version", "state", "policy_form", "band_low_usd"],
        ),
        "-- Model constants.",
        _upsert(
            "ref.insurance_param",
            ["version", "key", "value", "unit", "basis", "source_url", "note"],
            [[ins.version, p.key, p.value, p.unit, p.basis, p.source_url, p.note] for p in ins.params]
            + [
                [
                    ins.version,
                    f"naic_{s.lower()}_ho3_all_policies_avg",
                    Decimal(v),
                    "USD/year",
                    "source",
                    ins.source_url,
                    f"NAIC {ins.data_year} {ins.policy_form} average of all bands, {s}.",
                ]
                for s, v in ins.all_policies_avg.items()
            ],
            ["version", "key"],
        ),
        "-- OpenFEMA NFIP policy cost quartiles for the flood line.",
        _upsert(
            "ref.flood_policy_cost",
            [
                "version",
                "county_fips",
                "zone_group",
                "policies",
                "cost_p25_usd",
                "cost_median_usd",
                "cost_p75_usd",
                "median_building_coverage",
                "period_start",
                "period_end",
                "source_url",
                "note",
            ],
            [
                [
                    ins.version,
                    f.county_fips,
                    f.zone_group,
                    f.policies,
                    f.p25,
                    f.median,
                    f.p75,
                    f.median_building_coverage,
                    ins.flood_period_start,
                    ins.flood_period_end,
                    ins.flood_source_url,
                    f.note,
                ]
                for f in ins.flood_costs
            ],
            ["version", "county_fips", "zone_group"],
        ),
        "-- Primary-residence tax rules. A verified database row stays unless the file row is verified.",
        _upsert(
            "ref.tax_rule",
            [
                "state",
                "year",
                "residential_taxable_share",
                "exemption_percent",
                "exemption_cap",
                "exemption_land_acres",
                "verified",
                "verified_on",
                "source_url",
                "note",
                "loaded_by",
            ],
            [
                [
                    r.state,
                    r.year,
                    r.residential_taxable_share,
                    r.exemption_percent,
                    r.exemption_cap,
                    r.exemption_land_acres,
                    r.verified,
                    r.verified_on,
                    r.source_url,
                    r.note,
                    ACTOR,
                ]
                for r in rules
            ],
            ["state", "year"],
            where="NOT t.verified OR EXCLUDED.verified",
        ),
        "RESET ROLE;\nCOMMIT;\n",
    ]
    return "\n".join(parts)


def current_seed_sql() -> str:
    """Read the data files, check them and return the seed text."""
    load_permit_portals()
    return build_seed_sql(load_insurance_params(), load_tax_rules())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the property context seed.")
    parser.add_argument(
        "--check", action="store_true", help="Exit with 1 if the seed file is not up to date."
    )
    args = parser.parse_args(argv)
    try:
        text = current_seed_sql()
    except SeedError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.check:
        if not SEED_FILE.exists() or SEED_FILE.read_text(encoding="utf-8") != text:
            print(f"ERROR: {SEED_FILE} is not up to date. Run the module with no option.", file=sys.stderr)
            return 1
        print(f"{SEED_FILE} is up to date.")
        return 0
    SEED_FILE.write_text(text, encoding="utf-8")
    print(f"Wrote {SEED_FILE}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
