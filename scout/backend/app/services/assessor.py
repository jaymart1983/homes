"""Parcel / assessor lookup at a point (best-effort, keyless where possible).

Coverage today:
  • Meridian, ID — token-free ArcGIS Server (parcel APN, situs address, zoning, acreage).
  • Ada County — county-wide assessor (assessed value, last sale, year built, ...) ONLY when
    an `ada_arcgis_token` secret is set (the public Ada County hub layer is token-gated).

Every call is wrapped: outside coverage or on any error → None, so callers never break.
ArcGIS point-in-polygon is unreliable across SR transforms, so we intersect a tiny envelope
around the point and take the first feature. Cached ~1 day per rounded point."""
from __future__ import annotations

import time

import httpx

from . import secrets

_cache: dict = {}
_TTL = 86400
_UA = {"User-Agent": "scout-selfhosted/0.2 (personal)"}

# Token-free Meridian parcels (Meridian + impact area only).
_MERIDIAN = ("https://gis.meridiancity.org/server/rest/services/CD/AGOL_Parcels"
             "/FeatureServer/0/query")
# Ada County hub parcels — county-wide but token-gated (services3 AGOL).
_ADA = ("https://services3.arcgis.com/hrGHbYKdjpN9Dagg/ArcGIS/rest/services/Parcels"
        "/FeatureServer/0/query")


def _envelope(lat: float, lng: float, pad: float = 0.0008) -> str:
    return f"{lng - pad},{lat - pad},{lng + pad},{lat + pad}"


def _num(v):
    try:
        f = float(v)
        return f if f > -1e8 else None
    except (TypeError, ValueError):
        return None


async def _query(url: str, lat: float, lng: float, out_fields: str, token: str | None = None):
    params = {
        "geometry": _envelope(lat, lng), "geometryType": "esriGeometryEnvelope",
        "inSR": 4326, "spatialRel": "esriSpatialRelIntersects", "outFields": out_fields,
        "returnGeometry": "false", "resultRecordCount": 1, "f": "json",
    }
    if token:
        params["token"] = token
    async with httpx.AsyncClient(timeout=18.0, headers=_UA) as c:
        r = await c.get(url, params=params)
        r.raise_for_status()
        j = r.json()
    if j.get("error"):
        return None
    feats = j.get("features") or []
    return (feats[0].get("attributes") or {}) if feats else None


def _first(a: dict, *keys):
    """First non-empty attribute among candidate field names (case-insensitive)."""
    low = {k.lower(): v for k, v in a.items()}
    for k in keys:
        v = low.get(k.lower())
        if v not in (None, "", " "):
            return v
    return None


async def _meridian(lat: float, lng: float):
    a = await _query(_MERIDIAN, lat, lng, "PARCEL,ADDRESS,CITY_STATE,ZONING,ACRES")
    if not a:
        return None
    return {
        "apn": _first(a, "PARCEL"),
        "address": _first(a, "ADDRESS"),
        "zoning": _first(a, "ZONING"),
        "acreage": _num(_first(a, "ACRES")),
        "assessed_value": None, "last_sale_price": None, "last_sale_date": None,
        "year_built": None,
        "source": "meridian_gis",
    }


async def _ada(lat: float, lng: float, token: str):
    # Field names are not documented without a token; pull all and map best-effort.
    a = await _query(_ADA, lat, lng, "*", token=token)
    if not a:
        return None
    sale_dt = _first(a, "SaleDate", "LastSaleDate", "SALE_DATE", "DEEDDATE")
    if isinstance(sale_dt, (int, float)) and sale_dt > 1e11:   # epoch ms → year-month-day
        import datetime as _dt
        try:
            sale_dt = _dt.datetime.utcfromtimestamp(sale_dt / 1000).date().isoformat()
        except Exception:  # noqa: BLE001
            sale_dt = None
    return {
        "apn": _first(a, "PARCEL", "ParcelNumber", "PIN", "TaxAcct"),
        "address": _first(a, "ADDRESS", "SitusAddress", "PROP_ADDR"),
        "zoning": _first(a, "ZONING", "Zone", "ZONE_CODE"),
        "acreage": _num(_first(a, "ACRES", "Acreage", "GISAcres", "DEED_ACRES")),
        "assessed_value": _num(_first(a, "TotalValue", "AssessedValue", "TOTAL_VAL",
                                      "MarketValue", "TOTALVAL")),
        "last_sale_price": _num(_first(a, "SalePrice", "LastSalePrice", "SALE_PRICE")),
        "last_sale_date": sale_dt,
        "year_built": _num(_first(a, "YearBuilt", "YEAR_BUILT", "YrBuilt")),
        "source": "ada_county",
    }


async def parcel(lat: float, lng: float) -> dict | None:
    """Best-effort parcel/assessor record at a point. None when uncovered or on error."""
    key = (round(lat, 5), round(lng, 5))
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _TTL:
        return hit[1]
    out = None
    token = await secrets.get_secret("ada_arcgis_token")
    if token:
        try:
            out = await _ada(lat, lng, token)
        except Exception:  # noqa: BLE001
            out = None
    if not out:
        try:
            out = await _meridian(lat, lng)
        except Exception:  # noqa: BLE001
            out = None
    _cache[key] = (now, out)
    return out
