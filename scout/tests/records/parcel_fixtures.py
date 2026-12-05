"""Parcel features for the tests of work package AI-5.

Sources of the values:
- Parcel 15134280190000: the values of docs/rebuild/research/parcel-gis.md (verification rows 1 to 3).
  The legal description is the text of the Salt Lake County Recorder layer for this parcel
  (research request on 2026-11-15). It has no personal data. The polygon is synthetic. It has 1 ring
  with 7 vertices, as the research recorded.
- Lehi parcel 130230112: the id fields and the vesting document of the research request on 2026-11-15.
  PARCELID is a text field. PARCEL_NO is a number field. The other values are synthetic.
- The owner values are synthetic. They exist only to prove that the job drops them.
- Each other value is synthetic.
"""

from __future__ import annotations

import math
from typing import Any

from scout.connectors.arcgis import ArcgisFeature
from tests.records.area_report_fixtures import BOISE_LAT, BOISE_LON, LEHI_LAT, LEHI_LON, SLC_LAT, SLC_LON

SLC_APN = "15134280190000"
LEHI_APN = "130230112"
ADA_APN = "R1234567890"

SLC_LEGAL_TEXT = (
    "W 61 FT OF LOTS 1 & 44 BLK 3 QUAYLES ADD. TOGETHER WITH 1/2 VACATED ALLEY ABUTTING ON W "
    "3827-0033 5655-2141 6025-0813 6802-1540 8135-2970 9167-1581"
)
SLC_BOOK_PAGES = ("3827-0033", "5655-2141", "6025-0813", "6802-1540", "8135-2970", "9167-1581")

# Synthetic taxing entities. The sum of the rates is 0.010237. The county tax rate is 0.009611.
TAX_ENTITIES = (
    ("SALT LAKE COUNTY", 0.001394),
    ("SALT LAKE CITY SCHOOL DISTRICT", 0.004350),
    ("SALT LAKE CITY", 0.003178),
    ("SALT LAKE CITY LIBRARY", 0.000622),
    ("CENTRAL UTAH WATER CONSERVANCY", 0.000400),
    ("METROPOLITAN WATER DISTRICT", 0.000293),
)
OWNER_WORDS = ("OWNER", "CARE_NAME", "OWN_", "Synthetic Owner", "Synthetic Care", "PO BOX 1")


def offset(lon: float, lat: float, east_m: float, north_m: float) -> tuple[float, float]:
    """Return the point that is the given distance east and north of the point."""
    dx = east_m / (111_320.0 * math.cos(math.radians(lat)))
    return (lon + dx, lat + north_m / 110_574.0)


def polygon(lon: float, lat: float, corners_m: list[tuple[float, float]]) -> dict[str, Any]:
    """Return a GeoJSON polygon. corners_m are offsets from the point in meters, counterclockwise."""
    ring = [list(offset(lon, lat, east, north)) for east, north in corners_m]
    ring.append(ring[0])
    return {"type": "Polygon", "coordinates": [ring]}


def rectangle(lon: float, lat: float, west: float, south: float, east: float, north: float) -> dict[str, Any]:
    return polygon(lon, lat, [(west, south), (east, south), (east, north), (west, north)])


# 6 corners and the closing point: 7 vertices. The listing point is inside.
SLC_POLYGON = polygon(SLC_LON, SLC_LAT, [(-9, -15), (9, -15), (10, 0), (9, 15), (-9, 15), (-10, 0)])


def slco_parcel(geometry: bool = True) -> ArcgisFeature:
    return ArcgisFeature(
        attributes={
            "parcel_id": SLC_APN,
            "parcel_acres": 0.07,
            "property_type": 111,
            "lot_use": "R",
            "tax_year": 2026,
            "total_full_mkt": 351800,
            "full_mkt_total_land": 85400,
            "full_mkt_total_bldg": 266400,
            "taxable_value": 193490,
            "tax_rate": 0.009611,
            "tax_dist": "01V",
            "year_built": 1952,
            "total_sq_ft": 1200,
            "abv_grnd_sf": 1200,
            "num_housing_units": 1,
            "neighborhood_code": 215,
            "parent_parcel": None,
            "last_vesting": 13313531,
            "date_created": None,
        },
        geometry=SLC_POLYGON if geometry else None,
    )


def slco_legal() -> ArcgisFeature:
    return ArcgisFeature(attributes={"parcel_id": SLC_APN, "LegalDescription": SLC_LEGAL_TEXT})


def slco_zone() -> ArcgisFeature:
    return ArcgisFeature(
        attributes={
            "municipal_": "R-1-5000",
            "regional_c": "Single Family Residential",
            "zone_descr": "Single-family residential district",
            "municipali": "Salt Lake City",
            "authority_": "https://example.org/authority",
            "ordinance_": "https://example.org/ordinance/r-1-5000",
        }
    )


def lir_slco() -> ArcgisFeature:
    return ArcgisFeature(
        attributes={
            "PARCEL_ID": SLC_APN,
            "SUBDIV_NAME": "QUAYLES ADD",
            "EFFBUILT_YR": 1975,
            "CONST_MATERIAL": "Frame",
            "FLOORS_CNT": 1.0,
            "PRIMARY_RES": "Y",
            "PROP_CLASS": "Residential",
            "HOUSE_CNT": "1",
        }
    )


def tax_entities() -> list[ArcgisFeature]:
    return [
        ArcgisFeature(
            attributes={
                "ENT_DESC": name,
                "ENT_NBR": 1000 + n,
                "ENT_CODE": f"E{n}",
                "ENT_YR": 2026,
                "ENT_RATE": rate,
            }
        )
        for n, (name, rate) in enumerate(TAX_ENTITIES)
    ]


def slc_city_parcel() -> ArcgisFeature:
    """The Salt Lake City parcel row. The layer needs outFields=*, so the server sends owner fields."""
    return ArcgisFeature(
        attributes={
            "PARCEL_PIN": SLC_APN,
            "PARCEL_SID": "15-13-428-019-0000",
            "UNIT": None,
            "ZONING": "R-1/5000",
            "OVERLAYS": "Groundwater Source Protection",
            "OVDIST1": "GSP",
            "Landmark_Site": "N",
            "FP100YR": "N",
            "WUI": "N",
            "COMCOUNCIL": "Liberty Wells",
            "CITYCOUNCIL": 5,
            "PLAN_AREA": "Central Community",
            "SUBDIVISION": "QUAYLES ADDITION",
            "BLOCK": "3",
            "Lot": "1",
            "LEGAL_DESC": "W 61 FT OF LOTS 1 & 44 BLK 3 QUAYLES ADD",
            "ModDate": 1790812800000,
            "TOTAL_FULL_MKT": 355000,
            "PARCEL_ADDRESS": "1 Synthetic St",
            "OWN_NAME": "Synthetic Owner",
            "OWN_ADDR": "PO BOX 1",
            "CAREOF_NAME": "Synthetic Care",
            "MULTI_NAMES": "Synthetic Owner",
        }
    )


LEHI_POLYGON = rectangle(LEHI_LON, LEHI_LAT, -12, -18, 12, 18)


def lehi_parcel(*, owner_fields: bool = True) -> ArcgisFeature:
    attributes: dict[str, Any] = {
        "PARCELID": LEHI_APN,
        "PARCEL_NO": 130230112,
        "ACREAGE": 0.21,
        "MKT_CUR_VALUE": 612000,
        "TXBL_CUR_VALUE": 336600,
        "TOT_CUR_TAXES": 3101.55,
        "TAX_DISTRICT": "010",
        "YEARBLT_RES": 2004,
        "GLA_RES": 2450,
        "GLA_BEDROOMS_RES": 4,
        "BATHROOMS_RES": 2.5,
        "VESTING_DOC": "35321-2014",
        "BOOK_PAGE": 13023,
        "LEGAL_DESCR": "LOT 12, PLAT A, SYNTHETIC SUBDV. AREA 0.210 AC.",
        "SUB_NAME": "SYNTHETIC SUBDV",
        "ASMT_YEAR": 2026,
        "PROP_TYPE": 100,
        "TOTAL_UNIT_COUNT": 1,
        "UNIT_COUNT_1": 1,
    }
    if owner_fields:
        # A server that ignores outFields. The client must drop these fields.
        attributes.update(
            OWNER_NAME="Synthetic Owner", CARE_NAME="Synthetic Care", OWN_ADDR1="PO BOX 1", OWN_CITY="LEHI"
        )
    return ArcgisFeature(attributes=attributes, geometry=LEHI_POLYGON)


def lir_utah() -> ArcgisFeature:
    return ArcgisFeature(
        attributes={
            "PARCEL_ID": LEHI_APN,
            "PARCEL_ACRES": 0.21,
            "TOTAL_MKT_VALUE": 598000,
            "LAND_MKT_VALUE": 210000,
            "PROP_CLASS": "Residential",
            "PRIMARY_RES": "Y",
            "BUILT_YR": 2004,
            "BLDG_SQFT": 2450,
            "SUBDIV_NAME": "SYNTHETIC SUBDV",
            "TAX_DISTRICT": "010",
            "HOUSE_CNT": "1",
            "CURRENT_ASOF": 1790640000000,
        },
        geometry=LEHI_POLYGON,
    )


def ada_parcel(
    apn: str = ADA_APN,
    *,
    west: float = -10,
    south: float = -15,
    east: float = 10,
    north: float = 15,
    propcode: str = "R",
) -> ArcgisFeature:
    """An Ada County parcel. The text values have trailing spaces, as the layer has."""
    return ArcgisFeature(
        attributes={
            "PARCEL": f"{apn}   ",
            "PROPYEAR": 2026,
            "PROPCODE": f"{propcode}  ",
            "ZONING": "R-1C    ",
            "CODEAREA": "01-6   ",
            "TOTALVALUE": 540000,
            "HOMEEXEMPT": -125000,
            "ACRES": 0.18,
            "SUBNM": "SYNTHETIC SUB NO 2      ",
            "LEGAL1": "LOT 5 BLK 2     ",
            "LEGAL2": "SYNTHETIC SUB NO 2   ",
            "LEGAL3": "   ",
            "LEGAL4": None,
            "LEGAL5": None,
            "SECTION": "10 ",
        },
        geometry=rectangle(BOISE_LON, BOISE_LAT, west, south, east, north),
    )


def ada_buffer_parcels(*, containing: bool) -> list[ArcgisFeature]:
    """Return 101 Ada County parcels around the Boise point.

    100 parcels are 8 m or more from the point. With containing=True, 1 parcel contains the point.
    With containing=False, the nearest parcel is 3 m east of the point.
    """
    out: list[ArcgisFeature] = []
    for n in range(100):
        row, column = divmod(n, 10)
        west = 8.0 + column * 22.0
        south = -110.0 + row * 22.0
        out.append(ada_parcel(f"R90000{n:05d}", west=west, south=south, east=west + 20.0, north=south + 20.0))
    if containing:
        target = ada_parcel("R5550000001", west=-12, south=-12, east=6, north=12)
    else:
        target = ada_parcel("R5550000002", west=3, south=-4, east=7.5, north=4)
    # The target is in the middle of the list, so the order of the server does not select it.
    out.insert(50, target)
    return out


def ada_district(name: str, **more: Any) -> ArcgisFeature:
    return ArcgisFeature(attributes={"NAME": f"{name}  ", **more})


def ada_school() -> ArcgisFeature:
    return ArcgisFeature(attributes={"District": "Boise School District", "Zone": "1"})


def ada_plat() -> ArcgisFeature:
    return ArcgisFeature(
        attributes={
            "SubdivisionName": "SYNTHETIC SUB NO 2",
            "Instrument": "2004123456",
            "RecordedDate": 1088640000000,
            "RecorderPage": "8901",
            "InitialTaxYear": 2005,
        }
    )
