"""
Real-estate ingestion via RapidAPI — MULTI-PROVIDER with rotation + failover.

You subscribe (free) to several Zillow-family APIs on RapidAPI; they all use your
single account key. This module rotates across them and fails over when one is
rate-limited / quota-exhausted (429), so your effective ceiling is the SUM of all
the free tiers. Area-scoped, low-volume — fits the "pull the listings around my
route / pre-download an area" model.

Each provider has a built-in profile (host + search path + param style). Responses
are parsed by a TOLERANT Zillow-family parser that handles the small field-name
differences between providers, so adding/removing a provider is just editing
SCOUT_REALESTATE_PROVIDERS (comma list).

Pipeline: rotate→fetch (failover on 429) → normalize → upsert listing (geom from
lat/lng, else geocode) → append listing_snapshot (history) → notify on new ids.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx

from ..config import settings
from ..geocode import geocode
from . import ntfy


@dataclass
class ListingRecord:
    id: str
    source_site: str
    address: str | None
    lat: float | None
    lng: float | None
    price: int | None = None
    beds: int | None = None
    baths: float | None = None
    sqft: int | None = None
    status: str | None = None
    is_open_house: bool = False
    thumbnail_url: str | None = None    # front-of-house photo
    url: str | None = None              # link to the public listing page
    raw: dict = field(default_factory=dict)


class ProviderError(RuntimeError):
    pass


class RateLimited(ProviderError):
    """Provider returned 429 / quota exhausted — caller should fail over."""


def _as_int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _as_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ───────────────────────── tolerant Zillow-family parser ─────────────────────────

_LIST_KEYS = ("results", "props", "data", "searchResults", "properties",
              "listResults", "homes", "list")


def _find_list(data) -> list:
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for k in _LIST_KEYS:
        v = data.get(k)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):  # e.g. data.results
            inner = _find_list(v)
            if inner:
                return inner
    return []


def _addr(p) -> str | None:
    a = p.get("address")
    if isinstance(a, str):
        return a
    if isinstance(a, dict):
        parts = [a.get("streetAddress") or a.get("line"), a.get("city"),
                 a.get("state"), a.get("zipcode") or a.get("postal_code")]
        return ", ".join(str(x) for x in parts if x) or None
    return p.get("streetAddress") or p.get("formattedAddress")


def _num(p, *keys):
    for k in keys:
        v = p.get(k)
        if isinstance(v, dict):
            v = v.get("value")
        if v not in (None, ""):
            return v
    return None


def _img(p) -> str | None:
    for k in ("imgSrc", "image", "photo", "hiResImageLink", "imageUrl", "thumbnail"):
        v = p.get(k)
        if isinstance(v, str) and v:
            return v
    photos = p.get("photos") or p.get("responsivePhotos") or p.get("carouselPhotos")
    if isinstance(photos, list) and photos:
        first = photos[0]
        if isinstance(first, str):
            return first
        if isinstance(first, dict):
            return first.get("url") or first.get("href") or first.get("mixedSources", {}).get("jpeg", [{}])[0].get("url")
    return None


def _url(p, zpid) -> str | None:
    for k in ("detailUrl", "hdpUrl", "url", "permalink", "rdc_web_url"):
        v = p.get(k)
        if isinstance(v, str) and v:
            return v if v.startswith("http") else "https://www.zillow.com" + v
    if zpid:
        return f"https://www.zillow.com/homedetails/{zpid}_zpid/"
    return None


def parse_zillow_generic(data: dict) -> tuple[list[ListingRecord], int]:
    out = []
    for p in _find_list(data):
        if not isinstance(p, dict):
            continue
        zpid = p.get("zpid") or p.get("id") or p.get("property_id")
        lat = _as_float(_num(p, "latitude", "lat"))
        lng = _as_float(_num(p, "longitude", "lng", "lon"))
        rid = f"zillow:{zpid}" if zpid else None
        if not rid:
            continue
        out.append(ListingRecord(
            id=rid, source_site="zillow", address=_addr(p), lat=lat, lng=lng,
            price=_as_int(_num(p, "price", "listPrice", "unformattedPrice")),
            beds=_as_int(_num(p, "bedrooms", "beds")),
            baths=_as_float(_num(p, "bathrooms", "baths")),
            sqft=_as_int(_num(p, "livingArea", "area", "livingAreaValue", "sqft")),
            status=p.get("listingStatus") or p.get("homeStatus") or p.get("statusType"),
            thumbnail_url=_img(p), url=_url(p, zpid), raw=p,
        ))
    total_pages = _as_int((data or {}).get("totalPages")) or 1
    return out, total_pages


# ───────────────────────── provider registry ─────────────────────────

def _search_by_location(path: str, status_param: str = "status",
                        status_value: str = "forSale", location_param: str = "location"):
    def build(location: str, f: dict, page: int) -> dict:
        params = {location_param: location, "page": page, "output": "json"}
        if status_param:
            params[status_param] = status_value
        if f.get("min_beds"):
            params["bedsMin"] = f["min_beds"]
        if f.get("max_price"):
            params["maxPrice"] = f["max_price"]
        return {"method": "GET", "path": path, "params": params}
    return build


def _custom_profile() -> dict | None:
    """Build a provider profile from SCOUT_REALESTATE_CUSTOM_* env (no code needed)."""
    if not settings.realestate_custom_host:
        return None
    return {
        "host": settings.realestate_custom_host,
        "build": _search_by_location(
            settings.realestate_custom_path,
            settings.realestate_custom_status_param,
            settings.realestate_custom_status_value,
            settings.realestate_custom_location_param),
        "parse": parse_zillow_generic,
    }


# host + request builder + parser per provider. All Zillow-family → generic parser.
REGISTRY = {
    "zillow56": {
        "host": "zillow56.p.rapidapi.com",
        "build": _search_by_location("/search", "status", "forSale"),
        "parse": parse_zillow_generic,
    },
    "realtime_zillow": {
        "host": "real-time-zillow-data.p.rapidapi.com",
        "build": _search_by_location("/search", "status_type", "ForSale"),
        "parse": parse_zillow_generic,
    },
    "zillow_working": {
        "host": "zillow-working-api.p.rapidapi.com",
        "build": _search_by_location("/search/byaddress", "status", "forSale"),
        "parse": parse_zillow_generic,
    },
}


def _providers() -> list[str]:
    return [p.strip() for p in settings.realestate_providers.split(",") if p.strip()]


# ───────────────────────── fetch (rotation + failover) ─────────────────────────

async def _fetch_one(provider: str, location: str, filters: dict,
                     max_pages: int) -> list[ListingRecord]:
    prof = _custom_profile() if provider == "custom" else REGISTRY.get(provider)
    if not prof:
        raise ProviderError(f"unknown/unconfigured provider {provider!r}")
    host = prof["host"]
    headers = {"X-RapidAPI-Key": settings.rapidapi_key, "X-RapidAPI-Host": host}
    records: list[ListingRecord] = []
    async with httpx.AsyncClient(headers=headers, timeout=30.0) as c:
        page = 1
        while page <= max_pages:
            req = prof["build"](location, filters, page)
            r = await c.request(req["method"], f"https://{host}{req['path']}",
                                params=req.get("params"), json=req.get("json"))
            if r.status_code == 429:
                raise RateLimited(f"{provider}: 429 rate-limited / quota exhausted")
            if r.status_code in (401, 403):
                raise RateLimited(f"{provider}: not subscribed / auth ({r.status_code})")
            if r.status_code == 404:
                raise ProviderError(f"{provider}: 404 (wrong endpoint/host or unsubscribed)")
            r.raise_for_status()
            recs, total_pages = prof["parse"](r.json())
            records.extend(recs)
            if page >= total_pages or not recs:
                break
            page += 1
    return records


async def _fetch(conn, location: str, filters: dict, max_pages: int) -> tuple[str, list[ListingRecord]]:
    """Try providers in a rotating order; fail over on 429/auth. Returns (provider, records)."""
    if not settings.rapidapi_key:
        raise ProviderError("SCOUT_RAPIDAPI_KEY is not set — add it to .env")
    provs = _providers()
    if not provs:
        raise ProviderError("no providers configured (SCOUT_REALESTATE_PROVIDERS)")
    # rotate starting point to spread usage across the free tiers
    offset = (await conn.fetchval("SELECT count(*) FROM listing_area_pulls") or 0) % len(provs)
    ordered = provs[offset:] + provs[:offset]
    errors = []
    for p in ordered:
        try:
            recs = await _fetch_one(p, location, filters, max_pages)
            if recs:
                return p, recs
            errors.append(f"{p}: 0 results")
        except RateLimited as exc:
            errors.append(str(exc))
            continue
        except ProviderError as exc:
            errors.append(str(exc))
            continue
    raise ProviderError("all providers failed/exhausted → " + " | ".join(errors))


# ───────────────────────── ingest ─────────────────────────

async def _upsert(conn, rec: ListingRecord) -> bool:
    """Upsert a listing + append a snapshot. Returns True if it was new."""
    if (rec.lat is None or rec.lng is None) and rec.address:
        coords = await geocode(rec.address)
        if coords:
            rec.lat, rec.lng = coords
    if rec.lat is None or rec.lng is None:
        return False

    existed = await conn.fetchval("SELECT 1 FROM listings WHERE id=$1", rec.id)
    await conn.execute(
        """INSERT INTO listings
             (id, source_site, address, geom, price, beds, baths, sqft, status,
              is_open_house, thumbnail_url, details, last_seen)
           VALUES ($1,$2,$3, ST_MakePoint($4,$5)::geography, $6,$7,$8,$9,$10,$11,$12,$13::jsonb, now())
           ON CONFLICT (id) DO UPDATE SET
             address=EXCLUDED.address, geom=EXCLUDED.geom, price=EXCLUDED.price,
             beds=EXCLUDED.beds, baths=EXCLUDED.baths, sqft=EXCLUDED.sqft,
             status=EXCLUDED.status, thumbnail_url=EXCLUDED.thumbnail_url,
             details=EXCLUDED.details, last_seen=now()""",
        rec.id, rec.source_site, rec.address, rec.lng, rec.lat, rec.price,
        rec.beds, rec.baths, rec.sqft, rec.status, rec.is_open_house,
        rec.thumbnail_url, json.dumps({"listing_url": rec.url}),
    )
    await conn.execute(
        """INSERT INTO listing_snapshots (listing_id, price, status, raw)
           VALUES ($1,$2,$3,$4::jsonb)""",
        rec.id, rec.price, rec.status, json.dumps(rec.raw)[:200000],
    )
    return not existed


async def pull_area(conn, location: str, filters: dict | None = None,
                    *, max_pages: int = 1, notify: bool = True) -> dict:
    """Fetch + ingest listings for a location string (city/zip). Tracks a job run."""
    filters = filters or {}
    await conn.execute(
        """INSERT INTO scrape_jobs (id, kind, target, enabled)
           VALUES ('realestate-pull','realestate',$1,TRUE)
           ON CONFLICT (id) DO UPDATE SET target=EXCLUDED.target""", location)
    run_id = await conn.fetchval(
        "INSERT INTO job_runs (job_id, status) VALUES ('realestate-pull','running') RETURNING id")
    try:
        provider, records = await _fetch(conn, location, filters, max_pages)
        new_count = 0
        for rec in records:
            if await _upsert(conn, rec):
                new_count += 1
        await conn.execute(
            "INSERT INTO listing_area_pulls (source_site, label, listings) VALUES ($1,$2,$3)",
            provider, location, len(records))
        await conn.execute(
            "UPDATE job_runs SET status='ok', finished_at=now(), rows_written=$2 WHERE id=$1",
            run_id, len(records))
    except Exception as exc:  # noqa: BLE001
        await conn.execute(
            "UPDATE job_runs SET status='error', finished_at=now(), error=$2 WHERE id=$1",
            run_id, str(exc)[:500])
        raise

    if notify and new_count:
        from urllib.parse import quote
        from ..notifications import notify as push_notify
        await push_notify("listing", "New listings",
                          f"{new_count} new listing(s) in {location}",
                          data={"location": location, "count": new_count,
                                "link": f"tab=listings&q={quote(location)}"})
    return {"location": location, "provider": provider,
            "fetched": len(records), "new": new_count}
