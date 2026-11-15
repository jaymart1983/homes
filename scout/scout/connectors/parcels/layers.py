"""The four parcel layers and their field maps (work package PC-4).

Sources: subsystem-property-context.md sections 5.1 and 5.2, subsystem-area-intel.md section 5.1 (P1, P6,
P8 and P12). The layer keys are the keys of core.gis_layer in subsystem-area-intel.md.

| Layer key       | County          | Host                     | Provider          | Source slug |
|-----------------|-----------------|--------------------------|-------------------|-------------|
| slco_parcels    | 49035           | apps.saltlakecounty.gov  | slco-gis          | slco-gis    |
| slc_parcels     | 49035 (SLC)     | maps.slc.gov             | slc-gis           | slc-gis     |
| ugrc_lir_utah   | 49049 (Lehi)    | services1.arcgis.com     | arcgis-services1  | ugrc        |
| ada_parcels     | 16001           | services2.arcgis.com     | arcgis-services2  | ada-gis     |

Precedence rule for Salt Lake City parcels (section 5.2):
1. Value, land value, taxable value and tax rate come only from slco_parcels.
2. slc_parcels gives only ZONING, OVERLAYS, FP100YR, WUI and Landmark_Site.
3. The city value fields are used only when the county layer fails. The flag value_source then names
   slc_parcels, and the panel shows "value from Salt Lake City layer".
4. FULL_MKT_PRCL_TOTAL is never a market value. No allowlist of this module names it.

This module sends no request.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlsplit

from scout.connectors.parcels.query import NO_DISTANCE_HOSTS, check_out_fields, owner_fields
from scout.records.apn import normalize_apn
from scout.records.match import ParcelRow

SLCO = "49035"
UTAH = "49049"
ADA = "16001"

# Fields that must never give a market value (section 5.2, precedence rule 4).
FORBIDDEN_VALUE_FIELDS = frozenset({"FULL_MKT_PRCL_TOTAL"})

Mapper = Callable[[Mapping[str, Any], datetime | None], ParcelRow]


# Value parsers ---------------------------------------------------------------------------------------------


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            number = float(value.replace(",", "").strip())
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def money(value: Any, *, zero_is_none: bool = False) -> int | None:
    """Return a USD amount as a whole number. Return None for a missing, negative or invalid value."""
    number = _number(value)
    if number is None or number < 0 or number > 2_000_000_000:
        return None
    rounded = round(number)
    return None if zero_is_none and rounded == 0 else rounded


def count(value: Any) -> int | None:
    """Return a positive whole number (for example square feet). 0 and invalid values give None."""
    number = _number(value)
    if number is None or number <= 0 or number > 2_000_000_000:
        return None
    return round(number)


def year(value: Any, low: int = 1800) -> int | None:
    """Return a year from low to 2100. 0 and other values give None."""
    number = _number(value)
    if number is None or number != int(number) or not low <= number <= 2100:
        return None
    return int(number)


def year_of_date(value: Any) -> int | None:
    """Return the year of an ArcGIS date: epoch milliseconds or a text that starts with YYYY."""
    if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value):
        try:
            return year(datetime.fromtimestamp(value / 1000, tz=UTC).year, 1990)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and re.match(r"^\d{4}", value.strip()):
        return year(int(value.strip()[:4]), 1990)
    return None


def date_text(value: Any) -> str | None:
    """Return an ArcGIS date as ISO text (YYYY-MM-DD), or None."""
    if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value):
        try:
            return datetime.fromtimestamp(value / 1000, tz=UTC).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}", value.strip()):
        return value.strip()[:10]
    return None


def tax_rate(value: Any) -> Decimal | None:
    """Return a tax rate as a fraction (0.009611). A value of 0.1 or more is not a fraction and gives None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        rate = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not rate.is_finite() or rate < 0 or rate >= Decimal("0.1"):
        return None
    return rate


def text(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _values(**kw: Any) -> dict[str, Any]:
    return {k: v for k, v in kw.items() if v is not None}


def _flags(**kw: Any) -> dict[str, Any]:
    return {k: v for k, v in kw.items() if v is not None}


# Layer -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ParcelLayer:
    """One parcel layer: where to query, which fields to request and keep, and the field map."""

    key: str
    county_fips: str
    url: str
    provider_key: str
    source_slug: str
    id_field: str
    out_fields: tuple[str, ...]
    keep_fields: tuple[str, ...]
    mapper: Mapper
    strip_note: str | None = None

    def __post_init__(self) -> None:
        parts = urlsplit(self.url)
        if parts.scheme != "https" or not parts.hostname or not re.search(r"/\d+$", parts.path):
            raise ValueError(f"The layer URL of {self.key} must be https and end with a numeric layer id.")
        wildcard = self.out_fields == ("*",)
        # The wildcard needs a strip rule: the keep list. The keep list drops each owner field.
        check_out_fields(self.out_fields, allow_wildcard=wildcard and bool(self.strip_note))
        bad = owner_fields(self.keep_fields)
        if bad:
            raise ValueError(f"The keep list of {self.key} names owner or contact fields: {bad}.")
        forbidden = FORBIDDEN_VALUE_FIELDS & {f.upper() for f in (*self.out_fields, *self.keep_fields)}
        if forbidden:
            raise ValueError(f"The layer {self.key} names {sorted(forbidden)}. It is never a market value.")
        if self.id_field not in self.keep_fields:
            raise ValueError(f"The keep list of {self.key} must name the id field {self.id_field}.")
        if not wildcard and set(self.keep_fields) - set(self.out_fields):
            raise ValueError(f"The keep list of {self.key} names fields that out_fields does not request.")

    @property
    def host(self) -> str:
        host = urlsplit(self.url).hostname
        assert host is not None
        return host

    @property
    def query_url(self) -> str:
        return self.url + "/query"

    @property
    def supports_distance(self) -> bool:
        return self.host not in NO_DISTANCE_HOSTS

    def to_row(self, attributes: Mapping[str, Any], fetched_at: datetime | None) -> ParcelRow:
        return self.mapper(attributes, fetched_at)


# Field maps ------------------------------------------------------------------------------------------------


def map_slco(a: Mapping[str, Any], fetched_at: datetime | None) -> ParcelRow:
    """Salt Lake County Land/MapServer/1. The only value source in Salt Lake County."""
    return ParcelRow(
        county_fips=SLCO,
        apn_raw=str(a.get("parcel_id") or ""),
        tax_year=year(a.get("tax_year"), 1990),
        values=_values(
            market_value=money(a.get("total_full_mkt")),
            land_value=money(a.get("full_mkt_total_land")),
            building_value=money(a.get("full_mkt_total_bldg")),
            taxable_value=money(a.get("taxable_value")),
            tax_district=text(a.get("tax_dist")),
            tax_rate=tax_rate(a.get("tax_rate")),
            year_built=year(a.get("year_built")),
            building_sqft=count(a.get("total_sq_ft")),
        ),
        flags=_flags(
            source_layer="slco_parcels",
            property_type=text(a.get("property_type")),
            abv_grnd_sf=count(a.get("abv_grnd_sf")),
        ),
        fetched_at=fetched_at,
    )


def slc_context(a: Mapping[str, Any]) -> tuple[str | None, str | None, str | None, dict[str, Any]]:
    """Return (apn_norm, unit, zoning, flags) of a Salt Lake City parcel row. Precedence rule 2."""
    try:
        apn = normalize_apn(text(a.get("PARCEL_PIN")))
    except ValueError:
        apn = None
    flags = _flags(
        OVERLAYS=text(a.get("OVERLAYS")),
        FP100YR=text(a.get("FP100YR")),
        WUI=text(a.get("WUI")),
        Landmark_Site=text(a.get("Landmark_Site")),
        slc_mod_date=date_text(a.get("ModDate")),
    )
    return apn, text(a.get("UNIT")), text(a.get("ZONING")), flags


def map_slc_fallback(a: Mapping[str, Any], fetched_at: datetime | None) -> ParcelRow:
    """Salt Lake City parcel row with the city value fields. Use it only when the county layer fails."""
    _, unit, zoning, flags = slc_context(a)
    return ParcelRow(
        county_fips=SLCO,
        apn_raw=str(a.get("PARCEL_PIN") or ""),
        unit=unit,
        values=_values(
            market_value=money(a.get("TOTAL_FULL_MKT")),
            land_value=money(a.get("FULL_MKT_TOTAL_LAND")),
            building_value=money(a.get("FULL_MKT_TOTAL_BLDG")),
            taxable_value=money(a.get("TAXABLE_VALUE")),
            tax_rate=tax_rate(a.get("TAX_RATE")),
            zoning=zoning,
        ),
        flags={"source_layer": "slc_parcels", "value_source": "slc_parcels", **flags},
        fetched_at=fetched_at,
    )


def map_lir(a: Mapping[str, Any], fetched_at: datetime | None) -> ParcelRow:
    """UGRC SGID Parcels_Utah_LIR (Lehi). No taxable value and no tax rate. PC-11 adds the rate."""
    market = money(a.get("TOTAL_MKT_VALUE"), zero_is_none=True)
    return ParcelRow(
        county_fips=UTAH,
        apn_raw=str(a.get("PARCEL_ID") or ""),
        tax_year=year_of_date(a.get("CURRENT_ASOF")),
        values=_values(
            market_value=market,
            land_value=money(a.get("LAND_MKT_VALUE"), zero_is_none=True),
            tax_district=text(a.get("TAX_DISTRICT")),
            year_built=year(a.get("BUILT_YR")),
            building_sqft=count(a.get("BLDG_SQFT")),
            construction=text(a.get("CONST_MATERIAL")),
        ),
        flags=_flags(
            source_layer="ugrc_lir_utah",
            PRIMARY_RES=text(a.get("PRIMARY_RES")),
            PROP_CLASS=text(a.get("PROP_CLASS")),
            current_asof=date_text(a.get("CURRENT_ASOF")),
            market_value_missing=True if market is None else None,
        ),
        fetched_at=fetched_at,
    )


def map_ada(a: Mapping[str, Any], fetched_at: datetime | None) -> ParcelRow:
    """Ada County Parcels/FeatureServer/5. HOMEEXEMPT is a negative number in the layer.

    exemption_amount stores the size of the seller's exemption as a positive number.
    taxable_value = TOTALVALUE minus that exemption. raw.record keeps the sign of the layer.
    """
    total = money(a.get("TOTALVALUE"))
    exempt_raw = _number(a.get("HOMEEXEMPT"))
    exemption = None if exempt_raw is None else money(abs(exempt_raw))
    taxable = None if total is None else max(0, total - (exemption or 0))
    return ParcelRow(
        county_fips=ADA,
        apn_raw=str(a.get("PARCEL") or ""),
        unit=text(a.get("PROPUNIT")),
        tax_year=year(a.get("PROPYEAR"), 1990),
        values=_values(
            market_value=total,
            taxable_value=taxable,
            exemption_amount=exemption,
            tax_district=text(a.get("CODEAREA")),
            zoning=text(a.get("ZONING")),
        ),
        flags=_flags(source_layer="ada_parcels", PROPCODE=text(a.get("PROPCODE"))),
        fetched_at=fetched_at,
    )


# The four layers -------------------------------------------------------------------------------------------

SLCO_PARCELS = ParcelLayer(
    key="slco_parcels",
    county_fips=SLCO,
    url="https://apps.saltlakecounty.gov/slcogis/rest/services/Land/MapServer/1",
    provider_key="slco-gis",
    source_slug="slco-gis",
    id_field="parcel_id",
    out_fields=(
        "parcel_id",
        "tax_dist",
        "tax_rate",
        "tax_year",
        "property_type",
        "year_built",
        "total_sq_ft",
        "abv_grnd_sf",
        "total_full_mkt",
        "full_mkt_total_land",
        "full_mkt_total_bldg",
        "taxable_value",
    ),
    keep_fields=(
        "parcel_id",
        "tax_dist",
        "tax_rate",
        "tax_year",
        "property_type",
        "year_built",
        "total_sq_ft",
        "abv_grnd_sf",
        "total_full_mkt",
        "full_mkt_total_land",
        "full_mkt_total_bldg",
        "taxable_value",
    ),
    mapper=map_slco,
)

# An explicit field list failed with HTTP 400 on this layer (subsystem-area-intel.md P6). The client
# requests "*" and keeps only the keep list. The keep list has no owner field, so OWN_* never reaches storage.
SLC_PARCELS = ParcelLayer(
    key="slc_parcels",
    county_fips=SLCO,
    url="https://maps.slc.gov/server/rest/services/Accela/AccelaPermit/FeatureServer/0",
    provider_key="slc-gis",
    source_slug="slc-gis",
    id_field="PARCEL_PIN",
    out_fields=("*",),
    keep_fields=(
        "PARCEL_PIN",
        "UNIT",
        "ZONING",
        "OVERLAYS",
        "FP100YR",
        "WUI",
        "Landmark_Site",
        "ModDate",
        "TOTAL_FULL_MKT",
        "FULL_MKT_TOTAL_LAND",
        "FULL_MKT_TOTAL_BLDG",
        "TAXABLE_VALUE",
        "TAX_RATE",
    ),
    mapper=map_slc_fallback,
    strip_note="Keep list only. OWN_* and each other field are dropped in memory before any storage.",
)

LEHI_LIR = ParcelLayer(
    key="ugrc_lir_utah",
    county_fips=UTAH,
    url="https://services1.arcgis.com/99lidPhWCzftIe9K/ArcGIS/rest/services/Parcels_Utah_LIR/FeatureServer/0",
    provider_key="arcgis-services1",
    source_slug="ugrc",
    id_field="PARCEL_ID",
    out_fields=(
        "PARCEL_ID",
        "TOTAL_MKT_VALUE",
        "LAND_MKT_VALUE",
        "PROP_CLASS",
        "PRIMARY_RES",
        "BLDG_SQFT",
        "BUILT_YR",
        "CONST_MATERIAL",
        "TAX_DISTRICT",
        "CURRENT_ASOF",
    ),
    keep_fields=(
        "PARCEL_ID",
        "TOTAL_MKT_VALUE",
        "LAND_MKT_VALUE",
        "PROP_CLASS",
        "PRIMARY_RES",
        "BLDG_SQFT",
        "BUILT_YR",
        "CONST_MATERIAL",
        "TAX_DISTRICT",
        "CURRENT_ASOF",
    ),
    mapper=map_lir,
)

ADA_PARCELS = ParcelLayer(
    key="ada_parcels",
    county_fips=ADA,
    url="https://services2.arcgis.com/dgGjZc6xAH5m5JyP/arcgis/rest/services/Parcels/FeatureServer/5",
    provider_key="arcgis-services2",
    source_slug="ada-gis",
    id_field="PARCEL",
    out_fields=(
        "PARCEL",
        "PROPUNIT",
        "PROPYEAR",
        "PROPCODE",
        "ZONING",
        "CODEAREA",
        "TOTALVALUE",
        "HOMEEXEMPT",
    ),
    keep_fields=(
        "PARCEL",
        "PROPUNIT",
        "PROPYEAR",
        "PROPCODE",
        "ZONING",
        "CODEAREA",
        "TOTALVALUE",
        "HOMEEXEMPT",
    ),
    mapper=map_ada,
)

LAYERS: tuple[ParcelLayer, ...] = (SLCO_PARCELS, SLC_PARCELS, LEHI_LIR, ADA_PARCELS)
LAYERS_BY_KEY: dict[str, ParcelLayer] = {layer.key: layer for layer in LAYERS}
