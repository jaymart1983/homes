"""
Scraper control API (port 9100). The backend / web UI call this to run a scrape;
the noVNC relay (port 6080) surfaces the live browser when a site challenges us.

  POST /scrape   {site, location, max_pages}  -> drive browser, ingest to backend
  GET  /captcha                               -> relay status (pending? noVNC url)
  GET  /health
"""
from __future__ import annotations

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .browser import browser
from .config import cfg
from .relay import relay
from .sites import events as events_site
from .sites import redfin, zillow

app = FastAPI(title="Scout Scraper", version="0.1.0")

SITES = {"redfin": redfin, "zillow": zillow}


class ScrapeBody(BaseModel):
    site: str = "redfin"
    location: str = "Boise, ID"
    max_pages: int = 1
    with_photos: bool = True


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "sites": list(SITES), "captcha": relay.status()}


@app.get("/captcha")
async def captcha() -> dict:
    return relay.status()


@app.get("/debug/redfin")
async def debug_redfin(location: str = "Boise, ID") -> dict:
    async with browser.lock:
        page = await browser.page()
        return await redfin.debug_gis(page, location)


@app.get("/debug/redfin_auto")
async def debug_redfin_auto(location: str = "Boise, ID") -> dict:
    async with browser.lock:
        page = await browser.page()
        return await redfin.debug_autocomplete(page, location)


@app.get("/debug/redfin_photo")
async def debug_redfin_photo(url: str) -> dict:
    async with browser.lock:
        page = await browser.page()
        return await redfin.debug_photo(page, url)


@app.get("/debug/redfin_detail")
async def debug_redfin_detail(url: str) -> dict:
    """Inspect Redfin's home-detail API for a listing so we can map fact fields.
    Returns top-level keys (and a few candidate paths) from below/aboveTheFold."""
    async with browser.lock:
        page = await browser.page()
        return await redfin.debug_detail(page, url)


@app.get("/debug/redfin_fetch")
async def debug_redfin_fetch(url: str) -> dict:
    """Diagnose the in-page fetch() path (what og_photos actually sees)."""
    async with browser.lock:
        page = await browser.page()
        return await page.evaluate(
            """async (u) => {
                try {
                  const r = await fetch(u, {credentials:'include',
                    headers:{'accept':'text/html,application/xhtml+xml'}});
                  const t = await r.text(); const low = t.toLowerCase();
                  const m = t.match(/<meta property="og:image" content="([^"]+)"/);
                  return {ok: r.ok, status: r.status, length: t.length,
                          has_og: !!m, og: m && m[1],
                          cdn_cgi: low.includes('/cdn-cgi/'),
                          req_blocked: low.includes('request blocked'),
                          access_denied: low.includes('access denied'),
                          could_not_satisfy: low.includes('could not be satisfied'),
                          head: t.slice(0, 200)};
                } catch(e) { return {error: String(e)}; }
            }""", url)


async def _ingest(listings: list[dict], location: str) -> dict:
    async with httpx.AsyncClient(timeout=30.0) as c:
        r = await c.post(f"{cfg.backend_url}/realestate/ingest",
                         json={"listings": listings, "location": location})
        r.raise_for_status()
        return r.json()


class EventsBody(BaseModel):
    location: str = "Boise, ID"
    urls: list[str] | None = None      # optional: AI-extension-supplied event pages
    lat: float | None = None
    lng: float | None = None
    radius_mi: float | None = None


@app.post("/scrape_events")
async def scrape_events(body: EventsBody) -> dict:
    async with browser.lock:
        page = await browser.page()
        try:
            evs = await events_site.scrape(page, body.location, body.urls,
                                           lat=body.lat, lng=body.lng, radius_mi=body.radius_mi)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"events scrape failed: {exc}")
    return {"location": body.location, "events": evs, "count": len(evs)}


class EnrichBody(BaseModel):
    listings: list[dict]               # [{id, url}]


@app.post("/enrich_photos")
async def enrich_photos(body: EnrichBody) -> dict:
    """Gentle og:image fetch for given listing URLs; returns {id: photo_url}."""
    by_url = {l["url"]: l["id"] for l in body.listings if l.get("url")}
    async with browser.lock:
        page = await browser.page()
        # og_photos uses in-page fetch(), which is same-origin only — the shared
        # page may be on about:blank (post-restart) or an events site, so land on
        # redfin.com first. Without this the whole batch throws "Failed to fetch".
        if "redfin.com" not in (page.url or ""):
            await page.goto("https://www.redfin.com/", wait_until="domcontentloaded")
        res = await redfin.og_photos(page, list(by_url.keys()), limit=len(by_url) or 1)
    return {
        "photos": {by_url[u]: p for u, p in res.get("photos", {}).items() if u in by_url},
        "no_photo": [by_url[u] for u in res.get("no_og", []) if u in by_url],
        "blocked": [by_url[u] for u in res.get("blocked", []) if u in by_url],
    }


@app.post("/enrich_details")
async def enrich_details(body: EnrichBody) -> dict:
    """One detail-page fetch per listing → og:image photo + parsed facts (year built,
    lot, HOA, days-on-Redfin, tax, assessment). Returns {details:{id:{photo,facts}},
    no_data:[id], blocked:[id]}."""
    by_url = {l["url"]: l["id"] for l in body.listings if l.get("url")}
    if not by_url:
        return {"details": {}, "no_data": [], "blocked": []}
    async with browser.lock:
        page = await browser.page()
        if "redfin.com" not in (page.url or ""):
            await page.goto("https://www.redfin.com/", wait_until="domcontentloaded")
        res = await redfin.listing_details(page, list(by_url.keys()))
    return {
        "details": {by_url[u]: v for u, v in res.get("details", {}).items() if u in by_url},
        "no_data": [by_url[u] for u in res.get("no_data", []) if u in by_url],
        "blocked": [by_url[u] for u in res.get("blocked", []) if u in by_url],
    }


class CaptchaCampBody(BaseModel):
    location: str = "Idaho"


@app.post("/scrape_campgrounds_captcha")
async def scrape_campgrounds_captcha(body: CaptchaCampBody) -> dict:
    """CAPTCHA-gated Idaho/ReserveAmerica campground scrape. Pauses for a human solve
    via the relay. Only called for human-approved jobs."""
    from .sites import idaho
    async with browser.lock:
        page = await browser.page()
        try:
            return await idaho.scrape(page, body.location, relay)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"idaho scrape failed: {exc}")


@app.post("/scrape")
async def scrape(body: ScrapeBody) -> dict:
    mod = SITES.get(body.site)
    if not mod:
        raise HTTPException(400, f"unknown site {body.site!r}")
    async with browser.lock:
        page = await browser.page()
        try:
            listings = await mod.scrape(page, body.location, body.max_pages,
                                        with_photos=body.with_photos)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"{body.site} scrape failed: {exc}")
        await browser.human_pause()
    ingested = await _ingest(listings, body.location) if listings else {"new": 0, "received": 0}
    return {"site": body.site, "location": body.location,
            "scraped": len(listings), **ingested}
