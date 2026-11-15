"""Home insurance estimate model and flood line (work package PC-7).

Source: subsystem-property-context.md sections 6.2, 6.3 and 6.6. Each output is an estimate, not a quote.

Model (section 6.3):
1. Dwelling coverage: C = sqft x icc_cost_per_sqft x k_region. When the square feet are missing,
   C = price_share_for_coverage x price.
2. NAIC curve N(C, state): one anchor for each NAIC band with an anchor (ref.insurance_band.anchor_usd).
   - Between two anchors: linear interpolation.
   - Below the lowest anchor: the y value of the lowest anchor.
   - Above the top anchor: N = y_top x C / x_top.
3. Base range:
   - Utah: S = N(C, UT) / N(ut_reference_dwelling, UT). The Taylorsville 2025 values times S.
     Brick: low p25, mid median, high p75 of the brick column.
     Frame (also the default): low p25 and high p75 of the frame column, mid = brick median x frame_mid_ratio.
   - Idaho: mid = N(C, ID) x id_trend, low = mid x id_low_factor, high = mid x id_high_factor.
     Frame (also the default): low, mid and high x frame_mid_ratio.
4. House factors (low, mid and high, except where stated): built before 1960, built after 2015, private pool,
   Utah wildfire boundary, Idaho wildfire, and roof age unknown (high only).
5. Calibration: low, mid and high x k_area when the area has a calibration factor (work package PC-8).
6. Separate lines: flood (floodInfo low and high, else the OpenFEMA quartiles of the county and the
   zone group) and earthquake ("Quote required").

The functions of the model part are pure. They round half up to whole USD only at the end.
The database part reads the inputs and writes core.insurance_estimate. It sends no request.

Command (worker container), 0 requests:
    python -m scout.records.insurance [--listing ID ...] [--force]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal

from psycopg.types.json import Jsonb

from scout.connectors import realtyapi_normalize_records as nr
from scout.records.hazards import nri_wildfire_high

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from scout.records.property_context_seed import InsuranceParams

log = logging.getLogger(__name__)

#: Source slug of the floodInfo raw records (work package PC-7, scout.connectors.realtyapi_floodinfo).
FLOOD_INFO_SOURCE = "realtyapi-floodinfo"
#: External id of the floodInfo raw record of one listing.
FLOOD_INFO_EXTERNAL_ID = "listing:{listing_id}:floodinfo"
#: Setting that holds the calibration factor of each county: {"49035": 1.08, ...} (work package PC-8).
K_AREA_SETTING = "insurance.k_area"

STATE_OF_COUNTY: Mapping[str, str] = {"49035": "UT", "49049": "UT", "16001": "ID"}
#: County FIPS code from the state and the county name of core.listing (scout.connectors.realtyapi_redfin).
COUNTY_BY_NAME: Mapping[tuple[str, str], str] = {
    ("UT", "SALT LAKE"): "49035",
    ("UT", "UTAH"): "49049",
    ("ID", "ADA"): "16001",
}

#: The model constants of ref.insurance_param that the model needs.
REQUIRED_PARAMS: tuple[str, ...] = (
    "icc_cost_per_sqft",
    "k_region",
    "price_share_for_coverage",
    "ut_reference_dwelling",
    "ut_taylorsville_brick_p25",
    "ut_taylorsville_brick_median",
    "ut_taylorsville_brick_p75",
    "ut_taylorsville_frame_p25",
    "ut_taylorsville_frame_p75",
    "frame_mid_ratio",
    "id_trend",
    "id_low_factor",
    "id_high_factor",
    "factor_built_before_1960",
    "factor_built_after_2015",
    "factor_private_pool",
    "factor_ut_wildfire",
    "factor_id_wildfire",
    "factor_roof_unknown_high",
)

OLD_HOUSE_BEFORE = 1960
NEW_HOUSE_AFTER = 2015
#: Property types that get no HO-3 estimate. A lot has no house.
NO_HO3_TYPES = frozenset({"land"})

# FEMA NFHL zone codes (FLD_ZONE). Group A holds the special flood hazard zones A and V.
ZONE_A_PATTERN = r"^(A|AE|AH|AO|AR|A99|A[0-9]{1,2}|V|VE|V[0-9]{1,2})$"
_ZONE_A_RE = re.compile(ZONE_A_PATTERN)
_ZONE_XBC_RE = re.compile(r"^(X|B|C)$")

# Words in the MLS construction text or in the Lehi CONST_MATERIAL field.
_MASONRY_WORDS = ("brick", "masonry", "stone", "block", "concrete")
_FRAME_WORDS = ("frame", "wood", "log")
# Words in the MLS roof text that name a new or replaced roof, or a year.
_ROOF_KNOWN_RE = re.compile(r"\b(new|newer|replaced|replacement)\b|\b(19|20)[0-9]{2}\b", re.I)

ONE = Decimal(1)
HB48_NOTE = (
    "Utah high-risk wildfire boundary: the HB 48 wildfire fee can apply. "
    "The fee depends on the structure area."
)
EARTHQUAKE_NOT_INCLUDED = "Earthquake: not included. Quote required."

Construction = Literal["brick", "frame"]


class InsuranceModelError(ValueError):
    """The model constants are missing or not valid. The message holds no listing value."""


class FloodInfoError(ValueError):
    """A floodInfo payload is not valid. The message holds no listing value."""


# ------------------------------------------------------------------------------------------ data types


@dataclass(frozen=True)
class Anchor:
    """One point of the NAIC curve: x = dwelling coverage in USD, y = average premium in USD each year."""

    x: Decimal
    y: Decimal


@dataclass(frozen=True)
class FloodCost:
    """OpenFEMA policy cost quartiles of one county and zone group (ref.flood_policy_cost)."""

    county_fips: str
    zone_group: str
    p25: int
    median: int
    p75: int


@dataclass(frozen=True)
class ModelParams:
    """The constants of one model version. anchors maps a state to its curve points, sorted by x."""

    version: str
    anchors: Mapping[str, tuple[Anchor, ...]]
    values: Mapping[str, Decimal]
    flood_costs: Mapping[tuple[str, str], FloodCost] = field(default_factory=dict)

    def __post_init__(self) -> None:
        missing = [k for k in REQUIRED_PARAMS if k not in self.values]
        if missing:
            raise InsuranceModelError(
                f"The model version {self.version} has no value for these constants: {', '.join(missing)}."
            )
        for state in ("UT", "ID"):
            if not self.anchors.get(state):
                raise InsuranceModelError(f"The model version {self.version} has no NAIC anchor for {state}.")
        for state, points in self.anchors.items():
            xs = [p.x for p in points]
            if xs != sorted(xs) or len(set(xs)) != len(xs) or any(p.x <= 0 or p.y <= 0 for p in points):
                raise InsuranceModelError(
                    f"The NAIC anchors of {state} must have positive values and increase in x."
                )

    def v(self, key: str) -> Decimal:
        return self.values[key]

    @classmethod
    def from_seed(cls, ins: InsuranceParams, *, research_only: bool = False) -> ModelParams:
        """Build the constants from the seed file (scout.records.property_context_seed).

        research_only=True keeps only the NAIC bands that research/home-insurance.md 5.1 lists.
        The check table of design section 6.3 uses these bands.
        """
        anchors = anchors_from_bands(
            (b.state, b.anchor, b.avg_premium) for b in ins.bands if b.in_research or not research_only
        )
        values = {p.key: p.value for p in ins.params}
        costs = {
            (c.county_fips, c.zone_group): FloodCost(c.county_fips, c.zone_group, c.p25, c.median, c.p75)
            for c in ins.flood_costs
        }
        return cls(version=ins.version, anchors=anchors, values=values, flood_costs=costs)


@dataclass(frozen=True)
class FloodInfo:
    """The values of one RealtyAPI floodInfo response that the model uses. Prices: probably USD each year."""

    flood_factor: int | None = None
    low_price: int | None = None
    high_price: int | None = None
    providers: int | None = None
    fema_zones: tuple[str, ...] = ()

    @property
    def has_price(self) -> bool:
        return (
            self.low_price is not None
            and self.high_price is not None
            and 0 <= self.low_price <= self.high_price
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "flood_factor": self.flood_factor,
            "low_price": self.low_price,
            "high_price": self.high_price,
            "providers": self.providers,
            "fema_zones": list(self.fema_zones),
        }


@dataclass(frozen=True)
class HouseInputs:
    """The inputs of the model for one listing (design section 6.2).

    construction None means "not known". The model then uses frame.
    wildfire is the wildfire input of the state: the Utah boundary flag, or the Idaho rule of PC-5.
    """

    county_fips: str
    sqft: int | None = None
    price: int | None = None
    year_built: int | None = None
    construction: Construction | None = None
    construction_basis: str = "default"
    pool: bool | None = None
    roof_known: bool = False
    wildfire: bool | None = None
    flood_zone: str | None = None
    flood_sfha: bool | None = None
    liquefaction_class: str | None = None
    fault_rupture_zone: bool | None = None
    flood_info: FloodInfo | None = None
    redfin_estimate: int | None = None
    k_area: Decimal | None = None
    property_type: str | None = None

    @property
    def state(self) -> str:
        state = STATE_OF_COUNTY.get(self.county_fips)
        if state is None:
            raise InsuranceModelError(f"The county {self.county_fips!r} is not a county of the rebuild.")
        return state


@dataclass(frozen=True)
class Factor:
    """One house factor. applies_to is "all" (low, mid and high) or "high"."""

    key: str
    value: Decimal
    applies_to: Literal["all", "high"] = "all"


@dataclass(frozen=True)
class Ho3Range:
    """The HO-3 range before rounding."""

    low: Decimal
    mid: Decimal
    high: Decimal

    def times(self, f: Factor) -> Ho3Range:
        if f.applies_to == "high":
            return Ho3Range(self.low, self.mid, self.high * f.value)
        return Ho3Range(self.low * f.value, self.mid * f.value, self.high * f.value)

    def rounded(self) -> tuple[int, int, int]:
        return usd(self.low), usd(self.mid), usd(self.high)


@dataclass(frozen=True)
class FloodLine:
    """The flood line. It is not part of the HO-3 policy."""

    low: int | None = None
    mid: int | None = None
    high: int | None = None
    source: Literal["floodinfo", "openfema"] | None = None
    required: bool = False
    zone_group: str | None = None


@dataclass(frozen=True)
class Estimate:
    """The values of one core.insurance_estimate row."""

    method_version: str
    ho3_low: int | None
    ho3_mid: int | None
    ho3_high: int | None
    flood: FloodLine
    earthquake_note: str
    redfin_estimate: int | None
    inputs: dict[str, Any]
    calibrated: bool
    k_area: Decimal | None

    def row(self, listing_id: int) -> dict[str, Any]:
        """Return the parameters of the upsert of core.insurance_estimate."""
        return {
            "listing_id": listing_id,
            "method_version": self.method_version,
            "ho3_low": self.ho3_low,
            "ho3_mid": self.ho3_mid,
            "ho3_high": self.ho3_high,
            "flood_low": self.flood.low,
            "flood_mid": self.flood.mid,
            "flood_high": self.flood.high,
            "flood_required": self.flood.required,
            "flood_source": self.flood.source,
            "earthquake_note": self.earthquake_note,
            "redfin_estimate": self.redfin_estimate,
            "inputs": Jsonb(self.inputs),
            "calibrated": self.calibrated,
            "k_area": self.k_area,
        }


# ------------------------------------------------------------------------------------------ helpers


def usd(value: Decimal) -> int:
    """Round half up to whole USD."""
    return int(value.quantize(ONE, rounding=ROUND_HALF_UP))


def _num(value: Decimal) -> float:
    """Return a JSON number with 4 decimal places."""
    return float(value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def anchors_from_bands(rows: Iterable[tuple[str, int | None, int]]) -> dict[str, tuple[Anchor, ...]]:
    """Return the curve points of each state from (state, anchor_usd, avg_premium_usd) rows.

    A band with no anchor (the open bottom band) gives no point.
    """
    out: dict[str, list[Anchor]] = {}
    for state, anchor, avg in rows:
        if anchor is None:
            continue
        out.setdefault(state, []).append(Anchor(Decimal(anchor), Decimal(avg)))
    return {state: tuple(sorted(points, key=lambda p: p.x)) for state, points in out.items()}


def naic_curve(c: Decimal, anchors: Sequence[Anchor]) -> Decimal:
    """Return N(C) on the NAIC curve (design section 6.3, step 2)."""
    if not anchors:
        raise InsuranceModelError("The NAIC curve has no anchor.")
    if c <= 0:
        raise InsuranceModelError("The dwelling coverage must be more than 0.")
    first, top = anchors[0], anchors[-1]
    if c <= first.x:
        return first.y
    if c >= top.x:
        return top.y * c / top.x
    for left, right in zip(anchors, anchors[1:], strict=False):
        if left.x <= c <= right.x:
            return left.y + (right.y - left.y) * (c - left.x) / (right.x - left.x)
    raise InsuranceModelError("The NAIC anchors are not in order.")  # pragma: no cover


def dwelling_coverage(sqft: int | None, price: int | None, params: ModelParams) -> tuple[Decimal, str] | None:
    """Return (C, basis). basis is "sqft" or "price". Return None when both values are missing."""
    if sqft is not None and sqft > 0:
        return Decimal(sqft) * params.v("icc_cost_per_sqft") * params.v("k_region"), "sqft"
    if price is not None and price > 0:
        return params.v("price_share_for_coverage") * Decimal(price), "price"
    return None


def base_range(
    c: Decimal, state: str, construction: Construction | None, params: ModelParams
) -> tuple[Ho3Range, dict[str, Any]]:
    """Return the base range of step 3 and its values for the inputs JSON."""
    frame = construction != "brick"
    n = naic_curve(c, params.anchors[state])
    if state == "UT":
        n_ref = naic_curve(params.v("ut_reference_dwelling"), params.anchors["UT"])
        s = n / n_ref
        if frame:
            rng = Ho3Range(
                params.v("ut_taylorsville_frame_p25") * s,
                params.v("ut_taylorsville_brick_median") * params.v("frame_mid_ratio") * s,
                params.v("ut_taylorsville_frame_p75") * s,
            )
        else:
            rng = Ho3Range(
                params.v("ut_taylorsville_brick_p25") * s,
                params.v("ut_taylorsville_brick_median") * s,
                params.v("ut_taylorsville_brick_p75") * s,
            )
        return rng, {
            "N": _num(n),
            "N_ref": _num(n_ref),
            "S": _num(s),
            "column": "frame" if frame else "brick",
        }
    if state == "ID":
        mid = n * params.v("id_trend")
        rng = Ho3Range(mid * params.v("id_low_factor"), mid, mid * params.v("id_high_factor"))
        if frame:
            rng = rng.times(Factor("frame", params.v("frame_mid_ratio")))
        return rng, {
            "N": _num(n),
            "T_ID": _num(params.v("id_trend")),
            "column": "frame" if frame else "brick",
        }
    raise InsuranceModelError(f"The state {state!r} has no model.")


def house_factors(inputs: HouseInputs, params: ModelParams) -> list[Factor]:
    """Return the factors of step 4. The Idaho frame factor is part of base_range()."""
    out: list[Factor] = []
    year = inputs.year_built
    if year is not None and year < OLD_HOUSE_BEFORE:
        out.append(Factor("built_before_1960", params.v("factor_built_before_1960")))
    if year is not None and year > NEW_HOUSE_AFTER:
        out.append(Factor("built_after_2015", params.v("factor_built_after_2015")))
    if inputs.pool is True:
        out.append(Factor("private_pool", params.v("factor_private_pool")))
    if inputs.wildfire is True:
        key = "ut_wildfire" if inputs.state == "UT" else "id_wildfire"
        out.append(Factor(key, params.v(f"factor_{key}")))
    if not inputs.roof_known:
        out.append(Factor("roof_unknown", params.v("factor_roof_unknown_high"), "high"))
    return out


def zone_group(zone: str | None) -> str | None:
    """Return the OpenFEMA zone group of an NFHL zone: A (zones A and V), XBC, or None (unknown, D)."""
    if zone is None:
        return None
    text = zone.strip().upper()
    if _ZONE_A_RE.match(text):
        return "A"
    if _ZONE_XBC_RE.match(text):
        return "XBC"
    return None


def flood_line(
    county_fips: str,
    flood_zone: str | None,
    flood_sfha: bool | None,
    info: FloodInfo | None,
    costs: Mapping[tuple[str, str], FloodCost],
) -> FloodLine:
    """Return the flood line of step 6: floodInfo low and high, else the OpenFEMA row of the county."""
    group = zone_group(flood_zone)
    required = group == "A" or flood_sfha is True
    if info is not None and info.has_price:
        return FloodLine(
            low=info.low_price,
            high=info.high_price,
            source="floodinfo",
            required=required,
            zone_group=group,
        )
    row = costs.get((county_fips, group)) if group is not None else None
    if row is None:
        return FloodLine(required=required, zone_group=group)
    return FloodLine(
        low=row.p25, mid=row.median, high=row.p75, source="openfema", required=required, zone_group=group
    )


def earthquake_note(state: str, liquefaction_class: str | None, fault_rupture_zone: bool | None) -> str:
    """Return the earthquake line. No primary source gives an earthquake premium (design section 6.3)."""
    if state == "ID":
        return f"{EARTHQUAKE_NOT_INCLUDED} No liquefaction or fault rupture data for Idaho."
    rupture = "not known" if fault_rupture_zone is None else ("yes" if fault_rupture_zone else "no")
    return (
        f"{EARTHQUAKE_NOT_INCLUDED} Liquefaction class: {liquefaction_class or 'not known'}. "
        f"Fault rupture zone: {rupture}."
    )


def classify_construction(texts: Iterable[str | None]) -> Construction | None:
    """Return brick, frame or None (not known) from construction texts.

    A masonry word with no frame word gives brick. A frame word gives frame. Other texts give None.
    """
    words = " ".join(t.lower() for t in texts if isinstance(t, str) and t.strip())
    if not words:
        return None
    frame = any(re.search(rf"\b{w}", words) for w in _FRAME_WORDS)
    masonry = any(re.search(rf"\b{w}", words) for w in _MASONRY_WORDS)
    if frame:
        return "frame"
    if masonry:
        return "brick"
    return None


def roof_age_known(texts: Iterable[str | None]) -> bool:
    """Return True when an MLS roof text names a new or replaced roof, or a year."""
    return any(isinstance(t, str) and _ROOF_KNOWN_RE.search(t) for t in texts)


def county_of(parcel_fips: str | None, state: str | None, county: str | None) -> str | None:
    """Return the county FIPS code: the matched parcel first, else the state and the county name."""
    if parcel_fips in STATE_OF_COUNTY:
        return parcel_fips
    if not state or not county:
        return None
    name = county.strip().upper().removesuffix(" COUNTY").strip()
    return COUNTY_BY_NAME.get((state.strip().upper(), name))


# ------------------------------------------------------------------------------------------ estimate


def estimate(inputs: HouseInputs, params: ModelParams) -> Estimate:
    """Return the estimate of one listing. The function is pure."""
    state = inputs.state
    flood = flood_line(
        inputs.county_fips, inputs.flood_zone, inputs.flood_sfha, inputs.flood_info, params.flood_costs
    )
    quake = earthquake_note(state, inputs.liquefaction_class, inputs.fault_rupture_zone)
    k_area = inputs.k_area if inputs.k_area is not None and inputs.k_area > 0 else None
    notes: list[str] = []
    record: dict[str, Any] = {
        "state": state,
        "county_fips": inputs.county_fips,
        "construction": inputs.construction or "frame",
        "construction_basis": inputs.construction_basis if inputs.construction else "default",
        "year_built": inputs.year_built,
        "pool": inputs.pool,
        "roof_age": "known" if inputs.roof_known else "unknown",
        "wildfire": inputs.wildfire,
        "flood_zone": inputs.flood_zone,
        "zone_group": flood.zone_group,
        "flood_factor": inputs.flood_info.flood_factor if inputs.flood_info else None,
    }
    ho3: tuple[int, int, int] | None = None
    coverage = (
        None if inputs.property_type in NO_HO3_TYPES else dwelling_coverage(inputs.sqft, inputs.price, params)
    )
    if inputs.property_type in NO_HO3_TYPES:
        record["status"] = "no_house"
    elif coverage is None:
        record["status"] = "no_coverage_input"
    else:
        c, basis = coverage
        rng, curve = base_range(c, state, inputs.construction, params)
        factors = house_factors(inputs, params)
        for f in factors:
            rng = rng.times(f)
        if k_area is not None:
            rng = rng.times(Factor("k_area", k_area))
        ho3 = rng.rounded()
        if basis == "price":
            notes.append("No square feet. C = 0.75 x price (estimate).")
        if any(f.key == "ut_wildfire" for f in factors):
            notes.append(HB48_NOTE)
        if state == "ID":
            notes.append("Idaho: T = 1.15 is an unsourced estimate.")
        record.update(
            {
                "status": "ok",
                "C": _num(c),
                "C_basis": basis,
                **curve,
                "factors": [
                    {"key": f.key, "value": _num(f.value), "applies_to": f.applies_to} for f in factors
                ],
                "exact": {"low": _num(rng.low), "mid": _num(rng.mid), "high": _num(rng.high)},
            }
        )
    if inputs.flood_info is None:
        record["flood_info"] = None
    else:
        record["flood_info"] = inputs.flood_info.as_dict()
    record["notes"] = notes
    return Estimate(
        method_version=params.version,
        ho3_low=ho3[0] if ho3 else None,
        ho3_mid=ho3[1] if ho3 else None,
        ho3_high=ho3[2] if ho3 else None,
        flood=flood,
        earthquake_note=quake,
        redfin_estimate=inputs.redfin_estimate,
        inputs=record,
        calibrated=k_area is not None,
        k_area=k_area,
    )


# ------------------------------------------------------------------------------------------ floodInfo payload


def _opt_int(value: Any, name: str, low: int = 0, high: int = 10_000_000) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise FloodInfoError(f"The floodInfo field {name} is not a number.")
    if isinstance(value, float) and not value.is_integer():
        value = round(value)
    number = int(value)
    if not low <= number <= high:
        raise FloodInfoError(f"The floodInfo field {name} is outside the range {low} to {high}.")
    return number


def parse_flood_info(data: Any) -> FloodInfo:
    """Return the model values of the data object of a floodInfo response. Raise FloodInfoError.

    Paths (research/realtyapi-structure.md 8.1): floodFactor, lowInsurancePrice, highInsurancePrice,
    numberOfProviders, femaZones[].
    """
    if not isinstance(data, Mapping):
        raise FloodInfoError("The floodInfo data is not a JSON object.")
    factor = _opt_int(data.get("floodFactor"), "floodFactor", 0, 10)
    zones_raw = data.get("femaZones")
    zones: tuple[str, ...] = ()
    if isinstance(zones_raw, list):
        zones = tuple(z.strip()[:40] for z in zones_raw if isinstance(z, str) and z.strip())[:10]
    elif isinstance(zones_raw, str) and zones_raw.strip():
        zones = (zones_raw.strip()[:40],)
    return FloodInfo(
        flood_factor=factor if factor and factor >= 1 else None,
        low_price=_opt_int(data.get("lowInsurancePrice"), "lowInsurancePrice"),
        high_price=_opt_int(data.get("highInsurancePrice"), "highInsurancePrice"),
        providers=_opt_int(data.get("numberOfProviders"), "numberOfProviders", 0, 10_000),
        fema_zones=zones,
    )


def flood_info_of_raw(payload: Any) -> FloodInfo | None:
    """Return the FloodInfo of a stored floodInfo raw record, or None when it has no data object.

    The connector stores {"query": {...}, "data": {...}} or {"query": {...}, "error": "..."}.
    """
    if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), Mapping):
        return None
    try:
        return parse_flood_info(payload["data"])
    except FloodInfoError:
        return None


# ------------------------------------------------------------------------------------------ database


_PARAMS_SQL = "SELECT key, value FROM ref.insurance_param WHERE version = %s"
_BANDS_SQL = "SELECT state, anchor_usd, avg_premium_usd FROM ref.insurance_band WHERE version = %s"
_FLOOD_SQL = (
    "SELECT county_fips, zone_group, cost_p25_usd, cost_median_usd, cost_p75_usd "
    "FROM ref.flood_policy_cost WHERE version = %s"
)
#: The newest model version: the version with the highest year, then the highest number.
_VERSION_SQL = """
SELECT version FROM ref.insurance_param
 GROUP BY version
 ORDER BY split_part(version, '.', 1)::int DESC, split_part(version, '.', 2)::int DESC
 LIMIT 1
"""


async def current_version(conn: AsyncConnection) -> str:
    """Return the newest model version of ref.insurance_param. Raise InsuranceModelError when none exists."""
    cur = await conn.execute(_VERSION_SQL)
    row = await cur.fetchone()
    if row is None:
        raise InsuranceModelError(
            "ref.insurance_param has no row. Load the seed scout/db/seeds/property_context.sql first."
        )
    return str(row[0])


async def load_model(conn: AsyncConnection, version: str | None = None) -> ModelParams:
    """Read the model constants of one version (default: the newest) from the ref tables."""
    version = version or await current_version(conn)
    cur = await conn.execute(_PARAMS_SQL, (version,))
    values = {str(k): Decimal(v) for k, v in await cur.fetchall()}
    cur = await conn.execute(_BANDS_SQL, (version,))
    anchors = anchors_from_bands((str(s), a, int(y)) for s, a, y in await cur.fetchall())
    cur = await conn.execute(_FLOOD_SQL, (version,))
    costs = {
        (str(f), str(g)): FloodCost(str(f), str(g), int(a), int(b), int(c))
        for f, g, a, b, c in await cur.fetchall()
    }
    return ModelParams(version=version, anchors=anchors, values=values, flood_costs=costs)


def k_area_of_setting(value: Any) -> dict[str, Decimal]:
    """Read the JSON value of the setting insurance.k_area. A value that is not valid is ignored."""
    out: dict[str, Decimal] = {}
    if not isinstance(value, Mapping):
        return out
    for fips, k in value.items():
        if fips not in STATE_OF_COUNTY or isinstance(k, bool) or not isinstance(k, int | float | str):
            continue
        try:
            number = Decimal(str(k))
        except InvalidOperation:
            continue
        if number.is_finite() and Decimal("0.1") <= number <= Decimal(10):
            out[fips] = number
    return out


async def load_k_area(conn: AsyncConnection) -> dict[str, Decimal]:
    """Return the calibration factor of each county from the setting insurance.k_area (PC-8 writes it)."""
    cur = await conn.execute("SELECT value FROM ops.setting WHERE key = %s", (K_AREA_SETTING,))
    row = await cur.fetchone()
    return k_area_of_setting(row[0] if row else None)


_INPUTS_SQL = """
SELECT l.id, l.state, l.county, l.sqft, l.list_price, l.year_built, l.property_type,
       p.county_fips, p.building_sqft, p.year_built, p.construction,
       c.flood_zone, c.flood_sfha, c.wui_flag, c.liquefaction_class, c.fault_rupture_zone,
       c.nri_wildfire_rating,
       d.insurance_estimate, dr.payload, fi.payload
  FROM core.listing l
  LEFT JOIN core.listing_context c ON c.listing_id = l.id
  LEFT JOIN core.parcel p ON p.id = c.parcel_id
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
  LEFT JOIN raw.record dr
    ON dr.id = d.raw_record_id AND dr.payload IS NOT NULL AND dr.parse_status <> 'reject'
  LEFT JOIN raw.record fi
    ON fi.source_id = (SELECT id FROM core.source WHERE slug = %(flood_source)s)
   AND fi.external_id = 'listing:' || l.id || ':floodinfo' AND fi.is_current
 WHERE l.id = ANY (%(ids)s)
 ORDER BY l.id
"""


@dataclass(frozen=True)
class ListingInputs:
    """The inputs of one listing, or the reason why it has no estimate."""

    listing_id: int
    inputs: HouseInputs | None
    reason: str | None = None


def _detail_fields(payload: Any) -> nr.RecordFields | None:
    if payload is None:
        return None
    try:
        return nr.record_fields(payload)
    except nr.RecordsSchemaError:
        return None


def inputs_of_row(row: Sequence[Any], k_by_county: Mapping[str, Decimal]) -> ListingInputs:
    """Build the model inputs of one row of _INPUTS_SQL (design section 6.2)."""
    (
        listing_id, state, county, sqft, price, year_built, property_type,
        parcel_fips, parcel_sqft, parcel_year, parcel_construction,
        flood_zone, flood_sfha, wui_flag, liquefaction, rupture, nri_wildfire,
        redfin_estimate, detail_payload, flood_payload,
    ) = row  # fmt: skip
    fips = county_of(parcel_fips, state, county)
    if fips is None:
        return ListingInputs(int(listing_id), None, "county_not_known")
    detail = _detail_fields(detail_payload)
    # Construction: Lehi CONST_MATERIAL first, then the MLS text, else frame (design section 6.2).
    construction: Construction | None = None
    basis = "default"
    if fips == "49049" and parcel_construction:
        construction = classify_construction([parcel_construction])
        basis = "parcel" if construction else basis
    if construction is None and detail is not None and detail.construction:
        construction = classify_construction(detail.construction)
        basis = "mls" if construction else basis
    if STATE_OF_COUNTY[fips] == "UT":
        wildfire = wui_flag
    else:
        high = nri_wildfire_high(nri_wildfire)
        wildfire = (
            True
            if (wui_flag is True or high is True)
            else (None if wui_flag is None and high is None else False)
        )
    sqft_value = sqft or (detail.sqft_finished if detail else None) or parcel_sqft
    year_value = year_built or (detail.year_built if detail else None) or parcel_year
    redfin = redfin_estimate if redfin_estimate is not None else (detail.redfin_estimate if detail else None)
    return ListingInputs(
        int(listing_id),
        HouseInputs(
            county_fips=fips,
            sqft=int(sqft_value) if sqft_value else None,
            price=int(price) if price else None,
            year_built=int(year_value) if year_value else None,
            construction=construction,
            construction_basis=basis,
            pool=detail.has_private_pool if detail else None,
            roof_known=roof_age_known(detail.roof) if detail else False,
            wildfire=wildfire,
            flood_zone=flood_zone,
            flood_sfha=flood_sfha,
            liquefaction_class=liquefaction,
            fault_rupture_zone=rupture,
            flood_info=flood_info_of_raw(flood_payload),
            redfin_estimate=int(redfin) if redfin is not None else None,
            k_area=k_by_county.get(fips),
            property_type=property_type,
        ),
    )


async def read_inputs(conn: AsyncConnection, listing_ids: Sequence[int]) -> list[ListingInputs]:
    """Read the model inputs of the listings. Send no request. An unknown listing id gives no row."""
    k_by_county = await load_k_area(conn)
    cur = await conn.execute(
        _INPUTS_SQL, {"ids": [int(i) for i in listing_ids], "flood_source": FLOOD_INFO_SOURCE}
    )
    return [inputs_of_row(r, k_by_county) for r in await cur.fetchall()]


_UPSERT_SQL = """
INSERT INTO core.insurance_estimate AS e
       (listing_id, method_version, computed_at, ho3_low, ho3_mid, ho3_high, flood_low, flood_mid, flood_high,
        flood_required, flood_source, earthquake_note, redfin_estimate, inputs, calibrated, k_area)
VALUES (%(listing_id)s, %(method_version)s, now(), %(ho3_low)s, %(ho3_mid)s, %(ho3_high)s, %(flood_low)s,
        %(flood_mid)s, %(flood_high)s, %(flood_required)s, %(flood_source)s, %(earthquake_note)s,
        %(redfin_estimate)s, %(inputs)s, %(calibrated)s, %(k_area)s)
ON CONFLICT (listing_id, method_version) DO UPDATE
   SET computed_at = now(), ho3_low = EXCLUDED.ho3_low, ho3_mid = EXCLUDED.ho3_mid,
       ho3_high = EXCLUDED.ho3_high,
       flood_low = EXCLUDED.flood_low, flood_mid = EXCLUDED.flood_mid, flood_high = EXCLUDED.flood_high,
       flood_required = EXCLUDED.flood_required, flood_source = EXCLUDED.flood_source,
       earthquake_note = EXCLUDED.earthquake_note, redfin_estimate = EXCLUDED.redfin_estimate,
       inputs = EXCLUDED.inputs, calibrated = EXCLUDED.calibrated, k_area = EXCLUDED.k_area
"""


@dataclass
class ComputeStats:
    """Counts of one calculation. They hold no listing value."""

    written: int = 0
    skipped: dict[str, int] = field(default_factory=dict)


async def compute_estimates(
    conn: AsyncConnection, listing_ids: Sequence[int], *, model: ModelParams | None = None
) -> ComputeStats:
    """Calculate and store the estimates of the listings. Send no request. The caller commits.

    A listing with no known county gets no row. The function writes only core.insurance_estimate.
    """
    stats = ComputeStats()
    if not listing_ids:
        return stats
    model = model or await load_model(conn)
    rows: list[dict[str, Any]] = []
    for item in await read_inputs(conn, listing_ids):
        if item.inputs is None:
            reason = item.reason or "no_inputs"
            stats.skipped[reason] = stats.skipped.get(reason, 0) + 1
            continue
        rows.append(estimate(item.inputs, model).row(item.listing_id))
    if rows:
        async with conn.transaction(), conn.cursor() as cur:
            await cur.executemany(_UPSERT_SQL, rows)
    stats.written = len(rows)
    return stats


#: Listings whose estimate is missing or older than an input. Inputs: the listing, the detail, the hazard
#: and parcel context, the parcel, the floodInfo record, the calibration setting and the model constants.
_STALE_SQL = """
SELECT l.id
  FROM core.listing l
  LEFT JOIN core.listing_context c ON c.listing_id = l.id
  LEFT JOIN core.parcel p ON p.id = c.parcel_id
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
  LEFT JOIN core.insurance_estimate e ON e.listing_id = l.id AND e.method_version = %(version)s
  LEFT JOIN raw.record fi
    ON fi.source_id = (SELECT id FROM core.source WHERE slug = %(flood_source)s)
   AND fi.external_id = 'listing:' || l.id || ':floodinfo' AND fi.is_current
 WHERE l.id > %(after)s
   AND (%(force)s OR e.listing_id IS NULL OR e.computed_at < greatest(
         l.updated_at, d.updated_at, c.computed_at, c.hazards_at, p.updated_at, fi.last_seen_at,
         (SELECT updated_at FROM ops.setting WHERE key = %(k_setting)s),
         (SELECT max(loaded_at) FROM ref.insurance_param WHERE version = %(version)s),
         (SELECT max(loaded_at) FROM ref.insurance_band WHERE version = %(version)s),
         (SELECT max(loaded_at) FROM ref.flood_policy_cost WHERE version = %(version)s)))
 ORDER BY l.id
 LIMIT %(limit)s
"""


async def compute_stale_estimates(
    conn: AsyncConnection, *, force: bool = False, batch_size: int = 500
) -> ComputeStats:
    """Calculate the estimates of each listing whose estimate is missing or older than an input.

    force=True calculates each listing. The caller commits. The function sends no request.
    """
    if batch_size < 1:
        raise ValueError("The batch size must be 1 or more.")
    model = await load_model(conn)
    total = ComputeStats()
    after = 0
    while True:
        cur = await conn.execute(
            _STALE_SQL,
            {
                "version": model.version,
                "flood_source": FLOOD_INFO_SOURCE,
                "k_setting": K_AREA_SETTING,
                "after": after,
                "force": force,
                "limit": batch_size,
            },
        )
        ids = [int(r[0]) for r in await cur.fetchall()]
        if not ids:
            break
        stats = await compute_estimates(conn, ids, model=model)
        total.written += stats.written
        for key, count in stats.skipped.items():
            total.skipped[key] = total.skipped.get(key, 0) + count
        after = ids[-1]
    log.info(
        "The insurance model %s wrote %s estimates. Skipped: %s.", model.version, total.written, total.skipped
    )
    return total


# ------------------------------------------------------------------------------------------ command


async def _amain(listing_ids: list[int], force: bool) -> int:
    from psycopg import AsyncConnection as Conn

    from scout.jobs.config import WorkerConfigError, load_worker_settings

    try:
        settings = load_worker_settings()
    except WorkerConfigError as exc:
        log.error("%s", exc)
        return 2
    async with await Conn.connect(settings.conninfo("scout-insurance"), autocommit=True) as conn:
        async with conn.transaction():
            if listing_ids:
                stats = await compute_estimates(conn, listing_ids)
            else:
                stats = await compute_stale_estimates(conn, force=force)
    print(f"Estimates written: {stats.written}. Skipped: {stats.skipped}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Calculate the home insurance estimates (work package PC-7). "
        "The command sends no request."
    )
    parser.add_argument(
        "--listing", type=int, action="append", default=[], help="Calculate this listing only."
    )
    parser.add_argument(
        "--force", action="store_true", help="Calculate each listing, also with no input change."
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(_amain(args.listing, args.force))


if __name__ == "__main__":
    raise SystemExit(main())
