"""Recorded and synthetic ArcGIS responses for the parcel connector tests (work package PC-4).

Values of parcel 15134280190000 come from the live checks of 2026-11-14 in
subsystem-property-context.md section 5.1 (county layer, and the city layer of the critic live check).
Values that the design does not state are synthetic. Owner fields hold synthetic text only.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from scout.connectors.parcels.layers import ParcelLayer

TEST_APN = "15134280190000"
TEST_LON = -111.8931668
TEST_LAT = 40.7319291
# allTaxInfo 2025 value of the test listing (subsystem-property-context.md row PC-4).
ALL_TAX_INFO_2025 = 1804.11

SLCO_ATTRS: dict[str, Any] = {
    "parcel_id": TEST_APN,
    "tax_dist": "01V",
    "tax_rate": 0.009611,
    "tax_year": 2026,
    "year_built": 1952,
    "total_sq_ft": 1200,
    "total_full_mkt": 351800,
    "taxable_value": 193490,
    # The design does not state these values. Null keeps the fixture honest.
    "full_mkt_total_land": None,
    "full_mkt_total_bldg": None,
}

# City layer (critic live check, and the PC-4 manual check of 2026-11-14): TOTAL_FULL_MKT and
# TOTAL_ASSESSED 355,000, FULL_MKT_PRCL_TOTAL 82,700 (a part of the value, not the total),
# FULL_MKT_TOTAL_LAND 82,700, FULL_MKT_TOTAL_BLDG 272,300, taxable 195,250, TAX_RATE 0.00924.
# The flags are synthetic. ZONING R-2 is the value of the manual check.
SLC_ATTRS: dict[str, Any] = {
    "PARCEL_PIN": TEST_APN,
    "UNIT": None,
    "ZONING": "R-2",
    "OVERLAYS": None,
    "FP100YR": "N",
    "WUI": "N",
    "Landmark_Site": None,
    "ModDate": 1790812800000,  # 2026-10-01
    "TOTAL_ASSESSED": 355000,
    "TOTAL_FULL_MKT": 355000,
    "FULL_MKT_PRCL_TOTAL": 82700,
    "FULL_MKT_TOTAL_LAND": 82700,
    "FULL_MKT_TOTAL_BLDG": 272300,
    "TAXABLE_VALUE": 195250,
    "TAX_RATE": 0.00924,
    "OWN_NAME": "SYNTHETIC OWNER NAME",
    "OWN_ADDR": "SYNTHETIC MAIL ADDRESS",
    "OWNER_CITY": "SYNTHETIC",
}

LIR_ATTRS: dict[str, Any] = {
    "PARCEL_ID": "656210123",
    "TOTAL_MKT_VALUE": 612400,
    "LAND_MKT_VALUE": 210000,
    "PROP_CLASS": "Residential",
    "PRIMARY_RES": "Y",
    "BLDG_SQFT": 3120,
    "BUILT_YR": 2019,
    "CONST_MATERIAL": "Frame",
    "TAX_DISTRICT": "070",
    "CURRENT_ASOF": 1790726400000,  # 2026-09-30
}

ADA_ATTRS: dict[str, Any] = {
    "PARCEL": "R9437750042 ",
    "PROPUNIT": "  ",
    "PROPYEAR": 2026,
    "PROPCODE": "R  ",
    "ZONING": "R-1C",
    "CODEAREA": "01-6  ",
    "TOTALVALUE": 400000,
    "HOMEEXEMPT": -125000,
}

ARCGIS_ERROR = {
    "error": {"code": 400, "message": "Unable to complete operation.", "details": ["Invalid query"]}
}


def features(*attrs: Mapping[str, Any], rings: Sequence[Any] | None = None) -> bytes:
    items = []
    for a in attrs:
        item: dict[str, Any] = {"attributes": dict(a)}
        if rings is not None:
            item["geometry"] = {"rings": rings}
        items.append(item)
    return json.dumps({"features": items}).encode()


def square(lon: float, lat: float, half_deg: float, *, dx: float = 0.0) -> list[list[list[float]]]:
    """A square ring around (lon + dx, lat)."""
    cx = lon + dx
    return [
        [
            [cx - half_deg, lat - half_deg],
            [cx + half_deg, lat - half_deg],
            [cx + half_deg, lat + half_deg],
            [cx - half_deg, lat + half_deg],
            [cx - half_deg, lat - half_deg],
        ]
    ]


Handler = Callable[[ParcelLayer, dict[str, str]], tuple[int, bytes]]


@dataclass
class FakeHttp:
    """A ParcelHttp with fixed answers. It records each query in order. It sends no request."""

    handler: Handler
    calls: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    async def fetch(self, layer: ParcelLayer, params: Sequence[tuple[str, str]]) -> tuple[int, bytes]:
        p = dict(params)
        assert len(p) == len(params), "A parameter name occurs two times."
        self.calls.append((layer.key, p))
        return self.handler(layer, p)


def kind(params: Mapping[str, str]) -> str:
    """Return apn, point, buffer or envelope for the parameters of one query."""
    if "where" in params:
        return "apn"
    if params.get("geometryType") == "esriGeometryEnvelope":
        return "envelope"
    return "buffer" if "distance" in params else "point"
