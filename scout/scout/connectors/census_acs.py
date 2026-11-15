"""Census ACS connector: demographics for areas (work package OPT-HEAT, PLAN.md section 12.4 table).

The connector reads ACS 5-year values from the Census Data API (https://api.census.gov) and writes
area measures to core.area_metric (sink scout.ingest.area_metric_sink).

Rules:
1. The provider row census-acs is disabled after install. The schedule row census.acs is disabled too.
   The owner turns on both (scout/ops/runbooks/optional-heat-census.md).
2. Each request goes through ctx.http, thus through scout.egress. The connector imports no HTTP client.
3. The Census API needs a free key. The key comes from SCOUT_CENSUS_API_KEY or from the file in
   SCOUT_CENSUS_API_KEY_FILE (default /run/secrets/census_key). Without a key the run stops before
   the first request.
4. The key goes only in the query value "key". The raw record keeps a source URL with no key.
   The egress ledger keeps the host only.
5. The seed file census_acs_geographies.yaml maps each Scout area to Census geographies.
   One request covers one state and one level (county, place or tract), for all mapped areas.
6. An area with one county or one place gets each measure. An area with a list of tracts gets only
   the sums and the shares, because a median cannot be added.
7. A Census annotation value (for example -666666666) means "no value". The measure gets no row.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import yaml

from scout.ingest import area_metric_sink
from scout.ingest.connector import AreaRef, Candidate, Connector, RawItem, RejectRecord, TransientError
from scout.ingest.context import RunContext
from scout.ingest.registry import register_connector
from scout.jobs.kinds import register_schedule_kind

log = logging.getLogger(__name__)

KEY = "census-acs"
SCHEDULE_KIND = "census.acs"
API_HOST = "api.census.gov"
API_BASE = f"https://{API_HOST}/data"
GEOGRAPHIES_FILE = Path(__file__).with_name("census_acs_geographies.yaml")

KEY_ENV = "SCOUT_CENSUS_API_KEY"
KEY_FILE_ENV = "SCOUT_CENSUS_API_KEY_FILE"
DEFAULT_KEY_FILE = "/run/secrets/census_key"
# Census keys are 40 hexadecimal characters. The check permits a little more, but no other character.
_KEY_RE = re.compile(r"^[A-Za-z0-9]{20,64}$")

DATASETS = frozenset({"acs/acs5"})
LEVELS = ("county", "place", "tract")
_STATE_RE = re.compile(r"^\d{2}$")
_COUNTY_RE = re.compile(r"^\d{3}$")
_PLACE_RE = re.compile(r"^\d{5}$")
_TRACT_RE = re.compile(r"^\d{6}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
_VAR_RE = re.compile(r"^[A-Z]\d{5}_\d{3}E$")
# Census annotation values are large negative numbers (-111111111 to -999999999). They mean "no value".
_ANNOTATION_LIMIT = -100_000_000
# The ACS publishes the 5-year data of year Y in December of year Y + 1.
MIN_YEAR = 2009
MAX_ROWS = 20_000


# -- measures -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Measure:
    """One area measure from ACS variables.

    kind "sum": the sum of the variables. It adds over many Census areas.
    kind "median": one variable. Only for a Scout area with one Census area.
    kind "share": 100 times the sum of the numerator divided by the sum of the denominator.
    kind "ratio": the sum of the numerator divided by the sum of the denominator.
    """

    key: str
    kind: str
    numerator: tuple[str, ...]
    denominator: tuple[str, ...] = ()


MEASURES: tuple[Measure, ...] = (
    Measure("acs_population", "sum", ("B01003_001E",)),
    Measure("acs_households", "sum", ("B25003_001E",)),
    Measure("acs_median_age", "median", ("B01002_001E",)),
    Measure("acs_median_household_income", "median", ("B19013_001E",)),
    Measure("acs_median_home_value", "median", ("B25077_001E",)),
    Measure("acs_median_gross_rent", "median", ("B25064_001E",)),
    Measure("acs_median_real_estate_tax", "median", ("B25103_001E",)),
    Measure("acs_median_year_built", "median", ("B25035_001E",)),
    Measure("acs_owner_occupied_share", "share", ("B25003_002E",), ("B25003_001E",)),
    Measure(
        "acs_bachelors_share",
        "share",
        ("B15003_022E", "B15003_023E", "B15003_024E", "B15003_025E"),
        ("B15003_001E",),
    ),
    Measure("acs_households_with_children_share", "share", ("B11005_002E",), ("B11005_001E",)),
    Measure("acs_mean_commute_minutes", "ratio", ("B08013_001E",), ("B08303_001E",)),
)
METRIC_KEYS = frozenset(m.key for m in MEASURES)
VARIABLES: tuple[str, ...] = tuple(sorted({v for m in MEASURES for v in (*m.numerator, *m.denominator)}))
# One decimal for shares and ratios. Whole numbers for the other measures.
_DECIMALS = {"sum": 0, "median": 1, "share": 1, "ratio": 1}


def to_number(text: Any) -> float | None:
    """Return the number of one ACS cell, or None for an empty cell or an annotation value."""
    if text is None or isinstance(text, bool):
        return None
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if value != value or value <= _ANNOTATION_LIMIT:  # NaN or annotation
        return None
    return value


def _sum(rows: Sequence[Mapping[str, Any]], variables: Sequence[str]) -> float | None:
    """Return the sum of the variables over the rows. One missing cell gives None."""
    total = 0.0
    for row in rows:
        for var in variables:
            value = to_number(row.get(var))
            if value is None:
                return None
            total += value
    return total


def compute_metrics(rows: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """Return the measures of one Scout area from its ACS rows.

    One row: each measure. More rows: the sums, the shares and the ratios only.
    A measure with a missing input gets no value.
    """
    if not rows:
        return {}
    out: dict[str, float] = {}
    single = len(rows) == 1
    for m in MEASURES:
        if m.kind == "median":
            if not single:
                continue
            value = to_number(rows[0].get(m.numerator[0]))
        elif m.kind == "sum":
            value = _sum(rows, m.numerator)
        else:
            num = _sum(rows, m.numerator)
            den = _sum(rows, m.denominator)
            if num is None or den is None or den <= 0:
                value = None
            else:
                value = num / den * (100.0 if m.kind == "share" else 1.0)
        if value is not None:
            out[m.key] = round(value, _DECIMALS[m.kind])
    return out


# -- geographies -------------------------------------------------------------------------------------------


class GeographyFileError(ValueError):
    """The seed file of the Census geographies is not valid."""


@dataclass(frozen=True)
class Geography:
    """The Census areas of one Scout area."""

    area_slug: str
    state: str
    level: str
    county: str | None
    codes: tuple[str, ...]

    def geoid(self, code: str) -> str:
        """Return the full GEOID of one code: state + county + tract, or state + place, or state + county."""
        if self.level == "tract":
            return f"{self.state}{self.county}{code}"
        return f"{self.state}{code}"

    def describe(self) -> dict[str, Any]:
        return {"state": self.state, "level": self.level, "county": self.county, "codes": list(self.codes)}


@dataclass(frozen=True)
class GeographyConfig:
    dataset: str
    year: int
    areas: tuple[Geography, ...]

    @property
    def period_start(self) -> date:
        """First day of the 5-year period that ends in the year."""
        return date(self.year - 4, 1, 1)


def _need(cond: bool, text: str) -> None:
    if not cond:
        raise GeographyFileError(text)


def _geography(slug: str, raw: Any) -> Geography:
    _need(isinstance(slug, str) and bool(_SLUG_RE.match(slug)), f"The area slug {slug!r} is not valid.")
    _need(isinstance(raw, dict), f"The area {slug} needs a mapping.")
    state = raw.get("state")
    _need(isinstance(state, str) and bool(_STATE_RE.match(state)), f"The area {slug} needs a 2-digit state.")
    forms = [k for k in ("county", "place", "tracts") if k in raw]
    _need(len(forms) == 1, f"The area {slug} needs exactly one of county, place or tracts.")
    form = forms[0]
    if form == "county":
        county = raw["county"]
        _need(
            isinstance(county, str) and bool(_COUNTY_RE.match(county)),
            f"The area {slug} needs a 3-digit county.",
        )
        return Geography(slug, state, "county", None, (county,))
    if form == "place":
        place = raw["place"]
        _need(
            isinstance(place, str) and bool(_PLACE_RE.match(place)), f"The area {slug} needs a 5-digit place."
        )
        return Geography(slug, state, "place", None, (place,))
    tracts = raw["tracts"]
    _need(isinstance(tracts, dict), f"The tracts of the area {slug} need a mapping.")
    county = tracts.get("county")
    _need(
        isinstance(county, str) and bool(_COUNTY_RE.match(county)),
        f"The tracts of the area {slug} need a 3-digit county.",
    )
    ids = tracts.get("ids")
    _need(
        isinstance(ids, list) and bool(ids) and all(isinstance(t, str) and _TRACT_RE.match(t) for t in ids),
        f"The tracts of the area {slug} need a list of 6-digit tract codes.",
    )
    _need(len(set(ids)) == len(ids), f"The tract list of the area {slug} has a code two times.")
    return Geography(slug, state, "tract", county, tuple(ids))


def parse_geographies(data: Any) -> GeographyConfig:
    """Check the content of the seed file. Raise GeographyFileError for a bad value."""
    _need(isinstance(data, dict), "The geography file must hold a mapping.")
    dataset = data.get("dataset")
    _need(dataset in DATASETS, f"The dataset must be one of {sorted(DATASETS)}.")
    year = data.get("year")
    _need(
        isinstance(year, int) and not isinstance(year, bool) and MIN_YEAR <= year <= 2100,
        "The year must be a whole number from 2009.",
    )
    areas = data.get("areas")
    _need(isinstance(areas, dict) and bool(areas), "The geography file needs one or more areas.")
    geos = tuple(_geography(slug, raw) for slug, raw in areas.items())
    return GeographyConfig(dataset=dataset, year=year, areas=geos)


def load_geographies(path: Path = GEOGRAPHIES_FILE) -> GeographyConfig:
    with path.open(encoding="utf-8") as fh:
        return parse_geographies(yaml.safe_load(fh))


# -- requests ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AcsRequest:
    """One request: one state and one level, for each mapped area at that level."""

    dataset: str
    year: int
    state: str
    level: str
    county: str | None
    geographies: tuple[Geography, ...]

    @property
    def path(self) -> str:
        return f"/data/{self.year}/{self.dataset}"

    def query(self) -> dict[str, str]:
        """Return the query values with no key."""
        within = (
            f"state:{self.state}" if self.level != "tract" else f"state:{self.state} county:{self.county}"
        )
        return {"get": ",".join(("NAME", *VARIABLES)), "for": f"{self.level}:*", "in": within}

    def public_url(self) -> str:
        """Return the URL with no key. The raw record keeps this URL."""
        return f"https://{API_HOST}{self.path}?{urlencode(self.query())}"


def plan_requests(config: GeographyConfig, area_slug: str | None = None) -> list[AcsRequest]:
    """Group the mapped areas by state, level and county. Return one request for each group."""
    groups: dict[tuple[str, str, str | None], list[Geography]] = {}
    for geo in config.areas:
        if area_slug is not None and geo.area_slug != area_slug:
            continue
        groups.setdefault((geo.state, geo.level, geo.county), []).append(geo)
    return [
        AcsRequest(config.dataset, config.year, state, level, county, tuple(geos))
        for (state, level, county), geos in sorted(
            groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or "")
        )
    ]


# -- responses --------------------------------------------------------------------------------------------


class CensusResponseError(RuntimeError):
    """The Census API returned a response that the connector cannot use."""


class CensusKeyMissing(RuntimeError):
    """No Census API key is set. The run sent no request."""


def parse_table(body: Any) -> list[dict[str, str]]:
    """Return the rows of an ACS response (a list of lists with a header row)."""
    if not isinstance(body, list) or not body or not isinstance(body[0], list):
        raise CensusResponseError("The Census API response is not a table with a header row.")
    header = body[0]
    if not all(isinstance(h, str) for h in header) or len(set(header)) != len(header):
        raise CensusResponseError("The header row of the Census API response is not valid.")
    missing = [v for v in VARIABLES if v not in header]
    if missing:
        raise CensusResponseError(f"The Census API response has no column for {len(missing)} variables.")
    if len(body) - 1 > MAX_ROWS:
        raise CensusResponseError(f"The Census API response has more than {MAX_ROWS} rows.")
    rows = []
    for line in body[1:]:
        if not isinstance(line, list) or len(line) != len(header):
            raise CensusResponseError("A row of the Census API response has the wrong length.")
        rows.append({h: (None if v is None else str(v)) for h, v in zip(header, line, strict=True)})
    return rows


def row_code(row: Mapping[str, Any], level: str) -> str | None:
    value = row.get(level)
    return value if isinstance(value, str) else None


def read_api_key(env: Mapping[str, str] | None = None) -> str | None:
    """Return the Census API key, or None. Never log the value."""
    env = os.environ if env is None else env
    value = (env.get(KEY_ENV) or "").strip()
    if not value:
        path = env.get(KEY_FILE_ENV) or DEFAULT_KEY_FILE
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            return None
    if not value:
        return None
    if not _KEY_RE.match(value):
        raise CensusKeyMissing(
            "The Census API key has characters that are not permitted. Check the key file."
        )
    return value


# -- connector --------------------------------------------------------------------------------------------


@register_connector
class CensusAcsConnector(Connector):
    """ACS 5-year values for the Scout areas. One run sends one request for each state and level."""

    key = KEY
    source_slug = KEY
    provider_key = KEY
    run_kind = "pull"
    max_duration_s = 900.0

    def __init__(self, config: GeographyConfig | None = None, env: Mapping[str, str] | None = None) -> None:
        self._config = config
        self._env = env

    @property
    def config(self) -> GeographyConfig:
        if self._config is None:
            self._config = load_geographies()
        return self._config

    def plan(self, area: AreaRef | None, params: Mapping[str, Any]) -> Sequence[AcsRequest]:
        requests = plan_requests(self.config, area.slug if area is not None else None)
        if area is not None and not requests:
            log.warning(
                "The area %s has no Census geography in the seed file. The run sends no request.", area.slug
            )
        return requests

    async def fetch(self, ctx: RunContext, request: AcsRequest) -> Iterable[RawItem]:
        key = read_api_key(self._env)
        if key is None:
            raise CensusKeyMissing(
                f"No Census API key. Set {KEY_ENV} or put the key in the file of {KEY_FILE_ENV} "
                f"(default {DEFAULT_KEY_FILE}). The run sent no request."
            )
        params = {**request.query(), "key": key}
        response = await ctx.http.get(f"https://{API_HOST}{request.path}", params=params)
        status = response.status_code
        if status == 204:
            log.warning(
                "The Census API returned no rows for state %s, level %s.", request.state, request.level
            )
            return []
        if 300 <= status < 400:
            raise CensusResponseError(
                f"The Census API sent a redirect (HTTP {status}). The key is missing or not valid."
            )
        if status >= 500:
            raise TransientError(f"The Census API returned HTTP {status}. Try the run again later.")
        if status != 200:
            raise CensusResponseError(f"The Census API returned HTTP {status}.")
        try:
            body = response.json()  # type: ignore[attr-defined]
        except ValueError:
            raise CensusResponseError(
                "The Census API response is not JSON. The key can be wrong or the API can be down."
            ) from None
        rows = parse_table(body)
        by_code: dict[str, dict[str, str]] = {}
        for row in rows:
            code = row_code(row, request.level)
            if code is not None:
                by_code[code] = row
        items: list[RawItem] = []
        for geo in request.geographies:
            found = [by_code[c] for c in geo.codes if c in by_code]
            missing = len(geo.codes) - len(found)
            if not found:
                log.warning(
                    "The Census API returned no row for the area %s (%s %s).",
                    geo.area_slug,
                    geo.level,
                    geo.codes[0],
                )
                continue
            if missing:
                log.warning(
                    "The Census API returned no row for %s of %s tracts of the area %s. "
                    "The area gets no value.",
                    missing,
                    len(geo.codes),
                    geo.area_slug,
                )
                continue
            items.append(
                RawItem(
                    external_id=f"acs5:{request.year}:{geo.area_slug}",
                    payload={
                        "dataset": request.dataset,
                        "year": request.year,
                        "area_slug": geo.area_slug,
                        "geography": geo.describe(),
                        "rows": found,
                    },
                    source_url=request.public_url(),
                )
            )
        return items

    def normalize(self, raw: RawItem) -> Sequence[Candidate]:
        payload = raw.payload
        if not isinstance(payload, dict):
            raise RejectRecord("The raw record has no payload object.")
        year = payload.get("year")
        slug = payload.get("area_slug")
        rows = payload.get("rows")
        if not isinstance(year, int) or isinstance(year, bool) or year < MIN_YEAR:
            raise RejectRecord("The raw record has no valid year.")
        if not isinstance(slug, str) or not _SLUG_RE.match(slug):
            raise RejectRecord("The raw record has no valid area slug.")
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            raise RejectRecord("The raw record has no ACS rows.")
        metrics = compute_metrics(rows)
        if not metrics:
            raise RejectRecord(f"The ACS rows of the area {slug} give no value.")
        return [
            Candidate(
                "area",
                {"area_slug": slug, "period_start": date(year - 4, 1, 1).isoformat(), "metrics": metrics},
            )
        ]


area_metric_sink.register()
register_schedule_kind(SCHEDULE_KIND, KEY)
